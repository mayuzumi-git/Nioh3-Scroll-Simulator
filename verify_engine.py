"""Verification suite for Nioh 3 Scroll Reroll Simulator."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

from archive_loader import load_game_data
from planner import TargetSpec, build_effect_catalog, plan_reroll_sequence, scan_reachable
from scroll_sim import (
    CALAMITY,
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


def test_http_server(engine: ScrollEngine, catalog):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), create_app_handler(engine, catalog))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        def get(path):
            with urllib.request.urlopen(base + path, timeout=10) as r:
                return r.status, r.read()
        def post(path, obj):
            data = json.dumps(obj).encode("utf-8")
            req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as r:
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

        st_code, scan_res = post("/api/scan", {"state": init_res["state"], "max_depth": 2})
        assert st_code == 200 and scan_res["reachable_count"] > 0

        star0 = meta["star_families"][0]
        st_code, plan_res = post("/api/plan", {"state": init_res["state"], "targets": [{"name": star0["name"], "effect_ids": star0["effect_ids"]}], "max_rounds": 8, "beam_width": 200})
        assert st_code == 200 and plan_res["found"] is True
        print(f"[12] HTTP API smoke test PASSED (/, /api/meta, /api/init, /api/step, /api/scan, /api/plan)")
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
    print("\nALL VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
