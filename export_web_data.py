"""Export compact lossless scroll tables used by the browser engine."""
from itertools import groupby
import json
import struct
from pathlib import Path

from archive_loader import load_game_data
from scroll_sim import SCROLL_ITEMS, u16_at, u32_at, f32_at

PARAMS = (0x3AA3, 0x21B9, 0x6B48, 0x3BC3, 0x5893, 0x8B2A, 0x415, 0xA6D1,
          0xD56F, 0xAA65, 0x3472, 0x60CB, 0x32E1, 0x3534, 0xD254)
EFFECT_FIELDS = (
    "id row_index group_key category flags mode_word rarity_mults ng_mults "
    "selector scroll_weights name is_star is_grace is_special conflict_lo "
    "conflict_hi color_grade value_format"
).split()


def export(gd):
    ids = {0, 1, *gd.scroll_effect_ids, *gd.grace_effect_ids}
    effects = [dict({k: getattr(e, k) for k in EFFECT_FIELDS}, raw_row=list(e.raw_row[6:38]))
               for e in gd.effects_in_order if e.id in ids]
    checks = gd.table_checks
    data = dict(
        meta=dict(table_version=gd.table_version, exact_tables_match=gd.exact_tables_match, table_checks=checks,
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


def pack_js(data):
    dump = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    effects = data["effects_in_order"]
    # Store only byte columns that are nonzero in at least one record.
    columns = [i for i in range(32) if any(e["raw_row"][i] for e in effects)]
    pools = {"columns": columns}
    indices = {}

    def pool_idx(key, val):
        index = indices.setdefault(key, {})
        if val not in index:
            index[val] = len(index)
            pools.setdefault(key, []).append(val)
        return index[val]

    gc = data["group_conflicts"]
    rows = []
    for e in effects:
        if tuple(gc.get(e["group_key"], (0, 0))) != (e["conflict_lo"], e["conflict_hi"]):
            raise ValueError(f"Conflict flags differ for effect {e['id']}")
        raw = tuple(e["raw_row"][i] for i in columns)
        bits = int(e["is_star"]) | (int(e["is_grace"]) << 1) | (int(e["is_special"]) << 2)
        rows.append([
            e["id"], e["row_index"], e["group_key"], e["category"], e["flags"], e["mode_word"],
            pool_idx("rarity_mults", tuple(e["rarity_mults"])),
            pool_idx("ng_mults", tuple(e["ng_mults"])),
            e["selector"],
            pool_idx("scroll_weights", tuple(e["scroll_weights"])),
            pool_idx("name", e["name"]), bits, e["color_grade"],
            pool_idx("value_format", e["value_format"]),
            pool_idx("raw_row", raw),
        ])

    curve = data["level_curve"]
    deltas = [tuple(b - a for a, b in zip(x, y)) for x, y in zip(curve, curve[1:])]
    packed = dict(
        data,
        effects_in_order=rows,
        level_curve=[curve[0], [[sum(1 for _ in g), *d] for d, g in groupby(deltas)]],
    )
    return (
        "globalThis.NIOH3_SCROLL_DATA=" + dump(packed) + ";\n"
        "(()=>{const d=NIOH3_SCROLL_DATA,p=" + dump(pools) + ",c=d.group_conflicts,[f,rs]=d.level_curve,lc=[f];"
        "for(const[n,...v]of rs)for(let i=0;i<n;i++)lc.push(lc[lc.length-1].map((x,j)=>x+v[j]));"
        "d.level_curve=lc;"
        "d.effects_in_order=d.effects_in_order.map(r=>{"
        "const w=Array(32).fill(0);p.columns.forEach((c,i)=>w[c]=p.raw_row[r[14]][i]);"
        "const[lo,hi]=c[r[2]]||[0,0],b=r[11];"
        "return{id:r[0],row_index:r[1],group_key:r[2],category:r[3],flags:r[4],mode_word:r[5],"
        "rarity_mults:p.rarity_mults[r[6]].slice(),ng_mults:p.ng_mults[r[7]].slice(),selector:r[8],"
        "scroll_weights:p.scroll_weights[r[9]].slice(),name:p.name[r[10]],is_star:!!(b&1),is_grace:!!(b&2),"
        "is_special:!!(b&4),conflict_lo:lo,conflict_hi:hi,color_grade:r[12],"
        "value_format:p.value_format[r[13]],raw_row:w};});})();\n"
    )


if __name__ == "__main__":
    data = export(load_game_data())
    path = Path(__file__).parent / "web/data/scroll_data.js"
    path.parent.mkdir(exist_ok=True)
    path.write_text(pack_js(data), encoding="utf-8", newline="\n")
    print(path, path.stat().st_size, "bytes", len(data["effects_in_order"]), "effects",
          data["meta"]["tables_matched"], "/", data["meta"]["tables_total"])
