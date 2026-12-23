// Classic scripts work from file:// as well as in a worker.
(() => {
  "use strict";

  const f = Math.fround,
    int = Math.trunc,
    mul = Math.imul,
    MASK = 0xfffffff,
    CALAMITY = 0xd523;
  const hex = (x, n = 4) => "0x" + x.toString(16).toUpperCase().padStart(n, "0");
  const cmp = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const value_level = (g, l) => Math.min(l, 200) + (g === 5 ? 10 : 0);
  const seed_mask = s => !(s & 0x10000000) ? 1 : !(s & 0x20000000) ? 2 : 4;
  const grace_mask = (id, s) => id === CALAMITY ? seed_mask(s | 0x10000000) : 1;
  const assembly_seed = (id, s, extra = false) => (id === CALAMITY ? s | 0x10000000 | (extra ? 0x20000000 : 0) : s) >>> 0;
  const mode_gate = (flags, word, kind, hell, mask) => !(flags & 4 && kind === 1 || flags & 8 && kind === 0 || flags & 2048 && hell) && !!(word & mask & 7);
  const actionLabel = i => i === null ? "不替换词条" : "替换槽位 " + (i + 1);
  const insertAt = slots => {
    const i = slots.findIndex(s => s.is_grace || s.is_placeholder);
    return i < 0 ? slots.length : i;
  };
  class Stream {
    constructor(state) {
      this.state = state >>> 0;
      this.draws = 0;
    }
    high_word() {
      this.state = mul(this.state, 69069) + 1 >>> 0;
      this.draws++;
      return this.state >>> 16;
    }
    static index_from_word(hw, len) {
      return Math.min(len - 1, Math.max(0, int(f(f(hw / 65536) * f(len)))));
    }
    index(len) {
      return Stream.index_from_word(this.high_word(), len);
    }
  }
  function draw_weighted(pool, rng) {
    if (!pool.length) throw Error("空词条池");
    let total = 1;
    for (const [, w] of pool) total += w;
    if (total > 0xffffffff) throw Error("权重溢出");
    let t = rng.index(total);
    for (const [id, w] of pool) {
      if (t <= w) return id;
      t -= w;
    }
    throw Error("加权抽取失败");
  }
  function reroll_seed(seed, grade, slot, counter, entries) {
    if (slot < 0 || slot >= 7) throw Error("无效槽位索引: " + slot);
    const d = seed & MASK,
      c = counter & 65535;
    let state = d + c + mul(mul(grade, c), d >>> 16) + 7 * (slot << 16) >>> 0;
    for (const [id, r] of entries) state = state + mul(id, Math.min(r, 100)) >>> 0;
    const rng = new Stream(state);
    for (let k = slot + c & 31; k; k--) rng.high_word();
    return [state, rng];
  }
  function preserve_attempt(seed, counter, threshold) {
    if (threshold <= 0) return false;
    const z = (seed & MASK) + 1 + (counter & 65535),
      y = mul(z, 9) >>> 0;
    const rng = new Stream(mul(y ^ y >>> 11, 0x8001) + (z >>> 16));
    rng.index(10000);
    return rng.index(10000) < threshold;
  }
  const valueColors = ["白", "黄", "蓝", "紫", "绿", "橙"];
  function formatValue(format, raw) {
    switch (format) {
      case "percent_plus": return "+" + (raw / 10).toFixed(1) + "%";
      case "percent_minus": return "-" + (raw / 10).toFixed(1) + "%";
      case "integer_plus": return "+" + raw;
      case "integer": return String(raw);
      default: return "";
    }
  }
  function parseValue(input, options, color = null) {
    const text = String(input ?? "").normalize("NFKC").replace(/−/g, "-").replace(/\s/g, "");
    const grade = text ? valueColors.indexOf(text[0]) : -1;
    const v = grade < 0 ? text : text.slice(1);
    return options.filter(o => {
      if (color != null && color !== o.color_grade || grade >= 0 && grade !== o.color_grade) return false;
      if (!v || v === "不限") return true;
      if (typeof input === "number") return input === o.raw_value;
      if (!o.display_value || !/^[+-]?\d+(?:\.\d+)?%?$/.test(v)) return false;
      const percent = o.display_value.endsWith("%");
      if (v.endsWith("%") && !percent) return false;
      const n = Number(v.replace("%", ""));
      if (/^\d+$/.test(v) && n === o.raw_value) return true;
      if (/^[+-]/.test(v) && v[0] !== o.display_value[0] && !(v[0] === "+" && !percent)) return false;
      return Math.abs(n) === Math.abs(Number(o.display_value.replace("%", "")));
    });
  }
  class SlotState {
    constructor(group_key, effect_id, value, roll, cat_flags, eff_flags, slot_flag = 0) {
      Object.assign(this, {
        group_key,
        effect_id,
        value,
        roll,
        cat_flags,
        eff_flags,
        slot_flag
      });
    }
    static from_dict(s) {
      return new SlotState(+s.group_key, +s.effect_id, +s.value, +s.roll, +s.cat_flags, +s.eff_flags, Number(s.slot_flag ?? 0));
    }
    get is_special_slot() {
      return this.slot_flag !== 0;
    }
    get is_locked() {
      return !!(this.cat_flags & 64);
    }
    get is_grace() {
      return !!(this.eff_flags & 2);
    }
    get is_star() {
      return !!(this.eff_flags & 4);
    }
    get is_incomplete() {
      return !!(this.eff_flags & 128);
    }
    get is_placeholder() {
      return this.effect_id === 1;
    }
    get category() {
      return this.cat_flags & 63;
    }
    get metadata_u32() {
      return this.roll & 255 | (this.cat_flags & 255) << 8 | (this.eff_flags & 255) << 16;
    }
    key_tuple() {
      return [this.effect_id, this.roll, this.value, this.cat_flags, this.eff_flags, this.slot_flag];
    }
    to_dict(slot, e) {
      const eff = e.effects[this.effect_id],
        [conflict_lo, conflict_hi] = e.conflicts(this.group_key),
        effect_hex = hex(this.effect_id);
      return {
        ...this,
        slot,
        effect_hex,
        conflict_lo,
        conflict_hi,
        name: eff?.name ?? (this.is_placeholder ? "未完成的杰作" : effect_hex),
        color_grade: eff?.color_grade ?? 0,
        category: this.category,
        locked: this.is_locked,
        grace: this.is_grace,
        grace_effect: eff?.is_grace ?? this.is_grace,
        special: !!eff?.is_special,
        special_slot: this.is_special_slot,
        star: this.is_star,
        placeholder: this.is_placeholder,
        rerollable: !this.is_locked && !this.is_grace && !this.is_placeholder
      };
    }
  }
  class ScrollState {
    constructor(data) {
      Object.assign(this, {
        terrain: 0,
        calamity_extra: false
      }, data);
    }
    with(changes) {
      return new ScrollState({
        ...this,
        ...changes
      });
    }
    static from_dict(data) {
      const state = new ScrollState({
        slots: data.slots.map(SlotState.from_dict),
        calamity_extra: !!data.calamity_extra,
        terrain: +(data.terrain ?? 0)
      });
      for (const k of "item_id seed rarity level revision mode counter pity attempts flags".split(" ")) state[k] = Number(data[k]);
      return state;
    }
    dedup_key() {
      return [this.counter, this.rarity, this.pity, this.flags & 0x30000000, ...this.slots.map(s => [s.effect_id, s.roll, s.cat_flags & 127, s.eff_flags, s.slot_flag])].join(",");
    }
    to_dict(e) {
      const item = e.item(this.item_id),
        displayed_seed = this.seed & MASK;
      return {
        ...this,
        item_hex: item.hex,
        item_name: item.name,
        ng: item.ng,
        displayed_seed,
        seed_hex: hex(displayed_seed, 7),
        weight_col_nonreveal: e.weight_slot(this.item_id, this.mode, false),
        weight_col_reveal: e.weight_slot(this.item_id, this.mode, true),
        finishing_done: !!(this.flags & 0x10000000),
        painting_done: !!(this.flags & 0x20000000),
        grace_mask: grace_mask(this.item_id, this.seed),
        slots: this.slots.map((s, i) => s.to_dict(i, e))
      };
    }
  }
  class ScrollEngine {
    constructor(gd = globalThis.NIOH3_SCROLL_DATA) {
      this.gd = gd;
      this.effects = Object.fromEntries(gd.effects_in_order.map(e => [e.id, e]));
      this._scroll_rows = gd.scroll_effect_ids.map(id => this.effects[id]);
      this.bits = Object.fromEntries(gd.selector_headers);
      this.caps = gd.rarity_roll_rows.map((_, g) => {
        const a = Array(32).fill(0);
        for (const [id, limits,, hard] of gd.category_rows) a[id] = id === 26 ? limits[g] : Math.min(limits[g], hard);
        return a;
      });
      this.pools = new Map();
      this.rows = Object.fromEntries(gd.effects_in_order.map(e => [e.id, new DataView(Uint8Array.from(e.raw_row).buffer)]));
    }
    item(id) {
      const item = this.gd.meta.scroll_items.find(i => i.id === id);
      if (!item) throw Error("未知的绘卷物品 ID: 0x" + id.toString(16));
      return item;
    }
    conflicts(key) {
      return this.gd.group_conflicts[key] ?? [0, 0];
    }
    param(k) {
      return this.gd.params[k];
    }
    capacities(g) {
      return this.caps[g].slice();
    }
    weight_slot(id, mode, reveal) {
      return this.bits[mode] ? 61 + Number(reveal) : reveal ? 60 : this.gd.items_by_id[id].weight_slot;
    }
    attempts(rev, seed) {
      const mask = 0x1fc07f,
        rng = new Stream((seed & mask) << 7 | seed >>> 7 & mask);
      const low = int(this.param(rev === 1 ? 0x21b9 : 0x5893)),
        high = int(this.param(rev === 1 ? 0x6b48 : 0x8b2a));
      return low + rng.index(high - low + 1);
    }
    mode_terrain(rev, ng, s) {
      const orig = rev === 1,
        m = new Stream((s & 0x1e3c78f) << 3 | s >>> 4 & 0xe1c387);
      const cls = m.index(10000) < int(this.param(orig ? 0x3aa3 : 0x3bc3)) ? 2 : 1 - m.index(2);
      const modes = (orig ? this.gd.modes_original : this.gd.modes_expanded).filter(r => r[1] === cls);
      const t = new Stream(s >>> 14 & 16383 | (s & 16383) << 14);
      const terrain = (orig ? this.gd.terrain_original : this.gd.terrain_expanded).filter(([, v]) => !(v & 256) && (!(v & 512) || ng >= 4) && (cls === 2 || !(v & 2)));
      return [modes[m.index(modes.length)][0], terrain[t.index(terrain.length)][0]];
    }
    weight_factor(e, ng, g, selector = 0) {
      const adj = ng >= 5 && e.selector ? this.param(e.selector === selector ? 0x415 : 0xa6d1) : 1;
      return f(f(e.ng_mults[ng === 3 ? 1 : ng === 4 ? 2 : 0] * (e.rarity_mults[g] ?? 1)) * adj);
    }
    effect_weight(e, col, ng, g) {
      return int(f(this.weight_factor(e, ng, g) * f(100 * (e.scroll_weights[col - 59] || 0))));
    }
    grace_pool(id, g, mask) {
      const ng = this.item(id).playthrough;
      return this.gd.effects_in_order.filter(e => e.is_grace && mode_gate(e.flags, e.mode_word, -1, false, mask)).map(e => [e.id, int(f(this.weight_factor(e, ng, g) * 1000))]).filter(r => r[1] > 0);
    }
    roll_from_indices(g, j, k) {
      const {
        lo,
        hi
      } = this.gd.rarity_roll_rows[g];
      return int(f(f(lo) + f(f((hi - lo) * (j + k + (j === k ? 10 : 0))) / 100))) & 255;
    }
    legalRolls(g, extra = null) {
      const rolls = new Set();
      for (const grade of new Set([g, extra])) if (grade != null)
        for (let j = 0; j < 46; j++) for (let k = 0; k < 46; k++)
          rolls.add(this.roll_from_indices(grade, j, k));
      return [...rolls].sort((a, b) => a - b);
    }
    // The material can raise the level without updating an untouched slot.
    priorValues(slot, grade, level) {
      const values = new Set();
      for (let l = 1; l < Math.min(level, 200); l++)
        values.add(this.normalize_slot(slot.effect_id, slot.roll, value_level(grade, l))[2]);
      values.delete(slot.value);
      return values;
    }
    valueOptions(name, g, level, extra = null, special = false, ids = null, original = null) {
      const groups = new Map();
      const rolls = this.legalRolls(g, extra);
      const levels = new Set([value_level(g, level)]);
      if (extra != null) levels.add(value_level(extra, level));
      for (const eff of this._scroll_rows) {
        if (eff.name !== name || eff.is_special !== special || ids && !ids.has(eff.id)) continue;
        const add = (roll, raw) => {
          const display = formatValue(eff.value_format, raw);
          const key = eff.color_grade + ":" + raw;
          if (!groups.has(key)) groups.set(key, {color_grade: eff.color_grade,
            display_value: display, raw_value: raw, candidates: []});
          const candidates = groups.get(key).candidates;
          const last = candidates.at(-1);
          if (last?.effect_id !== eff.id || last.roll !== roll) candidates.push({effect_id: eff.id, roll});
        };
        for (const roll of rolls) {
          for (const lv of levels) add(roll, this.normalize_slot(eff.id, roll, lv)[2]);
          if (original?.effect_id === eff.id && original.roll === roll && extra != null)
            for (const raw of this.priorValues(original, extra, level)) add(roll, raw);
        }
      }
      return [...groups.values()].sort((a,b) => a.color_grade - b.color_grade || a.raw_value - b.raw_value);
    }
    roll(g, rng) {
      return this.roll_from_indices(g, rng.index(46), rng.index(46));
    }
    normalize_slot(id, roll, level) {
      // Exported byte zero corresponds to raw_row[6].
      const e = this.effects[id],
        row = this.rows[id],
        r = Math.min(100, roll),
        upper = e.raw_row[26] & 16;
      const base = row.getInt16(2, true),
        lo = row.getInt16(4, true),
        hi = row.getInt16(6, true);
      const scale = f((this.gd.level_curve[level]?.[row.getUint16(0, true)] ?? 0) * f(.001));
      const t = upper ? f((r - 80) / 20) : f(r * f(.01));
      return [e.group_key, e.category, upper && r < 80 ? base : int(f(base + f(scale * f(lo + f((hi - lo) * t)))))];
    }
    _get_fast_candidates(id, g, col, req = null) {
      const key = [id, g, col, req].join(",");
      if (this.pools.has(key)) return this.pools.get(key);
      const {
          school
        } = this.gd.items_by_id[id],
        ng = this.item(id).playthrough,
        out = [];
      for (const e of this._scroll_rows) {
        if (req ? e.is_star !== req[0] || e.is_special !== req[1] : e.is_special) continue;
        if (e.flags & 4 && !(school & 2048) || e.flags & 8 && !(school & 4096) || !this.caps[g][e.category]) continue;
        const weight = this.effect_weight(e, col, ng, g);
        if (weight) out.push({
          ...e,
          effect_id: e.id,
          weight
        });
      }
      this.pools.set(key, out);
      return out;
    }
    candidates(s, reveal, g = s.rarity, stage_req = null) {
      return this._get_fast_candidates(s.item_id, g, this.weight_slot(s.item_id, s.mode, reveal), stage_req);
    }
    get_theoretical_reroll_pool(s, protectedSlots = new Set()) {
      const pool = this.candidates(s, true),
        locked = s.slots.filter(x => x.is_locked),
        total = pool.reduce((a, c) => a + c.weight, 0) || 1;
      const i = s.slots.findIndex((x, i) => !protectedSlots.has(i) && !x.is_locked && x.is_special_slot);
      const ids = new Set(i < 0 ? [] : this._replacement_pool(s, i, [], true, s.rarity)[1].map(([id]) => id));
      const guides = ids.size ? this.candidates(s, true, s.rarity, [false, true]).filter(c => ids.has(c.id)) : [];
      const guideWeight = guides.reduce((a, c) => a + c.weight, 0) || 1;
      return pool.concat(guides).map(c => ({
        effect_id: c.id,
        effect_hex: hex(c.id),
        group_key: c.group_key,
        name: c.name,
        color_grade: c.color_grade,
        category: c.category,
        weight: c.weight,
        base_prob_pct: Number((c.weight * 100 / (c.is_special ? guideWeight : total)).toFixed(3)),
        special: c.is_special,
        star: c.is_star,
        conflicts_with_locked: locked.some(x => this.conflict(x, c))
      })).sort((a, b) => b.star - a.star || b.weight - a.weight || cmp(a.name, b.name) || a.effect_id - b.effect_id);
    }
    conflict(a, b) {
      const [l, h] = this.conflicts(a.group_key),
        [x, y] = this.conflicts(b.group_key);
      return a.group_key === b.group_key || !!(l & x | h & y);
    }
    category_pool(g, used) {
      const pool = [];
      for (const [id, limits, w, hard, key] of this.gd.category_rows) if (used[id] < Math.min(hard, limits[g])) pool.push([id, int(f(w * this.gd.category_count_mults[key][used[id]]))]);
      return pool;
    }
    stage_count(g) {
      return this.gd.rarity_roll_rows[g].count;
    }
    _make_slot(id, roll, g, level, index, extra = 0, slot_flag = 0) {
      const [key, cat, val] = this.normalize_slot(id, roll, value_level(g, level));
      return new SlotState(key, id, val, roll, cat | (index === 0 ? 64 : 0), extra | this.effects[id].raw_row[26] >> 1 & 4, slot_flag);
    }
    stage_generate(item_id, raw, g, level, revision = 2, calamity_extra = false, masterpiece = "auto") {
      revision = revision || 2;
      const ng = this.item(item_id).playthrough,
        seed = assembly_seed(item_id, raw, calamity_extra),
        [mode, terrain] = this.mode_terrain(revision, ng, seed);
      const rng = new Stream(seed & MASK),
        graces = g >= 4 ? this.grace_pool(item_id, g, grace_mask(item_id, seed)) : [];
      const grace = graces.length ? draw_weighted(graces, rng) : null,
        start = Number(grace !== null);
      const {
          count: n,
          trials,
          chance
        } = this.gd.rarity_roll_rows[g],
        stars = new Set();
      let promo = 0;
      for (let i = 0; i < trials; i++) if (rng.index(10000) < int(f(chance * 100))) promo++;
      if (promo && ng >= 3) {
        const order = [0, 1, 2, 3, 4, 5, 6];
        for (let i = 0; i < 7; i++) {
          const j = rng.index(7);
          [order[i], order[j]] = [order[j], order[i]];
        }
        for (const i of order.filter(i => i >= start && i < n).slice(0, promo)) stars.add(i - start);
      }
      const slots = [],
        caps = this.capacities(g),
        prior = [];
      // Occupied Grace slots consume no random effect or roll draws.
      for (let i = 0; i < n - start; i++) {
        const reqSpecial = item_id === CALAMITY && i === 1;
        const select = star => this._get_fast_candidates(item_id, g, 59, [star, reqSpecial]).filter(c => caps[c.category] > 0 && !prior.some(p => this.conflict(p, c))).map(c => [c.id, c.weight]);
        let pool = select(stars.has(i));
        if (!pool.length && stars.has(i)) pool = select(false);
        if (!pool.length) throw Error("初始生成槽位 " + i + " 词条池为空");
        const id = draw_weighted(pool, rng),
          roll = this.roll(g, rng),
          e = this.effects[id];
        prior.push(e);
        caps[e.category]--;
        slots.push(this._make_slot(id, roll, g, level, i, 0, Number(reqSpecial)));
      }
      const eligible = g === 3 || (g === 4 && revision > 1 && start);
      if (!["auto", "yes", "no"].includes(masterpiece) || (masterpiece === "yes" && !eligible))
        throw Error("未完成的杰作仅适用于 R3 或 DLC2 的 R4 绘卷。");
      if (eligible && masterpiece === "auto") {
        const threshold = int(f(f(this.param(0xd254) * f(.01)) * 10000));
        masterpiece = rng.index(10000) < threshold ? "yes" : "no";
      }
      if (masterpiece === "yes") slots.push(this._make_slot(1, 0, g, level, slots.length, 128));
      else if (start) slots.push(this._make_slot(grace, 0, g, level, slots.length, 2));
      return new ScrollState({
        item_id,
        seed,
        rarity: g,
        level,
        revision,
        mode,
        counter: 0,
        pity: 0,
        attempts: this.attempts(revision, seed),
        flags: 0,
        slots,
        calamity_extra,
        terrain
      });
    }
    _replacement_pool(s, target, prior, reveal, g, allow_special = true) {
      const caps = this.capacities(g),
        used = Array(32).fill(0),
        groups = new Set(prior);
      s.slots.forEach((slot, i) => {
        if (i === target) return;
        groups.add(slot.group_key);
        if (!(slot.eff_flags & 3)) {
          used[slot.category]++;
          caps[slot.category]--;
        }
      });
      let lo = 0,
        hi = 0;
      for (const key of groups) {
        const [l, h] = this.conflicts(key);
        lo |= l;
        hi |= h;
      }
      const old = s.slots[target]?.effect_id,
        pool = [];
      const req = allow_special && s.slots[target]?.is_special_slot ? [false, true] : null;
      for (const c of this.candidates(s, reveal, g, req)) if (c.id !== old && caps[c.category] > 0 && !groups.has(c.group_key) && !(lo & c.conflict_lo) && !(hi & c.conflict_hi)) pool.push([c.id, c.weight]);
      return [target < s.slots.length && this.category_pool(g, used).length > 0, pool];
    }
    replace_slot(s, target, counter, prior, reveal, g = s.rarity, allow_special = true) {
      const [, rng] = reroll_seed(s.seed, g, target, counter, s.slots.map(x => [x.effect_id, x.roll]));
      const [category, pool] = this._replacement_pool(s, target, prior, reveal, g, allow_special);
      if (category) rng.high_word();
      return this._make_slot(draw_weighted(pool, rng), this.roll(g, rng), g, s.level, target, 0, s.slots[target]?.slot_flag ?? 0);
    }
    _alternatives(s, counter, first, reveal = true) {
      const masterpiece = first && s.slots.some(x => x.is_placeholder);
      const prior = [],
        offers = [];
      for (const [i, x] of s.slots.entries()) {
        if (x.is_locked || x.is_grace || x.is_placeholder) continue;
        const cand = this.replace_slot(s, i, counter, prior, reveal, s.rarity, !first || masterpiece);
        if (first && cand.is_star && !(masterpiece && x.is_star)) return [[i, cand]];
        offers.push([i, cand]);
        prior.push(cand.group_key);
      }
      return first ? [] : offers;
    }
    finalize_first_clear(s) {
      if (s.rarity !== 4) return s;
      const slots = s.slots.slice();
      for (const [i, x] of this._alternatives(s, 0, true)) slots[i] = x;
      if (slots.length < 6 && slots.some(x => x.is_placeholder)) {
        const tmp = s.with({slots, rarity: 5});
        const prior = this._alternatives(tmp, 0, false, false).map(([, x]) => x.group_key);
        const added = this.replace_slot(tmp, slots.length, 0, prior, false);
        const at = slots.findIndex(x => x.is_placeholder);
        slots.splice(at < 0 ? slots.length : at, 0, added);
      }
      return s.with({
        slots
      });
    }
    finishing_eligible(s) {
      return !(s.flags & 0x10000000) && s.slots.some(x => x.is_placeholder);
    }
    painting_eligible(s) {
      if (s.rarity === 4 && s.slots.some(x => x.is_placeholder)) return false;
      return s.slots.length < 7 && !(s.flags & 0x20000000) && s.slots.length < this.stage_count(s.rarity) + Number(s.rarity >= 4);
    }
    ticket(seed, pity, keys) {
      const [base, step, cap] = keys.map(k => f(this.param(k) * f(.01)));
      const threshold = int(f(10000 * Math.min(cap, f(base + f(f(pity) * step)))));
      const rng = new Stream(seed);
      for (let i = 0; i < pity; i++) rng.high_word();
      return {
        draw: rng.index(10000),
        threshold,
        state: rng.state
      };
    }
    painting_ticket(seed, pity) {
      return this.ticket(~(seed & MASK), pity, [0xd56f, 0xaa65, 0x3472]);
    }
    finishing_touches_ticket(seed, pity) {
      return this.ticket(seed & MASK, Math.max(0, Math.min(100, pity)), [0x60cb, 0x32e1, 0x3534]);
    }
    finishing_blocked(s) {
      if (s.rarity !== 4 || s.revision <= 1 || this.item(s.item_id).playthrough > 2) return false;
      const pity = s.slots.find(x => x.is_placeholder).roll;
      const {draw, threshold} = this.finishing_touches_ticket(s.seed, pity);
      return draw < threshold && !this.grace_pool(s.item_id, 5, grace_mask(s.item_id, s.seed)).length;
    }
    apply_finishing_touches(s) {
      const slots = s.slots.slice(),
        i = slots.findIndex(x => x.is_placeholder);
      if (i < 0 || s.flags & 0x10000000) return [s, {
        eligible: false,
        success: false
      }];
      const {
        draw,
        threshold
      } = this.finishing_touches_ticket(s.seed, slots[i].roll);
      const info = {
        eligible: true,
        success: draw < threshold,
        draw,
        threshold
      };
      if (!info.success) {
        info.next_pity = Math.min(255, slots[i].roll + 1);
        slots[i] = SlotState.from_dict({
          ...slots[i],
          roll: info.next_pity
        });
        return [s.with({
          slots
        }), info];
      }
      const rarity = Math.min(s.rarity + 1, s.revision > 1 ? 5 : 4),
        d = s.seed & MASK;
      const pool = this.grace_pool(s.item_id, rarity, grace_mask(s.item_id, s.seed));
      if (!pool.length) throw Error(`缺少 R${rarity} 恩宠数据，无法推算点睛后的状态。`);
      const grace_id = draw_weighted(pool, new Stream(d)),
        eff = this.effects[grace_id];
      slots.splice(i, 1);
      slots.push(this._make_slot(grace_id, 0, rarity, s.level, slots.length, 130));
      if (rarity >= 5) {
        const rng = new Stream((5 + d << 16) + 5 + (d >>> 16));
        slots.forEach((x, j) => {
          if (x.is_grace || x.effect_id === 0xffffffff) return;
          const roll = this.roll(5, rng);
          if (roll > x.roll) slots[j] = SlotState.from_dict({
            ...x,
            roll,
            value: this.normalize_slot(x.effect_id, roll, value_level(5, s.level))[2]
          });
        });
      }
      return [s.with({
        slots,
        rarity,
        flags: (s.flags | 0x10000000) >>> 0
      }), {
        ...info,
        new_rarity: rarity,
        grace_id,
        grace_name: eff.name
      }];
    }
    predict_round_fast(s, preserved = false) {
      const choices = this._alternatives(s, s.counter, false),
        hasFT = this.finishing_eligible(s),
        eligible = !hasFT && this.painting_eligible(s);
      const {
        draw,
        threshold
      } = eligible ? this.painting_ticket(s.seed, s.pity) : {
        draw: 0,
        threshold: 0
      };
      const success = eligible && draw < threshold,
        counter = s.counter + 1 & 65535;
      if (hasFT && this.finishing_blocked(s)) return [choices, false, 0, 0, []];
      const branches = [[null, null], ...choices].map(([choice, replacement]) => {
        const slots = s.slots.slice();
        if (choice !== null) slots[choice] = replacement;
        const next = s.with({
          slots,
          counter,
          attempts: preserved ? s.attempts : Math.max(0, s.attempts - 1)
        });
        if (hasFT) {
          const [state, info] = this.apply_finishing_touches(next);
          return [choice, state, null, info];
        }
        let added = null;
        if (success) {
          added = this.replace_slot(next, slots.length, counter, [], false);
          slots.splice(insertAt(slots), 0, added);
          next.flags = (s.flags | 0x20000000) >>> 0;
        } else if (eligible) next.pity = Math.min(255, s.pity + 1);
        return [choice, next, added];
      });
      return [choices, success, draw, threshold, branches];
    }
    predict_round(s, pres = 0) {
      const attempt_preserved = preserve_attempt(s.seed, s.counter, pres);
      const [choices, success,,, paths] = this.predict_round_fast(s, attempt_preserved),
        next = paths[0]?.[1] ?? s.with({
          counter: s.counter + 1 & 65535,
          attempts: attempt_preserved ? s.attempts : Math.max(0, s.attempts - 1)
        });
      const {
        draw,
        threshold
      } = this.painting_ticket(s.seed, s.pity);
      let ft = paths[0]?.[3];
      if (!paths.length) ft = {...this.finishing_touches_ticket(s.seed, s.slots.find(x => x.is_placeholder).roll), success: true};
      const finishing_touches = ft ? {
        eligible: true,
        pity: s.slots.find(x => x.is_placeholder).roll,
        draw: ft.draw,
        threshold: ft.threshold,
        success: ft.success
      } : {eligible: false};
      if (!paths.length) finishing_touches.error = "缺少 R5 恩宠数据，无法推算点睛后的状态。";
      return {
        counter: s.counter,
        next_counter: next.counter,
        attempts: s.attempts,
        attempt_preserved,
        remaining_attempts: next.attempts,
        rerolls: choices.map(([i, x]) => x.to_dict(i, this)),
        painting: {
          eligible: !ft && this.painting_eligible(s),
          draw,
          threshold,
          success,
          next_pity: next.pity
        },
        finishing_touches,
        branches: paths.map(([choice, state, added, finishing_touches_result = null]) => ({
          finishing_touches_result,
          choice,
          action_label: actionLabel(choice),
          painting_effect: added ? added.to_dict(state.slots.indexOf(added), this) : null,
          next_state: state.to_dict(this)
        }))
      };
    }
    parse_record_bytes(raw) {
      if (raw.length !== 232) throw Error("Record 字节长度必须为 232 (0xE8)，实际为 " + raw.length);
      const view = new DataView(raw.buffer, raw.byteOffset, raw.length),
        u16 = i => view.getUint16(i, true),
        u32 = i => view.getUint32(i, true);
      const item_id = u16(0),
        seed = u32(32),
        revision = raw[15] || 2,
        slots = [];
      const [mode, terrain] = this.mode_terrain(revision, this.item(item_id).playthrough, seed);
      for (let i = 52; i < 220; i += 24) {
        if (u32(i + 4) === 0xffffffff && !u16(i)) continue;
        slots.push(new SlotState(u16(i), u32(i + 4), view.getInt32(i + 8, true), raw[i + 12], raw[i + 13], raw[i + 14], u32(i + 20)));
      }
      return new ScrollState({
        item_id,
        seed,
        revision,
        slots,
        mode,
        terrain,
        level: u16(6),
        counter: u16(12),
        flags: u32(24),
        rarity: raw[48],
        pity: raw[50],
        attempts: raw[51],
        calamity_extra: !!(seed & 0x20000000)
      });
    }
    parse_record_hex(str) {
      const h = str.replace(/\s/g, "");
      if (h.length % 2 || /[^a-f0-9]/i.test(h)) throw Error("Record 十六进制格式错误");
      return this.parse_record_bytes(Uint8Array.from(h.match(/../g) || [], x => parseInt(x, 16)));
    }
  }
  globalThis.Nioh3 = {
    Stream,
    SlotState,
    ScrollState,
    ScrollEngine,
    hex,
    cmp,
    actionLabel,
    insertAt,
    value_level, formatValue, parseValue, valueColors,
    assembly_seed,
    seed_mask,
    grace_mask,
    mode_gate,
    draw_weighted,
    reroll_seed,
    preserve_attempt
  };
})();
