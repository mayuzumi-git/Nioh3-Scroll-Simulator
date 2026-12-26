"""CLI interface for Nioh 3 Scroll Reroll Simulator."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List

from archive_loader import load_game_data
from planner import TargetSpec, build_effect_catalog, plan_reroll_sequence, scan_reachable
from scroll_sim import ScrollEngine


def _parse_int(s: str) -> int:
    s = s.strip()
    return int(s, 16) if s.lower().startswith("0x") else int(s, 10)


def _format_scroll(state_dict: dict) -> str:
    lines = [
        f"绘卷: {state_dict['item_name']} ({state_dict['item_hex']}) | R{state_dict['rarity']} | Lv.{state_dict['level']} | Rev.{state_dict['revision']}",
        f"Seed: {state_dict['displayed_seed']} ({state_dict['seed_hex']}) | Mode: {state_dict['mode']} | 权重列(特殊规则关/开): {state_dict['weight_col_nonreveal']}/{state_dict['weight_col_reveal']}",
        f"Counter: {state_dict['counter']} | 添画Pity: {state_dict['pity']} | 尝试次数: {state_dict['attempts']} | 添画完成: {state_dict['painting_done']}",
        "当前词条:",
    ]
    for s in state_dict["slots"]:
        tags = []
        if s["locked"]:
            tags.append("固定")
        if s["grace"]:
            tags.append("恩宠")
        if s["star"]:
            tags.append("★星号")
        if s["placeholder"]:
            tags.append("占位")
        tag_str = f" [{'/'.join(tags)}]" if tags else ""
        lines.append(
            f"  [{s['slot'] + 1}] {s['name']}{tag_str}  ({s['effect_hex']})  数值={s['value']}  分位={s['roll']}%"
        )
    return "\n".join(lines)


def _resolve_targets(engine: ScrollEngine, names_or_ids: List[str]) -> List[TargetSpec]:
    catalog = build_effect_catalog(engine)
    by_name = {c["name"]: c for c in catalog}
    specs: List[TargetSpec] = []
    for token in names_or_ids:
        token = token.strip()
        if not token:
            continue
        if token in by_name:
            c = by_name[token]
            specs.append(TargetSpec(label=str(c["name"]), effect_ids=frozenset(int(x) for x in c["effect_ids"])))
            continue
        try:
            eid = _parse_int(token)
            eff = engine.gd.effects_by_id.get(eid)
            specs.append(TargetSpec(label=eff.name if eff else f"0x{eid:04X}", effect_ids=frozenset([eid])))
            continue
        except ValueError:
            pass
        # Substring match
        matches = [c for c in catalog if token in str(c["name"])]
        if matches:
            c = matches[0]
            specs.append(TargetSpec(label=str(c["name"]), effect_ids=frozenset(int(x) for x in c["effect_ids"])))
        else:
            raise ValueError(f"未找到目标词条: {token}")
    return specs


def main() -> None:
    parser = argparse.ArgumentParser(description="仁王3 绘卷洗词条模拟器 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_scroll_args(p, search=False):
        p.add_argument("--seed", required=True, help="绘卷 Seed（十进制或 0x 十六进制）")
        p.add_argument("--item", default="0xD523", help="绘卷 ID (默认 0xD523 战界)")
        p.add_argument("--rarity", type=int, default=5, choices=[3, 4, 5])
        p.add_argument("--masterpiece", choices=["auto", "yes", "no"], default="auto",
                       help="掉落时是否带未完成的杰作（默认按无加成推算）")
        p.add_argument("--level", type=int, default=200)
        p.add_argument("--revision", type=int, default=2, choices=[1, 2])
        p.add_argument("--calamity-extra", action="store_true", help="战界深度 > 20")
        p.add_argument("--stage-one", action="store_true", help="使用初始掉落态（跳过 R4 首通揭秘）")
        p.add_argument("--rules", choices=["both", "on", "off"] if search else ["on", "off"],
                       default="both" if search else "on", help="特殊规则（both 混搜，on 开启，off 关闭）")
        p.add_argument("--json", action="store_true", help="输出 JSON")

    p_inspect = sub.add_parser("inspect", help="查看种子初始词条与下一轮可选洗练项")
    add_scroll_args(p_inspect)

    p_scan = sub.add_parser("scan", help="扫描前 N 轮可达词条与最短洗出路径")
    add_scroll_args(p_scan, search=True)
    p_scan.add_argument("--depth", type=int, default=3)

    p_plan = sub.add_parser("plan", help="规划多目标词条的洗练顺序")
    add_scroll_args(p_plan, search=True)
    p_plan.add_argument("--targets", nargs="+", required=True, help="目标词条名称或 0xID 列表")
    p_plan.add_argument("--max-rounds", type=int, default=12)
    p_plan.add_argument("--maximize-values", action="store_true", help="追求极限，优先提高目标数值")
    p_plan.add_argument("--beam", type=int, default=350)
    p_plan.add_argument("--lock-slot2", action="store_true", help="锁定槽位2（保留三界六道指引）")
    p_plan.add_argument("--lock-slots", nargs="*", type=int, default=[], help="额外锁定的槽位号（1起始）")
    p_plan.add_argument("--no-lock-grace", action="store_true", help="取消恩宠槽保护")

    args = parser.parse_args()
    gd = load_game_data()
    engine = ScrollEngine(gd)

    state = engine.stage_generate(
        item_id=_parse_int(args.item),
        raw_seed=_parse_int(args.seed),
        rarity=args.rarity,
        level=args.level,
        revision=args.revision,
        calamity_extra=args.calamity_extra,
        masterpiece=args.masterpiece,
    )
    if not args.stage_one:
        state = engine.finalize_first_clear(state)

    if args.cmd == "inspect":
        pred = engine.predict_round(state, special_rules=args.rules == "on")
        if args.json:
            print(json.dumps({"state": state.to_dict(engine), "prediction": pred}, ensure_ascii=False, indent=2))
            return
        print(_format_scroll(state.to_dict(engine)))
        print("\n本轮洗词条候选:")
        for c in pred["rerolls"]:
            star = " ★" if c["star"] else ""
            print(f"  替换槽位 {c['slot'] + 1} -> {c['name']}{star} ({c['effect_hex']}) 数值={c['value']} 分位={c['roll']}%")
        pt = pred["painting"]
        print(f"\n本轮添画: eligible={pt['eligible']} draw={pt['draw']} threshold={pt['threshold']} success={pt['success']}")
        return

    if args.cmd == "scan":
        res = scan_reachable(engine, state, max_depth=args.depth, rule_mode=args.rules)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        print(f"扫描深度: {res['max_depth']} 轮 | 探索状态: {res['states_explored']} | 耗时: {res['elapsed_ms']} ms")
        print(f"理论合法词条池: {res['theoretical_pool_count']} | 前 {res['max_depth']} 轮可达: {res['reachable_count']} (星号: {res['reachable_star_count']})")
        print("\n可达星号词条 (前 20):")
        for x in [r for r in res["reachable"] if r["star"]][:20]:
            pstr = " -> ".join(("开·" if p["special_rules"] else "关·") + p["label"] for p in x["path"])
            print(f"  R{x['earliest_round']} [{x['source']}] {x['name']} ({x['effect_hex']}) 最佳分位={x['best_roll']}% 路径: {pstr}")
        return

    if args.cmd == "plan":
        targets = _resolve_targets(engine, args.targets)
        locked_indices = [s - 1 for s in (args.lock_slots or []) if s >= 1]
        if args.lock_slot2 and 1 not in locked_indices:
            locked_indices.append(1)
        res = plan_reroll_sequence(
            engine,
            state,
            targets,
            max_rounds=args.max_rounds,
            rule_mode=args.rules,
            beam_width=args.beam,
            maximize_values=args.maximize_values,
            locked_slot_indices=locked_indices,
            lock_grace=not args.no_lock_grace,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        if not res["found"]:
            print(f"未在 {args.max_rounds} 轮内找到完整方案（耗时 {res['elapsed_ms']} ms）。")
            if not res["validation"]["ok"]:
                print("校验错误:", "；".join(res["validation"]["errors"]))
            elif res.get("best_partial"):
                bp = res["best_partial"]
                print(f"最佳部分方案: 命中 {bp['matched_count']}/{len(targets)} 个目标（{bp['rounds']} 轮）")
            sys.exit(1)
        sol = res["solutions"][0]
        if args.maximize_values:
            for slot in sol["target_slots"]:
                if slot["max_value"]:
                    print(f"{slot['name']} {slot['value']} / {slot['max_value']}")
        if sol["downgraded"]:
            print("本次搜索降档目标：" + "、".join(sol["downgraded"]))
        print(f"找到方案: {sol['rounds']} 轮 | 命中 {sol['matched_count']}/{len(targets)} | 耗时 {res['elapsed_ms']} ms")
        for st in sol["steps"]:
            extra = f" | 添画+{st['painting_effect']['name']}({st['painting_effect']['roll']}%)" if st["painting_effect"] else ""
            rule = "开" if st["special_rules"] else "关"
            if st["chosen_effect"]:
                ce = st["chosen_effect"]
                print(f"  第 {st['round']:2d} 轮: 规则{rule} · {st['action_label']} -> {ce['name']} (分位 {ce['roll']}%){extra}")
            else:
                print(f"  第 {st['round']:2d} 轮: 规则{rule} · 不替换词条{extra}")


if __name__ == "__main__":
    main()
