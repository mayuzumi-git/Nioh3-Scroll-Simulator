"""Recover possible reroll counters from a seed state and visible offers."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import replace
from itertools import product
from math import prod
from time import perf_counter

from scroll_sim import _LCG_JUMPS, ScrollEngine, ScrollState, Stream, reroll_seed

MASK = 0xFFFFFFFF
MAX_CHECKS = 40_000_000
TOO_MANY = "组合过多，请缩小最大洗练次数；确定同名槽位未洗过时，可关闭同名重算。"


def _number(raw, label, low, high):
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = int(str(raw).strip())
        if low <= value <= high:
            return value
    except ValueError:
        pass
    raise ValueError(f"{label}需填写 {low}～{high} 的整数。")


def _parse_rows(engine, base, rows):
    if base.rarity not in (3, 4, 5) or not 1 <= len(base.slots) <= 7:
        raise ValueError("请先载入有效的绘卷。")
    if not isinstance(rows, list) or len(rows) > 7 or not all(isinstance(r, dict) for r in rows):
        raise ValueError("请按顺序填写绘卷槽位。")
    order = list(range(len(base.slots)))
    added = len(rows) == len(order) + 1
    if added and engine.painting_eligible(base):
        at = next((i for i, s in enumerate(base.slots) if s.is_grace), len(order))
        order.insert(at, None)
    if [r["base_index"] for r in rows] != order:
        raise ValueError("请按初始槽位顺序填写，添画只能在恩宠前新增一次。")

    grade = base.rarity
    normal_by_name = defaultdict(set)
    special_by_name = defaultdict(set)
    for eff in engine._scroll_rows:
        if eff.is_special:
            special_by_name[eff.name].add(eff.id)
    for reveal in (True, False):
        col = engine.weight_slot(base.item_id, base.mode, reveal)
        for c in engine._get_fast_candidates(base.item_id, grade, col, None):
            normal_by_name[engine.gd.effects_by_id[c.effect_id].name].add(c.effect_id)
    rolls = engine.legal_rolls(grade)
    options, observations = [], {}
    for i, (index, row) in enumerate(zip(order, rows)):
        original = base.slots[index] if index is not None else None
        label = f"槽位 {i + 1}"
        name = str(row.get("effect_name") or "").strip()
        cand = str(row.get("cand_name") or "").strip()
        value = _number(row.get("value"), label + " 当前数值", -999999, 999999)
        cv = _number(row.get("cand_value"), label + " 候选数值", -999999, 999999)
        initial = original.to_dict(i, engine) if original else None
        if original and not initial["rerollable"]:
            if cand or cv is not None or (name and name != initial["name"]) or value not in (None, original.value):
                raise ValueError(label + " 是固定槽，请核对绘卷参数。")
            options.append([[original]])
            continue
        if not cand and (not observations or cv is not None):
            raise ValueError(label + " 请填写本轮候选词条。")
        by_name = special_by_name if initial and initial["special_slot"] else normal_by_name
        if cand and cand not in by_name:
            raise ValueError(label + " 候选词条不在该绘卷词条池中，请从列表选择。")
        observations[i] = (by_name.get(cand), cv)
        same_name = original is not None and initial["name"] == name
        if same_name and value is None and not row.get("retry_same"):
            options.append([[original]])
            continue
        if not same_name and name not in by_name:
            raise ValueError(label + " 当前词条无效，请从列表选择。")
        variants = []
        ids = set(by_name.get(name, ()))
        if same_name:
            ids.add(original.effect_id)
        for eid in sorted(ids):
            slots = []
            for roll in rolls:
                slot = engine._make_slot(eid, roll, grade, base.level, i, slot_flag=original.slot_flag if original else 0)
                if original and eid == original.effect_id:
                    slot = replace(original, value=slot.value, roll=roll)
                if value is None or slot.value == value:
                    slots.append(slot)
            # A saved value can predate a balance patch (e.g. green Life in 3.01.01).
            if same_name and original.effect_id == eid and value == original.value and original not in slots:
                slots.insert(0, original)
            if slots:
                variants.append(slots)
        if not variants:
            raise ValueError(label + " 当前数值不符，请核对或留空。")
        options.append(variants)
    if not observations:
        raise ValueError("这张绘卷没有可洗槽位。")
    # The same displayed name may have two IDs. Reject a pair only if every
    # possible combination is incompatible, as in the planner's pre-check.
    for i, variants in enumerate(options):
        for j in range(i):
            if all(_conflict(engine, a[0], b[0]) for a in variants for b in options[j]):
                raise ValueError(f"槽位 {i+1} 当前词条与槽位 {j+1} 重复或互斥，请核对。")
    return options, observations, order, normal_by_name, special_by_name


def _conflict(engine, a, b):
    if a.is_grace or b.is_grace or a.is_placeholder or b.is_placeholder:
        return False
    lo, hi = engine._group_conflicts.get(a.group_key, (0, 0))
    other_lo, other_hi = engine._group_conflicts.get(b.group_key, (0, 0))
    return a.group_key == b.group_key or bool(lo & other_lo or hi & other_hi)


def _offer_filters(engine, state, observations, special_rules):
    """Exact high-word intervals for consecutive known offers, including f32 rounding."""
    prior, filters = [], []
    for i, (ids, _) in observations.items():
        if not ids:
            break
        category, pool = engine._replacement_pool(state, i, prior, special_rules, state.rarity)
        total = 1 + sum(w for _, w in pool)
        allowed = bytearray(65536)
        groups = set()
        def ticket(word):
            return Stream.index_from_word(word, total)

        # draw_weighted uses <=, so the very first entry gets the extra ticket.
        start = 0
        for pos, (eid, weight) in enumerate(pool):
            end = start + weight + (pos == 0)
            if eid in ids:
                lo = bisect_left(range(65536), start, key=ticket)
                hi = bisect_left(range(65536), end, key=ticket)
                allowed[lo:hi] = b"\x01" * (hi - lo)
                groups.add(engine.gd.effects_by_id[eid].group_key)
            start = end
        if not groups:
            return []
        filters.append((i, category, allowed))
        if len(groups) != 1:
            break
        prior.append(groups.pop())
    return filters


def _screen(state, counter, filters, sums):
    # After k draws the contribution of the unknown sum is S * 69069**k.
    # Obtain the constant part from the engine itself with empty entries.
    hits = sums
    for i, category, allowed in filters:
        _, rng = reroll_seed(state.seed, state.rarity, i, counter, ())
        if category:
            rng.high_word()
        rng.high_word()
        a, b = _LCG_JUMPS[rng.draws][0], rng.state
        hits = [s for s in hits if allowed[((a * s + b) & MASK) >> 16]]
        if not hits:
            break
    return hits


def _matches(offers, observed):
    for i, slot in offers:
        ids, value = observed[i]
        if ids and slot.effect_id not in ids:
            return False
        if value is not None and slot.value != value:
            return False
    return True


def _after_skip(engine, state, painting):
    # Match what actually happened, rather than guessing the hidden pity counter.
    state = replace(state, counter=(state.counter + 1) & 0xFFFF)
    if engine.finishing_eligible(state):
        return engine.apply_finishing_touches(state)[0]
    if not painting:
        return state
    n = len(state.slots)
    slot = engine.replace_slot(state, n, state.counter, [], False)
    if engine.gd.effects_by_id[slot.effect_id].name != painting:
        return None
    at = next((i for i, s in enumerate(state.slots) if s.is_grace), n)
    return replace(state, slots=state.slots[:at] + (slot,) + state.slots[at:],
                   flags=state.flags | 0x20000000)


def infer_counter(engine: ScrollEngine, base: ScrollState, rows, max_counter=100, followup=None, special_rules=True):
    start = perf_counter()
    limit = _number(max_counter, "最大洗练次数", 0, 65535)
    if limit is None:
        raise ValueError("请填写最大洗练次数。")
    options, observed, order, normal_by_name, special_by_name = _parse_rows(engine, base, rows)
    added = None in order
    painting = ""
    next_names = {}
    if followup is not None:
        if not isinstance(followup, dict) or not isinstance(followup.get("names"), list):
            raise ValueError("请填写下一轮候选。")
        painting = str(followup.get("painting") or "").strip()
        if painting and (added or engine.finishing_eligible(base) or not engine.painting_eligible(base)):
            raise ValueError("这张绘卷不能再次添画。")
        next_order = order.copy()
        if painting and painting not in normal_by_name:
            raise ValueError("请从列表中选择实际添画的词条。")
        indices = list(observed)
        if painting:
            at = next((i for i, s in enumerate(base.slots) if s.is_grace), len(base.slots))
            next_order.insert(at, None)
            indices = sorted([i + (i >= at) for i in indices] + [at])
        if len(indices) != len(followup["names"]):
            raise ValueError("下一轮槽位数量不符，请检查是否触发添画。")
        for i, name in zip(indices, followup["names"]):
            name = str(name or "").strip()
            index = next_order[i]
            special = index is not None and base.slots[index].is_special_slot
            valid = special_by_name if special else normal_by_name
            if name and name not in valid:
                raise ValueError(f"下一轮槽位 {i+1} 候选无效，请从列表选择。")
            if name:
                next_names[i] = name
        if not next_names:
            raise ValueError("请至少填写一个下一轮候选。")
    # At most one original slot can be replaced per round. Painting can happen
    # alongside a replacement, but cannot already have happened at counter zero.
    minimum = max(int(added), sum(
        not any(base.slots[j] in v for v in variants)
        for j, variants in zip(order, options) if j is not None
    ))
    combos = prod(sum(map(len, variants)) for variants in options)
    if combos * (limit + 1) > MAX_CHECKS or combos > 1_000_000:
        raise ValueError(TOO_MANY)

    def changes(slots):
        return sum(s != base.slots[j] for s, j in zip(slots, order) if j is not None)

    # R5 boosts each slot separately, so equal weighted sums may diverge.
    split = bool(next_names) and engine.finishing_eligible(base)
    matches = {}
    checks = 0
    # A sum is interchangeable only with identical slot IDs. Different IDs can
    # exclude different effects from the pool even for the same displayed name.
    for variant in product(*options):
        template = replace(base, slots=tuple(v[0] for v in variant),
                           flags=base.flags | (0x20000000 if added else 0))
        filters = _offer_filters(engine, template, observed, special_rules)
        if not filters:
            continue
        sums, collisions, alternatives = {}, {}, defaultdict(list)
        for slots in product(*variant):
            key = sum(s.effect_id * min(s.roll, 100) for s in slots) & MASK
            if key in sums:
                if split:
                    alternatives[key].append(slots)
                    continue
                # Keep the representative requiring the fewest replacements.
                if changes(slots) < changes(sums[key]):
                    slots, sums[key] = sums[key], slots
                collisions[key] = min(collisions.get(key, 8), changes(slots))
            else:
                sums[key] = slots

        for counter in range(minimum, limit + 1):
            hits = _screen(template, counter, filters, sums)
            candidates = ((key, slots) for key in hits for slots in (sums[key], *alternatives.get(key, ())))
            for key, slots in candidates:
                if counter < len(base.slots) and changes(slots) > counter:
                    continue
                state = replace(template, counter=counter, slots=slots)
                checks += 1
                if checks > 30_000:
                    raise ValueError("符合条件的组合过多，请多填几个候选词条或缩小次数范围。")
                offers = engine._alternatives(state, counter, False, special_rules)
                if not _matches(offers, observed):
                    continue
                if next_names:
                    state = _after_skip(engine, state, painting)
                    if state is None:
                        continue
                    following = engine._alternatives(state, state.counter, False, followup.get("special_rules", special_rules))
                    if any(engine.gd.effects_by_id[s.effect_id].name != next_names[i]
                           for i, s in following if i in next_names):
                        continue
                if counter not in matches:
                    if len(matches) >= 500:
                        raise ValueError("匹配超过 500 个次数，请多填几个候选词条或缩小次数范围。")
                    matches[counter] = dict(counter=state.counter, original_counter=counter, state=state.to_dict(engine),
                                            sums=set(), variants=0, ambiguous=False)
                result = matches[counter]
                result["sums"].add(key)
                result["variants"] += 1
                result["ambiguous"] |= result["variants"] > 1 or collisions.get(key, 65536) <= counter

    results = [matches[c] for c in sorted(matches)]
    for result in results:
        result["distinct_S"] = len(result.pop("sums"))
    return dict(matches=results, combos=combos, counters_checked=limit + 1,
                elapsed_ms=round((perf_counter() - start) * 1000, 1))
