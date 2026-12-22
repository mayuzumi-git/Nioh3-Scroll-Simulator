// Read-only port of save_reader.py. Only the header, revision and scroll region are decoded.
(() => {
  "use strict";

  const {
    hex,
    elapsed
  } = Nioh3;
  const SBOX = [28, 47, 3, 83, 163, 1, 73, 218, 166, 205, 224, 138, 25, 167, 4, 212, 6, 26, 218, 73, 8, 226, 246, 178, 158, 225, 34, 73, 206, 123, 126, 94, 160, 9, 42, 99, 175, 73, 206, 112, 123, 60, 35, 128, 250, 23, 71, 242, 98, 98, 108, 89, 16, 204, 41, 156, 181, 70, 88, 199, 68, 19, 231, 56, 213, 175, 39, 131, 212, 213, 160, 158, 227, 118, 59, 133, 4, 217, 214, 152, 96, 102, 212, 120, 83, 234, 202, 14, 141, 86, 83, 68, 226, 239, 189, 169, 155, 16, 10, 161, 19, 147, 240, 67, 11, 124, 57, 138, 71, 223, 211, 197, 14, 52, 49, 166, 174, 90, 184, 231, 230, 49, 67, 192, 170, 15, 224, 130, 18, 76, 209, 223, 139, 165, 172, 112, 197, 61, 27, 142, 147, 23, 77, 121, 78, 206, 99, 196, 51, 14, 20, 87, 240, 216, 25, 91, 155, 97, 113, 242, 43, 51, 126, 253, 44, 11, 182, 35, 32, 185, 212, 145, 25, 148, 4, 164, 48, 19, 138, 241, 208, 5, 236, 94, 172, 74, 212, 214, 165, 23, 127, 249, 229, 246, 0, 41, 215, 147, 45, 94, 44, 241, 129, 163, 183, 99, 57, 87, 194, 51, 135, 45, 168, 63, 2, 204, 8, 103, 116, 96, 216, 240, 218, 103, 64, 100, 135, 85, 187, 127, 242, 16, 201, 3, 20, 181, 128, 102, 203, 145, 246, 31, 121, 88, 136, 188, 149, 194, 6, 95, 233, 9, 50, 237, 155, 133],
    blob = Uint8Array.from([84, 25, 49, 62, 244, 107, 228, 36, 205, 167, 150, 111, 171, 240, 105, 202, 0, 0, 128, 191, 236, 59, 157, 161, 70, 12, 221, 51, 243, 210, 88, 224, 192, 159, 199, 212, 246, 239, 220, 112, 146, 111, 82, 216, 241, 189, 84, 54, 162, 203, 172, 163, 153, 252, 200, 210, 169, 97, 114, 107, 215, 141, 21, 184, 128, 172, 160, 181, 154, 160, 238, 30, 139, 245, 217, 218, 44, 146, 174, 180, 157, 146, 224, 121, 170, 118, 85, 49, 188, 227, 2, 0, 122, 185, 83, 127, 226, 96, 245, 38, 43, 30, 125, 167, 93, 209, 189, 132, 35, 59, 228, 50, 51, 3, 164, 129, 132, 152, 151, 171, 99, 122, 130, 37, 57, 159, 192, 115, 73, 99, 148, 253, 216, 222, 168, 200, 176, 54, 82, 205, 7, 214, 162, 10, 242, 0, 140, 98]);
  const flip = x => x.map((_, i) => x[i ^ 3]);
  const xor = (x, y) => x.map((v, i) => v ^ y[i]);
  const xtime = x => x << 1 ^ (x >> 7) * 27;
  class RoundCipher {
    constructor(key) {
      const rk = this.rk = new Uint8Array(176);
      rk.set(flip(key));
      let rc = 1;
      for (let i = 16; i < 176; i += 4) {
        for (let j = 0; j < 4; j++) {
          const v = i % 16 ? rk[i - 4 + j] : SBOX[rk[i - 4 + (j + 1) % 4]] ^ (j ? 0 : rc);
          rk[i + j] = rk[i - 16 + j] ^ v;
        }
        if (!(i % 16)) rc = xtime(rc) & 255;
      }
    }
    encrypt(block) {
      const s = xor(block, this.rk),
        t = new Uint8Array(16);
      for (let round = 1; round <= 10; round++) {
        for (let i = 0; i < 16; i++) t[i] = SBOX[s[(i + 4 * (i % 4)) % 16]];
        for (let i = 0; i < 16; i += 4) {
          const sum = t[i] ^ t[i + 1] ^ t[i + 2] ^ t[i + 3];
          for (let j = 0; j < 4; j++) {
            const k = i + j;
            s[k] = t[k] ^ this.rk[round * 16 + k] ^ (round === 10 ? 0 : sum ^ xtime(t[k] ^ t[i + (j + 1) % 4]));
          }
        }
      }
      return s;
    }
  }
  function keys(source, header) {
    const slice = (buf, i) => buf.subarray(i, i + 16);
    const root = Uint8Array.from({
      length: 16
    }, (_, i) => blob[[8, 0, 12, 4][i >> 2] + i % 4]);
    const key = flip(xor(root, slice(blob, header ? 20 : 52))),
      iv = xor(root, slice(blob, header ? 36 : 68));
    let mask = new RoundCipher(key).encrypt(iv);
    return (header ? [[84, 116], [100, 132]] : [[0x49, 0x59], [0x69, 0x79]]).map(([k, v]) => {
      const cipher = new RoundCipher(flip(xor(slice(source, k), mask))),
        counter = xor(slice(source, v), mask);
      mask = cipher.encrypt(counter);
      return {
        cipher,
        counter
      };
    });
  }
  function add(counter, n) {
    for (let i = 15; i >= 0 && n; i--) {
      n += counter[i];
      counter[i] = n & 255;
      n >>>= 8;
    }
  }
  function region(raw, base, start, end, pairs) {
    const first = Math.floor((start - base) / 16),
      offset = base + 16 * first;
    const out = raw.slice(offset, end);
    for (const {
      cipher,
      counter
    } of pairs) {
      const iv = counter.slice();
      add(iv, first);
      for (let i = 0; i < out.length; i += 16) {
        const stream = cipher.encrypt(iv);
        for (let j = 0; j < 16 && i + j < out.length; j++) out[i + j] ^= stream[j];
        add(iv, 1);
      }
    }
    return out.subarray(start - offset);
  }
  function readScrollsFromBytes(input, e) {
    const start = performance.now(),
      raw = new Uint8Array(input.buffer ?? input, input.byteOffset ?? 0, input.byteLength);
    const size = 0x9001b0,
      len = 400 * 232;
    if (raw.length !== size) throw Error("存档大小不匹配：期望 " + size + " 字节 (" + hex(size) + ")，实际 " + raw.length + " 字节。");
    const magic = x => String.fromCharCode(...x.subarray(0, 6));
    const word = (x, i) => new DataView(x.buffer, x.byteOffset, x.length).getUint32(i, true);
    if (magic(raw).startsWith("NIOH")) throw Error("不支持的存档格式：文件头不是 RNNUSR。");
    const encrypted = magic(raw) !== "RNNUSR",
      header = encrypted ? region(raw, 0, 0, 0x158, keys(blob, true)) : raw;
    if (magic(header) !== "RNNUSR") throw Error("存档解密失败：魔数不是 RNNUSR（可能不是有效的仁王3角色存档）。");
    const pairs = encrypted ? keys(header, false) : [];
    const get = (a, b) => encrypted ? region(raw, 0x158, a, b, pairs) : raw.subarray(a, b);
    const rev = word(header, 8),
      body = word(get(0x15c, 0x160), 0),
      revision_hex = hex(rev, 8);
    if (rev !== body) throw Error("存档版本号不一致：header=" + revision_hex + ", body=" + hex(body, 8));
    let layout, data;
    if (rev === 0x03000001) {
      layout = "PC 3.x (DLC2)";
      const block = get(0x176f6e - 12, 0x176f6e + len),
        tag = word(block, 0),
        inner = word(block, 8);
      if (tag !== 0xd73a7c7f || inner !== len) throw Error("PC 3.x 绘卷区校验失败：tag=" + hex(tag, 8) + ", inner_len=" + inner);
      data = block.subarray(12);
    } else if ([0, 0x02000002, 0x02010000, 0x02020000].includes(rev)) {
      layout = "PC 2.x (Legacy)";
      data = get(0x176cce, 0x176cce + len);
    } else throw Error("未知的仁王3存档版本：" + revision_hex);
    const scrolls = [];
    let skipped_count = 0;
    for (let i = 0; i < 400; i++) {
      const rec = data.subarray(i * 232, (i + 1) * 232);
      if (!rec[0] && !rec[1]) continue;
      let s;
      try {
        s = e.parse_record_bytes(rec);
      } catch {
        skipped_count++;
        continue;
      }
      scrolls.push({
        inventory_slot: i,
        record_hex: Array.from(rec, v => v.toString(16).padStart(2, "0")).join(""),
        protected: !!(s.flags & 4),
        favorite: !!(s.flags & 0x20000),
        state: s.to_dict(e)
      });
    }
    return {
      layout,
      revision_hex,
      scroll_count: scrolls.length,
      skipped_count,
      elapsed_ms: elapsed(start),
      scrolls
    };
  }
  Object.assign(Nioh3, {
    RoundCipher,
    readScrollsFromBytes
  });
})();
