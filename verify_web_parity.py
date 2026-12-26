"""Compare browser scripts with the actual Python HTTP API. No save data is written."""
from contextlib import closing
import json
import os
import shutil
import struct
import subprocess
import threading
from dataclasses import replace
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import save_reader
from archive_loader import load_game_data
from export_web_data import export, pack_js
from planner import build_effect_catalog
from scroll_sim import ScrollEngine, ScrollState, reroll_seed, preserve_attempt, mode_gate, grace_mask, seed_mask
from server import create_app_handler
from verify_engine import generator_record, guide_fixture, observed_rows, residual_record

ROOT = Path(__file__).resolve().parent
NODE = os.getenv("NODE") or shutil.which("node") or str(
    Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe")
RUNNER = r"""
const fs = require('node:fs');
const {tests,tables} = JSON.parse(fs.readFileSync(0,'utf8'));
if (tables) require('node:vm').runInThisContext(tables);
else require('./web/data/scroll_data.js');
for (const name of ['scroll_sim','planner','counter_infer','save_reader','local_api'])
  require('./web/js/'+name+'.js');
const e = new Nioh3.ScrollEngine();
async function run([path,b]) {
  if (path === 'tables') return globalThis.NIOH3_SCROLL_DATA;
  if (path === 'kat') {
    const key = Uint8Array.from({length:16}, (_,i)=>i);
    return Buffer.from(new Nioh3.RoundCipher(key).encrypt(key.map(x=>17*x))).toString('hex');
  }
  if (path === 'saveLayout') {
    const raw = Buffer.alloc(0x9001b0);
    raw.write('RNNUSR');
    raw.writeUInt32LE(b.rev,8);
    raw.writeUInt32LE(b.rev,0x15c);
    Buffer.from(b.block,'hex').copy(raw,0x176f6e - 12);
    try { return await Nioh3.localApi('/api/saves/scrolls',raw); }
    catch (error) { return {error:error.message}; }
  }
  if (path === 'save') return Nioh3.localApi('/api/saves/scrolls',fs.readFileSync(b));
  if (path === 'boundary') {
    const [s,r] = Nioh3.reroll_seed(...b);
    return [s,r.state,r.draws];
  }
  if (path.startsWith('math/')) return Nioh3[path.slice(5)](...b);
  if (!path.startsWith('/')) return e[path](...b);
  try { return await Nioh3.localApi(path,b); }
  catch (error) { return {error:error.message}; }
}
(async()=>{
  const output=[];
  for (const test of tests) output.push(await run(test));
  process.stdout.write(JSON.stringify(output));
})().catch(err=>{console.error(err);process.exitCode=1});
"""


def compare(expected, actual, path):
    if type(expected) is not type(actual) and not (
        type(expected) in (float, int) and type(actual) in (float, int)
    ):
        raise AssertionError(f"{path}: {type(expected)} != {type(actual)}")
    if isinstance(expected, dict):
        assert expected.keys() == actual.keys(), (path, expected.keys() ^ actual.keys())
        for key in expected:
            if key == "elapsed_ms":
                assert isinstance(actual[key], (float, int)) and actual[key] >= 0
            elif path.endswith("/meta") and key in ("archive_dir", "server_version"):
                assert actual[key] == ("" if key == "archive_dir" else "static")
            else:
                compare(expected[key], actual[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert len(expected) == len(actual), (path, len(expected), len(actual))
        for i, (a, b) in enumerate(zip(expected, actual)):
            compare(a, b, f"{path}[{i}]")
    else:
        assert expected == actual, (path, expected, actual)


def main():
    engine = ScrollEngine(load_game_data())
    catalog = build_effect_catalog(engine)
    by_name = {t["name"]: t for t in catalog}
    tests, expected = [], []

    def add(path, args, result):
        tests.append([path, args])
        expected.append(result)

    # Compare every unpacked field, including unused rows and padding bytes.
    add("tables", None, json.loads(json.dumps(export(engine.gd))))
    # Synthetic containers only. A revision number alone must never select an unchecked region.
    raw = bytearray(save_reader.USER_CONTAINER_BYTES)
    raw[:6] = b"RNNUSR"
    size = save_reader.SCROLL_REGION_BYTES
    start = save_reader.SCROLL_START_PC30001 - 12
    for rev, tag, length in ((0x03000001, 0xD73A7C7F, size), (0x03010001, 0xD73A7C7F, size),
                             (0x03010001, 0, size), (0x03010001, 0xD73A7C7F, size - 1)):
        for offset in (8, 0x15C):
            struct.pack_into("<I", raw, offset, rev)
        block = struct.pack("<III", tag, size + 4, length) + generator_record()
        raw[start:start + len(block)] = block
        try:
            result = save_reader.read_scrolls_from_bytes(raw, engine)
            assert tag and length == size and result["scroll_count"] == 1
        except ValueError as error:
            assert not tag or length != size
            result = {"error": str(error)}
        add("saveLayout", dict(rev=rev, block=block.hex()), result)
    vector = save_reader.RoundCipher(bytes(range(16))).encrypt(bytes(range(0, 256, 17))).hex()
    assert vector == "f9d96e1d6179a094d146667109a62059"
    add("kat", None, vector)
    for seed in (0, 1, 121723131, 47878870, 0xffffffff):
        for pity in (*range(10), 99, 100, 101, 255):
            for name in ("painting_ticket", "finishing_touches_ticket"):
                add(name, [seed, pity], getattr(engine, name)(seed, pity))
        for fn, args in [(seed_mask, [seed]), (grace_mask, [0xd523, seed]),
                         (mode_gate, [seed, 7, 0, True, 4]),
                         (preserve_attempt, [seed, 65535, 4578])]:
            add("math/" + fn.__name__, args, fn(*args))
        for slot in (1, 6):
            args = [seed, 5, slot, 65535, [[0xffffffff, 255]] * 7]
            state, rng = reroll_seed(*args)
            add("boundary", args, [state, rng.state, rng.draws])

    with ThreadingHTTPServer(("127.0.0.1", 0), create_app_handler(engine, catalog)) as http:
        threading.Thread(target=http.serve_forever, daemon=True).start()

        def request(path, body=None):
            with closing(HTTPConnection(*http.server_address, timeout=30)) as conn:
                conn.request("GET" if body is None else "POST", path,
                             None if body is None else json.dumps(body))
                response = conn.getresponse()
                return response.status, response.getheader("Content-Type"), response.read()

        def api(route, **body):
            path = "/api/" + route
            status, _, data = request(path, body if body else None)
            assert status in (200, 400), (route, status, data[:100])
            result = json.loads(data)
            add(path, body, result)
            return result

        tables = None
        for file in (ROOT / "web").rglob("*"):
            if file.is_file():
                code, mime, data = request("/" + file.relative_to(ROOT / "web").as_posix())
                assert code == 200
                if file.name == "scroll_data.js":
                    assert data.decode() == pack_js(export(engine.gd))
                    if engine.gd.table_version == "3.01.01":
                        assert data.decode() == file.read_text(encoding="utf-8")
                    else:
                        tables = data.decode()  # Older PC installations serve their own tables.
                else:
                    assert data == file.read_bytes()
                if file.suffix == ".js":
                    assert mime == "application/javascript; charset=utf-8"
        for path in ("/../server.py", "/%2e%2e/server.py", "/..%5cREADME.md", "/../premium-ui.json"):
            assert request(path)[0] in (403, 404)
        api("meta")
        first = dict(item_id=0xD523, seed=314001683, rarity=4, level=185, revision=2)
        assert api("init", **first, stage_mode="stage_one")["state"]["slots"][1]["effect_id"] == 0xBA1C
        revealed = api("init", **first, stage_mode="finalized")["state"]["slots"][1]
        assert revealed["effect_id"] == 0xBA1C and revealed["special"] and revealed["special_slot"] and not revealed["star"]
        old = engine.stage_generate(0xD523, 314001683, 4, 185).to_dict(engine)
        old["slots"][1]["slot_flag"] = 0
        ordinary = api("recalc", state=old)
        assert ordinary["state"]["slots"][1]["special"] and not ordinary["state"]["slots"][1]["special_slot"]
        assert not ordinary["prediction"]["rerolls"][0]["special"]
        heart = dict(first, seed=268435641)
        assert api("init", **heart, stage_mode="stage_one")["state"]["slots"][1]["effect_id"] == 0xBA1C
        heart_fin = api("init", **heart, stage_mode="finalized")["state"]["slots"]
        assert heart_fin[1]["effect_id"] == 0xBA1C and heart_fin[3]["effect_id"] == 0x23E8
        star_skip = dict(first, seed=73, masterpiece="no")
        assert api("init", **star_skip, stage_mode="stage_one")["state"]["slots"][3]["effect_id"] == 0xDAC2
        assert api("init", **star_skip, stage_mode="finalized")["state"]["slots"][3]["effect_id"] == 0xDAC2

        # Green Life rolled on 3.00.02 keeps its saved value, even on the new tables.
        seed42 = engine.stage_generate(0xD523, 42, 5, 200, 2, True).to_dict(engine)
        saved = api("step", state=seed42, choice=2)["state"].copy()
        saved["slots"] = [dict(s) for s in saved["slots"]]
        life = saved["slots"][2]
        updated = engine.gd.table_version == "3.01.01"
        assert (life["effect_id"], life["roll"], life["value"]) == (0xE618, 95, 515 if updated else 231)
        life["value"] = 231
        saved_state = ScrollState.from_dict(saved)
        rows = observed_rows(engine, saved_state, saved_state)
        inferred = api("infer_counter", base_state=saved, rows=rows, max_counter=1)
        assert inferred["matches"][0]["state"]["slots"][2]["value"] == 231
        locked = api("plan", state=saved, targets=[by_name["体力"]], lock_slot_indices=[2])
        assert locked["already_satisfied"] and locked["solutions"][0]["downgraded"] == ["体力"]

        guide = guide_fixture(engine)
        initial = guide.to_dict(engine)
        step = api("step", state=initial, choice=1)
        current = step["state"]
        paint = step["applied_branch"]["painting_effect"]
        for obj, eid, roll in ((current["slots"][1], 0xBA1C, 95), (paint, 0xD40A, 84),
                               (step["prediction"]["rerolls"][0], 0xCF2B, 94)):
            assert (obj["effect_id"], obj["roll"]) == (eid, roll)
        assert current["slots"][1]["slot_flag"] == 1 and paint["slot_flag"] == 0
        second = api("step", state=current, choice=1)
        third = api("step", state=second["state"], choice=1)["state"]["slots"][1]
        assert (third["effect_id"], third["roll"], third["slot_flag"]) == (0x8BDA, 94, 1)
        assert api("recalc", state=current)["state"]["slots"][1]["slot_flag"] == 1
        legacy = guide.to_dict(engine)
        for slot in legacy["slots"]:
            slot.pop("slot_flag")
            slot.pop("special_slot")
        legacy_state = ScrollState.from_dict(legacy)
        old_step = api("step", state=legacy, choice=1)["state"]["slots"][1]
        assert (old_step["effect_id"], old_step["roll"], old_step["slot_flag"]) == (0xECD8, 95, 0)
        old_rows = observed_rows(engine, legacy_state, legacy_state)
        assert api("infer_counter", base_state=legacy, rows=old_rows, max_counter=0)["matches"]
        old_skip = api("step", state=legacy, choice=None)
        old_follow = {"names": [x["name"] for x in old_skip["prediction"]["rerolls"]],
                      "painting": old_skip["applied_branch"]["painting_effect"]["name"]}
        assert api("infer_counter", base_state=legacy, rows=old_rows, max_counter=0,
                   followup=old_follow)["matches"][0]["counter"] == 1
        assert not api("plan", state=legacy, targets=[by_name["通往人道的指引"]])["validation"]["ok"]
        raw = generator_record()
        for flag in (0, 1, 2, 3, 0x80000000, 0x80000001):
            expected_id = 0x5A80 if flag & 1 else 0x3A8E
            raw[0x60:0x64] = flag.to_bytes(4, "little")
            record = api("init", record_hex=raw.hex())
            assert record["state"]["slots"][1]["slot_flag"] == flag
            offer = record["prediction"]["rerolls"][0]
            assert (offer["effect_id"], offer["roll"], offer["slot_flag"]) == (expected_id, 92, flag)
        raw = residual_record()
        for pity, roll in ((0, 0), (0, 50), (5, 50)):
            raw[50], raw[184] = pity, roll
            record = api("init", record_hex=raw.hex())
            assert len(record["state"]["slots"]) == 5 and record["prediction"]["painting"]["eligible"]
            result = api("step", state=record["state"], choice=None)
            assert len(result["state"]["slots"]) == (6 if pity else 5)
            if not pity:
                base = engine.parse_record_bytes(raw)
                assert api("infer_counter", base_state=record["state"], rows=observed_rows(engine, base, base, False),
                           max_counter=0)["matches"]
        raw[196:220] = raw[172:196]
        assert len(api("init", record_hex=raw.hex())["prediction"]["branches"][0]["next_state"]["slots"]) == 7
        for locked in (False, True):
            api("scan", state=initial, max_depth=2, lock_slot2=locked)
            for maximize in (False, True):
                plan = api("plan", state=initial, targets=[by_name["通往修罗道的指引"]],
                           max_rounds=2, lock_slot2=locked, maximize_values=maximize)
                assert plan["found"] == plan["validation"]["ok"] == (not locked)
        over = api("plan", state=initial, targets=[by_name[n] for n in ("体力", "坚忍度", "体之深奥", "刚之深奥")])
        assert any("普通目标数量" in msg for msg in over["validation"]["errors"])
        rows = observed_rows(engine, guide, ScrollState.from_dict(current), False)
        skipped = api("step", state=current, choice=None)
        follow = {"names": [x["name"] for x in skipped["prediction"]["rerolls"]]}
        for check in (None, follow):
            result = api("infer_counter", base_state=initial, rows=rows, max_counter=12, followup=check)
            assert [m["original_counter"] for m in result["matches"]] == [1]
        for i, field, name in ((1, "effect_name", "体力"), (1, "cand_name", "体力"),
                               (2, "cand_name", "通往人道的指引"), (4, "effect_name", "通往人道的指引")):
            bad = [dict(row) for row in rows]
            bad[i][field] = name
            assert "error" in api("infer_counter", base_state=initial, rows=bad, max_counter=12)
        for i, name in ((0, "体力"), (1, "通往人道的指引")):
            bad = follow["names"].copy()
            bad[i] = name
            assert "error" in api("infer_counter", base_state=initial, rows=rows, followup={"names": bad})
        retry = observed_rows(engine, guide, guide, False)
        retry[1]["retry_same"] = True
        assert api("infer_counter", base_state=initial, rows=retry, max_counter=2)["combos"] > 1
        for item, grade in [(0x1e82, 3), (0x516d, 3), (0xe604, 3), (0xdd82, 4),
                            (0xd523, 3), (0xd523, 4), (0xd523, 5)]:
            for seed in (0, 1, 7, 42, 12345, 0xffffffff):
                for revision in (1, 2):
                    for extra in (True, False):
                        for stage in ("stage_one", "finalized"):
                            api("init", item_id=item, seed=seed, rarity=grade, level=180 if extra else 200,
                                revision=revision, calamity_extra=extra, stage_mode=stage)
        for seed in (1, 42, 121723131):
            result = api("init", seed=seed)
            painted = False
            for i in range(7):
                choice = result["prediction"]["rerolls"][0]["slot"] if i % 2 else None
                result = api("step", state=result["state"], choice=choice, preservation_threshold=4578)
                painted |= result["applied_branch"]["painting_effect"] is not None
            assert painted
            api("recalc", state=dict(result["state"], counter=65535))
        # PC 3.00.01 scroll-painting-and-rarity §3.3–3.4. Boundary rolls
        # 998/999 with and without the seven promotion shuffle draws.
        for seed, hit in [(805317065, True), (805311075, True),
                          (805317807, False), (805435327, False)]:
            for revision in (1, 2):
                slots = api("init", seed=seed, rarity=3, revision=revision)["state"]["slots"]
                assert len(slots) == 4 + hit and slots[-1]["placeholder"] == hit
        assert api("init", seed=957651848, rarity=4)["state"]["slots"][-1]["placeholder"]
        assert api("init", seed=957651848, rarity=4, revision=1)["state"]["slots"][4]["grace"]
        assert api("init", seed=805363025, rarity=4)["state"]["slots"][4]["grace"]
        forced = api("init", seed=805363025, rarity=4, masterpiece="yes")["state"]["slots"]
        assert len(forced) == 6 and forced[-1]["placeholder"]
        assert api("init", seed=957651848, rarity=4, masterpiece="no")["state"]["slots"][4]["grace"]

        result = api("init", seed=0x147CCA62, rarity=4, level=186, revision=2,
                     calamity_extra=False, masterpiece="yes")
        for choice in (4, 3, None, None):
            result = api("step", state=result["state"], choice=choice)
            if choice == 3:
                slot13 = ScrollState.from_dict(result["state"])
                assert [(x["effect_id"], x["roll"]) for x in result["prediction"]["rerolls"]] == [
                    (0x5A80, 91), (0xAC3C, 86), (0xA031, 92), (0x3F41, 95)]
        assert result["state"]["counter"] == 4 and result["state"]["painting_done"]

        # Deep Calamity, guide bit preserved. Skip once per finishing attempt.
        drop = dict(seed=1070826639, rarity=4, calamity_extra=True)
        fresh = api("init", **drop, stage_mode="stage_one")
        assert not fresh["prediction"]["painting"]["eligible"]
        slots = fresh["state"]["slots"]
        assert len(slots) == 5 and slots[4]["effect_id"] == 1
        state = api("init", **drop)["state"]
        assert state["rarity"] == 4 and state["slots"][1]["special_slot"]
        assert [(x["effect_id"], x["roll"]) for x in state["slots"]] == [
            (46611, 95), (35802, 94), (64974, 81), (40610, 90), (52762, 97), (1, 0)]
        scan = api("scan", state=state, max_depth=3, lock_grace=True)
        assert any(x["effect_id"] == 42813 and x["source"] == "添画" for x in scan["reachable"])
        plan = api("plan", state=state, targets=[{"effect_ids": [42813], "name": "体力"}],
                   lock_slot_indices=[1, 2, 3, 4], lock_grace=True, max_rounds=3)
        assert plan["found"] and plan["protection"]["locked_slot_indices"] == [1, 2, 3, 4]
        solution = plan["solutions"][0]
        assert [step["choice"] for step in solution["steps"]] == [None, None, None]
        assert solution["final_state"]["slots"][-1]["effect_id"] == 20120
        for success, draw, threshold in ((False, 9322, 1999), (True, 2388, 2999)):
            before = ScrollState.from_dict(state)
            result = api("step", state=state, choice=None)
            ft = result["applied_branch"]["finishing_touches_result"]
            assert (ft["success"], ft["draw"], ft["threshold"]) == (success, draw, threshold)
            state = result["state"]
            assert not state["painting_done"] and state["pity"] == 0
            follow = {"names": [x["name"] for x in result["prediction"]["rerolls"]]}
            matches = api("infer_counter", base_state=before.to_dict(engine), max_counter=2,
                          rows=observed_rows(engine, before, before), followup=follow)["matches"]
            assert any(m["counter"] == state["counter"] and m["state"]["slots"] == state["slots"] for m in matches)
            if not success:
                assert state["slots"][-1]["roll"] == 1
        assert state["rarity"] == 5 and state["slots"][-1]["grace"]
        state = api("step", state=state, choice=None)["state"]
        assert state["counter"] == 3 and state["painting_done"]
        assert [(x["effect_id"], x["roll"]) for x in state["slots"]] == [
            (46611, 95), (35802, 94), (64974, 92), (40610, 91),
            (52762, 97), (42813, 95), (20120, 0)]

        # These early journeys have no R5 Grace lottery. Stop at the
        # successful ticket without losing the current round's offers.
        for item_id in (0x516D, 0x1E82):
            early = api("init", item_id=item_id, **drop, masterpiece="yes")["state"]
            blocked = api("step", state=early, choice=None)["prediction"]
            assert blocked["rerolls"] and not blocked["branches"] and blocked["finishing_touches"]["error"]
            assert api("scan", state=early, max_depth=3)["truncated"]

        for seed in (0, 42, 12345):
            s = api("init", seed=seed, rarity=3, masterpiece="yes")["state"]
            api("finishing_touches", state=s)
            slots = [dict(x, roll=100) if x["placeholder"] else x for x in s["slots"]]
            api("finishing_touches", state=dict(s, slots=slots, rarity=4))
        base = engine.stage_generate(0xd523, 42, 5, 200, 2, True)
        state = base.to_dict(engine)
        # PC #7: the observed slot 4 identifies column 59 uniquely.
        first = api("init", seed=484810172, rarity=4, level=188, calamity_extra=False,
                    masterpiece="no", special_rules=False)
        assert first["state"]["slots"][1]["special_slot"]
        off = first["prediction"]
        assert (off["rerolls"][2]["name"], off["rerolls"][2]["value"]) == ("精力恢复速度", 75)
        assert api("predict", state=first["state"], special_rules=True)["rerolls"][2]["name"] == "冲刺精力消耗降低"
        observed = observed_rows(engine, ScrollState.from_dict(first["state"]), ScrollState.from_dict(first["state"]))
        for x in off["rerolls"]:
            observed[x["slot"]].update(cand_name=x["name"], cand_value=x["value"])
        assert api("infer_counter", base_state=first["state"], rows=observed, max_counter=0,
                   special_rules=False)["matches"]
        assert not api("infer_counter", base_state=first["state"], rows=observed, max_counter=0)["matches"]

        # Mixed steps must replay under their own rules, including the full offer list.
        start = api("init", seed=5)["state"]
        wanted = [by_name[n] for n in ("体之深奥", "刚之深奥")]
        for mode, expected_rounds in (("on", 5), ("off", 6), ("both", 4)):
            opts = {} if mode == "both" else {"rule_mode": mode}
            sol = api("plan", state=start, targets=wanted, **opts)["solutions"][0]
            assert sol["rounds"] == expected_rounds
            assert {x["special_rules"] for x in sol["steps"]} == ({True, False} if mode == "both" else {mode == "on"})
            current = start
            for step in sol["steps"]:
                enabled = step["special_rules"]
                assert step["offered"] == api("predict", state=current, special_rules=enabled)["rerolls"]
                after = api("step", state=current, choice=step["choice"], special_rules=enabled,
                            next_special_rules=not enabled)
                assert after["prediction"]["special_rules"] != enabled
                assert after["state"] == step["state_after"]
                current = after["state"]
            assert current == sol["final_state"]
            scan = api("scan", state=start, max_depth=2, **opts)
            for hit in scan["reachable"]:
                current = ScrollState.from_dict(start)
                for step in hit["path"]:
                    if mode != "both":
                        assert step["special_rules"] == (mode == "on")
                    pred = engine.predict_round(current, special_rules=step["special_rules"])
                    branch = next(b for b in pred["branches"] if b["choice"] == step["choice"])
                    current = ScrollState.from_dict(branch["next_state"])
                actual = branch["painting_effect"] if hit["source"] == "添画" else next(
                    x for x in pred["rerolls"] if x["slot"] == step["choice"])
                assert actual["effect_id"] == hit["effect_id"]

        api("scan", state=state, max_depth=3)
        api("scan", state=state, max_depth=5, max_states_per_depth=50, lock_slot2=True, lock_grace=True)
        api("plan", state=state, targets=[by_name[n] for n in ("体之深奥", "刚之深奥")])
        for limit in (1, 3, 4, 5):
            api("plan", state=state, targets=[by_name[n] for n in ("体力", "坚忍度")],
                lock_slot_indices=[1], max_rounds=limit)
        for maximize in (False, True):
            for locks in ([1], [1, 4]):
                api("plan", state=api("init", seed=1)["state"], max_rounds=6, beam_width=100,
                    targets=[by_name[n] for n in ("精髓并存（忍者）", "武技伤害")],
                    lock_slot_indices=locks, maximize_values=maximize)
        for maximize in (False, True):
            api("plan", state=api("init", seed=10)["state"], max_rounds=6, beam_width=100,
                targets=[by_name[n] for n in ("武之深奥", "体力")],
                lock_slot_indices=[1], maximize_values=maximize)
        api("plan", state=state, targets=[{"effect_id": 1}])
        api("infer_counter", base_state=state, rows=[])
        for pity in (0, 5):
            current = replace(base, counter=7, pity=pity)
            branch = engine.predict_round(current)["branches"][0]
            after = ScrollState.from_dict(branch["next_state"])
            paint = branch["painting_effect"]
            follow = {"names": [x["name"] for x in engine.predict_round(after)["rerolls"]],
                      "painting": paint["name"] if paint else ""}
            rows = observed_rows(engine, base, current, False)
            api("infer_counter", base_state=state, rows=rows, max_counter=200)
            sparse = [dict(x, cand_name=None) if i >= 2 else x for i, x in enumerate(rows)]
            api("infer_counter", base_state=state, rows=sparse, max_counter=200, followup=follow)
            api("infer_counter", base_state=state, rows=observed_rows(engine, base, after), max_counter=50)
        rows = observed_rows(engine, base, base, False)
        for row in rows[2:]:
            row["cand_name"] = None
        rows[2]["retry_same"] = rows[3]["retry_same"] = True
        api("infer_counter", base_state=state, rows=rows, max_counter=5)
        saves = [x for x in save_reader.discover_saves() if x["slot_name"] == "SAVEDATA02"]
        if not saves:
            print("SAVEDATA02 unavailable, skipping optional save comparison")
        for save in saves:
            result = save_reader.read_scrolls_from_bytes(Path(save["path"]).read_bytes(), engine)
            add("save", save["path"], result)
            print("SAVEDATA02:", result["revision_hex"], result["scroll_count"], "scrolls,", result["skipped_count"], "skipped")
            for record in result["scrolls"]:
                live = api("init", record_hex=record["record_hex"])
                assert live["state"] == record["state"]
                if record["inventory_slot"] == 12:
                    saved = engine.parse_record_hex(record["record_hex"])
                    if saved.seed == slot13.seed and saved.counter == 2 and saved.slots == slot13.slots:
                        print("#13 343722594 c=2: all six slots match replay")
                if record["inventory_slot"] in (0, 38, 40, 41, 42):
                    print("#%d c=%d flag=%d" % (record["inventory_slot"] + 1, live["state"]["counter"],
                                                live["state"]["slots"][1]["slot_flag"]),
                          [(x["slot"] + 1, x["effect_hex"], x["name"], x["roll"])
                           for x in live["prediction"]["rerolls"]])
        http.shutdown()
    payload = json.dumps(dict(tests=tests, tables=tables)).encode()
    raw = subprocess.check_output([NODE, "-e", RUNNER], cwd=ROOT, input=payload)
    actual = json.loads(raw)
    assert len(actual) == len(expected)
    for i, (a, b) in enumerate(zip(expected, actual)):
        compare(a, b, f"{i} {tests[i][0]}")
    print(len(tests), "Python/JS cases passed, including KAT, HTTP resources and traversal checks")


if __name__ == "__main__":
    main()
