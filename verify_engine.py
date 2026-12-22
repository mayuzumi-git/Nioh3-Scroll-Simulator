"""Verification suite for Nioh 3 Scroll Reroll Simulator."""

from __future__ import annotations

import json
import os
import random
import sys
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path

from archive_loader import load_game_data
from counter_infer import infer_counter
from planner import TargetSpec, build_effect_catalog, plan_reroll_sequence, scan_reachable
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
        pred = engine.predict_round(replay_st)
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
    assert {(s["value"], s["color_grade"]) for s in hp} == {(415, 0), (230, 4)}
    for limit, expected in ((1, {"体力", "坚忍度"}), (3, {"坚忍度"}), (5, set())):
        result = plan_reroll_sequence(engine, base, targets, max_rounds=limit, locked_slot_indices=[1])
        assert result["found"]
        for sol in result["solutions"]:
            assert set(sol["downgraded"]) == expected and sol["rounds"] == limit
            replay = base
            for step in sol["steps"]:
                assert step["choice"] != 1
                branch = next(b for b in engine.predict_round(replay)["branches"] if b["choice"] == step["choice"])
                replay = ScrollState.from_dict(branch["next_state"])
            assert replay.to_dict(engine) == sol["final_state"]
            assert (sol["target_slots"][0]["value"] > 300) == ("体力" not in expected)
    # A low variant already on the scroll is provisional unless explicitly locked.
    low = targets[1:]
    locked = plan_reroll_sequence(engine, base, low, locked_slot_indices=[4])
    assert locked["already_satisfied"] and locked["solutions"][0]["downgraded"] == ["坚忍度"]
    upgraded = plan_reroll_sequence(engine, base, low, max_rounds=6)
    assert upgraded["found"] and not upgraded["already_satisfied"]
    assert upgraded["solutions"][0]["downgraded"] == []
    print("[14] Value tiers passed: two, one, zero downgrades; replay, color and lock checks passed")


def test_maximize_and_painting(engine, catalog):
    targets = {c["name"]: TargetSpec(c["name"], frozenset(c["effect_ids"])) for c in catalog}
    base = engine.stage_generate(CALAMITY, 1, 5, 200, 2, True)
    assert len(base.slots) == 6 and engine.painting_eligible(base)
    star, damage = targets["精髓并存（忍者）"], targets["武技伤害"]

    def plan(state, wanted, maximize, locked=(1,)):
        result = plan_reroll_sequence(engine, state, wanted, max_rounds=6, beam_width=100,
                                      maximize_values=maximize, locked_slot_indices=locked)
        assert result["found"]
        return result["solutions"][0]

    normal = plan(base, [star, damage], False)
    best = plan(base, [star, damage], True)
    assert normal["target_slots"][1]["value"] == 126
    assert best["target_slots"][1]["value"] == 131 and best["target_slots"][1]["max_value"] == 133
    assert best["target_slots"][0]["max_value"] is None
    assert base.slots[4].effect_id in star.effect_ids and best["target_slots"][0]["slot"] == 2
    replay = base
    for step in best["steps"]:
        assert step["choice"] != 1
        branch = next(b for b in engine.predict_round(replay)["branches"] if b["choice"] == step["choice"])
        assert branch["next_state"] == step["state_after"]
        replay = ScrollState.from_dict(branch["next_state"])
    assert [s["round"] for s in best["steps"] if s["painting_success"]] == [5]
    assert best["steps"][0]["state_after"]["pity"] == 1
    assert not any(s["effect_id"] in star.effect_ids for s in best["steps"][0]["state_after"]["slots"])
    assert replay.slots[2].effect_id in star.effect_ids
    assert len(replay.slots) == 7 and replay.slots[6] == base.slots[5]
    assert replay.flags & 0x20000000 and not engine.painting_eligible(replay)

    locked = plan(base, [star, damage], True, (1, 4))
    assert all(s["choice"] not in (1, 4) for s in locked["steps"])
    assert locked["target_slots"][0]["slot"] == 4
    assert plan(base, [star], True)["rounds"] == 0
    # Already satisfied numerical goals still merit exploration below the cap.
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
        follow["names"][0] = base.to_dict(engine)["slots"][0]["name"]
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
    test_inference(engine)
    test_value_tiers(engine, catalog)
    test_maximize_and_painting(engine, catalog)
    print("\nALL VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
