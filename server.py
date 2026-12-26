"""Pure-Python HTTP server & JSON API for Nioh 3 Scroll Reroll Simulator."""

from __future__ import annotations

import argparse
import base64
from dataclasses import replace
import json
import socket
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import unquote, urlparse

from archive_loader import load_game_data
from counter_infer import infer_counter
from export_web_data import export, pack_js
from save_reader import (
    default_save_root,
    discover_saves,
    read_scrolls_from_bytes,
    read_scrolls_from_save,
)
from planner import (
    TargetSpec,
    build_effect_catalog,
    plan_reroll_sequence,
    scan_reachable,
)
from scroll_sim import (
    SCROLL_ITEMS,
    ScrollEngine,
    ScrollState,
    SlotState,
    value_level,
)

WEB_DIR = Path(__file__).resolve().parent / "web"
SERVER_VERSION = "2026-12-25-v8-pc30101"
SERVER_CAPABILITIES = ["save_reader", "slot_lock", "dynamic_grace_lock", "scan_slot_lock", "infer_counter", "infer_followup", "value_tiers", "maximize_values", "special_rules"]


class ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """Prevent Windows SO_REUSEADDR dual-bind so stale processes never hijack port 8765."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _parse_seed(raw: object) -> int:
    if isinstance(raw, int):
        return raw & 0xFFFFFFFF
    s = str(raw).strip()
    if s.lower().startswith("0x"):
        return int(s, 16) & 0xFFFFFFFF
    return int(s, 10) & 0xFFFFFFFF


def _locked_indices(body: Dict[str, object]) -> List[int]:
    out = [int(x) for x in body.get("lock_slot_indices", [])]
    if bool(body.get("lock_slot2", False)) and 1 not in out:
        out.append(1)
    return out


def _build_target_specs(engine: ScrollEngine, raw_targets: List[Dict[str, object]]) -> List[TargetSpec]:
    specs: List[TargetSpec] = []
    for item in raw_targets:
        label = str(item.get("label") or item.get("name") or "").strip()
        ids = item.get("effect_ids")
        if ids is None and item.get("effect_id") is not None:
            ids = [int(item["effect_id"])]
        if not ids:
            continue
        id_set = frozenset(int(x) for x in ids)
        if not label:
            first_id = next(iter(id_set))
            eff = engine.gd.effects_by_id.get(first_id)
            label = eff.name if eff else f"0x{first_id:04X}"
        min_roll = max(0, min(100, int(item.get("min_roll", 0))))
        specs.append(TargetSpec(label=label, effect_ids=id_set, min_roll=min_roll))
    return specs


def create_app_handler(engine: ScrollEngine, catalog: List[Dict[str, object]]):
    # PS calibration and the worker also need the local game's value curves.
    browser_tables = pack_js(export(engine.gd)).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            pass

        def _send_json(self, code: int, payload: Dict[str, object]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Dict[str, object]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if not path.startswith("/api/"):
                types = {".js": "application/javascript", ".json": "application/json",
                         ".css": "text/css", ".html": "text/html"}
                try:
                    target = (WEB_DIR / (unquote(path[1:]) or "index.html")).resolve()
                    mime = types.get(target.suffix.lower())
                    if not mime or not target.is_relative_to(WEB_DIR.resolve()) or not target.is_file():
                        raise FileNotFoundError
                    body = browser_tables if target == WEB_DIR / "data/scroll_data.js" else target.read_bytes()
                except (OSError, ValueError, RuntimeError):
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/meta":
                gd = engine.gd
                checks = gd.table_checks
                matched = sum(1 for v in checks.values() if v["match"])
                self._send_json(
                    200,
                    {
                        "server_version": SERVER_VERSION,
                        "capabilities": SERVER_CAPABILITIES,
                        "archive_dir": gd.archive_dir,
                        "table_version": gd.table_version,
                        "exact_tables_match": gd.exact_tables_match,
                        "tables_matched": matched,
                        "tables_total": len(checks),
                        "table_checks": checks,
                        "scroll_items": SCROLL_ITEMS,
                        "effect_catalog": catalog,
                        "star_families": [c for c in catalog if c["star"]],
                    },
                )
                return

            if path == "/api/saves":
                saves = discover_saves()
                self._send_json(
                    200,
                    {
                        "save_root": str(default_save_root()),
                        "saves": saves,
                    },
                )
                return

            self._send_json(404, {"error": "未找到接口"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()

                if path == "/api/saves/scrolls":
                    file_b64 = body.get("file_base64")
                    save_path = body.get("path")
                    if file_b64:
                        raw = base64.b64decode(str(file_b64))
                        res = read_scrolls_from_bytes(raw, engine)
                    elif save_path:
                        p = Path(str(save_path))
                        if not p.is_file():
                            self._send_json(400, {"error": f"找不到存档文件: {p}"})
                            return
                        res = read_scrolls_from_save(p, engine)
                    else:
                        self._send_json(400, {"error": "请提供存档路径或上传存档文件"})
                        return
                    self._send_json(200, res)
                    return

                special_rules = body.get("special_rules", True)
                if not isinstance(special_rules, bool):
                    raise ValueError("特殊规则必须为布尔值")
                if path == "/api/predict":
                    state = ScrollState.from_dict(body["state"])
                    self._send_json(200, engine.predict_round(state, special_rules=special_rules))
                    return

                if path == "/api/init":
                    record_hex = str(body.get("record_hex", "")).strip()
                    if record_hex:
                        state = engine.parse_record_hex(record_hex)
                    else:
                        seed = _parse_seed(body.get("seed", 0))
                        item_id = int(body.get("item_id", 0xD523))
                        rarity = int(body.get("rarity", 5))
                        level = max(1, min(200, int(body.get("level", 200))))
                        revision = int(body.get("revision", 2))
                        calamity_extra = bool(body.get("calamity_extra", True))
                        stage_mode = str(body.get("stage_mode", "finalized"))

                        state = engine.stage_generate(
                            item_id=item_id,
                            raw_seed=seed,
                            rarity=rarity,
                            level=level,
                            revision=revision,
                            calamity_extra=calamity_extra,
                            masterpiece=body.get("masterpiece", "auto"),
                        )
                        if stage_mode == "finalized":
                            state = engine.finalize_first_clear(state)

                    pres = int(body.get("preservation_threshold", 0))
                    pred = engine.predict_round(state, preservation_threshold=pres, special_rules=special_rules)
                    self._send_json(
                        200,
                        {
                            "state": state.to_dict(engine),
                            "prediction": pred,
                        },
                    )
                    return

                if path == "/api/step":
                    state = ScrollState.from_dict(body["state"])
                    choice_raw = body.get("choice")
                    choice: Optional[int] = None if choice_raw is None else int(choice_raw)
                    pres = int(body.get("preservation_threshold", 0))
                    pred = engine.predict_round(state, preservation_threshold=pres, special_rules=special_rules)
                    branch = next((b for b in pred["branches"] if b["choice"] == choice), None)
                    if branch is None:
                        self._send_json(400, {"error": f"无效的选择槽位: {choice}"})
                        return
                    next_state = ScrollState.from_dict(branch["next_state"])
                    next_rules = body.get("next_special_rules", special_rules)
                    if not isinstance(next_rules, bool):
                        raise ValueError("特殊规则必须为布尔值")
                    next_pred = engine.predict_round(next_state, preservation_threshold=pres, special_rules=next_rules)
                    self._send_json(
                        200,
                        {
                            "applied_branch": branch,
                            "state": next_state.to_dict(engine),
                            "prediction": next_pred,
                        },
                    )
                    return

                if path == "/api/infer_counter":
                    try:
                        result = infer_counter(
                            engine, ScrollState.from_dict(body["base_state"]), body["rows"],
                            body.get("max_counter", 100), body.get("followup"), special_rules,
                        )
                    except (KeyError, TypeError, ValueError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, result)
                    return

                if path == "/api/recalc":
                    # Recompute slot values after manual counter/pity/slot edits
                    state = ScrollState.from_dict(body["state"])
                    vlev = value_level(state.rarity, state.level)
                    fixed_slots = []
                    for s in state.slots:
                        if s.effect_id in engine.gd.effects_by_id and not s.is_grace and not s.is_placeholder:
                            gk, cat, val = engine.normalize_slot(s.effect_id, s.roll, vlev)
                            eff = engine.gd.effects_by_id[s.effect_id]
                            star_bit = (eff.raw_row[32] >> 1) & 4
                            cat_flags = (s.cat_flags & 0xC0) | (cat & 0x3F)
                            eff_flags = (s.eff_flags & ~0x04) | star_bit
                            fixed_slots.append(SlotState(gk, s.effect_id, val, s.roll, cat_flags, eff_flags, s.slot_flag))
                        else:
                            fixed_slots.append(s)
                    new_state = replace(state, slots=tuple(fixed_slots))
                    pres = int(body.get("preservation_threshold", 0))
                    pred = engine.predict_round(new_state, preservation_threshold=pres, special_rules=special_rules)
                    self._send_json(200, {"state": new_state.to_dict(engine), "prediction": pred})
                    return

                if path == "/api/finishing_touches":
                    state = ScrollState.from_dict(body["state"])
                    new_state, info = engine.apply_finishing_touches(state)
                    pred = engine.predict_round(new_state, special_rules=special_rules)
                    self._send_json(200, {"result": info, "state": new_state.to_dict(engine), "prediction": pred})
                    return

                if path == "/api/scan":
                    state = ScrollState.from_dict(body["state"])
                    result = scan_reachable(
                        engine,
                        state,
                        max_depth=int(body.get("max_depth", 4)),
                        max_states_per_depth=int(body.get("max_states_per_depth", 600)),
                        locked_slot_indices=_locked_indices(body),
                        lock_grace=bool(body.get("lock_grace", True)),
                        rule_mode=body.get("rule_mode", "both"),
                    )
                    self._send_json(200, result)
                    return

                if path == "/api/plan":
                    state = ScrollState.from_dict(body["state"])
                    targets = _build_target_specs(engine, list(body.get("targets", [])))
                    if not targets:
                        self._send_json(400, {"error": "请至少选择一个目标词条"})
                        return
                    result = plan_reroll_sequence(
                        engine,
                        state,
                        targets,
                        max_rounds=int(body.get("max_rounds", 12)),
                        beam_width=int(body.get("beam_width", 350)),
                        max_solutions=3,
                        lock_matched_slots=bool(body.get("lock_matched_slots", True)),
                        maximize_values=bool(body.get("maximize_values", False)),
                        locked_slot_indices=_locked_indices(body),
                        lock_grace=bool(body.get("lock_grace", True)),
                        rule_mode=body.get("rule_mode", "both"),
                    )
                    self._send_json(200, result)
                    return

                self._send_json(404, {"error": "未找到接口"})
            except Exception as exc:
                traceback.print_exc()
                self._send_json(400, {"error": str(exc)})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="仁王3 绘卷洗词条模拟器 Web 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()

    print("正在加载仁王3游戏数据表 (archive_03.bin / archive_17.bin)...")
    gd = load_game_data(use_cache=not args.no_cache)
    engine = ScrollEngine(gd)
    catalog = build_effect_catalog(engine)
    matched = sum(1 for v in gd.table_checks.values() if v["match"])
    print(f"已加载数据目录: {gd.archive_dir}")
    print(f"表校验: {matched}/{len(gd.table_checks)} 匹配 (exact={gd.exact_tables_match})，可洗词条种类: {len(catalog)}")

    handler = create_app_handler(engine, catalog)
    try:
        server = ExclusiveThreadingHTTPServer((args.host, args.port), handler)
    except OSError as exc:
        if args.port == 0:
            raise
        print(f"端口 {args.port} 被占用 ({exc})，自动切换至空闲端口...")
        server = ExclusiveThreadingHTTPServer((args.host, 0), handler)
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print(f"模拟器已启动: {url}")
    print("保持此窗口打开，关闭窗口即停止模拟器。")
    if args.open and not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止模拟器服务。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
