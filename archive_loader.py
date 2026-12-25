"""Zero-dependency reader for Nioh 3 archive_03.bin and archive_17.bin tables.

Matches crates/nioh3-pc30001/src/{archive.rs, resources.rs, catalog.rs} from
Master-Bayesian/Nioh3-Scroll-Generator.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import re
import struct
import winreg
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# Pinned table specifications: (ordinal, count, row_width, tail_bytes, sha256)
PINNED_TABLES: Dict[str, Tuple[int, int, int, int, str]] = {
    "item": (282, 3785, 416, 0, "b2ec71979b9df3bc4914a58d323b29d8b4a4ac0cecf04e5cf54111c3e940d6db"),
    "effect": (901, 3997, 216, 0, "cabf8044667c82aceecb9a6517b2450e1a92077ba97461c592561b518b61661d"),
    "effect_group": (329, 1260, 112, 0, "fd453582ac937d6d8adeef85aa334235913a412c9bdd5a19f86c3bdb990035b0"),
    "category": (307, 17, 108, 0, "d241b12ad80d134eefd79e497da888b547ca5d1c3913b6230d67eb652bf433d7"),
    "category_count_multiplier": (1355, 6, 32, 0, "b2e7fd2aceae4b499cfd4c86c851daa1ef784801ebea108c63619527f95e7ca2"),
    "level_curve": (918, 501, 10, 0, "e5e098e176c1f299c8a53b7388c02cf26d02edffaabf1ca366783e13ddac9921"),
    "rarity_roll": (66, 6, 248, 0, "30ba98fea0346f11dbc4e10b7cb6f2099b8d940bb5ff2f20665d5365720219b4"),
    "selector_headers": (353, 7, 20, 0, "8b6b5f5bef91426fe62642cd8d1fc10ec279f2ddf85d7474e794b4a83dc46b8b"),
    "terrain_original": (652, 20, 12, 0, "d8c2bfe251923e21a7d38efcbfc07f81df15571aaaa9c520e5fcff6081cfa5cc"),
    "terrain_expanded": (1180, 24, 12, 0, "ad24da40b718500b1a7ade4c3e20d5241159781039cd7f777adc077a808c13aa"),
    "modes_original": (942, 7, 32, 0, "faf214f05f819d0bd0c3b481a3ed38cf98b956f43f4235ba7e46b12c9ff1408e"),
    "modes_expanded": (888, 7, 32, 0, "faf214f05f819d0bd0c3b481a3ed38cf98b956f43f4235ba7e46b12c9ff1408e"),
}

# Steam build 27649325. Accept the two changed tables only as a matching pair.
PATCH_30101 = {
    "item": "fe0769e66fe9d669a926b3d74d786dacfd4db8fe63610eeec4b46069bdc14be2",
    "effect": "544765f51adf92dc2dca0bda2fed4bc6070571301f1cb79e6762c5f1ca9f74ae",
}


def _match_patch(checks):
    updated = all(checks[name]["sha256"] == digest for name, digest in PATCH_30101.items())
    for name in PATCH_30101:
        checks[name]["match"] = updated or checks[name]["sha256"] == PINNED_TABLES[name][-1]
    if all(checks[name]["match"] for name in PATCH_30101):
        return "3.01.01" if updated else "3.00.01 / 3.00.02"
    return None


OPTIONAL_SHARDS: List[Tuple[int, int, str]] = [
    (1449, 1754, "807b553ca702043b6d3650ccab5afe1476431d941d3704e52c6e287c468964f5"),
    (616, 153, "831d57a37dd25f43d6553df78070f7c83d7bf01af61a64d0bc21c03baa32f0d3"),
    (1336, 185, "d1322cc41fb420b8ef966201280766890dc74e46154ceecefb3d797fab5a1370"),
    (934, 9, "04a77637d94a8b8f70f03a96abbcd6d456d09ee88e96d41e9337d6665d97627b"),
    (1484, 27, "b60ed886ee6fff233f67d21553ccaec6bffe8551d01a4d59fe1f37277576654d"),
    (1022, 208, "25b0cc879a180d52777567c745ed249d67c61b39d7233b236b74e27a3c9e7f8c"),
    (1079, 41, "6374486dbb4f8b6a4d0d9194c4722520ccbef46709d13c220583ba46ea042c67"),
    (958, 7, "9a05a9a90d01b5835fa9571c510f29ecde51755235a1d10235d7053bf4ba4979"),
    (1473, 736, "38658f6f077cf6369c73e5ec360171696bfe8ca47d8c69ed801c65c9aaf4bf33"),
]
OPTIONAL_JOINED_SHA256 = "47bc6f8103e9b9dd372602a1de1f916e45a2d73cc942242c745b37c6c5a79338"

ZH_CN_BUNDLES = [571, 866, 504, 611, 25, 256, 177, 297, 644, 861, 441]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_chunks(src: bytes, expected: int) -> bytes:
    out = bytearray()
    at = 0
    src_len = len(src)
    while len(out) < expected:
        descriptor = struct.unpack_from("<I", src, at)[0]
        n = descriptor & 0x7FFF
        if descriptor > 0xFFFF or n == 0:
            raise ValueError(f"Invalid chunk header {descriptor:#x} at {at}")
        end = at + 4 + n
        if end > src_len:
            raise ValueError(f"Short chunk at {at}: need {end}, have {src_len}")
        chunk = src[at + 4 : end]
        limit = min(expected - len(out), 16384)
        if descriptor & 0x8000:
            dec = zlib.decompress(chunk)
            if not (1 <= len(dec) <= limit):
                raise ValueError(f"Compressed chunk size {len(dec)} outside 1..{limit}")
            out.extend(dec)
        else:
            if n > limit:
                raise ValueError(f"Literal chunk size {n} exceeds {limit}")
            out.extend(chunk)
        at = (end + 15) & ~15
    return bytes(out)


class ArchiveReader:
    def __init__(self, archive_dir: Path, number: int, expected_entries: int):
        self.archive_dir = archive_dir
        self.number = number
        data_path = archive_dir / f"archive_{number:02d}.bin"
        self._size = data_path.stat().st_size
        with data_path.open("rb") as f:
            self._dir = f.read(32 + expected_entries * 32)
        with (archive_dir / f"lfm_order_{number:02d}.bin").open("rb") as f:
            names = f.read(12)
        with (archive_dir / f"load_inf_{number:02d}.bin").open("rb") as f:
            sizes = f.read(4)
        header = struct.pack("<4sIQQQ", b"LFMB", 0, expected_entries, self._size, 4096)
        if len(self._dir) != 32 + expected_entries * 32 or not self._dir.startswith(header):
            raise ValueError(f"Invalid LFMB header for archive_{number:02d}.bin")
        if names != struct.pack("<4sII", b"LFMO", 1, expected_entries) or sizes != struct.pack("<I", expected_entries):
            raise ValueError(f"Invalid companion header for archive_{number:02d}")
        self._fh = data_path.open("rb")
        self.entries = expected_entries

    @property
    def data(self) -> bytes:
        """Materialize the full archive only for callers explicitly requesting it."""
        return Path(self._fh.name).read_bytes()

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> "ArchiveReader":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get_bytes(self, ordinal: int) -> bytes:
        if not (0 <= ordinal < self.entries):
            raise IndexError(f"Ordinal {ordinal} out of range (0..{self.entries})")
        start, length, stored, codec = struct.unpack_from("<QQQQ", self._dir, 32 + ordinal * 32)
        if start + stored > self._size:
            raise ValueError(f"Invalid archive range for ordinal {ordinal}")
        self._fh.seek(start)
        src = self._fh.read(stored)
        if codec == 0:
            return src
        if codec == 1:
            return _decode_chunks(src, length)
        raise ValueError(f"Unknown codec {codec} for ordinal {ordinal}")


def _decode_text_bundle(raw: bytes, out: Dict[int, str]) -> None:
    pos = 0
    total = len(raw)
    while pos < total:
        key, count = struct.unpack_from("<II", raw, pos)
        end = pos + 8 + 2 * count
        if count < 1 or end > total:
            raise ValueError(f"Invalid message entry at {pos}: key={key:#x}, count={count}")
        data = raw[pos + 8 : end]
        if not data.endswith(b"\x00\x00"):
            raise ValueError(f"Unterminated message key={key:#x}")
        label = data[:-2].decode("utf-16-le")
        out[key] = label
        pos = end


def _read_table(
    archive: ArchiveReader, ordinal: int, count: int, width: int, tail: int, expected_sha: str
) -> Tuple[List[bytes], bool, str]:
    raw = archive.get_bytes(ordinal)
    end = 8 + count * width
    if len(raw) != end + tail or raw[:4] != b"\x00\x22\x04\x20":
        raise ValueError(f"Table layout mismatch for archive ordinal {ordinal}")
    actual_count = struct.unpack_from("<I", raw, 4)[0]
    if actual_count != count:
        raise ValueError(f"Row count mismatch for ord {ordinal}: got {actual_count}, expected {count}")
    digest = _sha256_hex(raw)
    exact = digest == expected_sha
    rows = [raw[8 + i * width : 8 + (i + 1) * width] for i in range(count)]
    return rows, exact, digest


def find_nioh3_archive_dir() -> Path:
    candidates: List[Path] = []
    env_dir = os.environ.get("NIOH3_ARCHIVE_DIR")
    if env_dir:
        candidates.append(Path(env_dir))

    # Steam registry + libraryfolders.vdf auto-discovery
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam_path, _ = winreg.QueryValueEx(key, "SteamPath")
            sp = Path(steam_path)
            candidates.append(sp / "steamapps" / "common" / "Nioh3" / "archive")
            vdf = sp / "steamapps" / "libraryfolders.vdf"
            if vdf.is_file():
                text = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                    lib = Path(m.group(1).replace("\\\\", "\\"))
                    candidates.append(lib / "steamapps" / "common" / "Nioh3" / "archive")
    except OSError:
        pass

    # Generic fallback locations
    candidates.extend([
        Path(r"C:\Program Files (x86)\Steam\steamapps\common\Nioh3\archive"),
        Path(r"D:\SteamLibrary\steamapps\common\Nioh3\archive"),
        Path(r"E:\SteamLibrary\steamapps\common\Nioh3\archive"),
    ])

    for path in candidates:
        if (path / "archive_03.bin").is_file() and (path / "archive_17.bin").is_file():
            return path
    raise FileNotFoundError(
        "未找到仁王3游戏数据目录（archive_03.bin / archive_17.bin）。"
        "请设置环境变量 NIOH3_ARCHIVE_DIR 指向游戏 archive 目录。"
    )


@dataclass
class EffectInfo:
    id: int
    row_index: int
    group_key: int
    category: int
    flags: int          # u32 @ +28
    ext_flags: int      # u32 @ +32
    mode_word: int      # u16 @ +80
    rarity_mults: Tuple[float, ...]  # 6 x f32 @ +40
    ng_mults: Tuple[float, float, float]  # f32 @ +68, +72, +76
    need_progress: int  # u16 @ +84
    selector: int       # u16 @ +86
    scroll_weights: Tuple[int, int, int, int]  # cols 59, 60, 61, 62
    norm_params: Tuple[int, ...]  # 32 bytes @ +6..+28 packed as raw bytes below
    raw_row: bytes
    name: str
    raw_name: str
    argument: str
    is_star: bool
    is_grace: bool
    is_special: bool
    conflict_lo: int    # u32 @ group +84
    conflict_hi: int    # u32 @ group +88
    is_percent_hint: bool
    value_format: str

    @property
    def color_grade(self) -> int:
        # The scroll UI displays grace names in green, including grade-5 graces.
        return 4 if self.is_grace else self.raw_row[36]


@dataclass
class GameData:
    archive_dir: str
    table_version: Optional[str]
    exact_tables_match: bool
    table_checks: Dict[str, Dict[str, object]]
    items_by_id: Dict[int, bytes]
    item_names: Dict[int, str]
    effects_in_order: List[EffectInfo]
    effects_by_id: Dict[int, EffectInfo]
    groups_by_key: Dict[int, bytes]
    category_rows: List[bytes]
    category_count_mults: Dict[int, Tuple[float, ...]]
    level_curve: List[Tuple[int, ...]]
    rarity_roll_rows: List[bytes]
    selector_headers: List[bytes]
    modes_original: List[bytes]
    modes_expanded: List[bytes]
    terrain_original: List[bytes]
    terrain_expanded: List[bytes]
    params: Dict[int, float]
    scroll_effect_ids: List[int] = field(default_factory=list)
    grace_effect_ids: List[int] = field(default_factory=list)


CACHE_VERSION = 5
VALUE_FORMATS = {
    "+{}<dot>{}%": "percent_plus",
    "-{}<dot>{}%": "percent_minus",
    "+{}": "integer_plus",
    "{}": "integer",
    "": "special",
}


def _build_cache_key(archive_dir: Path) -> Tuple[Tuple[int, int], ...]:
    files = [
        "archive_03.bin", "lfm_order_03.bin", "load_inf_03.bin",
        "archive_17.bin", "lfm_order_17.bin", "load_inf_17.bin",
    ]
    key = []
    for name in files:
        st = (archive_dir / name).stat()
        key.append((st.st_size, st.st_mtime_ns))
    return tuple(key)


def _format_effect_name(raw_name: str, argument: str) -> str:
    if not raw_name:
        return ""
    if argument and "{}" in raw_name:
        return raw_name.replace("{}", argument)
    return raw_name


def _is_percent_name(name: str) -> bool:
    return any(tok in name for tok in ("%", "％", "率", "加成", "减少", "增加", "伤害", "精力", "消耗"))


def load_game_data(archive_dir: Optional[Path] = None, use_cache: bool = True) -> GameData:
    if archive_dir is None:
        archive_dir = find_nioh3_archive_dir()
    archive_dir = Path(archive_dir)

    cache_dir = Path(__file__).resolve().parent / ".cache"
    cache_file = cache_dir / f"gamedata_v{CACHE_VERSION}.pkl"
    cache_key = _build_cache_key(archive_dir)

    if use_cache and cache_file.is_file():
        try:
            with cache_file.open("rb") as f:
                cached_key, cached_data = pickle.load(f)
            if cached_key == cache_key and isinstance(cached_data, GameData):
                if cached_data.archive_dir == str(archive_dir):
                    return cached_data
        except Exception:
            pass

    with ArchiveReader(archive_dir, 3, 1534) as a03, ArchiveReader(archive_dir, 17, 920) as a17:
        table_checks = {}

        def checked_rows(name, ordinal, count, width, tail, expected):
            rows, ok, digest = _read_table(a03, ordinal, count, width, tail, expected)
            table_checks[name] = {"ordinal": ordinal, "rows": count, "match": ok, "sha256": digest}
            return rows

        tables = {name: checked_rows(name, *spec) for name, spec in PINNED_TABLES.items()}
        opt_records = []
        for ordinal, count, expected in OPTIONAL_SHARDS:
            opt_records.extend(checked_rows(f"optional_{ordinal}", ordinal, count, 32, 0, expected))

        # Decode zh-CN text bundles
        texts: Dict[int, str] = {}
        for bundle_ord in ZH_CN_BUNDLES:
            _decode_text_bundle(a17.get_bytes(bundle_ord), texts)

    header = struct.pack("<4sI", b"\x00\x22\x04\x20", len(opt_records))
    joined_sha = _sha256_hex(header + b"".join(opt_records))
    joined_ok = joined_sha == OPTIONAL_JOINED_SHA256
    table_checks["optional_multiplier_joined"] = {
        "ordinal": "9 shards",
        "rows": len(opt_records),
        "match": joined_ok,
        "sha256": joined_sha,
    }

    table_version = _match_patch(table_checks)
    exact_all = all(check["match"] for check in table_checks.values())

    # Build params lookup matching Resources::param (base_i32 as f32 * factor_f32)
    pack_f, unpack_f = struct.Struct("<f").pack, struct.Struct("<f").unpack
    params: Dict[int, float] = {}
    for rec in opt_records:
        base_i32, key_u32, factor_f32 = struct.unpack_from("<iIf", rec, 16)
        params[key_u32] = unpack_f(pack_f(unpack_f(pack_f(float(base_i32)))[0] * factor_f32))[0]

    # Items
    items_by_id: Dict[int, bytes] = {}
    item_names: Dict[int, str] = {}
    for row in tables["item"]:
        item_id = struct.unpack_from("<H", row, 0x152)[0]
        items_by_id[item_id] = row
        text_id = struct.unpack_from("<I", row, 0x68)[0]
        item_names[item_id] = texts.get(text_id, "")

    # Effect groups
    groups_by_key: Dict[int, bytes] = {}
    for row in tables["effect_group"]:
        gkey = struct.unpack_from("<H", row, 12)[0]
        groups_by_key[gkey] = row

    # Effects (keep exact row order!)
    effects_in_order: List[EffectInfo] = []
    effects_by_id: Dict[int, EffectInfo] = {}
    scroll_effect_ids: List[int] = []
    grace_effect_ids: List[int] = []

    for row_index, row in enumerate(tables["effect"]):
        eid = struct.unpack_from("<H", row, 0)[0]
        gkey = struct.unpack_from("<H", row, 2)[0]
        grow = groups_by_key[gkey]
        cat = struct.unpack_from("<H", grow, 36)[0]
        flags = struct.unpack_from("<I", row, 28)[0]
        ext_flags = struct.unpack_from("<I", row, 32)[0]
        mode_word = struct.unpack_from("<H", row, 80)[0]
        rarity_mults = struct.unpack_from("<6f", row, 40)
        ng_mults = struct.unpack_from("<3f", row, 68)
        need_progress, selector = struct.unpack_from("<HH", row, 84)
        scroll_weights = struct.unpack_from("<4H", row, 88 + 2 * 59)
        conflict_lo, conflict_hi = struct.unpack_from("<II", grow, 84)

        raw_name = texts.get(struct.unpack_from("<I", grow, 44)[0], "")
        template = texts.get(struct.unpack_from("<I", grow, 52)[0], "")
        argument = texts.get(struct.unpack_from("<I", grow, 56)[0], "")
        name = _format_effect_name(raw_name, argument) or f"未知词条 0x{eid:04X}"

        is_star = (ext_flags & 0x08) != 0
        is_grace = (flags & 0x02) != 0
        is_special = (flags & 0x0400) != 0

        info = EffectInfo(
            id=eid,
            row_index=row_index,
            group_key=gkey,
            category=cat,
            flags=flags,
            ext_flags=ext_flags,
            mode_word=mode_word,
            rarity_mults=rarity_mults,
            ng_mults=ng_mults,
            need_progress=need_progress,
            selector=selector,
            scroll_weights=scroll_weights,
            norm_params=tuple(struct.unpack_from("<9H", row, 6)),
            raw_row=row,
            name=name,
            raw_name=raw_name,
            argument=argument,
            is_star=is_star,
            is_grace=is_grace,
            is_special=is_special,
            conflict_lo=conflict_lo,
            conflict_hi=conflict_hi,
            is_percent_hint=_is_percent_name(name),
            value_format=VALUE_FORMATS.get(template, "special"),
        )
        effects_in_order.append(info)
        effects_by_id[eid] = info

        if row_index > 0 and any(row[206:214]) and (flags & 0x40) != 0 and any(scroll_weights):
            scroll_effect_ids.append(eid)
        if is_grace:
            grace_effect_ids.append(eid)

    # Category count multipliers keyed by word @ +28
    category_count_mults: Dict[int, Tuple[float, ...]] = {}
    for row in tables["category_count_multiplier"]:
        mkey = struct.unpack_from("<H", row, 28)[0]
        category_count_mults[mkey] = struct.unpack_from("<7f", row, 0)

    # Level curve: 501 x 5 u16
    level_curve = [struct.unpack_from("<5H", row, 0) for row in tables["level_curve"]]

    gd = GameData(
        archive_dir=str(archive_dir),
        table_version=table_version if exact_all else None,
        exact_tables_match=exact_all,
        table_checks=table_checks,
        items_by_id=items_by_id,
        item_names=item_names,
        effects_in_order=effects_in_order,
        effects_by_id=effects_by_id,
        groups_by_key=groups_by_key,
        category_rows=tables["category"],
        category_count_mults=category_count_mults,
        level_curve=level_curve,
        rarity_roll_rows=tables["rarity_roll"],
        selector_headers=tables["selector_headers"],
        modes_original=tables["modes_original"],
        modes_expanded=tables["modes_expanded"],
        terrain_original=tables["terrain_original"],
        terrain_expanded=tables["terrain_expanded"],
        params=params,
        scroll_effect_ids=scroll_effect_ids,
        grace_effect_ids=grace_effect_ids,
    )

    if use_cache:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            with cache_file.open("wb") as f:
                pickle.dump((cache_key, gd), f, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:
            pass

    return gd
