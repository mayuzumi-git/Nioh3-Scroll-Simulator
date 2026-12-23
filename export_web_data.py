"""Export only the scroll tables used by the browser engine."""
import json
import struct
from pathlib import Path

from archive_loader import load_game_data
from scroll_sim import SCROLL_ITEMS, u16_at, u32_at, f32_at

PARAMS = (0x3AA3, 0x21B9, 0x6B48, 0x3BC3, 0x5893, 0x8B2A, 0x415, 0xA6D1,
          0xD56F, 0xAA65, 0x3472, 0x60CB, 0x32E1, 0x3534, 0xD254)


def export(gd):
    ids = {0, 1, *gd.scroll_effect_ids, *gd.grace_effect_ids}
    fields = ("id row_index group_key category flags mode_word rarity_mults ng_mults "
              "selector scroll_weights name is_star is_grace is_special conflict_lo "
              "conflict_hi color_grade value_format").split()
    effects = [dict({k: getattr(e, k) for k in fields}, raw_row=list(e.raw_row[6:38]))
               for e in gd.effects_in_order if e.id in ids]
    checks = gd.table_checks
    data = dict(
        meta=dict(exact_tables_match=gd.exact_tables_match, table_checks=checks,
                  tables_matched=sum(c["match"] for c in checks.values()),
                  tables_total=len(checks), scroll_items=SCROLL_ITEMS),
        items_by_id={i: dict(school=u32_at(row, 176), weight_slot=u16_at(row, 348))
                     for item in SCROLL_ITEMS for i in [item["id"]] for row in [gd.items_by_id[i]]},
        effects_in_order=effects, scroll_effect_ids=gd.scroll_effect_ids,
        group_conflicts={k: struct.unpack_from("<II", gd.groups_by_key[k], 84)
                         for k in sorted({0, *(e["group_key"] for e in effects)})
                         if k in gd.groups_by_key},
        category_rows=[(u16_at(r, 8), struct.unpack_from("<6H", r, 24),
                        *struct.unpack_from("<3H", r, 90)) for r in gd.category_rows],
        category_count_mults=gd.category_count_mults, level_curve=gd.level_curve,
        rarity_roll_rows=[dict(lo=u32_at(r, 28), hi=u32_at(r, 32), count=u32_at(r, 76),
                               trials=u32_at(r, 88), chance=f32_at(r, 220))
                          for r in gd.rarity_roll_rows],
        selector_headers=[(r[16], r[17] & 1) for r in gd.selector_headers],
        params={k: gd.params[k] for k in PARAMS},
    )
    for suffix in ("original", "expanded"):
        data["modes_" + suffix] = [(r[24], r[25]) for r in getattr(gd, "modes_" + suffix)]
        data["terrain_" + suffix] = [(r[8], u16_at(r, 6)) for r in getattr(gd, "terrain_" + suffix)]
    return data


if __name__ == "__main__":
    data = export(load_game_data())
    path = Path(__file__).parent / "web/data/scroll_data.js"
    path.parent.mkdir(exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    path.write_text("globalThis.NIOH3_SCROLL_DATA=" + payload + ";\n", encoding="utf-8", newline="\n")
    print(path, path.stat().st_size, "bytes", len(data["effects_in_order"]), "effects",
          data["meta"]["tables_matched"], "/", data["meta"]["tables_total"])
