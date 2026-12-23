(() => {
  "use strict";

  const {
    Stream,
    SlotState,
    reroll_seed,
    insertAt,
    elapsed
  } = Nioh3;
  const clean = v => String(v || "").trim();
  const same = (a, b) => a === b || a.group_key === b.group_key && a.key_tuple().every((v, i) => v === b.key_tuple()[i]);
  function number(raw, label, low, high) {
    if (raw == null || String(raw).trim() === "") return null;
    if (/^[+-]?\d+$/.test(String(raw).trim()) && +raw >= low && +raw <= high) return +raw;
    throw Error(label + "需填写 " + low + "～" + high + " 的整数。");
  }
  function parseRows(e, base, rows, origin) {
    const g = base.rarity;
    if (![3, 4, 5].includes(g) || !base.slots.length || base.slots.length > 7) throw Error("请先载入有效的绘卷。");
    if (!Array.isArray(rows) || rows.length > 7 || rows.some(x => !x || typeof x !== "object" || Array.isArray(x))) throw Error("请按顺序填写绘卷槽位。");
    const order = base.slots.map((_, i) => i);
    const transfer = origin === "transfer";
    // PS rows always use the visible six-slot R5 layout. -1 represents
    // the unknown extra slot, distinct from a subsequent R5 painting.
    if (transfer) order.splice(4, 0, -1);
    const visible = order.map((_, i) => i);
    if (rows.length === order.length + 1 && e.painting_eligible(base)) {
      const at = transfer ? 5 : insertAt(base.slots);
      order.splice(at, 0, null);
      visible.splice(at, 0, null);
    }
    if (rows.some(r => !("base_index" in r))) throw Error("'base_index'");
    if (rows.length !== order.length || rows.some((r, i) => r.base_index !== visible[i])) throw Error("请按初始槽位顺序填写，添画只能在恩宠前新增一次。");
    const normalByName = new Map(),
      specialByName = new Map(),
      observed = new Map(),
      all = new Set();
    for (const c of e._scroll_rows) if (c.is_special) {
      if (!specialByName.has(c.name)) specialByName.set(c.name, new Set());
      specialByName.get(c.name).add(c.id);
    }
    for (const reveal of [true, false]) for (const c of e.candidates(base, reveal)) {
      if (!normalByName.has(c.name)) normalByName.set(c.name, new Set());
      normalByName.get(c.name).add(c.id);
    }
    for (let j = 0; j < 46; j++) for (let k = 0; k < 46; k++) all.add(e.roll_from_indices(g, j, k));
    const rolls = [...all].sort((a, b) => a - b);
    const oldGrade = transfer ? 4 : origin === "finish" && g === 4 ? 3 : null;
    const inherited = new Set(rolls);
    if (oldGrade) {
      for (let j = 0; j < 46; j++) for (let k = 0; k < 46; k++)
        inherited.add(e.roll_from_indices(oldGrade, j, k));
    }
    const options = rows.map((row, i) => {
      const original = base.slots[order[i]],
        initial = original?.to_dict(i, e),
        label = "槽位 " + (i + 1);
      const name = clean(row.effect_name),
        cand = clean(row.cand_name);
      const value = number(row.value, label + " 当前数值", -999999, 999999),
        cv = number(row.cand_value, label + " 候选数值", -999999, 999999);
      if (original && !initial.rerollable) {
        if (cand || cv !== null || name && name !== initial.name || value !== null && value !== original.value) throw Error(label + " 是固定槽，请核对绘卷参数。");
        return [[original]];
      }
      if (!cand && (!observed.size || cv !== null)) throw Error(label + " 请填写本轮候选词条。");
      const names = initial?.special_slot ? specialByName : normalByName;
      if (cand && !names.has(cand)) throw Error(label + " 候选词条不在该绘卷词条池中，请从列表选择。");
      observed.set(i, [names.get(cand), cv]);
      const sameName = original && initial.name === name,
        invalid = label + " 当前数值不符，请核对或留空。";
      if (sameName && value === null && !row.retry_same) return [[original]];
      if (!sameName && !names.has(name)) throw Error(label + " 当前词条无效，请从列表选择。");
      const ids = new Set(names.get(name));
      if (sameName) ids.add(original.effect_id);
      const variants = [];
      for (const id of [...ids].sort((a, b) => a - b)) {
        const slots = [];
        for (const roll of order[i] !== null && oldGrade ? inherited : rolls) {
          let x = e._make_slot(id, roll, g, base.level, i, 0, original?.slot_flag ?? 0);
          if (original?.effect_id === id) x = SlotState.from_dict({
            ...original,
            value: x.value,
            roll
          });
          if (value === null || value === x.value) slots.push(x);
        }
        if (slots.length) variants.push(slots);
      }
      if (!variants.length) throw Error(invalid);
      return variants;
    });
    if (!observed.size) throw Error("这张绘卷没有可洗槽位。");
    const conflict = (a, b) => !a.is_grace && !b.is_grace && !a.is_placeholder && !b.is_placeholder && e.conflict(a, b);
    options.forEach((variants, i) => {
      for (let j = 0; j < i; j++) if (variants.every(([a]) => options[j].every(([b]) => conflict(a, b)))) throw Error("槽位 " + (i + 1) + " 当前词条与槽位 " + (j + 1) + " 重复或互斥，请核对。");
    });
    return {
      options,
      observed,
      normalByName, specialByName,
      order
    };
  }
  // Invert the exact f32 ticket intervals only while the previous groups are known.
  function offerFilters(e, state, observed) {
    const prior = [],
      filters = [];
    for (const [i, [ids]] of observed) {
      if (!ids) break;
      const [category, pool] = e._replacement_pool(state, i, prior, true, state.rarity);
      const total = pool.reduce((n, x) => n + x[1], 1),
        allowed = new Uint8Array(65536),
        groups = new Set();
      function lower(ticket) {
        let lo = 0,
          hi = 65536;
        while (lo < hi) {
          const mid = lo + hi >> 1;
          if (Stream.index_from_word(mid, total) < ticket) lo = mid + 1;else hi = mid;
        }
        return lo;
      }
      let start = 0;
      pool.forEach(([id, w], pos) => {
        const end = start + w + Number(!pos);
        if (ids.has(id)) {
          allowed.fill(1, lower(start), lower(end));
          groups.add(e.effects[id].group_key);
        }
        start = end;
      });
      if (!groups.size) return [];
      filters.push({
        i,
        category,
        allowed
      });
      if (groups.size !== 1) break;
      prior.push(...groups);
    }
    return filters;
  }
  function* product(arrays, i = 0, path = []) {
    if (i === arrays.length) {
      yield path.slice();
      return;
    }
    for (const x of arrays[i]) {
      path[i] = x;
      yield* product(arrays, i + 1, path);
    }
  }
  function inferCounter(e, base, rows, maxCounter = 100, followup = null, ps = null) {
    const start = performance.now(),
      limit = number(maxCounter, "最大洗练次数", 0, 65535);
    if (limit === null) throw Error("请填写最大洗练次数。");
    const {
        options,
        observed,
        normalByName, specialByName,
        order
      } = parseRows(e, base, rows, ps?.origin),
      added = order.includes(null),
      nextNames = new Map();
    let painting = "";
    if (followup != null) {
      if (!Array.isArray(followup.names)) throw Error("请填写下一轮候选。");
      painting = clean(followup.painting);
      if (painting && (added || !e.painting_eligible(base))) throw Error("这张绘卷不能再次添画。");
      const nextOrder = [...order];
      if (painting && !normalByName.has(painting)) throw Error("请从列表中选择实际添画的词条。");
      let indices = [...observed.keys()];
      if (painting) {
        const at = insertAt(base.slots);
        nextOrder.splice(at, 0, null);
        indices = indices.map(i => i + Number(i >= at)).concat(at).sort((a, b) => a - b);
      }
      if (indices.length !== followup.names.length) throw Error("下一轮槽位数量不符，请检查是否触发添画。");
      indices.forEach((i, j) => {
        const name = clean(followup.names[j]);
        const valid = base.slots[nextOrder[i]]?.is_special_slot ? specialByName : normalByName;
        if (name && !valid.has(name)) throw Error("下一轮槽位 " + (i + 1) + " 候选无效，请从列表选择。");
        if (name) nextNames.set(i, name);
      });
      if (!nextNames.size) throw Error("请至少填写一个下一轮候选。");
    }
    // A transfer may have inherited changed slots before the current
    // counter began. Do not infer a minimum from those replacements.
    const counted = i => order[i] !== null && ps?.origin !== "transfer";
    const minimum = Math.max(+added, options.filter((v, i) => counted(i) && !v.some(xs => xs.some(x => same(x, base.slots[order[i]])))).length);
    const combos = options.reduce((a, v) => a * v.reduce((n, x) => n + x.length, 0), 1);
    if (combos * (limit + 1) > 40000000 || combos > 1000000) throw Error("组合过多，请缩小最大洗练次数；确定同名槽位未洗过时，可关闭同名重算。");
    const changes = slots => slots.filter((x, i) => counted(i) && !same(x, base.slots[order[i]])).length;
    // Equal weighted sums can diverge on a successful R5 boost, as it
    // takes the maximum separately for each individual slot.
    const split = ps?.rounds.some(r => r.finish === "success");
    const results = new Map();
    let checks = 0;
    for (const variant of product(options)) {
      const template = base.with({
        slots: variant.map(v => v[0]),
        flags: (base.flags | (added ? 0x20000000 : 0)) >>> 0
      });
      const filters = offerFilters(e, template, observed);
      if (!filters.length) continue;
      const sums = new Map(),
        collisions = new Map(), alternatives = new Map();
      for (let slots of product(variant)) {
        const key = slots.reduce((n, x) => n + Math.imul(x.effect_id, Math.min(100, x.roll)), 0) >>> 0;
        if (sums.has(key)) {
          if (split) {
            if (!alternatives.has(key)) alternatives.set(key, []);
            alternatives.get(key).push(slots);
            continue;
          }
          const old = sums.get(key);
          if (changes(slots) < changes(old)) {
            sums.set(key, slots);
            slots = old;
          }
          collisions.set(key, Math.min(collisions.get(key) ?? 8, changes(slots)));
        } else sums.set(key, slots);
      }
      for (let counter = minimum; counter <= limit; counter++) {
        let hits = sums.keys();
        for (const {
          i,
          category,
          allowed
        } of filters) {
          const [, rng] = reroll_seed(base.seed, base.rarity, i, counter, []);
          if (category) rng.high_word();
          rng.high_word();
          let a = 1;
          for (let j = 0; j < rng.draws; j++) a = Math.imul(a, 69069);
          const pass = [];
          for (const k of hits) if (allowed[Math.imul(a, k) + rng.state >>> 16]) pass.push(k);
          hits = pass;
          if (!hits.length) break;
        }
        for (const key of hits) for (const slots of alternatives.has(key)
          ? [sums.get(key), ...alternatives.get(key)] : [sums.get(key)]) {
          if (counter < base.slots.length && changes(slots) > counter) continue;
          let state = template.with({
            counter,
            slots
          });
          if (++checks > 30000) throw Error("符合条件的组合过多，请多填几个候选词条或缩小次数范围。");
          if (e._alternatives(state, counter, false).some(([i, x]) => {
            const [ids, v] = observed.get(i);
            return ids && !ids.has(x.effect_id) || v !== null && x.value !== v;
          })) continue;
          if (nextNames.size) {
            // Apply the observed event without assuming an unknown pity value.
            state = state.with({
              counter: counter + 1 & 65535
            });
            if (painting) {
              const slot = e.replace_slot(state, slots.length, state.counter, [], false);
              if (e.effects[slot.effect_id].name !== painting) continue;
              const after = slots.slice();
              after.splice(insertAt(slots), 0, slot);
              state = state.with({
                slots: after,
                flags: (state.flags | 0x20000000) >>> 0
              });
            }
            if (e._alternatives(state, state.counter, false).some(([i, x]) => nextNames.has(i) && e.effects[x.effect_id].name !== nextNames.get(i))) continue;
          }
          if (ps) {
            state = Nioh3.replayPS(e, state, ps.rounds);
            if (!state) continue;
          }
          if (!results.has(counter)) {
            if (results.size >= 500) throw Error("匹配超过 500 个次数，请多填几个候选词条或缩小次数范围。");
            results.set(counter, {
              counter: state.counter,
              original_counter: counter,
              state: state.to_dict(e),
              sums: new Set(),
              variants: 0,
              ambiguous: false
            });
          }
          const result = results.get(counter);
          result.sums.add(key);
          result.variants++;
          result.ambiguous = result.ambiguous || result.variants > 1 || collisions.get(key) <= counter;
        }
      }
    }
    const matches = [...results.values()].sort((a, b) => a.original_counter - b.original_counter).map(({
      sums,
      ...r
    }) => ({
      ...r,
      distinct_S: sums.size
    }));
    return {
      matches,
      combos,
      counters_checked: limit + 1,
      elapsed_ms: elapsed(start)
    };
  }
  Nioh3.inferCounter = inferCounter;
})();
