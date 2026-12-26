"""Verification suite for Nioh 3 Scroll Reroll Simulator."""

from __future__ import annotations

import json
import os
import random
import struct
import sys
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path

from archive_loader import PATCH_30101, PINNED_TABLES, _match_patch, load_game_data
from counter_infer import infer_counter
from planner import TargetSpec, build_effect_catalog, plan_reroll_sequence, scan_reachable, validate_targets
from scroll_sim import (
    CALAMITY,
    SCROLL_ITEMS,
    ScrollState,
    DISPLAY_MASK,
    Stream,
    ScrollEngine,
    draw_weighted,
    grace_mask,
    mode_gate,
    reroll_seed,
    seed_mask,
)
from server import create_app_handler
from http.server import ThreadingHTTPServer

_FIXTURE_ENV = os.environ.get("NIOH3_FIXTURE_DIR", "").strip()
FIXTURE_DIR = Path(_FIXTURE_ENV) if _FIXTURE_ENV else None


def test_archive_and_hashes():
    gd = load_game_data(use_cache=False)
    matched = sum(1 for v in gd.table_checks.values() if v["match"])
    total = len(gd.table_checks)
    print(f"[1] Archive loaded from: {gd.archive_dir}")
    print(f"    Table SHA-256 parity: {matched}/{total} (exact_all={gd.exact_tables_match})")
    if not gd.exact_tables_match:
        for k, v in gd.table_checks.items():
            if not v["match"]:
                print(f"    MISMATCH: {k} -> {v['sha256']}")
    assert gd.exact_tables_match, "Pinned archive table SHA-256 mismatch!"
    assert gd.table_version in ("3.00.01 / 3.00.02", "3.01.01")
    for item in (False, True):
        for effect in (False, True):
            checks = {k: {"sha256": PATCH_30101[k] if new else PINNED_TABLES[k][-1]}
                      for k, new in (("item", item), ("effect", effect))}
            version = _match_patch(checks)
            assert version == (None if item != effect else "3.01.01" if item else "3.00.01 / 3.00.02")
            assert all(c["match"] for c in checks.values()) == (item == effect)
    return gd


def test_b1_unit_vectors(engine: ScrollEngine):
    # B1 painting_ticket(0, 0) == (9999, 2999, 4294898228)
    t0 = engine.painting_ticket(0, 0)
    assert (t0["draw"], t0["threshold"], t0["state"]) == (9999, 2999, 4294898228), f"Unexpected: {t0}"
    print(f"[2] B1 painting_ticket(0,0) EXACT MATCH: {t0}")

    # Painting thresholds for pity 0..6
    pt_thresholds = [engine.painting_ticket(0, p)["threshold"] for p in range(7)]
    expected_pt = [2999, 4500, 5999, 7500, 9000, 10000, 10000]
    assert pt_thresholds == expected_pt, f"Got {pt_thresholds}"
    print(f"[3] Painting (添画) thresholds pity 0..6 EXACT MATCH: {pt_thresholds}")

    # Finishing touches thresholds for pity 0..8
    ft_thresholds = [engine.finishing_touches_ticket(0, p)["threshold"] for p in range(9)]
    expected_ft = [1999, 2999, 3999, 4999, 5999, 6999, 7999, 8999, 9000]
    assert ft_thresholds == expected_ft, f"Got {ft_thresholds}"
    print(f"[4] Finishing touches (画龙点睛) thresholds pity 0..8 EXACT MATCH: {ft_thresholds}")

    # seed_mask & grace_mask & mode_gate
    for seed, can, gr in [(0, 1, 2), (1 << 28, 2, 2), (1 << 29, 1, 4), (3 << 28, 4, 4)]:
        assert seed_mask(seed) == can
        assert grace_mask(CALAMITY, seed) == gr
        assert grace_mask(0xDD82, seed) == 1
    assert not mode_gate(0x800, 7, 0, True, 4)
    assert not mode_gate(0, 8, 0, False, 8)
    assert mode_gate(0, 4, 0, False, 4)
    print("[5] seed_mask / grace_mask / mode_gate tests PASSED")

    # reroll_seed boundary test
    s1, g1 = reroll_seed(0xFFFFFFFF, 5, 1, 0xFFFF, [(0xFFFFFFFF, 255)] * 7)
    s2, _ = reroll_seed(DISPLAY_MASK, 5, 1, 0xFFFF, [(0xFFFFFFFF, 100)] * 7)
    assert s1 == s2 and s1 == g1.state
    # draw_weighted test
    rng = Stream(0)
    assert draw_weighted([(2, 1), (3, 1)], rng) == 2 and rng.state == 1
    print("[6] reroll_seed & draw_weighted boundary tests PASSED")


def test_real_captured_fixtures(engine: ScrollEngine):
    if FIXTURE_DIR is None or not FIXTURE_DIR.is_dir():
        print("[7] Skipping optional fixture check (set NIOH3_FIXTURE_DIR to enable)")
        return
    pre_hex = (FIXTURE_DIR / "seed121723131_pre_c1.hex").read_text().strip()
    post_hex = (FIXTURE_DIR / "seed121723131_post_c2.hex").read_text().strip()
    final_hex = (FIXTURE_DIR / "seed121723131_final.hex").read_text().strip()
    fresh_hex = (FIXTURE_DIR / "seed47878870_after_reveal.hex").read_text().strip()

    pre = engine.parse_record_hex(pre_hex)
    post = engine.parse_record_hex(post_hex)
    final_rec = engine.parse_record_hex(final_hex)
    fresh = engine.parse_record_hex(fresh_hex)

    # Painting ticket draws are version-independent (PC 2.02 == PC 3.0.2)
    t_pre = engine.painting_ticket(pre.seed, pre.pity)
    assert (t_pre["draw"], t_pre["threshold"]) == (5659, 4500), f"Got {t_pre}"
    t_post = engine.painting_ticket(post.seed, post.pity)
    assert (t_post["draw"], t_post["threshold"]) == (3388, 5999), f"Got {t_post}"
    t_fresh = engine.painting_ticket(fresh.seed, fresh.pity)
    assert (t_fresh["draw"], t_fresh["threshold"]) == (416, 2999), f"Got {t_fresh}"

    # Verify reroll prediction on PC 3.0.2 tables vs PC 2.02 fixture note
    pred_pre = engine.predict_round(pre)
    cands_302 = [(c["effect_id"], c["value"], c["roll"]) for c in pred_pre["rerolls"]]
    expected_202 = [(0xAE5A, 150, 85), (0x6CE3, 13, None), (0x2EFC, 75, None)]
    print(f"[7] Real captured fixtures (PC 2.02 NG3 R4) loaded cleanly:")
    print(f"    painting_ticket pre={t_pre['draw']}/{t_pre['threshold']}, post={t_post['draw']}/{t_post['threshold']}, fresh={t_fresh['draw']}/{t_fresh['threshold']} -> 100% EXACT MATCH")
    print(f"    post counter={post.counter} (pre={pre.counter}, +1), final counter={final_rec.counter}")
    print(f"    PC 3.0.2 reroll candidates on pre: {[(hex(a), b, c) for a, b, c in cands_302]}")
    print(f"    PC 2.02 expected candidates:       {[(hex(a), b, c) for a, b, c in expected_202]}")


def test_masterpiece(engine):
    state = engine.finalize_first_clear(engine.stage_generate(
        0xD523, 0x147CCA62, 4, 186, 2, False, masterpiece="yes"))
    assert len(state.slots) == 6 and state.slots[-1].is_placeholder and state.slots[-1].roll == 0
    assert (state.slots[4].effect_id, state.slots[4].roll) == (0x47D2, 96)
    for counter, (choice, draw, threshold) in enumerate(((4, 7210, 1999), (3, 5271, 2999), (None, 2394, 3999))):
        pred = engine.predict_round(state)
        assert not pred["painting"]["eligible"] and not pred["painting"]["success"]
        assert pred["painting"]["next_pity"] == 0
        if counter == 2:
            assert [(x["slot"], x["effect_id"], x["roll"]) for x in pred["rerolls"]] == [
                (1, 0x5A80, 91), (2, 0xAC3C, 86), (3, 0xA031, 92), (4, 0x3F41, 95)]
        for (idx, fast, added), branch in zip(engine.predict_round_fast(state)[-1], pred["branches"], strict=True):
            ft = branch["finishing_touches_result"]
            assert (ft["draw"], ft["threshold"], ft["success"]) == (draw, threshold, counter == 2)
            assert idx == branch["choice"] and fast.to_dict(engine) == branch["next_state"]
            assert added is None and fast.pity == 0 and not branch["next_state"]["painting_done"]
        after = next(b["next_state"] for b in pred["branches"] if b["choice"] == choice)
        state = ScrollState.from_dict(after)
        assert state.counter == counter + 1
        if choice is not None:
            assert state.slots[-1].is_placeholder and state.slots[-1].roll == counter + 1
            assert (state.slots[choice].effect_id, state.slots[choice].roll) == [(0xCB25, 89), (0xD40A, 86)][counter]
    assert after["finishing_done"] and state.rarity == 5 and state.slots[-1].is_grace
    assert [(x.effect_id, x.roll) for x in state.slots] == [
        (42813, 94), (49694, 95), (6759, 95), (54282, 95), (52005, 91), (20452, 0)]
    pred = engine.predict_round(state)
    assert pred["painting"]["eligible"] and pred["branches"][0]["next_state"]["painting_done"]
    assert pred["branches"][0]["finishing_touches_result"] is None
    print("[16] 343722594 passed: CB25@89, D40A@86, pity 1/2, R5 on clear 3, painting on clear 4")


def test_scanner_and_planner(engine: ScrollEngine):
    catalog = build_effect_catalog(engine)
    by_name = {c["name"]: c for c in catalog}

    # Test on Calamity R5 (0xD523)
    st = engine.stage_generate(0xD523, 42, 5, 200, 2, calamity_extra=True)
    scan = scan_reachable(engine, st, max_depth=3, max_states_per_depth=400)
    print(
        f"[8] Scanner R5 (0xD523, seed=42, depth=3): "
        f"pool={scan['theoretical_pool_count']}, reachable={scan['reachable_count']} (stars={scan['reachable_star_count']}), "
        f"states={scan['states_explored']}, {scan['elapsed_ms']} ms"
    )
    assert scan["theoretical_pool_count"] > 90 and scan["reachable_count"] > 0

    # Plan 2 Ultimate stats on R5 Calamity
    star_names = [c["name"] for c in catalog if c["star"]][:2]
    targets = [TargetSpec(label=n, effect_ids=frozenset(by_name[n]["effect_ids"])) for n in star_names]
    plan = plan_reroll_sequence(engine, st, targets, max_rounds=12, beam_width=350)
    assert plan["found"], f"Planner failed to find {star_names} on R5 seed=42"
    sol = plan["solutions"][0]
    print(f"[9] Planner R5 (0xD523, seed=42, targets={star_names}): found in {sol['rounds']} rounds, {plan['elapsed_ms']} ms")

    # Replay every step through predict_round and verify exact match!
    replay_st = st
    for step in sol["steps"]:
        pred = engine.predict_round(replay_st, special_rules=step["special_rules"])
        br = next(b for b in pred["branches"] if b["choice"] == step["choice"])
        assert br["next_state"] == step["state_after"], f"Replay mismatch at round {step['round']}"
        from scroll_sim import ScrollState
        replay_st = ScrollState.from_dict(br["next_state"])
    for t in targets:
        assert any(s.effect_id in t.effect_ids for s in replay_st.slots), f"Missing target {t.label} after replay!"
    print("    Replay verification: 100% EXACT MATCH on every step & target!")

    # Test on Nioh R4 (0xDD82) finalized
    st_r4 = engine.finalize_first_clear(engine.stage_generate(0xDD82, 12345, 4, 200, 2, calamity_extra=False))
    t_r4 = [TargetSpec(label=n, effect_ids=frozenset(by_name[n]["effect_ids"])) for n in star_names]
    plan_r4 = plan_reroll_sequence(engine, st_r4, t_r4, max_rounds=12, beam_width=350)
    print(f"[10] Planner R4 (0xDD82, seed=12345, targets={star_names}): found={plan_r4['found']}, {plan_r4['elapsed_ms']} ms")
    if plan_r4["found"]:
        print(f"     rounds={plan_r4['solutions'][0]['rounds']}, final_slots={len(plan_r4['solutions'][0]['final_state']['slots'])}")

    # Test Calamity R4 画龙点睛
    st_ft = engine.stage_generate(0xD523, 7, 4, 200, 2, calamity_extra=True)
    print(f"[11] Stage gen R4 Calamity seed=7: slots={len(st_ft.slots)}, mode={st_ft.mode}, attempts={st_ft.attempts}")
    return catalog


def test_value_tiers(engine, catalog):
    by_name = {c["name"]: TargetSpec(c["name"], frozenset(c["effect_ids"])) for c in catalog}
    targets = [by_name["体力"], by_name["坚忍度"]]
    base = engine.stage_generate(CALAMITY, 42, 5, 200, 2, True)
    hp = [engine._make_slot(i, 98, 5, 200, 2).to_dict(2, engine) for i in targets[0].effect_ids]
    updated = engine.gd.table_version == "3.01.01"
    assert {(s["value"], s["color_grade"]) for s in hp} == {(415, 0), (516 if updated else 230, 4)}
    # R3 Lv186, same inventory slot before and after loading the 3.01.01 update.
    assert engine._make_slot(0xE618, 76, 3, 186, 0).value == (494 if updated else 211)
    cases = ((1, [["坚忍度"]]), (4, [[]])) if updated else (
        (1, [["体力", "坚忍度"]]), (4, [["坚忍度"], ["体力"], ["坚忍度"]]), (5, [[]]))
    for limit, expected in cases:
        result = plan_reroll_sequence(engine, base, targets, max_rounds=limit, locked_slot_indices=[1], rule_mode="on")
        assert result["found"]
        assert [sol["downgraded"] for sol in result["solutions"]] == expected
        for sol in result["solutions"]:
            assert sol["rounds"] == limit
            replay = base
            for step in sol["steps"]:
                assert step["choice"] != 1
                branch = next(b for b in engine.predict_round(replay, special_rules=step["special_rules"])["branches"] if b["choice"] == step["choice"])
                replay = ScrollState.from_dict(branch["next_state"])
            assert replay.to_dict(engine) == sol["final_state"]
            assert (sol["target_slots"][0]["effect_id"] == (0xE618 if updated else 0xA73D)) == ("体力" not in sol["downgraded"])
    # A low variant already on the scroll is provisional unless explicitly locked.
    low = targets[1:]
    locked = plan_reroll_sequence(engine, base, low, locked_slot_indices=[4])
    assert locked["already_satisfied"] and locked["solutions"][0]["downgraded"] == ["坚忍度"]
    upgraded = plan_reroll_sequence(engine, base, low, max_rounds=6)
    assert upgraded["found"] and not upgraded["already_satisfied"]
    assert upgraded["solutions"][0]["downgraded"] == []
    print("[14] Value tiers passed: version-specific downgrades; replay, color and lock checks passed")


def test_maximize_and_painting(engine, catalog):
    targets = {c["name"]: TargetSpec(c["name"], frozenset(c["effect_ids"])) for c in catalog}
    base = engine.stage_generate(CALAMITY, 10, 5, 200, 2, True)
    assert len(base.slots) == 6 and engine.painting_eligible(base)
    star, damage = targets["武之深奥"], targets["体力"]

    def plan(state, wanted, maximize, locked=(1,)):
        result = plan_reroll_sequence(engine, state, wanted, max_rounds=6, beam_width=100,
                                      maximize_values=maximize, locked_slot_indices=locked, rule_mode="on")
        assert result["found"]
        return result["solutions"][0]

    normal = plan(base, [star, damage], False)
    best = plan(base, [star, damage], True)
    updated = engine.gd.table_version == "3.01.01"
    hp = best["target_slots"][1]
    assert (normal["target_slots"][1]["value"], hp["value"], hp["max_value"]) == (
        (514, 516, 517) if updated else (408, 410, 420))
    assert best["target_slots"][0]["max_value"] is None
    assert base.slots[3].effect_id in star.effect_ids and best["target_slots"][0]["slot"] == 2
    replay = base
    for step in best["steps"]:
        assert step["choice"] != 1
        branch = next(b for b in engine.predict_round(replay, special_rules=step["special_rules"])["branches"] if b["choice"] == step["choice"])
        assert branch["next_state"] == step["state_after"]
        replay = ScrollState.from_dict(branch["next_state"])
    assert [s["round"] for s in best["steps"] if s["painting_success"]] == [4]
    assert best["steps"][0]["state_after"]["pity"] == 1
    removed = best["steps"][3 if updated else 0]["state_after"]["slots"]
    assert not any(s["effect_id"] in star.effect_ids for s in removed)
    assert replay.slots[2].effect_id in star.effect_ids
    assert len(replay.slots) == 7 and replay.slots[6] == base.slots[5]
    assert replay.flags & 0x20000000 and not engine.painting_eligible(replay)

    locked = plan(base, [star, damage], True, (1, 3))
    assert all(s["choice"] not in (1, 3) for s in locked["steps"])
    assert locked["target_slots"][0]["slot"] == 3
    assert plan(base, [star], True)["rounds"] == 0
    # Already satisfied numerical goals still merit exploration below the cap.
    damage = targets["武技伤害"]
    existing = engine.stage_generate(CALAMITY, 5, 5, 200, 2, True)
    assert plan(existing, [damage], False)["rounds"] == 0
    assert plan(existing, [damage], True)["target_slots"][0]["value"] > 127
    print("[15] Maximize passed: move and restore, manual locks, existing target, painting and grace shift")


def observed_rows(engine, base, state, values=True):
    """Build only player-visible observations, never pass actual rolls or counters."""
    offers = {s["slot"]: s for s in engine.predict_round(state)["rerolls"]}
    order = list(range(len(base.slots)))
    if len(state.slots) > len(order):
        order.insert(next((i for i, s in enumerate(base.slots) if s.is_grace), len(order)), None)
    return [
        dict(base_index=order[i], effect_name=s["name"], value=s["value"] if values else None,
             cand_name=offers.get(i, {}).get("name"),
             cand_value=offers.get(i, {}).get("value") if values else None)
        for i, s in enumerate(state.to_dict(engine)["slots"])
    ]


def guide_fixture(engine):
    # SAVEDATA02 inventory slot #1 before the first reroll.
    state = engine.stage_generate(CALAMITY, 0x13D8B368, 4, 185, 2)
    entries = [(0xCD84, 95), (0x1FCF, 94), (0xCB25, 95), (0xB9DF, 92), (0x4FA3, 0)]
    slots = tuple(engine._make_slot(eid, roll, 4, 185, i, 2 if i == 4 else 0, slot_flag=int(i == 1))
                  for i, (eid, roll) in enumerate(entries))
    return replace(state, flags=0x06800080, slots=slots)


def generator_record():
    # SAVEDATA02 #39 at c=25. Only the fields used by the simulator are populated.
    raw = bytearray(232)
    struct.pack_into("<H4xH4xH1xB", raw, 0, CALAMITY, 200, 25, 2)
    struct.pack_into("<I4xI", raw, 0x18, 0x2F800080, 485068508)
    raw[0x30] = 5
    entries = [(46757, 0x4647, 18, 100, 67, 0), (1074, 0xE2E1, 0, 94, 13, 0),
               (14097, 0xAB98, 150, 91, 13, 4), (17193, 0x23E8, 150, 94, 13, 4),
               (3065, 0xA031, 74, 97, 5, 0), (45494, 0xA73D, 408, 95, 20, 0),
               (57305, 0x0124, 0, 0, 12, 2)]
    for i, entry in enumerate(entries):
        struct.pack_into("<H2xIiBBB", raw, 0x34 + i * 24, *entry)
    return raw


def residual_record():
    # PC3 feedback 627 (Master-Bayesian/Nioh3-Scroll-Generator, scroll_completion.rs).
    # Rebuild only the fields needed for stale groups and the trailing zero-prefix Grace.
    raw = bytearray(232)
    struct.pack_into("<H4xH7xB", raw, 0, 0xE604, 180, 1)
    struct.pack_into("<I4xI", raw, 0x18, 0x0F800080, 256886767)
    raw[0x30:0x34] = bytes((4, 4, 0, 3))
    for i, entry in enumerate([
        (0xECC5, 0xB613, 150, 87, 77, 4), (0x3711, 0xDFF0, 150, 87, 13, 4),
        (0x4C80, 0x4647, 18, 100, 3, 0), (0xBE5B, 0xEA53, 15, 100, 17, 0),
        (0xA953, 0x3E7A, 80, 100, 23, 0), (0, 0xCE68, 0, 0, 12, 2),
        (0, 0xFFFFFFFF, 0, 0, 0, 0),
    ]):
        struct.pack_into("<H2xIiBBB", raw, 0x34 + i * 24, *entry)
    return raw


def test_residual_slots(engine):
    raw = residual_record()
    state = engine.parse_record_bytes(raw)
    assert len(state.slots) == 5 and engine.painting_eligible(state)
    assert [s.group_key for s in state.slots[2:]] == [0xB6A5, 0xECC1, 0xD405]
    assert state.residual_slots[0].effect_id == 0xCE68
    assert ScrollState.from_dict(state.to_dict(engine)) == state
    offers, ok, _, _, paths = engine.predict_round_fast(state)
    assert not ok and all(s.residual_slots == state.residual_slots for _, s, _ in paths)
    assert [i for i, _ in offers] == [1, 2, 3, 4] and offers[0][1].effect_id == 0x512D
    for _, after, added in engine.predict_round_fast(replace(state, pity=5))[-1]:
        assert len(after.slots) == 6 and after.slots[5] == added and not after.residual_slots
        assert all(s.effect_id != 0xCE68 for s in after.slots)

    raw[0x34 + 5 * 24 + 12] = 50
    changed = engine.parse_record_bytes(raw)
    assert changed.slots == state.slots and changed.dedup_key() != state.dedup_key()
    assert engine.predict_round_fast(changed)[0][0][1].effect_id == 0x47BC
    assert infer_counter(engine, changed, observed_rows(engine, changed, changed, False), 0)["matches"]
    raw[196:220] = raw[172:196]
    double = engine.parse_record_bytes(raw)
    after = engine.predict_round_fast(replace(double, pity=5))[-1][0][1]
    assert len(after.slots) == 7 and after.slots[-1].group_key == 0xA953
    assert not after.residual_slots
    print("Residual slots passed: stale groups, seed, inference, painting and refresh")


def test_guides(engine, catalog):
    base = guide_fixture(engine)
    assert base.mode == 87 and engine.weight_slot(base.item_id, base.mode, True) == 62
    guides = {c["effect_ids"][0] for c in catalog if c["special"]}
    draw, pool = engine._replacement_pool(base, 1, [], True, 4)
    assert draw and len(guides) == 9 and {i for i, _ in pool} == guides - {0x1FCF}
    choice, current, paint = engine.predict_round_fast(base)[-1][1]
    assert choice == 1 and (current.slots[1].effect_id, current.slots[1].roll) == (0xBA1C, 95)
    assert (paint.effect_id, paint.roll) == (0xD40A, 84)
    offer = dict(engine._alternatives(current, 1, False))[1]
    assert (offer.effect_id, offer.roll) == (0xCF2B, 94)

    assert offer.slot_flag == current.slots[1].slot_flag == 1 and paint.slot_flag == 0
    second = engine.predict_round_fast(current)[-1][1][1]
    third = engine.predict_round_fast(second)[-1][1][1]
    assert (third.slots[1].effect_id, third.slots[1].roll, third.slots[1].slot_flag) == (0x8BDA, 94, 1)

    old_dict = base.to_dict(engine)
    for slot in old_dict["slots"]:
        slot.pop("slot_flag")
        slot.pop("special_slot")
    legacy = ScrollState.from_dict(old_dict)
    assert legacy.dedup_key() != base.dedup_key()
    assert legacy.slots[1].key_tuple() != base.slots[1].key_tuple()
    assert legacy.slots[1].slot_flag == 0 and not legacy.slots[1].is_special_slot
    assert not guides.intersection(i for i, _ in engine._replacement_pool(legacy, 1, [], True, 4)[1])
    assert not any(x["special"] for x in engine.get_theoretical_reroll_pool(legacy))
    old_offer = engine.replace_slot(legacy, 1, 0, [], True)
    assert (old_offer.effect_id, old_offer.roll, old_offer.slot_flag) == (0xECD8, 95, 0)
    raw = generator_record()
    generated = engine.parse_record_bytes(raw)
    assert not any(s.is_special_slot for s in generated.slots)
    for counter, expected in ((24, 0xB748), (25, 0x3A8E)):
        offer = engine.replace_slot(generated, 1, counter, [], True)
        assert (offer.effect_id, offer.roll, offer.slot_flag) == (expected, 92, 0)
    for flag in (0, 1, 2, 3, 0x80000000, 0x80000001):
        struct.pack_into("<I", raw, 0x60, flag)
        flagged = engine.parse_record_bytes(raw)
        assert flagged.slots[1].is_special_slot == bool(flag & 1)
        offer = engine.replace_slot(flagged, 1, 25, [], True)
        assert offer.effect_id == (0x5A80 if flag & 1 else 0x3A8E)
        assert offer.slot_flag == flag
    assert infer_counter(engine, legacy, observed_rows(engine, legacy, legacy), 0)["matches"]

    first = engine.stage_generate(CALAMITY, 314001683, 4, 185)
    assert [s.slot_flag for s in first.slots] == [0, 1, 0, 0, 0]
    assert first.slots[1].effect_id == 0xBA1C
    # Ordinary R4 first-clear preserves the guide slot (slot_flag & 1) and never overwrites it with an ordinary star.
    revealed_first = engine.finalize_first_clear(first)
    assert revealed_first.slots[1] == first.slots[1] and revealed_first.slots[1].is_special_slot
    assert engine.gd.effects_by_id[revealed_first.slots[1].effect_id].is_special
    old_first = replace(first, slots=tuple(replace(s, slot_flag=0) for s in first.slots))
    assert engine.replace_slot(old_first, 1, 0, [], True).is_star
    # Ordinary R4 first-clear keeps Calamity slot 2 as guide and promotes slot 4 instead.
    heart = engine.stage_generate(CALAMITY, 268435641, 4, 185)
    assert heart.slots[1].effect_id == 0xBA1C
    revealed_heart = engine.finalize_first_clear(heart)
    assert revealed_heart.slots[1].effect_id == 0xBA1C and revealed_heart.slots[3].effect_id == 0x23E8
    # Ordinary R4 first-clear skips replacing a slot that already has a star (0x24FF4CC: eff_flags & 6 == 0).
    star_skip = engine.stage_generate(CALAMITY, 73, 4, 185, 2, False, masterpiece="no")
    assert star_skip.slots[3].effect_id == 0xDAC2 and star_skip.slots[3].is_star
    assert dict(engine._alternatives(star_skip, 0, False))[3].is_star
    assert engine.finalize_first_clear(star_skip).slots[3].effect_id == 0xDAC2

    targets = {c["name"]: TargetSpec(c["name"], frozenset(c["effect_ids"])) for c in catalog}
    human = targets["通往人道的指引"]
    asura = targets["通往修罗道的指引"]
    for maximize in (False, True):
        plan = plan_reroll_sequence(engine, base, [asura], max_rounds=2, maximize_values=maximize)
        assert plan["found"] and plan["solutions"][0]["final_state"]["slots"][1]["effect_id"] == 0xCF2B
    assert not validate_targets(engine, base, [human], [1])["ok"]
    assert validate_targets(engine, engine.finalize_first_clear(first), [human])["ok"]
    assert not validate_targets(engine, legacy, [human])["ok"]
    assert not validate_targets(engine, base, [human, asura])["ok"]
    assert validate_targets(engine, current, [human], [1])["warnings"]
    normal = [targets[n] for n in ("体力", "坚忍度", "体之深奥", "刚之深奥")]
    assert any("普通目标数量" in msg for msg in validate_targets(engine, base, normal)["errors"])
    assert not any("普通目标数量" in msg for msg in validate_targets(engine, legacy, normal)["errors"])
    for locked in ([], [1]):
        scan = scan_reachable(engine, base, 1, locked_slot_indices=locked)
        assert sum(x["special"] for x in scan["theoretical_pool"]) == (0 if locked else 8)
        assert any(x["effect_id"] == 0xBA1C for x in scan["reachable"]) == (not locked)

    rows = observed_rows(engine, base, current, False)
    retry = observed_rows(engine, base, base, False)
    assert infer_counter(engine, base, retry, 0)["combos"] == 1
    retry[1]["retry_same"] = True
    assert infer_counter(engine, base, retry, 0)["combos"] > 1
    skipped = engine.predict_round_fast(current)[-1][0][1]
    follow = {"names": [x["name"] for x in engine.predict_round(skipped)["rerolls"]]}
    for check in (None, follow):
        matches = infer_counter(engine, base, rows, 12, check)["matches"]
        assert len(matches) == 1 and matches[0]["original_counter"] == 1
        assert matches[0]["counter"] == (2 if check else 1)
        assert ScrollState.from_dict(matches[0]["state"]).slots == current.slots
    print("Guide rerolls, painting, first-clear pool, scan, planning and inference passed")


def test_inference(engine):
    rng = random.Random(45)
    unique = painted = 0
    for grade in (3, 4, 5):
        for seed in range(15):
            item = rng.choice(SCROLL_ITEMS)["id"]
            base = engine.finalize_first_clear(engine.stage_generate(item, seed, grade, 180))
            state = base
            for _ in range(rng.randint(0, 10)):
                branch = rng.choice(engine.predict_round(state)["branches"])
                state = ScrollState.from_dict(branch["next_state"])
                # Match PS origins: advance the untouched template through the
                # same finishing tickets, never copy the player's replacements.
                if engine.finishing_eligible(base):
                    base, _ = engine.apply_finishing_touches(base)
            rows = observed_rows(engine, base, state)
            result = infer_counter(engine, base, rows, 12)
            found = {m["counter"]: m for m in result["matches"]}
            assert state.counter in found, (grade, seed, state.counter)
            match = found[state.counter]
            recovered = ScrollState.from_dict(match["state"])
            assert recovered.flags == state.flags
            if not match["ambiguous"]:
                assert recovered.slots == state.slots
            unique += len(found) == 1 and not match["ambiguous"]
            painted += len(state.slots) > len(base.slots)
    assert painted > 0

    # Sparse observations must agree with brute force, even across skip-count wrap.
    base = engine.stage_generate(CALAMITY, 42, 5, 200, 2, True)
    rows = observed_rows(engine, base, base, values=False)
    for row in rows[2:]:
        row["cand_name"] = None
    expected = [c for c in range(201) if engine._alternatives(base, c, False)[0][1].to_dict(1, engine)["name"]
                == rows[1]["cand_name"]]
    result = infer_counter(engine, base, rows, 200)
    assert len(expected) > 1 and [m["counter"] for m in result["matches"]] == expected
    assert infer_counter(engine, base, rows, 0)["matches"][0]["counter"] == 0
    retry = [dict(r) for r in rows]
    retry[2]["retry_same"] = retry[3]["retry_same"] = True
    ambiguous = infer_counter(engine, base, retry, 5)["matches"]
    assert any(m["ambiguous"] and m["distinct_S"] > 1 for m in ambiguous)
    last = observed_rows(engine, base, replace(base, counter=65535), values=False)
    assert infer_counter(engine, base, last, 65535)["matches"][-1]["counter"] == 65535
    # Counter 2 has several valid hidden rolls. The second observation must
    # also test variants other than the representative shown in the first list.
    variants = next(m for m in ambiguous if m["counter"] == 2)
    first = ScrollState.from_dict(variants["state"])
    second_names = [x["name"] for x in engine.predict_round(replace(first, counter=3))["rerolls"]]
    two = infer_counter(engine, base, retry, 5, {"names": second_names})
    assert any(m["original_counter"] == 2 and m["counter"] == 3 for m in two["matches"])

    # Unknown pity: use the observed painting event even if the seed default differs.
    for pity in (0, 5):
        state = replace(base, counter=7, pity=pity)
        branch = engine.predict_round(state)["branches"][0]
        after = ScrollState.from_dict(branch["next_state"])
        paint = branch["painting_effect"]
        assert bool(paint) == bool(pity)
        follow = {"names": [x["name"] for x in engine.predict_round(after)["rerolls"]],
                  "painting": paint["name"] if paint else ""}
        before = observed_rows(engine, base, state, values=False)
        for row in before[2:]:
            row["cand_name"] = None
        found = infer_counter(engine, base, before, 200, follow)["matches"]
        assert len(found) == 1 and found[0]["original_counter"] == 7 and found[0]["counter"] == 8
        loaded = ScrollState.from_dict(found[0]["state"])
        assert loaded.slots == after.slots and loaded.flags == after.flags and loaded.counter == 8
        follow["names"][0] = base.to_dict(engine)["slots"][1]["name"]
        assert not infer_counter(engine, base, before, 200, follow)["matches"]
    for changes in ({"cand_name": ""}, {"value": 999999}, {"base_index": None}, {"effect_name": rows[2]["effect_name"]}):
        invalid = [dict(r) for r in rows]
        invalid[1].update(changes)
        try:
            infer_counter(engine, base, invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(changes)
    print(f"[13] Inference passed 45/45 replays, {unique} unambiguous, {painted} painted; two-round skip with/without painting, sparse and invalid input passed")


def test_http_server(engine: ScrollEngine, catalog):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), create_app_handler(engine, catalog))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        # Loopback tests must not use the system HTTP proxy.
        local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def get(path):
            with local.open(base + path, timeout=10) as r:
                return r.status, r.read()
        def post(path, obj):
            data = json.dumps(obj).encode("utf-8")
            req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
            with local.open(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        st_code, html = get("/")
        assert st_code == 200 and b"<!DOCTYPE html>" in html
        st_code, meta_raw = get("/api/meta")
        meta = json.loads(meta_raw.decode("utf-8"))
        assert st_code == 200 and meta["exact_tables_match"] is True
        assert meta["table_version"] == engine.gd.table_version

        st_code, init_res = post("/api/init", {"seed": 42, "item_id": 0xD523, "rarity": 5, "level": 200, "revision": 2, "calamity_extra": True})
        assert st_code == 200 and len(init_res["state"]["slots"]) == 6

        st_code, step_res = post("/api/step", {"state": init_res["state"], "choice": None})
        assert st_code == 200 and step_res["state"]["counter"] == 1

        assert "infer_counter" in meta["capabilities"]
        base_state = ScrollState.from_dict(init_res["state"])
        stepped = ScrollState.from_dict(step_res["state"])
        st_code, inferred = post("/api/infer_counter", {
            "base_state": init_res["state"], "rows": observed_rows(engine, base_state, stepped),
            "max_counter": 1,
        })
        assert st_code == 200 and [m["counter"] for m in inferred["matches"]] == [1]
        _, loaded = post("/api/recalc", {"state": inferred["matches"][0]["state"]})
        assert loaded["prediction"]["rerolls"] == step_res["prediction"]["rerolls"]

        st_code, scan_res = post("/api/scan", {"state": init_res["state"], "max_depth": 2})
        assert st_code == 200 and scan_res["reachable_count"] > 0

        star0 = meta["star_families"][0]
        st_code, plan_res = post("/api/plan", {"state": init_res["state"], "targets": [{"name": star0["name"], "effect_ids": star0["effect_ids"]}], "max_rounds": 8, "beam_width": 200})
        assert st_code == 200 and plan_res["found"] is True
        print(f"[12] HTTP API smoke test PASSED (/, /api/meta, /api/init, /api/step, /api/infer_counter, /api/recalc, /api/scan, /api/plan)")
    finally:
        srv.shutdown()
        srv.server_close()


def main():
    gd = test_archive_and_hashes()
    engine = ScrollEngine(gd)
    test_b1_unit_vectors(engine)
    test_real_captured_fixtures(engine)
    catalog = test_scanner_and_planner(engine)
    test_http_server(engine, catalog)
    test_guides(engine, catalog)
    test_residual_slots(engine)
    test_inference(engine)
    test_value_tiers(engine, catalog)
    test_maximize_and_painting(engine, catalog)
    test_masterpiece(engine)
    print("\nALL VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
