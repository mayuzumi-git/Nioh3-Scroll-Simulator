"""Reachability scanner & guided beam-search reroll sequence planner."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from scroll_sim import ScrollEngine, ScrollState, SlotState, u32_at


@dataclass(frozen=True)
class TargetSpec:
    label: str
    effect_ids: FrozenSet[int]  # accept any of these IDs (e.g. A/B star pair)
    min_roll: int = 0


def build_effect_catalog(engine: ScrollEngine) -> List[Dict[str, object]]:
    """Build grouped effect catalog across all legal scroll reroll effects (cols 59..62)."""
    by_name: Dict[str, List[int]] = defaultdict(list)
    for eid in engine.gd.scroll_effect_ids:
        eff = engine.gd.effects_by_id[eid]
        if eff.is_special:
            continue
        by_name[eff.name].append(eid)

    catalog: List[Dict[str, object]] = []
    for name, ids in by_name.items():
        ids.sort()
        first = engine.gd.effects_by_id[ids[0]]
        catalog.append(
            {
                "name": name,
                "effect_ids": ids,
                "effect_hexes": [f"0x{i:04X}" for i in ids],
                "star": first.is_star,
                "category": first.category,
                "weights": list(first.scroll_weights),
                "group_keys": sorted({engine.gd.effects_by_id[i].group_key for i in ids}),
            }
        )
    catalog.sort(key=lambda x: (-int(x["star"]), str(x["name"])))
    return catalog


def _is_grace_slot(engine: ScrollEngine, slot: SlotState) -> bool:
    if slot.is_grace:
        return True
    eff = engine.gd.effects_by_id.get(slot.effect_id)
    return bool(eff.is_grace) if eff else False


def _resolve_user_locked(
    engine: ScrollEngine, state: ScrollState, locked_slot_indices: Sequence[int]
) -> FrozenSet[int]:
    n = len(state.slots)
    out = set()
    for raw_idx in locked_slot_indices:
        idx = int(raw_idx)
        if not (0 <= idx < n):
            continue
        s = state.slots[idx]
        if s.is_locked or s.is_placeholder or _is_grace_slot(engine, s):
            continue
        out.add(idx)
    return frozenset(out)


def validate_targets(
    engine: ScrollEngine,
    state: ScrollState,
    targets: Sequence[TargetSpec],
    locked_slot_indices: Sequence[int] = (),
    lock_grace: bool = True,
) -> Dict[str, object]:
    """Pre-check whether requested target effects are legally co-obtainable."""
    warnings: List[str] = []
    errors: List[str] = []

    if not targets:
        return {"ok": True, "errors": [], "warnings": []}

    col = engine.weight_slot(state.item_id, state.mode, True)
    pool_cands = engine._get_fast_candidates(state.item_id, state.rarity, col, None)
    pool_by_id = {c.effect_id: c for c in pool_cands}

    user_locked = _resolve_user_locked(engine, state, locked_slot_indices)
    effective_locked_pairs = [
        (i, s) for i, s in enumerate(state.slots) if s.is_locked or i in user_locked
    ]
    effective_locked_slots = [s for _, s in effective_locked_pairs]
    locked_groups = {s.group_key for s in effective_locked_slots}
    locked_lo = 0
    locked_hi = 0
    for s in effective_locked_slots:
        lo, hi = engine._group_conflicts.get(s.group_key, (0, 0))
        locked_lo |= lo
        locked_hi |= hi

    def _slot_label(idx: int, slot: SlotState) -> str:
        eff = engine.gd.effects_by_id.get(slot.effect_id)
        name = eff.name if eff else f"0x{slot.effect_id:04X}"
        kind = "固定" if slot.is_locked else "已保护"
        return f"槽位{idx + 1}「{name}」({kind})"

    def _matching_locked(t: TargetSpec) -> Optional[Tuple[int, SlotState]]:
        for i, s in effective_locked_pairs:
            if s.effect_id in t.effect_ids and s.roll >= t.min_roll:
                return (i, s)
        return None

    def _conflicting_locked(cands: Sequence[object]) -> List[Tuple[int, SlotState]]:
        out = []
        for i, s in effective_locked_pairs:
            lo, hi = engine._group_conflicts.get(s.group_key, (0, 0))
            if any(
                c.group_key == s.group_key
                or (c.conflict_lo & lo) != 0
                or (c.conflict_hi & hi) != 0
                for c in cands
            ):
                out.append((i, s))
        return out

    rerollable_now = sum(
        1
        for i, s in enumerate(state.slots)
        if (not s.is_locked)
        and (i not in user_locked)
        and (not s.is_placeholder)
        and (not (s.is_grace or (lock_grace and _is_grace_slot(engine, s))))
    )
    future_painting = 1 if engine.painting_eligible(state) else 0
    max_target_slots = rerollable_now + future_painting

    satisfied_by_locked = 0
    for t in targets:
        if _matching_locked(t) is not None:
            satisfied_by_locked += 1

    unmet_targets = len(targets) - satisfied_by_locked
    if unmet_targets > max_target_slots:
        locked_note = f"，已额外锁定 {len(user_locked)} 个槽位" if user_locked else ""
        errors.append(
            f"待洗目标数量 ({unmet_targets}) 超过可用可洗词条槽位上限 ({max_target_slots}，当前可洗 {rerollable_now} + 可添画 {future_painting}{locked_note})。"
        )

    caps = engine.capacities(state.rarity)
    for s in effective_locked_slots:
        if (s.eff_flags & 0x03) == 0 and caps[s.category] > 0:
            caps[s.category] -= 1

    valid_options_per_target: List[List[object]] = []
    for t in targets:
        matched_locked = _matching_locked(t)
        in_pool = [pool_by_id[eid] for eid in t.effect_ids if eid in pool_by_id]
        if not in_pool:
            if matched_locked is not None:
                warnings.append(f"「{t.label}」已由{_slot_label(*matched_locked)}满足。")
            else:
                errors.append(
                    f"「{t.label}」不在当前绘卷的洗词条候选池中（可能仅限战界初生词条或当前稀有度不可洗）。"
                )
            valid_options_per_target.append([])
            continue

        non_conflicting = [
            c for c in in_pool
            if c.group_key not in locked_groups
            and (c.conflict_lo & locked_lo) == 0
            and (c.conflict_hi & locked_hi) == 0
        ]
        if not non_conflicting:
            if matched_locked is not None:
                warnings.append(f"「{t.label}」已由{_slot_label(*matched_locked)}提供，无需再洗。")
            else:
                conf = _conflicting_locked(in_pool)
                conf_desc = "、".join(_slot_label(i, s) for i, s in conf) if conf else "已固定/已保护词条"
                errors.append(f"「{t.label}」与{conf_desc}互斥，无法同时存在。")
            valid_options_per_target.append([])
            continue
        valid_options_per_target.append(non_conflicting)

    # Check pairwise conflicts when every option of A conflicts with every option of B
    for i in range(len(targets)):
        opts_a = valid_options_per_target[i]
        if not opts_a:
            continue
        for j in range(i + 1, len(targets)):
            opts_b = valid_options_per_target[j]
            if not opts_b:
                continue
            compatible_pair = False
            for a in opts_a:
                for b in opts_b:
                    if (
                        a.group_key != b.group_key
                        and (a.conflict_lo & b.conflict_lo) == 0
                        and (a.conflict_hi & b.conflict_hi) == 0
                    ):
                        compatible_pair = True
                        break
                if compatible_pair:
                    break
            if not compatible_pair:
                errors.append(f"「{targets[i].label}」与「{targets[j].label}」同组或互斥，无法同时出现。")

    # Category capacity rough check
    cat_needed: Dict[int, int] = defaultdict(int)
    for t, opts in zip(targets, valid_options_per_target):
        if opts and len({c.category for c in opts}) == 1:
            cat = opts[0].category
            cat_needed[cat] += 1
    for cat, need in cat_needed.items():
        if need > caps[cat]:
            warnings.append(f"分类 {cat} 的目标数 ({need}) 可能超过剩余容量上限 ({caps[cat]})。")

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}


def _describe_step(
    engine: ScrollEngine,
    round_num: int,
    state_before: ScrollState,
    choice: Optional[int],
    choices: List[Tuple[int, SlotState]],
    paint_ok: bool,
    paint_draw: int,
    paint_threshold: int,
    paint_added: Optional[SlotState],
    state_after: ScrollState,
) -> Dict[str, object]:
    chosen_slot_dict = None
    if choice is not None:
        for idx, cand in choices:
            if idx == choice:
                chosen_slot_dict = cand.to_dict(idx, engine)
                break
    return {
        "round": round_num,
        "counter_before": state_before.counter,
        "counter_after": state_after.counter,
        "choice": choice,
        "action_label": "不替换词条" if choice is None else f"替换槽位 {choice + 1}",
        "chosen_effect": chosen_slot_dict,
        "offered": [cand.to_dict(idx, engine) for idx, cand in choices],
        "painting_success": paint_ok,
        "painting_draw": paint_draw,
        "painting_threshold": paint_threshold,
        "painting_effect": paint_added.to_dict(
            next((j for j, s in enumerate(state_after.slots) if s == paint_added), len(state_after.slots) - 1),
            engine,
        ) if paint_added is not None else None,
        "state_after": state_after.to_dict(engine),
    }


def scan_reachable(
    engine: ScrollEngine,
    initial_state: ScrollState,
    max_depth: int = 4,
    max_states_per_depth: int = 600,
    locked_slot_indices: Sequence[int] = (),
    lock_grace: bool = True,
) -> Dict[str, object]:
    """BFS scan to find every effect reachable within max_depth clears and its shortest path."""
    t0 = time.perf_counter()
    max_depth = max(1, min(int(max_depth), 6))
    max_states_per_depth = max(50, min(int(max_states_per_depth), 2500))
    init_locked = _resolve_user_locked(engine, initial_state, locked_slot_indices)

    # Store parent pointers: node_id -> (parent_id, round_num, choice, effect_id, cur_locked, state)
    nodes: List[Tuple[int, int, Optional[int], Optional[int], FrozenSet[int], ScrollState]] = [
        (-1, 0, None, None, init_locked, initial_state)
    ]
    # hits[effect_id] = dict with earliest_round, best_roll, best_value, hit_count, best_node_id, source
    hits: Dict[int, Dict[str, object]] = {}

    def record_hit(
        eid: int, rnd: int, roll: int, val: int, node_id: int, slot_idx: int, source: str
    ) -> None:
        entry = hits.get(eid)
        if entry is None:
            hits[eid] = {
                "effect_id": eid,
                "earliest_round": rnd,
                "best_roll": roll,
                "best_value": val,
                "hit_count": 1,
                "best_node_id": node_id,
                "slot": slot_idx,
                "source": source,
            }
        else:
            entry["hit_count"] = int(entry["hit_count"]) + 1
            if roll > int(entry["best_roll"]) or (
                roll == int(entry["best_roll"]) and rnd < int(entry["earliest_round"])
            ):
                entry["best_roll"] = roll
                entry["best_value"] = val
                if rnd <= int(entry["earliest_round"]):
                    entry["best_node_id"] = node_id
                    entry["slot"] = slot_idx
                    entry["source"] = source

    frontier: List[int] = [0]
    seen_global: Set[Tuple[object, ...]] = {(initial_state.dedup_key(), init_locked)}
    states_explored = 0
    truncated = False

    for depth in range(1, max_depth + 1):
        next_frontier: List[int] = []
        if len(frontier) > max_states_per_depth:
            frontier = frontier[:max_states_per_depth]
            truncated = True
        for nid in frontier:
            _, _, _, _, cur_locked, st = nodes[nid]
            choices, paint_ok, _, _, branches = engine.predict_round_fast(st)
            states_explored += 1

            insert_at = (
                next((j for j, s in enumerate(st.slots) if s.is_grace), len(st.slots))
                if paint_ok
                else None
            )

            # Record offered rerolls only on unlocked, unprotected slots
            for slot_idx, cand in choices:
                if slot_idx in cur_locked:
                    continue
                if lock_grace and _is_grace_slot(engine, st.slots[slot_idx]):
                    continue
                record_hit(cand.effect_id, depth, cand.roll, cand.value, nid, slot_idx, "洗出")

            # Expand branches respecting locks and shifting indices across 添画
            for choice_idx, next_st, added in branches:
                if choice_idx is not None:
                    if choice_idx in cur_locked:
                        continue
                    if lock_grace and _is_grace_slot(engine, st.slots[choice_idx]):
                        continue
                if added is not None and insert_at is not None:
                    next_locked = frozenset(
                        idx + 1 if idx >= insert_at else idx for idx in cur_locked
                    )
                else:
                    next_locked = cur_locked

                if added is not None:
                    new_nid = len(nodes)
                    nodes.append((nid, depth, choice_idx, added.effect_id, next_locked, next_st))
                    record_hit(added.effect_id, depth, added.roll, added.value, new_nid, -1, "添画")
                    if depth < max_depth:
                        dk = (next_st.dedup_key(), next_locked)
                        if dk not in seen_global:
                            seen_global.add(dk)
                            next_frontier.append(new_nid)
                elif depth < max_depth:
                    dk = (next_st.dedup_key(), next_locked)
                    if dk not in seen_global:
                        seen_global.add(dk)
                        new_nid = len(nodes)
                        nodes.append((nid, depth, choice_idx, None, next_locked, next_st))
                        next_frontier.append(new_nid)
        frontier = next_frontier
        if not frontier:
            break

    # Reconstruct concise path strings for each hit
    def build_path(nid: int, final_choice: Optional[int], final_source: str, final_rnd: int) -> List[Dict[str, object]]:
        chain: List[Tuple[int, Optional[int]]] = []
        cur = nid
        if final_source == "添画":
            while cur > 0:
                parent, rnd, ch, _, _, _ = nodes[cur]
                chain.append((rnd, ch))
                cur = parent
            chain.reverse()
        else:
            while cur > 0:
                parent, rnd, ch, _, _, _ = nodes[cur]
                chain.append((rnd, ch))
                cur = parent
            chain.reverse()
            chain.append((final_rnd, final_choice))
        return [
            {
                "round": r,
                "choice": c,
                "label": "不替换" if c is None else f"换槽位{c + 1}",
            }
            for r, c in chain
        ]

    reachable_list: List[Dict[str, object]] = []
    for eid, info in hits.items():
        eff = engine.gd.effects_by_id.get(eid)
        slot_idx = int(info["slot"])
        source = str(info["source"])
        rnd = int(info["earliest_round"])
        nid = int(info["best_node_id"])
        reachable_list.append(
            {
                "effect_id": eid,
                "effect_hex": f"0x{eid:04X}",
                "name": eff.name if eff else f"0x{eid:04X}",
                "star": bool(eff.is_star) if eff else False,
                "category": eff.category if eff else 0,
                "earliest_round": rnd,
                "best_roll": int(info["best_roll"]),
                "best_value": int(info["best_value"]),
                "hit_count": int(info["hit_count"]),
                "source": source,
                "path": build_path(nid, slot_idx if source == "洗出" else None, source, rnd),
            }
        )

    reachable_list.sort(
        key=lambda x: (
            -int(x["star"]),
            int(x["earliest_round"]),
            -int(x["best_roll"]),
            str(x["name"]),
        )
    )

    theoretical = engine.get_theoretical_reroll_pool(initial_state)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    return {
        "max_depth": max_depth,
        "states_explored": states_explored,
        "truncated": truncated,
        "elapsed_ms": elapsed_ms,
        "protection": {
            "locked_slot_indices": sorted(init_locked),
            "lock_grace": bool(lock_grace),
        },
        "reachable_count": len(reachable_list),
        "reachable_star_count": sum(1 for x in reachable_list if x["star"]),
        "reachable": reachable_list,
        "theoretical_pool_count": len(theoretical),
        "theoretical_pool": theoretical,
    }


def _match_targets_on_state(
    slots: Sequence[SlotState], targets: Sequence[TargetSpec]
) -> Tuple[int, List[int], int]:
    """Return (matched_count, matched_slot_indices, roll_sum_of_matched)."""
    used_slots: Set[int] = set()
    matched_slots: List[int] = []
    roll_sum = 0
    for t in targets:
        best_idx = -1
        best_roll = -1
        for i, s in enumerate(slots):
            if i in used_slots:
                continue
            if s.effect_id in t.effect_ids and s.roll >= t.min_roll:
                if s.roll > best_roll:
                    best_roll = s.roll
                    best_idx = i
        if best_idx >= 0:
            used_slots.add(best_idx)
            matched_slots.append(best_idx)
            roll_sum += best_roll
    return len(matched_slots), matched_slots, roll_sum


def plan_reroll_sequence(
    engine: ScrollEngine,
    initial_state: ScrollState,
    targets: Sequence[TargetSpec],
    max_rounds: int = 12,
    beam_width: int = 350,
    max_solutions: int = 3,
    lock_matched_slots: bool = True,
    locked_slot_indices: Sequence[int] = (),
    lock_grace: bool = True,
) -> Dict[str, object]:
    """Guided beam search for shortest reroll sequences matching all targets."""
    t0 = time.perf_counter()
    init_locked = _resolve_user_locked(engine, initial_state, locked_slot_indices)
    protection_info = {
        "locked_slot_indices": sorted(init_locked),
        "lock_grace": bool(lock_grace),
    }
    validation = validate_targets(
        engine,
        initial_state,
        targets,
        locked_slot_indices=init_locked,
        lock_grace=lock_grace,
    )
    if not validation["ok"]:
        return {
            "found": False,
            "validation": validation,
            "protection": protection_info,
            "solutions": [],
            "states_explored": 0,
            "elapsed_ms": 0.0,
        }

    max_rounds = max(1, min(int(max_rounds), 25))
    beam_width = max(50, min(int(beam_width), 1500))
    max_solutions = max(1, min(int(max_solutions), 5))
    n_targets = len(targets)
    all_target_ids: Set[int] = set()
    for t in targets:
        all_target_ids.update(t.effect_ids)

    # Check if already satisfied at round 0
    m0, _, r0 = _match_targets_on_state(initial_state.slots, targets)
    if m0 == n_targets:
        return {
            "found": True,
            "already_satisfied": True,
            "validation": validation,
            "protection": protection_info,
            "solutions": [
                {
                    "rounds": 0,
                    "roll_sum": r0,
                    "steps": [],
                    "final_state": initial_state.to_dict(engine),
                }
            ],
            "states_explored": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    # Node storage: (parent_id, state, choice, choices_snap, paint_ok, paint_draw, paint_thresh, paint_added, round_num, cur_locked)
    nodes: List[
        Tuple[
            int,
            ScrollState,
            Optional[int],
            List[Tuple[int, SlotState]],
            bool,
            int,
            int,
            Optional[SlotState],
            int,
            FrozenSet[int],
        ]
    ] = [(-1, initial_state, None, [], False, 0, 0, None, 0, init_locked)]

    beam: List[Tuple[int, int]] = [(0, 0)]  # (score, node_id)
    seen: Set[Tuple[object, ...]] = {(initial_state.dedup_key(), init_locked)}
    solutions: List[Tuple[int, int, int]] = []  # (rounds, -roll_sum, node_id)
    best_partial = (m0, r0, 0)
    states_explored = 0

    for rnd in range(1, max_rounds + 1):
        next_candidates: List[Tuple[int, int]] = []
        found_this_round = False
        for _, nid in beam:
            st = nodes[nid][1]
            cur_locked = nodes[nid][9]
            choices, paint_ok, paint_draw, paint_thresh, branches = engine.predict_round_fast(st)
            states_explored += 1

            # Determine which slots already match targets (to optionally lock)
            _, matched_idxs, _ = _match_targets_on_state(st.slots, targets)
            matched_set = set(matched_idxs)

            # Insertion index used by scroll_sim when 添画 triggers on this state
            insert_at = (
                next((j for j, s in enumerate(st.slots) if s.is_grace), len(st.slots))
                if paint_ok
                else None
            )

            for choice_idx, next_st, added in branches:
                if choice_idx is not None:
                    # Respect user-locked slots (including slot 2 / 三界六道指引)
                    if choice_idx in cur_locked:
                        continue
                    # Respect dynamic Grace slot protection regardless of slot shifts
                    if lock_grace and _is_grace_slot(engine, st.slots[choice_idx]):
                        continue

                if lock_matched_slots and choice_idx in matched_set:
                    # Allow only if replacing with a strictly better roll of a target effect
                    old_s = st.slots[choice_idx]
                    new_s = next_st.slots[choice_idx]
                    if not (new_s.effect_id in all_target_ids and new_s.roll > old_s.roll):
                        continue

                # Shift user-locked indices across 添画 insertion so newly painted slot is never accidentally locked
                if added is not None and insert_at is not None:
                    next_locked = frozenset(
                        idx + 1 if idx >= insert_at else idx for idx in cur_locked
                    )
                else:
                    next_locked = cur_locked

                mc, _, rsum = _match_targets_on_state(next_st.slots, targets)
                if (mc, rsum) > (best_partial[0], best_partial[1]):
                    best_partial = (mc, rsum, len(nodes))

                if mc == n_targets:
                    sol_nid = len(nodes)
                    nodes.append(
                        (nid, next_st, choice_idx, choices, paint_ok, paint_draw, paint_thresh, added, rnd, next_locked)
                    )
                    solutions.append((rnd, -rsum, sol_nid))
                    found_this_round = True
                    continue

                if found_this_round:
                    continue

                dk = (next_st.dedup_key(), next_locked)
                if dk in seen:
                    continue
                seen.add(dk)

                # Heuristic score: prioritize matched targets, roll quality, unlocked extra slot, non-empty pity progress
                extra_slot_bonus = 200 if len(next_st.slots) > len(initial_state.slots) else 0
                score = mc * 10000 + rsum * 10 + extra_slot_bonus + next_st.pity * 5
                new_nid = len(nodes)
                nodes.append(
                    (nid, next_st, choice_idx, choices, paint_ok, paint_draw, paint_thresh, added, rnd, next_locked)
                )
                next_candidates.append((score, new_nid))

        if found_this_round:
            # Stop at earliest round that achieves full match!
            break

        next_candidates.sort(key=lambda x: x[0], reverse=True)
        beam = next_candidates[:beam_width]
        if not beam:
            break

    def reconstruct(sol_nid: int) -> Dict[str, object]:
        chain: List[int] = []
        cur = sol_nid
        while cur > 0:
            chain.append(cur)
            cur = nodes[cur][0]
        chain.reverse()
        steps: List[Dict[str, object]] = []
        for idx in chain:
            parent_id, st_after, choice, choices_snap, pok, pdraw, pthresh, padded, rnum, _ = nodes[idx]
            st_before = nodes[parent_id][1]
            step_dict = _describe_step(
                engine, rnum, st_before, choice, choices_snap, pok, pdraw, pthresh, padded, st_after
            )
            if padded is not None:
                grace_before = next((j for j, s in enumerate(st_before.slots) if _is_grace_slot(engine, s)), None)
                grace_after = next((j for j, s in enumerate(st_after.slots) if _is_grace_slot(engine, s)), None)
                if grace_before is not None and grace_after is not None and grace_after != grace_before:
                    step_dict["grace_shifted"] = {"from": grace_before, "to": grace_after}
            steps.append(step_dict)
        final_st = nodes[sol_nid][1]
        mc, _, rsum = _match_targets_on_state(final_st.slots, targets)
        return {
            "rounds": len(steps),
            "matched_count": mc,
            "roll_sum": rsum,
            "steps": steps,
            "final_state": final_st.to_dict(engine),
        }

    solutions.sort(key=lambda x: (x[0], x[1]))
    out_solutions = [reconstruct(nid) for _, _, nid in solutions[:max_solutions]]

    best_partial_info = None
    if not out_solutions and best_partial[2] > 0:
        best_partial_info = reconstruct(best_partial[2])

    return {
        "found": len(out_solutions) > 0,
        "already_satisfied": False,
        "validation": validation,
        "protection": protection_info,
        "solutions": out_solutions,
        "best_partial": best_partial_info,
        "max_rounds": max_rounds,
        "beam_width": beam_width,
        "states_explored": states_explored,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
