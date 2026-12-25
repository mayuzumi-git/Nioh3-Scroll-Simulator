"""Read-only Nioh 3 save file discovery, custom cipher decryption, and scroll listing.

Faithfully mirrors crates/nioh3-save/src/{nioh_cipher.rs, crypto.rs, paths.rs, layout.rs, user_layout.rs}.
SAFETY: Never writes to, modifies, or moves any save file. Always opens files with "rb".
"""

from __future__ import annotations

import os
import struct
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from scroll_sim import ScrollEngine, ScrollState

BLOCK_BYTES = 0x10
CONTAINER_HEADER_BYTES = 0x158
USER_BODY_BYTES = 0x900058
USER_CONTAINER_BYTES = CONTAINER_HEADER_BYTES + USER_BODY_BYTES  # 0x9001B0
USER_SAVE_MAGIC = b"RNNUSR"

BODY_KEY_1_OFFSET = 0x49
BODY_IV_1_OFFSET = 0x59
BODY_KEY_2_OFFSET = 0x69
BODY_IV_2_OFFSET = 0x79

SCROLL_RECORD_BYTES = 0xE8
SCROLL_SLOT_COUNT = 400
SCROLL_REGION_BYTES = SCROLL_SLOT_COUNT * SCROLL_RECORD_BYTES  # 92800
SCROLL_START_LEGACY = 0x176CCE
SCROLL_START_PC30001 = 0x176F6E
PC30001_REVISION = 0x03000001
PC30101_REVISION = 0x03010001
PC30001_SCROLL_TAG = 0xD73A7C7F

KNOWN_SCROLL_ITEMS = {0x1E82, 0x516D, 0xE604, 0xDD82, 0xD523}
RECORD_LOCK_FLAG = 0x00000004
RECORD_FAVORITE_FLAG = 0x00020000

RCON = (0x8D, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)

SBOX = (
    0x1C, 0x2F, 0x03, 0x53, 0xA3, 0x01, 0x49, 0xDA, 0xA6, 0xCD, 0xE0, 0x8A, 0x19, 0xA7, 0x04, 0xD4,
    0x06, 0x1A, 0xDA, 0x49, 0x08, 0xE2, 0xF6, 0xB2, 0x9E, 0xE1, 0x22, 0x49, 0xCE, 0x7B, 0x7E, 0x5E,
    0xA0, 0x09, 0x2A, 0x63, 0xAF, 0x49, 0xCE, 0x70, 0x7B, 0x3C, 0x23, 0x80, 0xFA, 0x17, 0x47, 0xF2,
    0x62, 0x62, 0x6C, 0x59, 0x10, 0xCC, 0x29, 0x9C, 0xB5, 0x46, 0x58, 0xC7, 0x44, 0x13, 0xE7, 0x38,
    0xD5, 0xAF, 0x27, 0x83, 0xD4, 0xD5, 0xA0, 0x9E, 0xE3, 0x76, 0x3B, 0x85, 0x04, 0xD9, 0xD6, 0x98,
    0x60, 0x66, 0xD4, 0x78, 0x53, 0xEA, 0xCA, 0x0E, 0x8D, 0x56, 0x53, 0x44, 0xE2, 0xEF, 0xBD, 0xA9,
    0x9B, 0x10, 0x0A, 0xA1, 0x13, 0x93, 0xF0, 0x43, 0x0B, 0x7C, 0x39, 0x8A, 0x47, 0xDF, 0xD3, 0xC5,
    0x0E, 0x34, 0x31, 0xA6, 0xAE, 0x5A, 0xB8, 0xE7, 0xE6, 0x31, 0x43, 0xC0, 0xAA, 0x0F, 0xE0, 0x82,
    0x12, 0x4C, 0xD1, 0xDF, 0x8B, 0xA5, 0xAC, 0x70, 0xC5, 0x3D, 0x1B, 0x8E, 0x93, 0x17, 0x4D, 0x79,
    0x4E, 0xCE, 0x63, 0xC4, 0x33, 0x0E, 0x14, 0x57, 0xF0, 0xD8, 0x19, 0x5B, 0x9B, 0x61, 0x71, 0xF2,
    0x2B, 0x33, 0x7E, 0xFD, 0x2C, 0x0B, 0xB6, 0x23, 0x20, 0xB9, 0xD4, 0x91, 0x19, 0x94, 0x04, 0xA4,
    0x30, 0x13, 0x8A, 0xF1, 0xD0, 0x05, 0xEC, 0x5E, 0xAC, 0x4A, 0xD4, 0xD6, 0xA5, 0x17, 0x7F, 0xF9,
    0xE5, 0xF6, 0x00, 0x29, 0xD7, 0x93, 0x2D, 0x5E, 0x2C, 0xF1, 0x81, 0xA3, 0xB7, 0x63, 0x39, 0x57,
    0xC2, 0x33, 0x87, 0x2D, 0xA8, 0x3F, 0x02, 0xCC, 0x08, 0x67, 0x74, 0x60, 0xD8, 0xF0, 0xDA, 0x67,
    0x40, 0x64, 0x87, 0x55, 0xBB, 0x7F, 0xF2, 0x10, 0xC9, 0x03, 0x14, 0xB5, 0x80, 0x66, 0xCB, 0x91,
    0xF6, 0x1F, 0x79, 0x58, 0x88, 0xBC, 0x95, 0xC2, 0x06, 0x5F, 0xE9, 0x09, 0x32, 0xED, 0x9B, 0x85,
)

ROOT_CRYPTO_BLOB = bytes([
    0x54, 0x19, 0x31, 0x3E, 0xF4, 0x6B, 0xE4, 0x24, 0xCD, 0xA7, 0x96, 0x6F, 0xAB, 0xF0, 0x69, 0xCA,
    0x00, 0x00, 0x80, 0xBF, 0xEC, 0x3B, 0x9D, 0xA1, 0x46, 0x0C, 0xDD, 0x33, 0xF3, 0xD2, 0x58, 0xE0,
    0xC0, 0x9F, 0xC7, 0xD4, 0xF6, 0xEF, 0xDC, 0x70, 0x92, 0x6F, 0x52, 0xD8, 0xF1, 0xBD, 0x54, 0x36,
    0xA2, 0xCB, 0xAC, 0xA3, 0x99, 0xFC, 0xC8, 0xD2, 0xA9, 0x61, 0x72, 0x6B, 0xD7, 0x8D, 0x15, 0xB8,
    0x80, 0xAC, 0xA0, 0xB5, 0x9A, 0xA0, 0xEE, 0x1E, 0x8B, 0xF5, 0xD9, 0xDA, 0x2C, 0x92, 0xAE, 0xB4,
    0x9D, 0x92, 0xE0, 0x79, 0xAA, 0x76, 0x55, 0x31, 0xBC, 0xE3, 0x02, 0x00, 0x7A, 0xB9, 0x53, 0x7F,
    0xE2, 0x60, 0xF5, 0x26, 0x2B, 0x1E, 0x7D, 0xA7, 0x5D, 0xD1, 0xBD, 0x84, 0x23, 0x3B, 0xE4, 0x32,
    0x33, 0x03, 0xA4, 0x81, 0x84, 0x98, 0x97, 0xAB, 0x63, 0x7A, 0x82, 0x25, 0x39, 0x9F, 0xC0, 0x73,
    0x49, 0x63, 0x94, 0xFD, 0xD8, 0xDE, 0xA8, 0xC8, 0xB0, 0x36, 0x52, 0xCD, 0x07, 0xD6, 0xA2, 0x0A,
    0xF2, 0x00, 0x8C, 0x62,
])


def _xtime(v: int) -> int:
    return ((v << 1) ^ (((v >> 7) & 1) * 0x1B)) & 0xFF


def _scale(coeff: int, v: int) -> int:
    if coeff == 1:
        return v
    if coeff == 2:
        return _xtime(v)
    if coeff == 3:
        return _xtime(v) ^ v
    return 0


def _build_mix_tables() -> Tuple[Tuple[int, ...], ...]:
    coeffs = ((2, 1, 1, 3), (3, 2, 1, 1), (1, 3, 2, 1), (1, 1, 3, 2))
    tables = []
    for pos in range(4):
        c0, c1, c2, c3 = coeffs[pos]
        t = []
        for val in range(256):
            s = SBOX[val]
            word = (
                _scale(c0, s)
                | (_scale(c1, s) << 8)
                | (_scale(c2, s) << 16)
                | (_scale(c3, s) << 24)
            )
            t.append(word)
        tables.append(tuple(t))
    return tuple(tables)


MIX_T0, MIX_T1, MIX_T2, MIX_T3 = _build_mix_tables()
_PACK_4I = struct.Struct("<4I").pack
_UNPACK_4I = struct.Struct("<4I").unpack


def _key_expansion(key: bytes) -> Tuple[int, ...]:
    rk = bytearray(176)
    for i in range(4):
        rk[i * 4] = key[i * 4 + 3]
        rk[i * 4 + 1] = key[i * 4 + 2]
        rk[i * 4 + 2] = key[i * 4 + 1]
        rk[i * 4 + 3] = key[i * 4]
    for i in range(4, 44):
        t0, t1, t2, t3 = rk[(i - 1) * 4 : i * 4]
        if i % 4 == 0:
            t0, t1, t2, t3 = SBOX[t1] ^ RCON[i // 4], SBOX[t2], SBOX[t3], SBOX[t0]
        p = (i - 4) * 4
        rk[i * 4] = rk[p] ^ t0
        rk[i * 4 + 1] = rk[p + 1] ^ t1
        rk[i * 4 + 2] = rk[p + 2] ^ t2
        rk[i * 4 + 3] = rk[p + 3] ^ t3
    return struct.unpack("<44I", rk)


class RoundCipher:
    __slots__ = ("_rk",)

    def __init__(self, key: bytes):
        self._rk = _key_expansion(key)

    def encrypt(self, block: bytes) -> bytes:
        rk = self._rk
        t0, t1, t2, t3 = MIX_T0, MIX_T1, MIX_T2, MIX_T3
        sb = SBOX
        s0, s1, s2, s3 = _UNPACK_4I(block)
        s0 ^= rk[0]
        s1 ^= rk[1]
        s2 ^= rk[2]
        s3 ^= rk[3]
        for base in range(4, 40, 4):
            s0, s1, s2, s3 = (
                t0[s0 & 0xFF] ^ t1[(s1 >> 8) & 0xFF] ^ t2[(s2 >> 16) & 0xFF] ^ t3[s3 >> 24] ^ rk[base],
                t0[s1 & 0xFF] ^ t1[(s2 >> 8) & 0xFF] ^ t2[(s3 >> 16) & 0xFF] ^ t3[s0 >> 24] ^ rk[base + 1],
                t0[s2 & 0xFF] ^ t1[(s3 >> 8) & 0xFF] ^ t2[(s0 >> 16) & 0xFF] ^ t3[s1 >> 24] ^ rk[base + 2],
                t0[s3 & 0xFF] ^ t1[(s0 >> 8) & 0xFF] ^ t2[(s1 >> 16) & 0xFF] ^ t3[s2 >> 24] ^ rk[base + 3],
            )
        return _PACK_4I(
            (sb[s0 & 0xFF] | (sb[(s1 >> 8) & 0xFF] << 8) | (sb[(s2 >> 16) & 0xFF] << 16) | (sb[s3 >> 24] << 24)) ^ rk[40],
            (sb[s1 & 0xFF] | (sb[(s2 >> 8) & 0xFF] << 8) | (sb[(s3 >> 16) & 0xFF] << 16) | (sb[s0 >> 24] << 24)) ^ rk[41],
            (sb[s2 & 0xFF] | (sb[(s3 >> 8) & 0xFF] << 8) | (sb[(s0 >> 16) & 0xFF] << 16) | (sb[s1 >> 24] << 24)) ^ rk[42],
            (sb[s3 & 0xFF] | (sb[(s0 >> 8) & 0xFF] << 8) | (sb[(s1 >> 16) & 0xFF] << 16) | (sb[s2 >> 24] << 24)) ^ rk[43],
        )

    def encrypt_int_xor(self, block_bytes: bytes) -> int:
        return int.from_bytes(self.encrypt(block_bytes), "little")


def _flip_32(block: bytes) -> bytes:
    b = bytearray(block)
    for i in range(0, 16, 4):
        b[i : i + 4] = b[i : i + 4][::-1]
    return bytes(b)


def _header_root_pair() -> Tuple[bytes, bytes]:
    blob = ROOT_CRYPTO_BLOB
    buf = bytearray(32)
    for i in range(4):
        c1, c2, c3, c4 = blob[8 + i], blob[i], blob[12 + i], blob[4 + i]
        buf[i] = c1 ^ blob[20 + i]
        buf[4 + i] = c2 ^ blob[24 + i]
        buf[8 + i] = c3 ^ blob[28 + i]
        buf[12 + i] = c4 ^ blob[32 + i]
        buf[16 + i] = c1 ^ blob[36 + i]
        buf[20 + i] = c2 ^ blob[40 + i]
        buf[24 + i] = c3 ^ blob[44 + i]
        buf[28 + i] = c4 ^ blob[48 + i]
    return _flip_32(bytes(buf[:16])), bytes(buf[16:32])


def _body_root_pair() -> Tuple[bytes, bytes]:
    blob = ROOT_CRYPTO_BLOB
    buf = bytearray(32)
    for i in range(4):
        c1, c2, c3 = blob[i], blob[8 + i], blob[12 + i]
        c4, c5, c6, c7 = blob[56 + i], blob[52 + i], blob[60 + i], blob[4 + i]
        buf[i] = c2 ^ blob[68 + i]
        buf[4 + i] = c1 ^ blob[72 + i]
        buf[8 + i] = c3 ^ blob[76 + i]
        buf[12 + i] = c7 ^ blob[80 + i]
        buf[16 + i] = c2 ^ c5
        buf[20 + i] = c1 ^ c4
        buf[24 + i] = c3 ^ c6
        buf[28 + i] = c7 ^ blob[64 + i]
    # Body pair swaps halves relative to header pair
    return _flip_32(bytes(buf[16:32])), bytes(buf[:16])


def _key_setup(
    key_1: bytes, iv_1: bytes, key_2: bytes, iv_2: bytes, root_key: bytes, root_iv: bytes
) -> Tuple[bytes, bytes, bytes, bytes]:
    mix = RoundCipher(root_key).encrypt(root_iv)
    k1 = _flip_32(bytes(a ^ b for a, b in zip(key_1, mix)))
    v1 = bytes(a ^ b for a, b in zip(iv_1, mix))
    mix2 = RoundCipher(k1).encrypt(v1)
    k2 = _flip_32(bytes(a ^ b for a, b in zip(key_2, mix2)))
    v2 = bytes(a ^ b for a, b in zip(iv_2, mix2))
    return k1, v1, k2, v2


def _header_keys() -> Tuple[bytes, bytes, bytes, bytes]:
    blob = ROOT_CRYPTO_BLOB
    rk, rv = _header_root_pair()
    return _key_setup(blob[84:100], blob[116:132], blob[100:116], blob[132:148], rk, rv)


def _body_keys(header: bytes) -> Tuple[bytes, bytes, bytes, bytes]:
    rk, rv = _body_root_pair()
    return _key_setup(
        header[BODY_KEY_1_OFFSET : BODY_KEY_1_OFFSET + 16],
        header[BODY_IV_1_OFFSET : BODY_IV_1_OFFSET + 16],
        header[BODY_KEY_2_OFFSET : BODY_KEY_2_OFFSET + 16],
        header[BODY_IV_2_OFFSET : BODY_IV_2_OFFSET + 16],
        rk,
        rv,
    )


def _decrypt_blocks(
    container: bytes,
    region_base: int,
    start: int,
    end: int,
    keys: Tuple[bytes, bytes, bytes, bytes],
) -> bytes:
    """Random-access decryption of bytes [start, end) inside region starting at region_base."""
    k1, v1, k2, v2 = keys
    c1 = RoundCipher(k1)
    c2 = RoundCipher(k2)
    mask128 = (1 << 128) - 1
    first_block = (start - region_base) // BLOCK_BYTES
    last_block = (end - region_base + BLOCK_BYTES - 1) // BLOCK_BYTES
    iv1_int = (int.from_bytes(v1, "big") + first_block) & mask128
    iv2_int = (int.from_bytes(v2, "big") + first_block) & mask128

    aligned_start = region_base + first_block * BLOCK_BYTES
    out = bytearray((last_block - first_block) * BLOCK_BYTES)
    enc1 = c1.encrypt
    enc2 = c2.encrypt
    total_len = len(container)

    for b_idx in range(last_block - first_block):
        s1 = enc1(iv1_int.to_bytes(16, "big"))
        s2 = enc2(iv2_int.to_bytes(16, "big"))
        iv1_int = (iv1_int + 1) & mask128
        iv2_int = (iv2_int + 1) & mask128
        src_off = aligned_start + b_idx * BLOCK_BYTES
        dst_off = b_idx * BLOCK_BYTES
        if src_off + 16 <= total_len:
            src_chunk = container[src_off : src_off + 16]
        else:
            tail = container[src_off:total_len]
            src_chunk = tail + b"\x00" * (16 - len(tail))
        # Fast XOR via 16-byte big integers
        x = (
            int.from_bytes(src_chunk, "big")
            ^ int.from_bytes(s1, "big")
            ^ int.from_bytes(s2, "big")
        )
        out[dst_off : dst_off + 16] = x.to_bytes(16, "big")

    trim = start - aligned_start
    return bytes(out[trim : trim + (end - start)])


def default_save_root() -> Path:
    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        return Path(local) / "KoeiTecmo" / "NIOH3" / "Savedata"
    return Path.home() / "AppData" / "Local" / "KoeiTecmo" / "NIOH3" / "Savedata"


def discover_saves(root: Optional[Path] = None) -> List[Dict[str, object]]:
    """List `<root>/<account_id>/SAVEDATA<nn>/SAVEDATA.BIN` strictly read-only."""
    save_root = Path(root) if root is not None else default_save_root()
    if not save_root.is_dir():
        return []
    found: List[Tuple[int, int, Dict[str, object]]] = []
    try:
        for acct_dir in save_root.iterdir():
            if not acct_dir.is_dir() or not acct_dir.name.isdigit():
                continue
            acct_id = int(acct_dir.name)
            for slot_dir in acct_dir.iterdir():
                if not slot_dir.is_dir():
                    continue
                name = slot_dir.name
                if not (name.startswith("SAVEDATA") and len(name) == 10 and name[8:].isdigit()):
                    continue
                save_file = slot_dir / "SAVEDATA.BIN"
                if not save_file.is_file():
                    continue
                st = save_file.stat()
                slot_idx = int(name[8:])
                found.append(
                    (
                        acct_id,
                        slot_idx,
                        {
                            "path": str(save_file),
                            "account_id": str(acct_id),
                            "slot_index": slot_idx,
                            "slot_name": name,
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                            "mtime_text": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        },
                    )
                )
    except OSError:
        return []
    found.sort(key=lambda x: (x[0], x[1]))
    return [item[2] for item in found]


def _extract_scroll_region(raw: bytes) -> Tuple[str, int, bytes]:
    """Return (layout_name, revision, scroll_region_bytes[400 * 0xE8])."""
    if len(raw) != USER_CONTAINER_BYTES:
        raise ValueError(
            f"存档大小不匹配：期望 {USER_CONTAINER_BYTES} 字节 (0x{USER_CONTAINER_BYTES:X})，实际 {len(raw)} 字节。"
        )
    encrypted = (not raw.startswith(b"NIOH")) and (not raw.startswith(USER_SAVE_MAGIC))
    if encrypted:
        hkeys = _header_keys()
        header = _decrypt_blocks(raw, 0, 0, CONTAINER_HEADER_BYTES, hkeys)
        if not header.startswith(USER_SAVE_MAGIC):
            raise ValueError("存档解密失败：魔数不是 RNNUSR（可能不是有效的仁王3角色存档）。")
        bkeys = _body_keys(header)
        body_rev_bytes = _decrypt_blocks(raw, CONTAINER_HEADER_BYTES, 0x15C, 0x160, bkeys)
        get_region = lambda start, end: _decrypt_blocks(raw, CONTAINER_HEADER_BYTES, start, end, bkeys)
    else:
        if not raw.startswith(USER_SAVE_MAGIC):
            raise ValueError("不支持的存档格式：文件头不是 RNNUSR。")
        header = raw[:CONTAINER_HEADER_BYTES]
        body_rev_bytes = raw[0x15C:0x160]
        get_region = lambda start, end: raw[start:end]

    hdr_rev = struct.unpack_from("<I", header, 8)[0]
    body_rev = struct.unpack_from("<I", body_rev_bytes, 0)[0]
    if hdr_rev != body_rev:
        raise ValueError(f"存档版本号不一致：header=0x{hdr_rev:08X}, body=0x{body_rev:08X}")

    if hdr_rev in (PC30001_REVISION, PC30101_REVISION):
        layout_name = "PC 3.x (DLC2)"
        scroll_start = SCROLL_START_PC30001
        region_with_hdr = get_region(scroll_start - 12, scroll_start + SCROLL_REGION_BYTES)
        tag, total_len, inner_len = struct.unpack_from("<III", region_with_hdr, 0)
        if tag != PC30001_SCROLL_TAG or inner_len != SCROLL_REGION_BYTES:
            raise ValueError(
                f"PC 3.x 绘卷区校验失败：tag=0x{tag:08X}, inner_len={inner_len}"
            )
        return layout_name, hdr_rev, region_with_hdr[12:]

    if hdr_rev in (0, 0x02000002, 0x02010000, 0x02020000):
        layout_name = "PC 2.x (Legacy)"
        scroll_start = SCROLL_START_LEGACY
        region = get_region(scroll_start, scroll_start + SCROLL_REGION_BYTES)
        return layout_name, hdr_rev, region

    raise ValueError(f"未知的仁王3存档版本：0x{hdr_rev:08X}")


def read_scrolls_from_bytes(raw: bytes, engine: ScrollEngine) -> Dict[str, object]:
    t0 = time.perf_counter()
    layout_name, rev, region = _extract_scroll_region(raw)
    scrolls: List[Dict[str, object]] = []
    skipped = 0

    for slot_idx in range(SCROLL_SLOT_COUNT):
        off = slot_idx * SCROLL_RECORD_BYTES
        rec = region[off : off + SCROLL_RECORD_BYTES]
        item_id = struct.unpack_from("<H", rec, 0)[0]
        if item_id == 0:
            continue
        if item_id not in KNOWN_SCROLL_ITEMS:
            skipped += 1
            continue
        try:
            state: ScrollState = engine.parse_record_bytes(rec)
        except Exception:
            skipped += 1
            continue
        st_dict = state.to_dict(engine)
        flags = state.flags
        scrolls.append(
            {
                "inventory_slot": slot_idx,
                "record_hex": rec.hex(),
                "protected": bool(flags & RECORD_LOCK_FLAG),
                "favorite": bool(flags & RECORD_FAVORITE_FLAG),
                "state": st_dict,
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "layout": layout_name,
        "revision_hex": f"0x{rev:08X}",
        "scroll_count": len(scrolls),
        "skipped_count": skipped,
        "elapsed_ms": elapsed_ms,
        "scrolls": scrolls,
    }


def read_scrolls_from_save(save_path: Path, engine: ScrollEngine) -> Dict[str, object]:
    p = Path(save_path)
    if not p.is_file():
        raise FileNotFoundError(f"存档文件不存在: {p}")
    with p.open("rb") as f:
        raw = f.read()
    res = read_scrolls_from_bytes(raw, engine)
    res["path"] = str(p)
    return res
