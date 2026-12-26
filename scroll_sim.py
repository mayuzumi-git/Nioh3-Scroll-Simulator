"""Exact deterministic Nioh 3 scroll generation, reroll, 添画 & 画龙点睛 simulator.

Faithfully mirrors:
- crates/nioh3-pc30001/src/{math.rs, scroll_engine.rs, equipment_rules.rs}
- crates/nioh3-worker/src/pc30001/generation.rs
- crates/nioh3-protected/src/scroll_completion.rs
- docs/knowledge/versions/pc-v3.00.01/scroll-painting-and-rarity.md
"""

from __future__ import annotations

import struct
from dataclasses import asdict, dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from archive_loader import EffectInfo, GameData

DISPLAY_MASK = 0x0FFFFFFF
CALAMITY = 0xD523
EMPTY_EFFECT_ID = 0xFFFFFFFF

SCROLL_ITEMS: List[Dict[str, object]] = [
    {"id": 0xD523, "hex": "0xD523", "ng": 5, "playthrough": 4, "name": "百境百怪绘卷·战界"},
    {"id": 0xDD82, "hex": "0xDD82", "ng": 4, "playthrough": 4, "name": "百境百怪绘卷·仁王"},
    {"id": 0xE604, "hex": "0xE604", "ng": 3, "playthrough": 3, "name": "百境百怪绘卷·顿悟"},
    {"id": 0x516D, "hex": "0x516D", "ng": 2, "playthrough": 2, "name": "百境百怪绘卷·将军"},
    {"id": 0x1E82, "hex": "0x1E82", "ng": 1, "playthrough": 1, "name": "百境百怪绘卷"},
]

_PACK_F = struct.Struct("<f").pack
_UNPACK_F = struct.Struct("<f").unpack


def f32(x: float) -> float:
    return _UNPACK_F(_PACK_F(x))[0]


def f32_add(a: float, b: float) -> float:
    return _UNPACK_F(_PACK_F(a + b))[0]


def f32_sub(a: float, b: float) -> float:
    return _UNPACK_F(_PACK_F(a - b))[0]


def f32_mul(a: float, b: float) -> float:
    return _UNPACK_F(_PACK_F(a * b))[0]


def f32_div(a: float, b: float) -> float:
    return _UNPACK_F(_PACK_F(a / b))[0]


_INV_65536 = f32(1.0 / 65536.0)
_F32_0_01 = f32(0.01)
_F32_0_001 = f32(0.001)
_F32_20_0 = f32(20.0)
_F32_100_0 = f32(100.0)
_F32_1000_0 = f32(1000.0)
_F32_10000_0 = f32(10000.0)

_LCG_JUMPS: List[Tuple[int, int]] = [(1, 0)]
# 31 initial draws plus the category and effect tickets used by inference.
for _ in range(33):
    _ja, _jb = _LCG_JUMPS[-1]
    _LCG_JUMPS.append(((_ja * 69069) & 0xFFFFFFFF, (_jb * 69069 + 1) & 0xFFFFFFFF))


def u16_at(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<H", buf, offset)[0]


def i16_at(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<h", buf, offset)[0]


def u32_at(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<I", buf, offset)[0]


def i32_at(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<i", buf, offset)[0]


def f32_at(buf: bytes, offset: int) -> float:
    return struct.unpack_from("<f", buf, offset)[0]


class Stream:
    """Nioh 3 32-bit LCG: state = state * 69069 + 1 (mod 2^32)."""

    __slots__ = ("state", "draws")

    def __init__(self, state: int):
        self.state = state & 0xFFFFFFFF
        self.draws = 0

    def high_word(self) -> int:
        self.state = (self.state * 69069 + 1) & 0xFFFFFFFF
        self.draws += 1
        return self.state >> 16

    def index(self, length: int) -> int:
        return self.index_from_word(self.high_word(), length)

    @staticmethod
    def index_from_word(hw: int, length: int) -> int:
        if 0 <= hw <= 65535:
            f_len = length if 0 <= length <= 16777216 else _UNPACK_F(_PACK_F(length))[0]
            val = int(_UNPACK_F(_PACK_F((hw * _INV_65536) * f_len))[0])
        else:
            val = int(f32_mul(f32_mul(f32(hw), _INV_65536), f32(length)))
        if val >= length:
            return length - 1
        return val if val >= 0 else 0


def playthrough_for_item(item_id: int) -> int:
    if item_id == 0x1E82:
        return 1
    if item_id == 0x516D:
        return 2
    if item_id == 0xE604:
        return 3
    if item_id in (0xDD82, CALAMITY):
        return 4
    raise ValueError(f"未知的绘卷物品 ID: {item_id:#x}")


def assembly_seed(item_id: int, seed: int, calamity_extra: bool = False) -> int:
    seed &= 0xFFFFFFFF
    if item_id == CALAMITY:
        return seed | (1 << 28) | ((1 if calamity_extra else 0) << 29)
    return seed


def seed_mask(seed: int) -> int:
    if (seed & (1 << 28)) == 0:
        return 1
    if (seed & (1 << 29)) == 0:
        return 2
    return 4


def grace_mask(item_id: int, seed: int) -> int:
    if item_id == CALAMITY:
        return seed_mask(seed | (1 << 28))
    return 1


def mode_gate(flags: int, mode_word: int, kind: int, hell: bool, mask: int) -> bool:
    if (flags & 4) != 0 and kind == 1:
        return False
    if (flags & 8) != 0 and kind == 0:
        return False
    if (flags & 0x800) != 0 and hell:
        return False
    return (mode_word & mask & 7) != 0


def progress_bin(need: int) -> int:
    if need <= 7000:
        return 0
    if need <= 8000:
        return 1
    if need <= 9000:
        return 2
    return 3


def draw_weighted(pool: Sequence[Tuple[int, int]], rng: Stream) -> int:
    if not pool:
        raise ValueError("空词条池")
    total = 1
    for _, w in pool:
        total += w
    if total > 0xFFFFFFFF:
        raise ValueError("权重溢出")
    t = rng.index(total)
    for eid, w in pool:
        if t <= w:
            return eid
        t -= w
    raise ValueError("加权抽取失败")


def _slots_weighted_sum(slots: Sequence["SlotState"]) -> int:
    total = 0
    for s in slots[:7]:
        r = s.roll if s.roll < 100 else 100
        total += (s.effect_id & 0xFFFFFFFF) * r
    return total & 0xFFFFFFFF


def reroll_seed(
    seed: int,
    grade: int,
    slot: int,
    counter: int,
    entries: Sequence[Tuple[int, int]] = (),
    weighted: Optional[int] = None,
) -> Tuple[int, Stream]:
    if not (0 <= slot < 7):
        raise ValueError(f"无效槽位索引: {slot}")
    d = seed & DISPLAY_MASK
    c = counter & 0xFFFF
    state = (
        d
        + c
        + ((grade * c) & 0xFFFFFFFF) * (d >> 16)
        + 7 * ((slot << 16) & 0xFFFFFFFF)
    ) & 0xFFFFFFFF
    if weighted is not None:
        state = (state + weighted) & 0xFFFFFFFF
    else:
        for eid, roll in entries:
            state = (state + ((eid & 0xFFFFFFFF) * (roll if roll < 100 else 100))) & 0xFFFFFFFF
    skip = (slot + c) & 31
    a, b = _LCG_JUMPS[skip]
    rng = Stream((a * state + b) & 0xFFFFFFFF)
    rng.draws = skip
    return state, rng


def preserve_attempt(seed: int, counter: int, threshold: int) -> bool:
    if threshold <= 0:
        return False
    z = (seed & DISPLAY_MASK) + 1 + (counter & 0xFFFF)
    y = (z * 9) & 0xFFFFFFFF
    s = ((((y ^ (y >> 11)) * 0x8001) & 0xFFFFFFFF) + (z >> 16)) & 0xFFFFFFFF
    rng = Stream(s)
    rng.index(10000)
    return rng.index(10000) < threshold


def painting_target(occupied_count: int) -> Optional[int]:
    return occupied_count if 0 <= occupied_count < 7 else None


def value_level(grade: int, stored_level: int) -> int:
    return min(stored_level, 200) + (10 if grade == 5 else 0)


@dataclass(frozen=True, slots=True)
class SlotState:
    group_key: int
    effect_id: int
    value: int
    roll: int
    cat_flags: int    # byte +0x0D: bit 6 (0x40) locked, low 6 bits category
    eff_flags: int    # byte +0x0E: bit 1 (0x02) grace, bit 2 (0x04) star, bit 7 (0x80) placeholder/incomplete
    slot_flag: int = 0  # u32 +0x14, independent of the current effect's flags

    @property
    def is_special_slot(self) -> bool:
        return bool(self.slot_flag & 1)

    @property
    def is_locked(self) -> bool:
        return (self.cat_flags & 0x40) != 0

    @property
    def is_grace(self) -> bool:
        return (self.eff_flags & 0x02) != 0

    @property
    def is_star(self) -> bool:
        return (self.eff_flags & 0x04) != 0

    @property
    def is_incomplete(self) -> bool:
        return (self.eff_flags & 0x80) != 0

    @property
    def category(self) -> int:
        return self.cat_flags & 0x3F

    @property
    def is_placeholder(self) -> bool:
        return self.effect_id == 1

    @property
    def metadata_u32(self) -> int:
        return (self.roll & 0xFF) | ((self.cat_flags & 0xFF) << 8) | ((self.eff_flags & 0xFF) << 16)

    def key_tuple(self) -> Tuple[int, int, int, int, int, int]:
        return (self.effect_id, self.roll, self.value, self.cat_flags, self.eff_flags, self.slot_flag)

    def to_dict(self, slot_index: int, engine: "ScrollEngine") -> Dict[str, object]:
        eff = engine.gd.effects_by_id.get(self.effect_id)
        name = eff.name if eff else (
            "未完成的杰作" if self.effect_id == 1 else f"0x{self.effect_id:04X}"
        )
        clo, chi = engine._group_conflicts.get(self.group_key, (0, 0))
        return {
            "slot": slot_index,
            "effect_id": self.effect_id,
            "effect_hex": f"0x{self.effect_id:04X}",
            "group_key": self.group_key,
            "conflict_lo": clo,
            "conflict_hi": chi,
            "name": name,
            "color_grade": eff.color_grade if eff else 0,
            "value": self.value,
            "roll": self.roll,
            "category": self.category,
            "cat_flags": self.cat_flags,
            "eff_flags": self.eff_flags,
            "slot_flag": self.slot_flag,
            "special_slot": self.is_special_slot,
            "locked": self.is_locked,
            "grace": self.is_grace,
            "grace_effect": bool(eff.is_grace) if eff else self.is_grace,
            "special": bool(eff.is_special) if eff else False,
            "star": self.is_star,
            "placeholder": self.is_placeholder,
            "rerollable": (not self.is_locked) and (not self.is_grace) and (not self.is_placeholder),
        }


@dataclass(frozen=True, slots=True)
class ScrollState:
    item_id: int
    seed: int           # full seed including Calamity bits 28/29 when applicable
    rarity: int         # 3, 4, or 5
    level: int          # 1..200
    revision: int       # 1 or 2
    mode: int           # resolved mode id
    counter: int        # u16 record +0x0C
    pity: int           # u8 record +0x32 (添画保底)
    attempts: int       # u8 record +0x33
    flags: int          # u32 record +0x18 (bit 28: 画龙点睛完成, bit 29: 添画完成)
    slots: Tuple[SlotState, ...]
    calamity_extra: bool = False
    terrain: int = 0
    # Zero-prefix physical slots still contribute to the reroll seed until overwritten.
    residual_slots: Tuple[SlotState, ...] = ()

    def physical_slot(self, index: int) -> Optional[SlotState]:
        if index < len(self.slots):
            return self.slots[index]
        offset = index - len(self.slots)
        return self.residual_slots[offset] if offset < len(self.residual_slots) else None

    def dedup_key(self) -> Tuple[object, ...]:
        return (
            self.counter,
            self.rarity,
            self.pity,
            self.flags & 0x30000000,
            self.residual_slots,
            tuple((s.effect_id, s.roll, s.cat_flags & 0x7F, s.eff_flags, s.slot_flag) for s in self.slots),
        )

    def to_dict(self, engine: "ScrollEngine") -> Dict[str, object]:
        ng = playthrough_for_item(self.item_id)
        item_name = next((x["name"] for x in SCROLL_ITEMS if x["id"] == self.item_id), f"0x{self.item_id:04X}")
        col_reveal = engine.weight_slot(self.item_id, self.mode, True)
        col_nonreveal = engine.weight_slot(self.item_id, self.mode, False)
        return {
            "item_id": self.item_id,
            "item_hex": f"0x{self.item_id:04X}",
            "item_name": item_name,
            "ng": 5 if self.item_id == CALAMITY else ng,
            "calamity_extra": self.calamity_extra,
            "seed": self.seed,
            "displayed_seed": self.seed & DISPLAY_MASK,
            "seed_hex": f"0x{self.seed & DISPLAY_MASK:07X}",
            "rarity": self.rarity,
            "level": self.level,
            "revision": self.revision,
            "mode": self.mode,
            "terrain": self.terrain,
            "weight_col_nonreveal": col_nonreveal,
            "weight_col_reveal": col_reveal,
            "counter": self.counter,
            "pity": self.pity,
            "attempts": self.attempts,
            "flags": self.flags,
            "finishing_done": bool(self.flags & (1 << 28)),
            "painting_done": bool(self.flags & (1 << 29)),
            "grace_mask": grace_mask(self.item_id, self.seed),
            "slots": [s.to_dict(i, engine) for i, s in enumerate(self.slots)],
            "residual_slots": [asdict(s) for s in self.residual_slots],
        }

    @staticmethod
    def from_dict(data: Dict[str, object]) -> "ScrollState":
        def read_slot(s):
            return SlotState(
                group_key=int(s["group_key"]),
                effect_id=int(s["effect_id"]),
                value=int(s["value"]),
                roll=int(s["roll"]),
                cat_flags=int(s["cat_flags"]),
                eff_flags=int(s["eff_flags"]),
                slot_flag=int(s.get("slot_flag", 0)),
            )
        slots = tuple(map(read_slot, data["slots"]))
        return ScrollState(
            item_id=int(data["item_id"]),
            seed=int(data["seed"]),
            rarity=int(data["rarity"]),
            level=int(data["level"]),
            revision=int(data["revision"]),
            mode=int(data["mode"]),
            counter=int(data["counter"]),
            pity=int(data["pity"]),
            attempts=int(data["attempts"]),
            flags=int(data["flags"]),
            slots=slots,
            calamity_extra=bool(data.get("calamity_extra", False)),
            terrain=int(data.get("terrain", 0)),
            residual_slots=tuple(map(read_slot, data.get("residual_slots", ()))),
        )


@dataclass(slots=True)
class _FastCandidate:
    effect_id: int
    group_key: int
    category: int
    conflict_lo: int
    conflict_hi: int
    weight: int
    is_star: bool
    is_special: bool


# Reuse (effect_id, weight) pairs instead of allocating them on each draw.
_PoolRow = Tuple[int, int, int, int, Tuple[int, int]]


class ScrollEngine:
    def __init__(self, gd: GameData):
        self.gd = gd
        self._cat_meta: List[Tuple[int, Tuple[int, ...], int, int, Tuple[float, ...]]] = []
        for row in gd.category_rows:
            cat_id = u16_at(row, 8)
            grade_caps = struct.unpack_from("<6H", row, 24)
            base_weight, hard_cap, mult_key = struct.unpack_from("<3H", row, 90)
            self._cat_meta.append((cat_id, grade_caps, base_weight, hard_cap, gd.category_count_mults[mult_key]))

        self._caps_cache: Dict[int, Tuple[int, ...]] = {}
        self._cat_draw_caps: Dict[int, Tuple[Tuple[int, int], ...]] = {}
        for g in range(6):
            caps = [0] * 32
            draw_caps: List[Tuple[int, int]] = []
            for cat_id, grade_caps, _, hard_cap, _ in self._cat_meta:
                n = grade_caps[g]
                caps[cat_id] = n if cat_id == 26 else min(n, hard_cap)
                dcap = min(hard_cap, n)
                if dcap > 0:
                    draw_caps.append((cat_id, dcap))
            self._caps_cache[g] = tuple(caps)
            self._cat_draw_caps[g] = tuple(draw_caps)

        self._group_conflicts: Dict[int, Tuple[int, int]] = {}
        self._group_mask64: Dict[int, int] = {}
        for gkey, grow in gd.groups_by_key.items():
            lo, hi = struct.unpack_from("<II", grow, 84)
            self._group_conflicts[gkey] = (lo, hi)
            self._group_mask64[gkey] = (hi << 32) | lo

        self._mode_bit0: Dict[int, bool] = {row[16]: (row[17] & 1) != 0 for row in gd.selector_headers}
        self._scroll_rows: List[EffectInfo] = [
            eff for eff in gd.effects_in_order[1:]
            if any(eff.raw_row[206:214]) and (eff.flags & 0x40) != 0
        ]

        self._roll_by_sum: Dict[int, bytes] = {}
        self._legal_rolls: Dict[int, List[int]] = {}
        for g, rrow in enumerate(gd.rarity_roll_rows):
            lo, hi = struct.unpack_from("<II", rrow, 28)
            f_lo, span = f32(lo), hi - lo
            tbl = bytes(
                int(f32_add(f_lo, f32_div(f32(span * s), _F32_100_0))) & 0xFF
                for s in range(101)
            )
            self._roll_by_sum[g] = tbl
            self._legal_rolls[g] = sorted({tbl[j + k + (10 if j == k else 0)] for j in range(46) for k in range(46)})

        self._fast_pool_cache: Dict[Tuple[int, int, int, Optional[Tuple[bool, bool]]], List[_FastCandidate]] = {}
        self._fast_tuples_cache: Dict[
            Tuple[int, int, int, Optional[Tuple[bool, bool]]],
            Tuple[_PoolRow, ...],
        ] = {}
        self._grace_cache: Dict[Tuple[int, int, int], List[Tuple[int, int]]] = {}
        self._norm_cache: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}

    def param(self, key: int) -> float:
        return self.gd.params[key]

    def capacities(self, grade: int) -> List[int]:
        return list(self._caps_cache[grade])

    def weight_slot(self, item_id: int, mode: int, reveal: bool) -> int:
        if self._mode_bit0[mode]:
            return 61 + (1 if reveal else 0)
        if reveal:
            return 60
        return u16_at(self.gd.items_by_id[item_id], 348)

    def _pool_tables(self, revision: int) -> Tuple[List[bytes], List[bytes], int, int, int]:
        if revision == 1:
            return (
                self.gd.modes_original,
                self.gd.terrain_original,
                int(self.param(0x3AA3)),
                int(self.param(0x21B9)),
                int(self.param(0x6B48)),
            )
        return (
            self.gd.modes_expanded,
            self.gd.terrain_expanded,
            int(self.param(0x3BC3)),
            int(self.param(0x5893)),
            int(self.param(0x8B2A)),
        )

    def attempts(self, revision: int, seed: int) -> int:
        _, _, _, low, high = self._pool_tables(revision)
        mask = 0x001FC07F
        rng = Stream((((seed & mask) << 7) | ((seed >> 7) & mask)) & 0xFFFFFFFF)
        return low + rng.index(high - low + 1)

    def mode_terrain(self, revision: int, ng: int, seed: int) -> Tuple[int, int]:
        modes, terrains, mode_threshold, _, _ = self._pool_tables(revision)
        mrng = Stream((((seed & 0x01E3C78F) << 3) | ((seed >> 4) & 0xE1C387)) & 0xFFFFFFFF)
        if mrng.index(10000) < mode_threshold:
            cls = 2
        else:
            cls = 1 if mrng.index(2) == 0 else 0
        mode_cands = [r[24] for r in modes if r[25] == cls]
        mode = mode_cands[mrng.index(len(mode_cands))]

        trng = Stream((((seed >> 14) & 0x3FFF) | ((seed & 0x3FFF) << 14)) & 0xFFFFFFFF)
        terr_cands = [
            r[8] for r in terrains
            if (u16_at(r, 6) & 0x100) == 0
            and ((u16_at(r, 6) & 0x200) == 0 or ng >= 4)
            and (cls == 2 or (u16_at(r, 6) & 2) == 0)
        ]
        terrain = terr_cands[trng.index(len(terr_cands))]
        return mode, terrain

    def weight_factor(self, eff: EffectInfo, ng: int, rarity: int, selector: int = 0) -> float:
        # progress = [9999; 4] always passes need check
        g = eff.rarity_mults[rarity] if 0 <= rarity <= 5 else 1.0
        if ng == 3:
            mult = eff.ng_mults[1]
        elif ng == 4:
            mult = eff.ng_mults[2]
        else:
            mult = eff.ng_mults[0]
        if ng >= 5 and eff.selector != 0:
            adj = self.param(0x415 if eff.selector == selector else 0xA6D1)
        else:
            adj = 1.0
        return f32_mul(f32_mul(mult, g), adj)

    def effect_weight(self, eff: EffectInfo, column: int, ng: int, rarity: int) -> int:
        if not (59 <= column <= 62):
            return 0
        raw_w = eff.scroll_weights[column - 59]
        if raw_w == 0:
            return 0
        wf = self.weight_factor(eff, ng, rarity)
        return int(f32_mul(wf, f32(100 * raw_w)))

    def grace_pool(self, item_id: int, grade: int, mask: int) -> List[Tuple[int, int]]:
        key = (item_id, grade, mask)
        if key in self._grace_cache:
            return self._grace_cache[key].copy()
        ng = playthrough_for_item(item_id)
        out: List[Tuple[int, int]] = []
        for eff in self.gd.effects_in_order:
            if eff.is_grace and mode_gate(eff.flags, eff.mode_word, 0xFFFFFFFF, False, mask):
                w = int(f32_mul(self.weight_factor(eff, ng, grade), _F32_1000_0))
                if w > 0:
                    out.append((eff.id, w))
        self._grace_cache[key] = out.copy()
        return out

    def roll_from_indices(self, grade: int, j: int, k: int) -> int:
        return self._roll_by_sum[grade][j + k + (10 if j == k else 0)]

    def legal_rolls(self, grade: int) -> List[int]:
        return self._legal_rolls[grade].copy()

    def roll(self, grade: int, rng: Stream) -> int:
        # Multiplication by 46 stays within the 24-bit f32 significand.
        return self.roll_from_indices(grade, rng.high_word() * 46 >> 16, rng.high_word() * 46 >> 16)

    def normalize_slot(self, effect_id: int, roll_val: int, vlevel: int) -> Tuple[int, int, int]:
        """Return (group_key, category, value) for given effect_id, roll, value_level."""
        r = roll_val if roll_val < 100 else 100
        ck = (effect_id, r, vlevel)
        cached = self._norm_cache.get(ck)
        if cached is not None:
            return cached

        eff = self.gd.effects_by_id[effect_id]
        col, v, lo, hi = struct.unpack_from("<H3h", eff.raw_row, 6)
        upper = eff.raw_row[32] & 16
        if upper and r < 80:
            base = v
        else:
            scale_val = self.gd.level_curve[vlevel][col] if (0 <= vlevel <= 500 and col < 5) else 0
            sc = f32_mul(f32(scale_val), _F32_0_001)
            tt = f32_div(f32(r - 80), _F32_20_0) if upper else f32_mul(f32(r), _F32_0_01)
            span = f32_add(f32(lo), f32_mul(f32(hi - lo), tt))
            base = int(f32_add(f32(v), f32_mul(sc, span)))

        res = (eff.group_key, eff.category, base)
        self._norm_cache[ck] = res
        return res

    def _get_fast_candidates(
        self,
        item_id: int,
        grade: int,
        column: int,
        stage_req: Optional[Tuple[bool, bool]],
    ) -> List[_FastCandidate]:
        key = (item_id, grade, column, stage_req)
        cached = self._fast_pool_cache.get(key)
        if cached is not None:
            return cached

        school = u32_at(self.gd.items_by_id[item_id], 176)
        ng = playthrough_for_item(item_id)
        caps = self._caps_cache[grade]
        out: List[_FastCandidate] = []
        for eff in self._scroll_rows:
            if stage_req is not None:
                req_bonus, req_special = stage_req
                if eff.is_special != req_special or eff.is_star != req_bonus:
                    continue
            else:
                if eff.is_special:
                    continue
            if (eff.flags & 4) != 0 and (school & 2048) == 0:
                continue
            if (eff.flags & 8) != 0 and (school & 4096) == 0:
                continue
            if caps[eff.category] == 0:
                continue
            w = self.effect_weight(eff, column, ng, grade)
            if w != 0:
                out.append(
                    _FastCandidate(
                        effect_id=eff.id,
                        group_key=eff.group_key,
                        category=eff.category,
                        conflict_lo=eff.conflict_lo,
                        conflict_hi=eff.conflict_hi,
                        weight=w,
                        is_star=eff.is_star,
                        is_special=eff.is_special,
                    )
                )
        self._fast_tuples_cache[key] = tuple(
            (c.effect_id, c.group_key, c.category, (c.conflict_hi << 32) | c.conflict_lo, (c.effect_id, c.weight))
            for c in out
        )
        self._fast_pool_cache[key] = out
        return out

    def _get_fast_tuples(
        self,
        item_id: int,
        grade: int,
        column: int,
        stage_req: Optional[Tuple[bool, bool]],
    ) -> Tuple[_PoolRow, ...]:
        key = (item_id, grade, column, stage_req)
        cached = self._fast_tuples_cache.get(key)
        if cached is not None:
            return cached
        self._get_fast_candidates(item_id, grade, column, stage_req)
        return self._fast_tuples_cache[key]

    def get_theoretical_reroll_pool(self, state: ScrollState, locked=(), special_rules=True) -> List[Dict[str, object]]:
        """All effects in the legal reroll pool for the selected rule."""
        col = self.weight_slot(state.item_id, state.mode, special_rules)
        cands = self._get_fast_candidates(state.item_id, state.rarity, col, None)
        locked_groups = [s.group_key for s in state.slots if s.is_locked]
        locked_lo = 0
        locked_hi = 0
        for g in locked_groups:
            lo, hi = self._group_conflicts.get(g, (0, 0))
            locked_lo |= lo
            locked_hi |= hi

        total_w = sum(c.weight for c in cands) or 1
        guides = []
        for i, slot in enumerate(state.slots):
            if i not in locked and not slot.is_locked and slot.is_special_slot:
                _, pool = self._replacement_pool(state, i, [], special_rules, state.rarity)
                ids = {eid for eid, _ in pool}
                guides = [c for c in self._get_fast_candidates(state.item_id, state.rarity, col, (False, True))
                          if c.effect_id in ids]
                break
        guide_weight = sum(c.weight for c in guides) or 1
        out: List[Dict[str, object]] = []
        for c in (*cands, *guides):
            eff = self.gd.effects_by_id[c.effect_id]
            conflict_locked = (
                c.group_key in locked_groups
                or (c.conflict_lo & locked_lo) != 0
                or (c.conflict_hi & locked_hi) != 0
            )
            out.append(
                {
                    "effect_id": c.effect_id,
                    "effect_hex": f"0x{c.effect_id:04X}",
                    "group_key": c.group_key,
                    "name": eff.name,
                    "color_grade": eff.color_grade,
                    "category": c.category,
                    "weight": c.weight,
                    "base_prob_pct": round(c.weight * 100.0 / (guide_weight if c.is_special else total_w), 3),
                    "special": c.is_special,
                    "star": c.is_star,
                    "conflicts_with_locked": conflict_locked,
                }
            )
        out.sort(key=lambda x: (-int(x["star"]), -int(x["weight"]), str(x["name"]), int(x["effect_id"])))
        return out

    def category_pool(self, grade: int, used: Sequence[int]) -> List[Tuple[int, int]]:
        pool: List[Tuple[int, int]] = []
        for cat_id, grade_caps, base_w, hard_cap, mults in self._cat_meta:
            cnt = used[cat_id]
            if cnt >= min(hard_cap, grade_caps[grade]):
                continue
            pool.append((cat_id, int(f32_mul(f32(base_w), mults[cnt]))))
        return pool

    def stage_count(self, grade: int) -> int:
        return u32_at(self.gd.rarity_roll_rows[grade], 76)

    def _make_slot(
        self, effect_id: int, roll_val: int, grade: int, level: int, slot_index: int, extra_flags: int = 0,
        slot_flag: int = 0,
    ) -> SlotState:
        gkey, cat, val = self.normalize_slot(effect_id, roll_val, value_level(grade, level))
        return SlotState(
            group_key=gkey,
            effect_id=effect_id,
            value=val,
            roll=roll_val,
            cat_flags=cat | (0x40 if slot_index == 0 else 0),
            eff_flags=extra_flags | ((self.gd.effects_by_id[effect_id].ext_flags >> 1) & 4),
            slot_flag=slot_flag,
        )

    def stage_generate(
        self,
        item_id: int,
        raw_seed: int,
        rarity: int,
        level: int,
        revision: int = 2,
        calamity_extra: bool = False,
        masterpiece: str = "auto",
        *,
        preferred_grace_miss: bool = False,
    ) -> ScrollState:
        rev = 2 if revision == 0 else revision
        ng = playthrough_for_item(item_id)
        seed = assembly_seed(item_id, raw_seed, calamity_extra)
        mask = grace_mask(item_id, seed)
        mode, terrain = self.mode_terrain(rev, ng, seed)
        att = self.attempts(rev, seed)

        rng = Stream(seed & DISPLAY_MASK)
        grace_id: Optional[int] = None
        if rarity >= 4:
            gpool = self.grace_pool(item_id, rarity, mask)
            if gpool:
                if preferred_grace_miss:
                    rng.index(10000)
                grace_id = draw_weighted(gpool, rng)

        start = 1 if grace_id is not None else 0
        n = self.stage_count(rarity)
        requests: List[List[bool]] = [[False, False] for _ in range(n)]
        # Slot 1 (second random request) is marked special for Calamity
        if item_id == CALAMITY and n > 1:
            requests[1][1] = True

        rrow = self.gd.rarity_roll_rows[rarity]
        trials = u32_at(rrow, 0x58)
        threshold = int(f32_mul(f32_at(rrow, 0xDC), _F32_100_0))
        promo_count = sum(1 for _ in range(trials) if rng.index(10000) < threshold)
        if promo_count > 0 and ng >= 3:
            order = [0, 1, 2, 3, 4, 5, 6]
            for i in range(7):
                j = rng.index(7)
                order[i], order[j] = order[j], order[i]
            picked = [i for i in order if start <= i < n][:promo_count]
            for i in picked:
                requests[i - start][0] = True

        prior_groups: set[int] = set()
        prior_mask = 0
        caps = self.capacities(rarity)
        out: List[SlotState] = []

        for i in range(n - start):
            req_bonus, req_special = requests[i]
            select = lambda b: [
                ticket
                for eid, gk, cat, m64, ticket in self._get_fast_tuples(item_id, rarity, 59, (b, req_special))
                if caps[cat] > 0 and gk not in prior_groups and (m64 & prior_mask) == 0
            ]
            pool = select(req_bonus)
            if not pool and req_bonus:
                pool = select(False)
            if not pool:
                raise ValueError(f"初始生成槽位 {i} 词条池为空")
            eid = draw_weighted(pool, rng)
            rv = self.roll(rarity, rng)
            eff = self.gd.effects_by_id[eid]
            prior_groups.add(eff.group_key)
            prior_mask |= (eff.conflict_hi << 32) | eff.conflict_lo
            caps[eff.category] -= 1
            out.append(self._make_slot(eid, rv, rarity, level, i, slot_flag=int(req_special)))

        # 0x25052D0 runs after occupied slots have been skipped. At zero
        # drop bonus the single-precision threshold is 999, not 1000.
        eligible = rarity == 3 or (rarity == 4 and rev > 1 and grace_id is not None)
        if masterpiece not in ("auto", "yes", "no") or (masterpiece == "yes" and not eligible):
            raise ValueError("未完成的杰作仅适用于 R3 或 DLC2 的 R4 绘卷。")
        if eligible and masterpiece == "auto":
            threshold = int(f32_mul(f32_mul(self.param(0xD254), _F32_0_01), _F32_10000_0))
            masterpiece = "yes" if rng.index(10000) < threshold else "no"
        if masterpiece == "yes":
            out.append(self._make_slot(1, 0, rarity, level, len(out), 0x80))
        elif grace_id is not None:
            out.append(self._make_slot(grace_id, 0, rarity, level, len(out), 2))

        return ScrollState(
            item_id=item_id,
            seed=seed,
            rarity=rarity,
            level=level,
            revision=rev,
            mode=mode,
            counter=0,
            pity=0,
            attempts=att,
            flags=0,
            slots=tuple(out),
            calamity_extra=calamity_extra,
            terrain=terrain,
        )

    def replace_slot(
        self,
        state: ScrollState,
        target: int,
        counter: int,
        prior_groups: Sequence[int],
        reveal: bool,
        grade_override: Optional[int] = None,
        weighted: Optional[int] = None,
    ) -> SlotState:
        grade = grade_override if grade_override is not None else state.rarity
        slots = state.slots
        n = len(slots)
        if weighted is None:
            weighted = _slots_weighted_sum(slots + state.residual_slots)
        _, rng = reroll_seed(state.seed, grade, target, counter, weighted=weighted)

        category_draw, pool = self._replacement_pool(state, target, prior_groups, reveal, grade)
        if category_draw:
            rng.high_word()
        eid = draw_weighted(pool, rng)
        rv = self.roll(grade, rng)
        original = state.physical_slot(target)
        flag = original.slot_flag if original else 0
        if target >= n:
            flag &= 1
        return self._make_slot(eid, rv, grade, state.level, target, slot_flag=flag)

    def _replacement_pool(
        self, state: ScrollState, target: int, prior_groups: Sequence[int], reveal: bool, grade: int,
    ) -> Tuple[bool, List[Tuple[int, int]]]:
        slots = state.slots
        n = len(slots)
        caps = self._caps_cache[grade]
        used = [0] * 32
        pg_set = set(prior_groups)
        gmasks = self._group_mask64
        cmask = 0
        for g in prior_groups:
            cmask |= gmasks.get(g, 0)

        for i, s in enumerate(slots):
            if i == target:
                continue
            gk = s.group_key
            pg_set.add(gk)
            cmask |= gmasks.get(gk, 0)
            if (s.eff_flags & 0x03) == 0:
                used[s.category] += 1

        # The category draw advances the stream once, but its result does not
        # change caps or the effect pool.
        category_draw = target < n and any(used[cid] < cap for cid, cap in self._cat_draw_caps[grade])

        col = self.weight_slot(state.item_id, state.mode, reveal)
        original = state.physical_slot(target)
        old_id = original.effect_id if original else None
        req = (False, True) if original and original.is_special_slot else None
        cands = self._get_fast_tuples(state.item_id, grade, col, req)
        pool = [
            ticket
            for eid, gk, cat, m64, ticket in cands
            if eid != old_id and used[cat] < caps[cat] and gk not in pg_set and (m64 & cmask) == 0
        ]
        return category_draw, pool

    def _alternatives(self, state: ScrollState, counter: int, first: bool, reveal: bool = True) -> List[Tuple[int, SlotState]]:
        prior_groups: List[int] = []
        out: List[Tuple[int, SlotState]] = []
        weighted = _slots_weighted_sum(state.slots + state.residual_slots)
        # First-clear replays always obey slot_flag (guide pool) and skip
        # replacing slots that already carry a star (0x24FF4CC: eff_flags & 6 == 0).
        for i, s in enumerate(state.slots):
            if s.is_locked or s.is_grace or s.is_placeholder:
                continue
            cand = self.replace_slot(state, i, counter, prior_groups, reveal, weighted=weighted)
            prior_groups.append(cand.group_key)
            out.append((i, cand))
            if first and cand.is_star and not s.is_star:
                return [(i, cand)]
        return [] if first else out

    def finalize_first_clear(self, state: ScrollState) -> ScrollState:
        """Matches crates/nioh3-worker/src/pc30001/generation.rs::finalize."""
        if state.rarity != 4:
            return state
        slots = list(state.slots)
        picked = self._alternatives(state, 0, True)
        if picked:
            idx, cand = picked[0]
            slots[idx] = cand
        n = len(slots)
        if n < 6 and any(s.is_placeholder for s in slots):
            # Temporary R5 fill replays non-reveal offers for exclusions only.
            tmp = replace(state, slots=tuple(slots), rarity=5)
            prior = [s.group_key for _, s in self._alternatives(tmp, 0, False, reveal=False)]
            added = self.replace_slot(tmp, n, 0, prior, False)
            at = next((j for j, s in enumerate(slots) if s.is_placeholder), n)
            slots.insert(at, added)
        return replace(state, slots=tuple(slots), residual_slots=state.residual_slots[len(slots) - n:])

    def apply_painting(self, state: ScrollState) -> Tuple[ScrollState, SlotState]:
        n = len(state.slots)
        added = self.replace_slot(state, n, state.counter, (), False)
        at = next((i for i, s in enumerate(state.slots) if s.is_grace or s.is_placeholder), n)
        slots = state.slots[:at] + (added,) + state.slots[at:]
        # Painting overwrites the first empty slot and refreshes later valid prefixes.
        for i, s in enumerate(state.residual_slots[1:], n + 1):
            if s.effect_id in (0, EMPTY_EFFECT_ID):
                continue
            if i != len(slots) or s.effect_id not in self.gd.effects_by_id:
                raise ValueError(f"添画后槽位 {i + 1} 的残留词条无效")
            slots += (replace(s, group_key=self.gd.effects_by_id[s.effect_id].group_key),)
        return replace(state, flags=state.flags | (1 << 29), slots=slots, residual_slots=()), added

    def finishing_eligible(self, state: ScrollState) -> bool:
        return not (state.flags & (1 << 28)) and any(s.is_placeholder for s in state.slots)

    def painting_eligible(self, state: ScrollState) -> bool:
        n = len(state.slots)
        # A fresh R4 masterpiece reserves its sixth slot for the first clear.
        if state.rarity == 4 and any(s.is_placeholder for s in state.slots):
            return False
        if n >= 7 or (state.flags & (1 << 29)) != 0:
            return False
        cap = u32_at(self.gd.rarity_roll_rows[state.rarity], 76) + (1 if state.rarity >= 4 else 0)
        return n < cap

    def _ticket(self, rng_seed: int, pity: int, k_base: int, k_step: int, k_cap: int) -> Dict[str, int]:
        base = f32_mul(self.param(k_base), _F32_0_01)
        step = f32_mul(self.param(k_step), _F32_0_01)
        cap = f32_mul(self.param(k_cap), _F32_0_01)
        prob = min(cap, f32_add(base, f32_mul(f32(pity), step)))
        threshold = int(f32_mul(_F32_10000_0, prob))
        rng = Stream(rng_seed)
        for _ in range(pity):
            rng.high_word()
        return {"draw": rng.index(10000), "threshold": threshold, "state": rng.state}

    def painting_ticket(self, seed: int, pity: int) -> Dict[str, int]:
        return self._ticket((~(seed & DISPLAY_MASK)) & 0xFFFFFFFF, pity, 0xD56F, 0xAA65, 0x3472)

    def finishing_touches_ticket(self, seed: int, pity: int) -> Dict[str, int]:
        return self._ticket(seed & DISPLAY_MASK, min(max(pity, 0), 100), 0x60CB, 0x32E1, 0x3534)

    def finishing_blocked(self, state: ScrollState) -> bool:
        # Early journeys have no R5 Grace lottery. Keep current offers visible
        # but never fabricate the state after a successful ticket.
        if state.rarity != 4 or state.revision <= 1 or playthrough_for_item(state.item_id) > 2:
            return False
        pity = next(s.roll for s in state.slots if s.is_placeholder)
        ticket = self.finishing_touches_ticket(state.seed, pity)
        return ticket["draw"] < ticket["threshold"] and not self.grace_pool(
            state.item_id, 5, grace_mask(state.item_id, state.seed))

    def apply_finishing_touches(self, state: ScrollState) -> Tuple[ScrollState, Dict[str, object]]:
        """Simulate 画龙点睛 (0x24FF100 -> 0x2504E44 -> 0x240D640 -> 0x250008C)."""
        id1_idx = next((i for i, s in enumerate(state.slots) if s.effect_id == 1), None)
        if id1_idx is None or (state.flags & (1 << 28)) != 0:
            return state, {"eligible": False, "success": False}
        pity = state.slots[id1_idx].roll
        ticket = self.finishing_touches_ticket(state.seed, pity)
        success = ticket["draw"] < ticket["threshold"]
        if not success:
            slots = list(state.slots)
            old = slots[id1_idx]
            slots[id1_idx] = replace(old, roll=min(old.roll + 1, 255))
            return replace(state, slots=tuple(slots)), {
                "eligible": True,
                "success": False,
                "draw": ticket["draw"],
                "threshold": ticket["threshold"],
                "next_pity": min(pity + 1, 255),
            }

        max_grade = 5 if state.revision > 1 else 4
        new_grade = min(state.rarity + 1, max_grade)
        mask = grace_mask(state.item_id, state.seed)
        gpool = self.grace_pool(state.item_id, new_grade, mask)
        if not gpool:
            raise ValueError(f"缺少 R{new_grade} 恩宠数据，无法推算点睛后的状态。")
        grng = Stream(state.seed & DISPLAY_MASK)
        grace_id = draw_weighted(gpool, grng)
        geff = self.gd.effects_by_id[grace_id]
        slots = list(state.slots)
        slots.pop(id1_idx)
        slots.append(self._make_slot(grace_id, 0, new_grade, state.level, len(slots), 0x82))
        # If reaching R5, upgrade rolls via 0x250008C
        if new_grade >= 5:
            d = state.seed & DISPLAY_MASK
            g = 5
            boost_seed = ((((g + d) << 16) + g + (d >> 16)) & 0xFFFFFFFF)
            brng = Stream(boost_seed)
            vlev = value_level(5, state.level)
            for i, s in enumerate(slots):
                if s.is_grace or s.effect_id == EMPTY_EFFECT_ID:
                    continue
                new_roll = self.roll(5, brng)
                if new_roll > s.roll:
                    _, _, new_val = self.normalize_slot(s.effect_id, new_roll, vlev)
                    slots[i] = SlotState(s.group_key, s.effect_id, new_val, new_roll, s.cat_flags, s.eff_flags, s.slot_flag)

        new_state = replace(state, rarity=new_grade, flags=state.flags | (1 << 28), slots=tuple(slots))
        return new_state, {
            "eligible": True,
            "success": True,
            "draw": ticket["draw"],
            "threshold": ticket["threshold"],
            "new_rarity": new_grade,
            "grace_id": grace_id,
            "grace_name": geff.name,
        }

    def search_round(self, state: ScrollState, rule_mode: str, offers_only: bool = False):
        """Merge actions after each rule has independently resolved prior-group exclusions."""
        if rule_mode not in ("both", "on", "off"):
            raise ValueError("无效的特殊规则模式")
        enabled = rule_mode != "off"
        choices = self._alternatives(state, state.counter, False, enabled)
        rules = [enabled] * (len(choices) + 1)  # Skip once, then one flag per replacement.
        if rule_mode == "both":
            other = self._alternatives(state, state.counter, False, False)
            for j, pair in enumerate(other):
                if pair != choices[j]:
                    choices.append(pair)
                    rules.append(False)
        if offers_only:
            return choices, False, 0, 0, (), rules
        return (*self.predict_round_fast(state, choices=choices), rules)

    def predict_round_fast(
        self, state: ScrollState, preserved: bool = False, special_rules: bool = True, *,
        choices: Optional[List[Tuple[int, SlotState]]] = None,
    ) -> Tuple[List[Tuple[int, SlotState]], bool, int, int, List[Tuple[Optional[int], ScrollState, Optional[SlotState]]]]:
        """Fast inner-loop round prediction for BFS/beam planner.

        Returns (choices, painting_success, draw, threshold, branches).
        Each branch is (choice_slot_or_None, next_state, painting_added_slot_or_None).
        """
        if choices is None:
            choices = self._alternatives(state, state.counter, False, special_rules)
        has_ft = self.finishing_eligible(state)
        if has_ft and self.finishing_blocked(state):
            return choices, False, 0, 0, []
        eligible = not has_ft and self.painting_eligible(state)
        if eligible:
            ticket = self.painting_ticket(state.seed, state.pity)
            draw, thresh = ticket["draw"], ticket["threshold"]
            paint_ok = draw < thresh
        else:
            draw = thresh = 0
            paint_ok = False
        next_counter = (state.counter + 1) & 0xFFFF
        next_attempts = state.attempts if preserved else max(state.attempts - 1, 0)
        new_pity = state.pity if (not eligible or paint_ok) else min(state.pity + 1, 255)
        branches = []
        for choice_idx, replacement in ((None, None), *choices):
            slots = state.slots
            if choice_idx is not None:
                slots = slots[:choice_idx] + (replacement,) + slots[choice_idx + 1:]
            next_state = ScrollState(
                state.item_id, state.seed, state.rarity, state.level, state.revision, state.mode,
                next_counter, new_pity, next_attempts, state.flags, slots, state.calamity_extra, state.terrain,
                state.residual_slots,
            )
            added = None
            if has_ft:
                next_state, _ = self.apply_finishing_touches(next_state)
            elif paint_ok:
                next_state, added = self.apply_painting(next_state)
            branches.append((choice_idx, next_state, added))

        return choices, paint_ok, draw, thresh, branches

    def predict_round(self, state: ScrollState, preservation_threshold: int = 0, special_rules: bool = True) -> Dict[str, object]:
        preserved = preserve_attempt(state.seed, state.counter, preservation_threshold)
        choices, paint_ok, draw, threshold, branches = self.predict_round_fast(state, preserved, special_rules)
        has_ft = self.finishing_eligible(state)
        eligible = not has_ft and self.painting_eligible(state)
        if not eligible:
            ticket = self.painting_ticket(state.seed, state.pity)
            draw, threshold = ticket["draw"], ticket["threshold"]
        next_counter = (state.counter + 1) & 0xFFFF
        next_attempts = state.attempts if preserved else max(state.attempts - 1, 0)

        ft_info: Dict[str, object] = {"eligible": False}
        ft_result = None
        if has_ft:
            pity = next(s.roll for s in state.slots if s.is_placeholder)
            if not branches:
                ft = self.finishing_touches_ticket(state.seed, pity)
                ft_info = {
                    "eligible": True, "success": True, "pity": pity,
                    "draw": ft["draw"], "threshold": ft["threshold"],
                    "error": "缺少 R5 恩宠数据，无法推算点睛后的状态。",
                }
            else:
                _, ft_result = self.apply_finishing_touches(state)
                ft_info = {k: ft_result[k] for k in ("eligible", "success", "draw", "threshold")}
                ft_info["pity"] = pity

        branches_out = [
            {
                "choice": choice_idx,
                "action_label": "不替换词条" if choice_idx is None else f"替换槽位 {choice_idx + 1}",
                "painting_effect": (
                    added.to_dict(next_st.slots.index(added), self) if added is not None else None
                ),
                "finishing_touches_result": ft_result.copy() if ft_result else None,
                "next_state": next_st.to_dict(self),
            }
            for choice_idx, next_st, added in branches
        ]
        return {
            "counter": state.counter,
            "special_rules": special_rules,
            "next_counter": next_counter,
            "attempts": state.attempts,
            "attempt_preserved": preserved,
            "remaining_attempts": next_attempts,
            "rerolls": [cand.to_dict(i, self) for i, cand in choices],
            "painting": {
                "eligible": eligible,
                "draw": draw,
                "threshold": threshold,
                "success": paint_ok,
                "next_pity": state.pity if (not eligible or paint_ok) else min(state.pity + 1, 255),
            },
            "finishing_touches": ft_info,
            "branches": branches_out,
        }

    def parse_record_bytes(self, raw: bytes) -> ScrollState:
        if len(raw) != 0xE8:
            raise ValueError(f"Record 字节长度必须为 232 (0xE8)，实际为 {len(raw)}")
        item_id = u16_at(raw, 0x00)
        level = u16_at(raw, 0x06)
        counter = u16_at(raw, 0x0C)
        rev = raw[0x0F]
        if rev == 0:
            rev = 2
        flags = u32_at(raw, 0x18)
        seed = u32_at(raw, 0x20)
        rarity = raw[0x30]
        pity = raw[0x32]
        attempts = raw[0x33]
        ng = playthrough_for_item(item_id)
        mode, terrain = self.mode_terrain(rev, ng, seed)
        slots: List[SlotState] = []
        residual = []
        for i in range(7):
            off = 0x34 + i * 0x18
            prefix = u16_at(raw, off)
            eid = u32_at(raw, off + 4)
            val = i32_at(raw, off + 8)
            roll = raw[off + 12]
            cat_flags = raw[off + 13]
            eff_flags = raw[off + 14]
            # Occupancy comes from the prefix, exclusion groups from the effect table.
            eff = self.gd.effects_by_id.get(eid)
            slot = SlotState(eff.group_key if eff else prefix, eid, val, roll, cat_flags, eff_flags, u32_at(raw, off + 20))
            if not prefix:
                residual.append(slot)
                continue
            if residual:
                raise ValueError(f"槽位 {i + 1} 前存在空槽")
            slots.append(slot)
        while residual and residual[-1].effect_id in (0, EMPTY_EFFECT_ID) and not residual[-1].roll and not residual[-1].slot_flag:
            residual.pop()
        return ScrollState(
            item_id=item_id,
            seed=seed,
            rarity=rarity,
            level=level,
            revision=rev,
            mode=mode,
            counter=counter,
            pity=pity,
            attempts=attempts,
            flags=flags,
            slots=tuple(slots),
            calamity_extra=bool(seed & (1 << 29)),
            terrain=terrain,
            residual_slots=tuple(residual),
        )

    def parse_record_hex(self, hex_str: str) -> ScrollState:
        cleaned = hex_str.strip().replace(" ", "").replace("\n", "")
        raw = bytes.fromhex(cleaned)
        return self.parse_record_bytes(raw)
