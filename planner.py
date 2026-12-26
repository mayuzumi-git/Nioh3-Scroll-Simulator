"""Reachability scanner & guided beam-search reroll sequence planner."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from scroll_sim import ScrollEngine, ScrollState, SlotState, u32_at, value_level


@dataclass(frozen=True, slots=True)
class TargetSpec:
    label: str
    effect_ids: FrozenSet[int]  # accept any of these IDs (e.g. A/B star pair)
    min_roll: int = 0


def build_effect_catalog(engine: ScrollEngine) -> List[Dict[str, object]]:
    """Build grouped effect catalog across all legal scroll reroll effects (cols 59..62)."""
    by_name: Dict[str, List[int]] = defaultdict(list)
    for eid in engine.gd.scroll_effect_ids:
        eff = engine.gd.effects_by_id[eid]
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
                "special": bool(first.is_special),
                "category": first.category,
                "weights": list(first.scroll_weights),
                "group_keys": sorted({engine.gd.effects_by_id[i].group_key for i in ids}),
                "variants": [
                    {
                        "effect_id": i,
                        "group_key": engine.gd.effects_by_id[i].group_key,
                        "category": engine.gd.effects_by_id[i].category,
                        "conflict_lo": engine.gd.effects_by_id[i].conflict_lo,
                        "conflict_hi": engine.gd.effects_by_id[i].conflict_hi,
                    }
                    for i in ids
                ],
            }
        )
    catalog.sort(key=lambda x: (x["special"], -int(x["star"]), str(x["name"])))
    return catalog


def _is_grace_slot(engine: ScrollEngine, slot: SlotState) -> bool:
    if slot.is_grace:
        return True
    eff = engine.gd.effects_by_id.get(slot.effect_id)
    return bool(eff.is_grace) if eff else False


def _paint_insert_at(slots: Tuple[SlotState, ...], paint_ok: bool) -> Optional[int]:
    return next((j for j, s in enumerate(slots) if s.is_grace), len(slots)) if paint_ok else None


def _shift_locked(cur_locked: FrozenSet[int], added: Optional[SlotState], insert_at: Optional[int]) -> FrozenSet[int]:
    if added is None or insert_at is None or not cur_locked:
        return cur_locked
    return frozenset(idx + 1 if idx >= insert_at else idx for idx in cur_locked)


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
    guides = engine._get_fast_candidates(state.item_id, state.rarity, col, (False, True))
    pool_by_id = {c.effect_id: c for c in (*pool_cands, *guides)}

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

    free = [
        s
        for i, s in enumerate(state.slots)
        if (not s.is_locked)
        and (i not in user_locked)
        and (not s.is_placeholder)
        and (not (s.is_grace or (lock_grace and _is_grace_slot(engine, s))))
    ]
    special_rerollable_now = sum(s.is_special_slot for s in free)
    normal_rerollable_now = len(free) - special_rerollable_now
    # A completed R4 masterpiece can gain a normal slot on a later R5 clear.
    future = state
    if state.rarity == 4 and state.revision > 1 and engine.finishing_eligible(state):
        future = replace(state, rarity=5)
    future_painting = int(engine.painting_eligible(future))
    max_target_slots = normal_rerollable_now + future_painting
    unmet = [t for t in targets if _matching_locked(t) is None]
    special_need = sum(any(engine.gd.effects_by_id[eid].is_special for eid in t.effect_ids
                           if eid in engine.gd.effects_by_id) for t in unmet)
    if special_need > special_rerollable_now:
        errors.append(f"指引目标 ({special_need}) 超过未锁定指引槽数量 ({special_rerollable_now})。请取消锁槽2或更换战界绘卷。")
    unmet_targets = len(unmet) - special_need
    if unmet_targets > max_target_slots:
        locked_note = f"，已额外锁定 {len(user_locked)} 个槽位" if user_locked else ""
        errors.append(
            f"待洗普通目标数量 ({unmet_targets}) 超过可用可洗词条槽位上限 ({max_target_slots}，当前可洗 {normal_rerollable_now} + 可添画 {future_painting}{locked_note})。"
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
                    f"「{t.label}」不在当前绘卷的洗词条候选池中（请核对绘卷类型和稀有度）。"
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
    rule_mode: str = "both",
) -> Dict[str, object]:
    """BFS scan to find every effect reachable within max_depth clears and its shortest path."""
    t0 = time.perf_counter()
    max_depth = max(1, min(int(max_depth), 6))
    max_states_per_depth = max(50, min(int(max_states_per_depth), 2500))
    init_locked = _resolve_user_locked(engine, initial_state, locked_slot_indices)

    # Store parent pointers: node_id -> (parent_id, round_num, choice, special_rules, cur_locked, state)
    nodes: List[Tuple[int, int, Optional[int], bool, FrozenSet[int], ScrollState]] = [
        (-1, 0, None, True, init_locked, initial_state)
    ]
    # hits[effect_id] = dict with earliest_round, best_roll, best_value, hit_count, best_node_id, source
    hits: Dict[int, Dict[str, object]] = {}

    def record_hit(
        eid: int, rnd: int, roll: int, val: int, node_id: int, slot_idx: int, source: str, enabled: bool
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
                "special_rules": enabled,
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
                    entry["special_rules"] = enabled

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
            offers_only = depth == max_depth and not engine.finishing_eligible(st) and not engine.painting_eligible(st)
            choices, paint_ok, _, _, branches, rules = engine.search_round(st, rule_mode, offers_only)
            if not offers_only and not branches:
                truncated = True
            states_explored += 1

            insert_at = _paint_insert_at(st.slots, paint_ok)

            # Record offered rerolls only on unlocked, unprotected slots
            for j, (slot_idx, cand) in enumerate(choices, 1):
                if slot_idx in cur_locked:
                    continue
                if lock_grace and _is_grace_slot(engine, st.slots[slot_idx]):
                    continue
                record_hit(cand.effect_id, depth, cand.roll, cand.value, nid, slot_idx, "洗出", rules[j])

            # Expand branches respecting locks and shifting indices across 添画
            for enabled, (choice_idx, next_st, added) in zip(rules, branches):
                if choice_idx is not None:
                    if choice_idx in cur_locked:
                        continue
                    if lock_grace and _is_grace_slot(engine, st.slots[choice_idx]):
                        continue
                next_locked = _shift_locked(cur_locked, added, insert_at)

                if added is not None:
                    new_nid = len(nodes)
                    nodes.append((nid, depth, choice_idx, enabled, next_locked, next_st))
                    record_hit(added.effect_id, depth, added.roll, added.value, new_nid, -1, "添画", enabled)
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
                        nodes.append((nid, depth, choice_idx, enabled, next_locked, next_st))
                        next_frontier.append(new_nid)
        frontier = next_frontier
        if not frontier:
            break

    # Reconstruct concise path strings for each hit
    def build_path(nid: int, final_choice: Optional[int], final_source: str, final_rnd: int, enabled: bool) -> List[Dict[str, object]]:
        chain: List[Tuple[int, Optional[int], bool]] = []
        cur = nid
        while cur > 0:
            parent, rnd, ch, rule, _, _ = nodes[cur]
            chain.append((rnd, ch, rule))
            cur = parent
        chain.reverse()
        if final_source != "添画":
            chain.append((final_rnd, final_choice, enabled))
        return [
            {
                "round": r,
                "choice": c,
                "special_rules": rule,
                "label": "不替换" if c is None else f"换槽位{c + 1}",
            }
            for r, c, rule in chain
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
                "special": bool(eff and eff.is_special),
                "color_grade": eff.color_grade if eff else 0,
                "category": eff.category if eff else 0,
                "earliest_round": rnd,
                "best_roll": int(info["best_roll"]),
                "best_value": int(info["best_value"]),
                "hit_count": int(info["hit_count"]),
                "source": source,
                "path": build_path(nid, slot_idx if source == "洗出" else None, source, rnd, bool(info["special_rules"])),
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

    theoretical = engine.get_theoretical_reroll_pool(initial_state, init_locked, rule_mode != "off")
    if rule_mode == "both":
        off = {x["effect_id"]: x for x in engine.get_theoretical_reroll_pool(initial_state, init_locked, False)}
        for row in theoretical:
            other = off[row["effect_id"]]
            row.update(off_weight=other["weight"], off_prob_pct=other["base_prob_pct"])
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


def _target_values(engine: ScrollEngine, state: ScrollState, targets: Sequence[TargetSpec], available: Set[int]):
    """Rank same-name numerical variants by simulator values, independently of color."""
    level = value_level(state.rarity, state.level)
    row = engine.gd.rarity_roll_rows[state.rarity]
    lo, hi = u32_at(row, 28), u32_at(row, 32)
    lower, maxima = set(), {}
    for target in targets:
        effects = [engine.gd.effects_by_id.get(i) for i in target.effect_ids]
        if any(not e or e.is_star or e.is_special for e in effects):
            continue
        if len({e.name for e in effects}) != 1:
            continue
        # Compare identical rolls. Equal curves (including non-numerical effects)
        # remain interchangeable. A higher maximum wins, then the average.
        scores, possible = {}, set()
        for eff in effects:
            values = [engine.normalize_slot(eff.id, r, level)[2]
                      for r in range(max(lo, target.min_roll), hi + 1)]
            if values:
                scores[eff.id] = (max(values), sum(values))
                if eff.id in available:
                    possible.update(values)
        if scores:
            best = max(scores.values())
            lower.update(i for i, score in scores.items() if score < best)
        if len(possible) > 1 and max(possible) > 0:
            maxima[target] = max(possible)
    return lower, maxima


def _is_lower(slot, lower):
    # A saved pre-3.01.01 green Life can be below the new base value of 400.
    return slot.effect_id in lower or (slot.effect_id == 0xE618 and 0xA73D in lower and slot.value < 400)


def _match_targets_on_state(slots, targets, lower):
    """Map each matched slot to its target, preferring the stronger version."""
    matched = {}
    roll_sum = drops = 0
    for t in targets:
        best = None
        for i, slot in enumerate(slots):
            if slot.effect_id not in t.effect_ids or slot.roll < t.min_roll or i in matched:
                continue
            rank = (not _is_lower(slot, lower), slot.roll)
            if best is None or rank > best[0]:
                best = (rank, i)
        if best is not None:
            (preferred, roll), i = best
            matched[i] = t
            roll_sum += roll
            drops += not preferred
    return matched, drops, roll_sum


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
    maximize_values: bool = False,
    rule_mode: str = "both",
) -> Dict[str, object]:
    """Prioritize high variants, optionally optimizing actual values before path length."""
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
    # A protected low variant cannot be improved. Avoid searching past a complete
    # solution when every remaining downgrade is forced by a lock or the pool.
    available = {s.effect_id for s in initial_state.slots}
    for reveal in (True, False):
        col = engine.weight_slot(initial_state.item_id, initial_state.mode, reveal)
        available.update(c.effect_id for c in engine._get_fast_candidates(
            initial_state.item_id, initial_state.rarity, col, None))
    if any(i not in init_locked and not s.is_locked and s.is_special_slot
           for i, s in enumerate(initial_state.slots)):
        col = engine.weight_slot(initial_state.item_id, initial_state.mode, True)
        available.update(c.effect_id for c in engine._get_fast_candidates(
            initial_state.item_id, initial_state.rarity, col, (False, True)))
    lower, maxima = _target_values(engine, initial_state, targets, available)
    initial, drops0, r0 = _match_targets_on_state(initial_state.slots, targets, lower)
    forced = {t for i, t in initial.items() if _is_lower(initial_state.slots[i], lower)
              and (i in init_locked or initial_state.slots[i].is_locked)}
    min_drops = sum(t in forced or not ((t.effect_ids - lower) & available) for t in targets)

    # Equal weight per numerical target, regardless of its unit. A manual lock
    # is immutable, so its shortfall cannot justify exploring extra rounds.
    optimize = maximize_values and bool(maxima)
    unit = 1_000_000
    def value_score(slots, matched):
        if not optimize:
            return 0
        return sum(slots[i].value * unit // maxima[t] for i, t in matched.items() if t in maxima)

    ceiling = len(maxima) * unit if optimize else 0
    if optimize:
        for i, t in initial.items():
            slot = initial_state.slots[i]
            if t in maxima and (slot.is_locked or i in init_locked):
                ceiling -= unit - slot.value * unit // maxima[t]

    # Node storage: (parent_id, state, choice, special_rules, paint_ok, paint_draw, paint_thresh, paint_added, round_num, cur_locked)
    nodes: List[
        Tuple[
            int,
            ScrollState,
            Optional[int],
            bool,
            bool,
            int,
            int,
            Optional[SlotState],
            int,
            FrozenSet[int],
        ]
    ] = [(-1, initial_state, None, True, False, 0, 0, None, 0, init_locked)]

    beam: List[Tuple[int, int]] = [(0, 0)]  # (score, node_id)
    seen: Set[Tuple[object, ...]] = {(initial_state.dedup_key(), init_locked)}
    # Share one tree across all subsets of downgraded targets. Keep the best
    # complete tier as a fallback, but continue searching for fewer downgrades.
    best_tier = (n_targets + 1, 0, max_rounds + 1)
    solutions = []
    if len(initial) == n_targets:
        best_tier = (drops0, -value_score(initial_state.slots, initial), 0)
        solutions.append((-r0, 0))
    best_partial = (len(initial), r0, 0)
    states_explored = 0
    init_n_slots = len(initial_state.slots)

    for rnd in range(1, max_rounds + 1):
        if best_tier[:2] == (min_drops, -ceiling):
            break
        next_candidates: List[Tuple[int, int]] = []
        detours = []
        for _, nid in beam:
            st = nodes[nid][1]
            cur_locked = nodes[nid][9]
            _, paint_ok, paint_draw, paint_thresh, branches, rules = engine.search_round(st, rule_mode)
            if not branches:
                validation["warnings"].append("缺少 R5 恩宠数据，无法推算点睛后的状态。")
                break
            states_explored += 1

            matched = _match_targets_on_state(st.slots, targets, lower)[0] if (lock_matched_slots and not optimize) else None
            insert_at = _paint_insert_at(st.slots, paint_ok)

            for enabled, (choice_idx, next_st, added) in zip(rules, branches):
                if choice_idx is not None:
                    if choice_idx in cur_locked:
                        continue
                    if lock_grace and _is_grace_slot(engine, st.slots[choice_idx]):
                        continue

                    if matched is not None and choice_idx in matched:
                        old_s = st.slots[choice_idx]
                        new_s = next_st.slots[choice_idx]
                        target = matched[choice_idx]
                        if not _is_lower(old_s, lower) and (
                            new_s.effect_id not in target.effect_ids or _is_lower(new_s, lower)
                            or new_s.roll <= old_s.roll
                        ):
                            continue

                next_locked = _shift_locked(cur_locked, added, insert_at)
                found, drops, rsum = _match_targets_on_state(next_st.slots, targets, lower)
                mc = len(found)
                complete = mc == n_targets
                if best_tier[:2] == (min_drops, -ceiling) and not (complete and drops == min_drops):
                    continue
                dk = (next_st.dedup_key(), next_locked)
                if dk in seen:
                    continue
                seen.add(dk)
                new_nid = len(nodes)
                nodes.append(
                    (nid, next_st, choice_idx, enabled, paint_ok, paint_draw, paint_thresh, added, rnd, next_locked)
                )
                if (mc, rsum) > best_partial[:2]:
                    best_partial = (mc, rsum, new_nid)
                points = value_score(next_st.slots, found)
                if complete:
                    tier = (drops, -points, rnd)
                    if tier < best_tier:
                        best_tier = tier
                        solutions.clear()
                    if tier == best_tier:
                        solutions.append((0 if optimize else -rsum, new_nid))
                if optimize:
                    score = ((mc - drops) * 10 + mc) * 10 * unit + points
                    if not complete:
                        detours.append((points, mc - drops, mc, new_nid))
                else:
                    extra_slot_bonus = 200 if len(next_st.slots) > init_n_slots else 0
                    score = (mc - drops) * 100000 + mc * 10000 + rsum * 10 + extra_slot_bonus + next_st.pity * 5
                next_candidates.append((score, new_nid))

        next_candidates.sort(key=lambda x: x[0], reverse=True)
        beam = next_candidates[:beam_width]
        if detours and len(next_candidates) > beam_width:
            # Retain routes that traded an existing target for a stronger roll.
            # Otherwise complete but mediocre states can fill the entire beam.
            detours.sort(reverse=True)
            reserve = {entry[-1] for entry in detours[:beam_width // 4]}
            extras = [pair for pair in next_candidates if pair[1] in reserve]
            main = [pair for pair in next_candidates if pair[1] not in reserve]
            beam = main[:beam_width - len(extras)] + extras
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
            parent_id, st_after, choice, enabled, pok, pdraw, pthresh, padded, rnum, _ = nodes[idx]
            st_before = nodes[parent_id][1]
            choices_snap = engine._alternatives(st_before, st_before.counter, False, enabled)
            step_dict = _describe_step(
                engine, rnum, st_before, choice, choices_snap, pok, pdraw, pthresh, padded, st_after
            )
            step_dict["special_rules"] = enabled
            if padded is not None:
                grace_before = next((j for j, s in enumerate(st_before.slots) if _is_grace_slot(engine, s)), None)
                grace_after = next((j for j, s in enumerate(st_after.slots) if _is_grace_slot(engine, s)), None)
                if grace_before is not None and grace_after is not None and grace_after != grace_before:
                    step_dict["grace_shifted"] = {"from": grace_before, "to": grace_after}
            steps.append(step_dict)
        final_st = nodes[sol_nid][1]
        found, _, rsum = _match_targets_on_state(final_st.slots, targets, lower)
        return {
            "rounds": len(steps),
            "matched_count": len(found),
            "downgraded": [t.label for i, t in found.items() if _is_lower(final_st.slots[i], lower)],
            "target_slots": [
                {**final_st.slots[i].to_dict(i, engine), "max_value": maxima.get(t)}
                for i, t in found.items()
            ],
            "roll_sum": rsum,
            "steps": steps,
            "final_state": final_st.to_dict(engine),
        }

    solutions.sort()
    out_solutions = [reconstruct(nid) for _, nid in solutions[:max_solutions]]

    best_partial_info = None
    if not out_solutions and best_partial[2] > 0:
        best_partial_info = reconstruct(best_partial[2])

    return {
        "found": len(out_solutions) > 0,
        "already_satisfied": best_tier[2] == 0,
        "maximize_values": maximize_values,
        "numeric_targets": len(maxima),
        "validation": validation,
        "protection": protection_info,
        "solutions": out_solutions,
        "best_partial": best_partial_info,
        "max_rounds": max_rounds,
        "beam_width": beam_width,
        "states_explored": states_explored,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
