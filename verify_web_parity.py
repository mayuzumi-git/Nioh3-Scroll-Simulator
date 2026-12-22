"""Compare browser scripts with the actual Python HTTP API. No save data is written."""
from contextlib import closing
import json
import os
import shutil
import subprocess
import threading
from dataclasses import replace
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import save_reader
from archive_loader import load_game_data
from planner import build_effect_catalog
from scroll_sim import ScrollEngine, ScrollState, reroll_seed, preserve_attempt, mode_gate, grace_mask, seed_mask
from server import create_app_handler
from verify_engine import observed_rows

ROOT = Path(__file__).resolve().parent
NODE = os.getenv("NODE") or shutil.which("node") or str(
    Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe")
RUNNER = r"""
const fs = require('node:fs');
require('./web/data/scroll_data.js');
for (const name of ['scroll_sim','planner','counter_infer','save_reader','local_api'])
  require('./web/js/'+name+'.js');
const e = new Nioh3.ScrollEngine();
async function run([path,b]) {
  if (path === 'kat') {
    const key = Uint8Array.from({length:16}, (_,i)=>i);
    return Buffer.from(new Nioh3.RoundCipher(key).encrypt(key.map(x=>17*x))).toString('hex');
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
  for (const test of JSON.parse(fs.readFileSync(0,'utf8'))) output.push(await run(test));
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

        for file in (ROOT / "web").rglob("*"):
            if file.is_file():
                code, mime, data = request("/" + file.relative_to(ROOT / "web").as_posix())
                assert code == 200 and data == file.read_bytes()
                if file.suffix == ".js":
                    assert mime == "application/javascript; charset=utf-8"
        for path in ("/../server.py", "/%2e%2e/server.py", "/..%5cREADME.md", "/../premium-ui.json"):
            assert request(path)[0] in (403, 404)
        api("meta")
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
        for seed in (0, 42, 12345):
            s = api("init", seed=seed, rarity=3)["state"]
            api("finishing_touches", state=s)
            slots = [dict(x, roll=100) if x["placeholder"] else x for x in s["slots"]]
            api("finishing_touches", state=dict(s, slots=slots, rarity=4))
        base = engine.stage_generate(0xd523, 42, 5, 200, 2, True)
        state = base.to_dict(engine)
        api("scan", state=state, max_depth=3)
        api("scan", state=state, max_depth=5, max_states_per_depth=50, lock_slot2=True, lock_grace=True)
        api("plan", state=state, targets=[by_name[n] for n in ("体之深奥", "刚之深奥")])
        for limit in (1, 3, 5):
            api("plan", state=state, targets=[by_name[n] for n in ("体力", "坚忍度")],
                lock_slot_indices=[1], max_rounds=limit)
        for maximize in (False, True):
            for locks in ([1], [1, 4]):
                api("plan", state=api("init", seed=1)["state"], max_rounds=6, beam_width=100,
                    targets=[by_name[n] for n in ("精髓并存（忍者）", "武技伤害")],
                    lock_slot_indices=locks, maximize_values=maximize)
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
            print("SAVEDATA02:", result["scroll_count"], "scrolls")
            if result["scrolls"]:
                api("init", record_hex=result["scrolls"][0]["record_hex"])
        http.shutdown()
    raw = subprocess.check_output([NODE, "-e", RUNNER], cwd=ROOT, input=json.dumps(tests).encode())
    actual = json.loads(raw)
    assert len(actual) == len(expected)
    for i, (a, b) in enumerate(zip(expected, actual)):
        compare(a, b, f"{i} {tests[i][0]}")
    print(len(tests), "Python/JS cases passed, including KAT, HTTP resources and traversal checks")


if __name__ == "__main__":
    main()
