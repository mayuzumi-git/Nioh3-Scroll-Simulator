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
  const PLACEHOLDER_NAME = "未完成的杰作";
  function graceMap(e) {
    const map = new Map();
    for (const c of e.gd.effects_in_order) if (c.is_grace) map.set(c.name, c);
    return map;
  }
  function isEmptyRow(r) {
    return !clean(r.effect_name) && !clean(r.cand_name) &&
      (r.value == null || clean(r.value) === "") && (r.cand_value == null || clean(r.cand_value) === "");
  }
  function parseRows(e, base, rawRows, origin, flexible = false, mode = "manual", fixedSlots = null) {
    const g = base.rarity;
    if (![3, 4, 5].includes(g) || !base.slots.length || base.slots.length > 7) throw Error("请先载入有效的绘卷。");
    if (!Array.isArray(rawRows) || rawRows.length > 7 || rawRows.some(x => !x || typeof x !== "object" || Array.isArray(x))) throw Error("请按顺序填写绘卷槽位。");
    const transfer = origin === "transfer";
    const graces = graceMap(e);
    const useFlexible = !!(origin && (flexible || (rawRows.length > 0 && rawRows.some(r => !("base_index" in r)))));
    let rows = rawRows;
    let order;
    let kinds = null;
    if (useFlexible) {
      let end = rawRows.length;
      while (end > 1 && isEmptyRow(rawRows[end - 1])) end--;
      rows = rawRows.slice(0, end);
      if (rows.length < 2) throw Error("请按实机填写槽位 2 起的词条。");
      kinds = rows.map((row, i) => {
        if (i === 0) return "fixed";
        const name = clean(row.effect_name);
        if (!name) throw Error("槽位 " + (i + 1) + " 当前词条不能为空，请按顺序填写；多余槽位请留空在末尾。");
        if (graces.has(name)) return "grace";
        if (name === PLACEHOLDER_NAME) return "placeholder";
        return "normal";
      });
      const graceIdxs = kinds.map((k, i) => k === "grace" ? i : -1).filter(i => i >= 0);
      const phIdxs = kinds.map((k, i) => k === "placeholder" ? i : -1).filter(i => i >= 0);
      if (graceIdxs.length > 1) throw Error("一张绘卷最多只能有一个恩宠槽位，请核对。");
      if (phIdxs.length > 1) throw Error("一张绘卷最多只能有一个「未完成的杰作」槽位，请核对。");
      if (graceIdxs.length && phIdxs.length) throw Error("「未完成的杰作」与恩宠不能同时存在，请核对。");
      const baseGraceIdx = base.slots.findIndex(s => s.is_grace);
      const basePhIdx = base.slots.findIndex(s => s.is_placeholder);
      const baseNormal = base.slots.map((s, i) => !s.is_grace && !s.is_placeholder ? i : -1).filter(i => i >= 0);
      const userNormal = kinds.map((k, i) => k === "fixed" || k === "normal" ? i : -1).filter(i => i >= 0);
      if (basePhIdx >= 0 && !phIdxs.length) {
        if (g === 4 && (rows.length === 7 || graceIdxs.length))
          throw Error("当前载入的是尚未点睛的 R4 杰作卷。若已升至 R5 神宝，请先在顶部将「稀有度」设为 R5 神宝并重新载入；若该 R4 卷原本就带恩宠，请将「掉落时的未完成杰作」选为「无未完成的杰作」并重新载入。");
        throw Error("当前载入的绘卷带有「未完成的杰作」，请在对应槽位选择「未完成的杰作」。");
      }
      if (basePhIdx < 0 && phIdxs.length)
        throw Error("当前来源不含「未完成的杰作」。若实机仍带有未完成的杰作，请在顶部选择 R3/R4 及「有未完成的杰作」并重新载入。");
      if (baseGraceIdx >= 0 && !graceIdxs.length)
        throw Error("请填写该绘卷的恩宠槽位（在对应槽位选择实机恩宠）。");
      if (baseGraceIdx < 0 && graceIdxs.length) {
        if (g === 3) throw Error("R3 绘卷不会拥有恩宠。若已升阶至 R4/R5，请先在顶部切换为当前稀有度并重新载入。");
        throw Error("当前来源不含恩宠槽位，请核对稀有度与绘卷类型。");
      }
      const extraNormal = userNormal.length - baseNormal.length;
      if (transfer) {
        if (baseNormal.length !== 4 || extraNormal < 0 || extraNormal > g - 3)
          throw Error("槽位数量不符：合轴来源应为 5～" + (g + 2) + " 条词条，实际填写了 " + rows.length + " 条。");
      } else {
        const canPaint = e.painting_eligible(base);
        if (extraNormal !== 0 && !(extraNormal === 1 && canPaint)) {
          if (g < 5 && rows.length === 7)
            throw Error("R" + g + " 绘卷最多 " + (g === 3 ? 5 : 6) + " 条词条。若已升阶至 R5 神宝，请先在顶部将「稀有度」设为 R5 神宝并重新载入。");
          const minSlots = base.slots.length;
          const maxSlots = minSlots + Number(canPaint);
          throw Error("槽位数量不符：当前来源应为 " + (minSlots === maxSlots ? minSlots : minSlots + "～" + maxSlots) + " 条词条，实际填写了 " + rows.length + " 条。");
        }
      }
      let normalPos = 0;
      order = kinds.map(k => {
        if (k === "grace") return baseGraceIdx;
        if (k === "placeholder") return basePhIdx;
        const pos = normalPos++;
        if (pos < baseNormal.length) return baseNormal[pos];
        if (transfer && g === 5 && pos === baseNormal.length) return -1;
        return null;
      });
    } else {
      order = base.slots.map((_, i) => i);
      // -1 is the R5 transfer slot. A later painting uses null at either grade.
      if (transfer && g === 5 && rows.length >= 6) order.splice(4, 0, -1);
      const visible = order.map((_, i) => i);
      if (rows.length === order.length + 1 && e.painting_eligible(base)) {
        const at = transfer && g === 5 ? 5 : insertAt(base.slots);
        order.splice(at, 0, null);
        visible.splice(at, 0, null);
      }
      if (rows.some(r => !("base_index" in r))) throw Error("'base_index'");
      if (rows.length !== order.length || rows.some((r, i) => r.base_index !== visible[i])) throw Error("请按初始槽位顺序填写，添画只能在恩宠前新增一次。");
    }
    const normalByName = new Map(),
      specialByName = new Map(),
      observed = new Map(),
      optional = new Set(), locked = new Set();
    for (const c of e._scroll_rows) if (c.is_special) {
      if (!specialByName.has(c.name)) specialByName.set(c.name, new Set());
      specialByName.get(c.name).add(c.id);
    }
    for (const reveal of [true, false]) for (const c of e.candidates(base, reveal)) {
      if (!normalByName.has(c.name)) normalByName.set(c.name, new Set());
      normalByName.get(c.name).add(c.id);
    }
    const rolls = e.legalRolls(g);
    const oldGrade = transfer ? g - 1 : origin === "finish" && g === 4 ? 3 : null;
    const inherited = oldGrade ? e.legalRolls(g, oldGrade) : rolls;
    const options = rows.map((row, i) => {
      const idx = order[i],
        original = idx !== null && idx >= 0 ? base.slots[idx] : undefined,
        initial = original?.to_dict(i, e),
        label = "槽位 " + (i + 1);
      const name = clean(row.effect_name),
        cand = clean(row.cand_name);
      const value = origin ? row.value ?? null : number(row.value, label + " 当前数值", -999999, 999999),
        cv = number(row.cand_value, label + " 候选数值", -999999, 999999);
      if (kinds && kinds[i] === "grace") {
        if (cand || cv !== null) throw Error(label + " 是恩宠，不能填写候选词条。");
        const eff = graces.get(name);
        if (original && original.is_grace && original.effect_id === eff.id) return [[original]];
        return [[e._make_slot(eff.id, 0, g, base.level, i, original?.is_grace ? original.eff_flags : 2)]];
      }
      if (kinds && kinds[i] === "placeholder") {
        if (cand || cv !== null) throw Error(label + " 是未完成的杰作，不能填写候选词条。");
        return [[original]];
      }
      if (i === 0 && fixedSlots) {
        if (cand || cv !== null) throw Error("槽位 1 是固定槽，不能填写候选词条。");
        return fixedSlots;
      }
      if (original && !initial.rerollable) {
        if (cand || cv !== null || name && name !== initial.name || value !== null && value !== original.value) throw Error(label + " 是固定槽，请核对绘卷参数。");
        return [[original]];
      }
      if (!cand && (!observed.size || cv !== null)) throw Error(label + " 请填写本轮候选词条。");
      const names = initial?.special_slot ? specialByName : normalByName;
      if (cand && !names.has(cand)) throw Error(label + " 候选词条不在该绘卷词条池中，请从列表选择。");
      observed.set(i, [names.get(cand), cv]);
      const sameName = original && initial.name === name,
        invalid = label + " 当前数值或颜色不符，请核对或留空。";
      const color = number(row.color_grade, label + " 颜色品级", 0, 5);
      function accepts(x) {
        const eff = e.effects[x.effect_id];
        if (color !== null && color !== eff.color_grade) return false;
        if (value == null || value === "") return true;
        if (typeof value === "number") return value === x.value;
        const option = {color_grade: eff.color_grade, raw_value: x.value,
          display_value: Nioh3.formatValue(eff.value_format, x.value)};
        return (Array.isArray(value) ? value : [value]).some(v =>
          v && typeof v === "object" ? v.raw_value === x.value &&
            (v.color_grade == null || v.color_grade === eff.color_grade) :
            Nioh3.parseValue(v, [option]).length);
      }
      if (sameName && !row.retry_same && accepts(original) && (origin || value === null)) {
        if (mode === "manual") {
          locked.add(i);
          return [[original]];
        }
        if (mode === "auto") optional.add(i);
      }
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
          if (accepts(x)) slots.push(x);
          else if (transfer && idx !== null) {
            const oldValue = e.normalize_slot(id, roll, Nioh3.value_level(oldGrade, base.level))[2];
            if (oldValue !== x.value) {
              const kept = SlotState.from_dict({...x, value: oldValue});
              if (accepts(kept)) slots.push(kept);
            }
          }
        }
        if (sameName && original.effect_id === id && accepts(original) && !slots.some(x => same(x, original)))
          slots.unshift(original);
        if (transfer && sameName && original.effect_id === id && !accepts(original)) {
          for (const raw of e.priorValues(original, oldGrade, base.level)) {
            const kept = SlotState.from_dict({...original, value:raw});
            if (accepts(kept) && !slots.some(x => same(x, kept))) slots.unshift(kept);
          }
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
      options, optional, locked,
      observed,
      normalByName, specialByName,
      order
    };
  }
  // Invert the exact f32 ticket intervals only while the previous groups are known.
  function offerFilters(e, state, observed, specialRules) {
    const prior = [],
      filters = [];
    for (const [i, [ids]] of observed) {
      if (!ids) break;
      const [category, pool] = e._replacement_pool(state, i, prior, specialRules, state.rarity);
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
  function inferCounter(e, base, rows, maxCounter = 100, followup = null, ps = null, specialRules = ps?.special_rules ?? true) {
    const start = performance.now(),
      limit = number(maxCounter, "最大洗练次数", 0, 65535);
    if (limit === null) throw Error("请填写最大洗练次数。");
    const {
        options, optional,
        observed,
        normalByName, specialByName,
        order
      } = ps?.parsed || parseRows(e, base, rows, ps?.origin, !!ps?.flexible, ps?.mode),
      added = order.includes(null),
      nextNames = new Map();
    let painting = "";
    if (followup != null) {
      if (!Array.isArray(followup.names)) throw Error("请填写下一轮候选。");
      painting = clean(followup.painting);
      if (painting && (added || e.finishing_eligible(base) || !e.painting_eligible(base))) throw Error("这张绘卷不能再次添画。");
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
    // Grace and placeholder slots are never rerolled, so exclude them too.
    // The original generation may differ in every slot. A discrepancy
    // against that preview is not evidence of a reroll after correction.
    const counted = i => !ps?.corrected && order[i] !== null && order[i] >= 0 && ps?.origin !== "transfer" &&
      !base.slots[order[i]].is_grace && !base.slots[order[i]].is_placeholder;
    const minimum = Math.max(+added, options.filter((v, i) => counted(i) && !v.some(xs => xs.some(x => same(x, base.slots[order[i]])))).length);
    const combos = options.reduce((a, v) => a * v.reduce((n, x) => n + x.length, 0), 1);
    const layer = ps?.layer;
    const split = e.finishing_eligible(base) && (nextNames.size || ps?.rounds?.length);
    const results = new Map();
    const budget = ps?.budget ?? {work: 40000000, checks: 30000};
    const changed = (x, i) => order[i] >= 0 && order[i] !== null && !same(x, base.slots[order[i]]);
    const domains = options.map((v, i) => layer === 0 && optional.has(i) ? [[base.slots[order[i]]]] : v);
    let truncated = false;
    for (const variant of product(domains)) {
      if (minimum > limit || truncated) break;
      if (variant.filter((xs,i) => counted(i) && xs.every(x => changed(x,i))).length > limit) continue;
      if (ps?.corrected && variant.slice(1).some(([x]) =>
          !x.is_grace && !x.is_placeholder && e.conflict(variant[0][0], x))) continue;
      const template = base.with({
        slots: variant.map(v => v[0]),
        flags: (base.flags | (added ? 0x20000000 : 0)) >>> 0
      });
      const filters = offerFilters(e, template, observed, specialRules);
      if (!filters.length) continue;
      // The LCG is affine in S. Precompute its coefficient and offset once per offer/counter.
      for (const filter of filters) {
        const {i, category} = filter;
        filter.a = new Int32Array(limit + 1);
        filter.b = new Uint32Array(limit + 1);
        for (let c = minimum; c <= limit; c++) {
          const [, rng] = reroll_seed(base.seed, base.rarity, i, c, []);
          if (category) rng.high_word();
          rng.high_word();
          filter.a[c] = Stream.jumpA[rng.draws];
          filter.b[c] = rng.state;
        }
      }
      const slots = new Array(variant.length);
      const terms = variant.map((xs, i) => xs.map(x => ({
        x, weight: Math.imul(x.effect_id, Math.min(100, x.roll)),
        change: +(counted(i) && changed(x, i)),
        retry: Number(optional.has(i) && changed(x, i))
      })));
      const nTerms = terms.length;
      const required = new Uint8Array(nTerms + 1), remaining = new Uint8Array(nTerms + 1);
      for (let i = nTerms - 1; i >= 0; i--) {
        required[i] = required[i + 1] + Number(terms[i].every(t => t.change));
        remaining[i] = remaining[i + 1] + Number(terms[i].some(t => t.retry));
      }
      // Only successful hits need collision tracking. A later R5 boost can
      // separate equal sums, so replay each slot vector before merging.
      const hits = new Map();
      const f0 = filters[0], a0 = f0.a, b0 = f0.b, al0 = f0.allowed, nFilters = filters.length;
      let workLeft = budget.work, checksLeft = budget.checks;
      function visit(i, key, changes, retries) {
        if (changes + required[i] > limit || layer != null &&
            (retries > layer || retries + remaining[i] < layer)) return;
        while (i < nTerms && terms[i].length === 1) {
          if (--workLeft < 0) { truncated = true; return; }
          const t = terms[i][0];
          slots[i++] = t.x;
          key = (key + t.weight) >>> 0;
          changes += t.change;
          retries += t.retry;
          if (changes + required[i] > limit || layer != null &&
              (retries > layer || retries + remaining[i] < layer)) return;
        }
        if (i < nTerms) {
          const ti = terms[i];
          for (let k = 0; k < ti.length; k++) {
            if (--workLeft < 0) { truncated = true; return; }
            const t = ti[k];
            slots[i] = t.x;
            visit(i + 1, (key + t.weight) >>> 0, changes + t.change, retries + t.retry);
            if (truncated) return;
          }
          return;
        }
        counters: for (let counter = Math.max(minimum, changes); counter <= limit; counter++) {
          if (--workLeft < 0) { truncated = true; return; }
          if (!al0[(Math.imul(a0[counter], key) + b0[counter]) >>> 16]) continue;
          for (let j = 1; j < nFilters; j++) {
            const f = filters[j];
            if (!f.allowed[(Math.imul(f.a[counter], key) + f.b[counter]) >>> 16]) continue counters;
          }
          if (--checksLeft < 0) { truncated = true; return; }
          let state = template.with({counter, slots: slots.slice()});
          if (e._alternatives(state, counter, false, specialRules).some(([i, x]) => {
            const [ids, v] = observed.get(i);
            return ids && !ids.has(x.effect_id) || v !== null && x.value !== v;
          })) continue;
          if (nextNames.size) {
            // Apply the observed event without assuming an unknown pity value.
            state = state.with({
              counter: counter + 1 & 65535
            });
            if (e.finishing_eligible(state)) {
              [state] = e.apply_finishing_touches(state);
            } else if (painting) {
              const slot = e.replace_slot(state, slots.length, state.counter, [], false);
              if (e.effects[slot.effect_id].name !== painting) continue;
              const after = slots.slice();
              after.splice(insertAt(slots), 0, slot);
              state = state.with({
                slots: after,
                flags: (state.flags | 0x20000000) >>> 0
              });
            }
            if (e._alternatives(state, state.counter, false, followup.special_rules ?? specialRules).some(([i, x]) => nextNames.has(i) && e.effects[x.effect_id].name !== nextNames.get(i))) continue;
          }
          if (ps) {
            state = Nioh3.replayPS(e, state, ps.rounds || []);
            if (!state) continue;
          }
          if (!results.has(counter)) {
            if (results.size >= 500) { truncated = true; return; }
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
          const token = counter + ":" + key;
          if (!split && hits.has(token)) {
            result.ambiguous = true;
            if (result.first === token && changes < hits.get(token)) result.state = state.to_dict(e);
            hits.set(token, Math.min(changes, hits.get(token)));
            continue;
          }
          hits.set(token, changes);
          if (!result.variants) result.first = token;
          result.sums.add(key);
          result.variants++;
          result.ambiguous ||= result.variants > 1;
        }
      }
      visit(0, 0, 0, 0);
      budget.work = workLeft;
      budget.checks = checksLeft;
    }
    if (truncated && !ps) throw Error("达到搜索预算，请补充数值或缩小最大洗练次数。");
    const matches = [...results.values()].sort((a, b) => a.original_counter - b.original_counter).map(({
      sums, first,
      ...r
    }) => ({
      ...r,
      distinct_S: sums.size
    }));
    return {
      matches,
      combos,
      ...(ps ? {truncated} : {}),
      counters_checked: limit + 1,
      elapsed_ms: elapsed(start)
    };
  }
  Object.assign(Nioh3, {inferCounter, parseRows});
})();
