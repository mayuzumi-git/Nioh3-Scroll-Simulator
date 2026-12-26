(() => {
  "use strict";
  const {ScrollState, insertAt} = Nioh3;

  // Origins are hypotheses about the first observation. Never run upgrade
  // attempts against the player's live counter to construct a seed template.
  function origins(e, loaded, preferredGraceMiss = false) {
    const s = ScrollState.from_dict(loaded);
    const paths = [];
    function add(id, label, base, note) {
      paths.push({id, label, base, note, fixed: e.effects[base.slots[0].effect_id].name,
        grace: e.effects[base.slots.find(x => x.is_grace)?.effect_id]?.name || ""});
    }
    function previous(grade, masterpiece) {
      return e.finalize_first_clear(e.stage_generate(s.item_id, s.seed, grade, s.level,
        s.revision, s.calamity_extra, masterpiece, {preferredGraceMiss}));
    }
    const unfinished = s.slots.some(x => x.is_placeholder);
    const hasGrace = s.slots.some(x => x.is_grace);
    const canShift = grade => !preferredGraceMiss || grade >= 4 &&
      e.grace_pool(s.item_id, grade, Nioh3.grace_mask(s.item_id, s.seed)).length;
    if (canShift(s.rarity - 1) && !unfinished && hasGrace && (s.rarity === 4 || s.rarity === 5 && s.revision > 1)) {
      const start = previous(s.rarity - 1, "yes");
      let before = start;
      // The successful ticket determines eligibility, not the player's
      // elapsed clears. Failure only increments the placeholder roll.
      for (let i = 0; i <= 100; i++) {
        const [after, info] = e.apply_finishing_touches(before);
        if (info.success) {
          add("finish", "杰作点睛 R" + before.rarity + " → R" + s.rarity, after,
            "按首通后未换词条的底卷回放。点睛替换杰作，升 R5 时提升较低分位。");
          paths.at(-1).start = start;
          break;
        }
        before = after;
      }
    }
    if (!preferredGraceMiss && s.rarity === 4 && !unfinished && hasGrace) {
      const old = previous(3, "no");
      const pool = e.grace_pool(s.item_id, 4, Nioh3.grace_mask(s.item_id, s.seed));
      if (old.slots.length === 4 && pool.length) {
        const id = Nioh3.draw_weighted(pool, new Nioh3.Stream(s.seed & 0xfffffff));
        const grace = e._make_slot(id, 0, 4, s.level, 4, 0x82);
        add("transfer", "合轴 R3 → R4", old.with({
          rarity: 4, slots: [...old.slots, grace], flags: (old.flags & ~0x30000000) >>> 0, pity: 0
        }), "保留原 4 槽的 R3 分位和数值，按种子补 R4 恩宠。");
      }
    }
    if (s.rarity === 5 && s.revision > 1 && canShift(4)) {
      const old = previous(4, "no");
      if (old.slots.length === 5 && old.slots.at(-1).is_grace) {
        // Keep the predicted fill separate: an already painted R4 may differ.
        add("transfer", "合轴 R4 → R5", old.with({
          rarity: 5, flags: (old.flags & ~0x20000000) >>> 0, pity: 0
        }), "保留前 4 槽的 R4 分位、数值和原恩宠，在恩宠前补第 5 槽。升阶后可再添画。已添画 R4 底卷仍待实机核对。");
        const path = paths.at(-1);
        path.fill = e.replace_slot(path.base, 5, 0, [], false);
        if (preferredGraceMiss) {
          const slots = path.base.slots.slice();
          slots.splice(4, 0, path.fill);
          path.start = path.base.with({slots});
        }
      }
    }
    // Some early scroll types have no R5 Grace lottery. The direct
    // generator has six ordinary slots and cannot share a Grace layout.
    if (!hasGrace && paths.length) {
      paths[0].note += " 本类卷缺少 R5 恩宠池，仅核对保留 R4 恩宠的合轴假设。";
      return paths;
    }
    if (preferredGraceMiss) {
      if (canShift(s.rarity)) {
        const initial = previous(s.rarity, loaded.masterpiece ?? (unfinished ? "yes" : "auto"));
        add("seed", "", initial, "");
        paths.at(-1).start = initial;
      }
      return paths;
    }
    add("seed", s.rarity === 5 ? "直接按 R5 生成（兼容）" : "按载入的种子状态", s,
      s.rarity === 5 ? "用于对照旧模拟器或生成器，不代表实机直接掉落 R5。" :
        unfinished ? "核对点睛已失败次数。每次失败都会改变杰作槽的隐藏值。" : "按顶部载入的状态反推。");
    if (!s.counter && !s.pity && !(s.flags & 0x30000000)) {
      const initial = previous(s.rarity, unfinished ? "yes" : "no");
      if (initial.dedup_key() === s.dedup_key()) paths.at(-1).start = initial;
    }
    return paths;
  }

  // One observation per actual skip, in visible rerollable order.
  function replay(e, initial, rounds) {
    let state = initial;
    for (const [j, round] of rounds.entries()) {
      const label = "第 " + (j + 2) + " 轮";
      state = state.with({counter: (state.counter + 1) & 65535});
      const checkFinish = round.finish && round.finish !== "none";
      if (checkFinish && (!e.finishing_eligible(state) || !["success", "failure"].includes(round.finish)))
        throw Error(label + " 无法点睛，请核对前一轮状态。");
      if (e.finishing_eligible(state)) {
        if (round.painting) throw Error(label + " 自动点睛，本轮不能添画。");
        const [next, info] = e.apply_finishing_touches(state);
        if (checkFinish && info.success !== (round.finish === "success")) return null;
        state = next;
      } else if (round.painting) {
        if (!e.painting_eligible(state)) throw Error(label + " 不能添画，请检查槽数和前面的记录。");
        const slot = e.replace_slot(state, state.slots.length, state.counter, [], false);
        if (e.effects[slot.effect_id].name !== round.painting) return null;
        const slots = state.slots.slice();
        slots.splice(insertAt(slots), 0, slot);
        state = state.with({slots, flags: (state.flags | 0x20000000) >>> 0});
      } else if (e.painting_eligible(state)) {
        // Initial painting pity is unknown. Only count observed failures.
        state = state.with({pity: Math.min(255, state.pity + 1)});
      }
      const offers = e._alternatives(state, state.counter, false, round.special_rules ?? true);
      if (!Array.isArray(round.names) || round.names.length !== offers.length || !round.names.some(Boolean))
        throw Error(label + " 请按可洗槽位顺序至少填写一个候选。");
      if (offers.some(([, x], i) => round.names[i] && round.names[i] !== e.effects[x.effect_id].name))
        return null;
    }
    return state;
  }

  function enteredGrace(e, rows) {
    if (!Array.isArray(rows)) return "";
    const graces = new Set(e.gd.effects_in_order.filter(x => x.is_grace).map(x => x.name));
    for (let i = 1; i < rows.length; i++) {
      const name = String(rows[i]?.effect_name || "").trim();
      if (graces.has(name)) return name;
    }
    return "";
  }

  function fixedOption(e, p) {
    const x = p.base.slots[0], eff = e.effects[x.effect_id];
    return {color_grade: eff.color_grade, raw_value: x.value,
      display_value: Nioh3.formatValue(eff.value_format, x.value)};
  }

  // Use the stage pool, not reroll candidates. Slot 1 can be a star,
  // but never a guide, Grace or unfinished masterpiece.
  function fixedPool(e, p) {
    const s = p.base, g = s.rarity - Number(p.id !== "seed");
    const stars = e.item(s.item_id).playthrough >= 3 ? [false, true] : [false];
    return stars.flatMap(star => e._get_fast_candidates(s.item_id, g, 59, [star, false]));
  }

  function fixedOptions(e, p, name) {
    const s = p.base, g = s.rarity;
    const ids = new Set(fixedPool(e,p).filter(x => x.name === name).map(x => x.id));
    if (!ids.size) return [];
    if (p.id === "transfer")
      return e.valueOptions(name, g-1, s.level, g-1, false, ids, s.slots[0]);
    if (p.id !== "finish") return e.valueOptions(name, g, s.level, null, false, ids);
    const inherited = e.valueOptions(name, g-1, s.level, null, false, ids);
    if (g === 4) return inherited;
    // R5 finishing only updates the value when the new roll beats the old one.
    const boost = e.roll(5, e.finishingRollStream(s.seed));
    const raised = e.valueOptions(name, g, s.level, null, false, ids);
    for (const o of inherited) o.candidates = o.candidates.filter(c => c.roll >= boost);
    for (const o of raised) o.candidates = o.candidates.filter(c => c.roll === boost);
    return [...inherited, ...raised].filter(o => o.candidates.length);
  }

  function correctedSlots(e, p, correction) {
    const options = fixedOptions(e, p, correction.name);
    if (!options.length) throw Error("槽位 1 固定词条无效，请从列表选择。");
    const groups = new Map();
    for (const o of Nioh3.parseValue(correction.value, options)) {
      for (const {effect_id, roll} of o.candidates) {
        const slot = e._make_slot(effect_id, roll, p.base.rarity, p.base.level, 0);
        slot.value = o.raw_value;
        if (!groups.has(effect_id)) groups.set(effect_id, []);
        const variants = groups.get(effect_id);
        if (!variants.some(x => x.roll === roll && x.value === slot.value)) variants.push(slot);
      }
    }
    if (!groups.size) throw Error("槽位 1 数值或颜色不符，请核对词条、等级和来源。");
    return [...groups.values()];
  }

  function fixedMatches(e, p, correction) {
    if (p.fixed !== correction.name) return false;
    const option = fixedOption(e, p);
    // Some effects have no displayed number. Their name is the entire observation.
    return (!option.display_value || /\d/.test(String(correction.value).normalize("NFKC"))) &&
      !!Nioh3.parseValue(correction.value, [option]).length;
  }

  function fixedTrials(e, loaded, correction = null, shifted = origins(e, loaded, true)) {
    if (!correction) return shifted;
    const trials = shifted.filter(p => fixedMatches(e, p, correction));
    if (trials.some(p => p.id === "seed")) return trials;
    // Legacy forced promotion samples are preview hints only.
    const s = ScrollState.from_dict(loaded);
    for (const forcePromotion of e.item(s.item_id).playthrough >= 3 ? [false,true] : [false]) {
      const state = e.stage_generate(s.item_id, s.seed, s.rarity, s.level, s.revision,
        s.calamity_extra, s.slots.some(x => x.is_placeholder) ? "yes" : "no", {forcePromotion});
      const fixed = e.effects[state.slots[0].effect_id].name;
      if (fixed !== correction.name ||
          !Nioh3.parseValue(correction.value, [fixedOption(e, {base:state})]).length) continue;
      const base = forcePromotion && state.slots.some(x => x.is_star) &&
        !state.slots.some(x => x.is_placeholder) ? state : e.finalize_first_clear(state);
      trials.push({id:"seed", fixed, base, draws:forcePromotion ? 7 : 0});
    }
    return trials;
  }

  function forward(e, p, parsed, limit, rounds, specialRules, budget) {
    const {options, observed} = parsed;
    // The same roll can display a different value after migration.
    const keyOf = x => p.shifted ? x.effect_id + ":" + x.roll + ":" + x.value : x.effect_id * 256 + x.roll;
    const allowed = options.map(v => new Set(v.flat().map(keyOf)));
    const matches = new Map(), seen = new Set(), history = [], historyRules = [];
    function visit(s) {
      if (--budget < 0) return false;
      if (s.rarity > p.base.rarity || s.slots.length > options.length) return true;
      const key = s.dedup_key();
      if (seen.has(key)) return true;
      seen.add(key);
      const possible = s.rarity === p.base.rarity && s.slots.length === options.length &&
        s.slots.every((x, i) => allowed[i].has(keyOf(x)));
      if (!possible && s.counter === limit) return true;
      // Earlier unobserved rounds can use either rule, but an observation
      // must match one complete set of offers under the selected rule.
      const offers = possible && e._alternatives(s, s.counter, false, specialRules);
      if (possible && offers.length === observed.size && offers.every(([i, x]) => {
        const pair = observed.get(i);
        return pair && (!pair[0] || pair[0].has(x.effect_id)) && (pair[1] == null || pair[1] === x.value);
      })) {
        const state = replay(e, s, rounds);
        if (state) {
          const sum = Nioh3.slotSum(s.slots);
          if (!matches.has(s.counter)) matches.set(s.counter, {
            original_counter: s.counter, counter: state.counter, state: state.to_dict(e),
            history: history.slice(), history_rules: historyRules.slice(), variants: 0, sums: new Set(), ambiguous: false
          });
          const hit = matches.get(s.counter);
          hit.sums.add(sum);
          hit.ambiguous = ++hit.variants > 1;
        }
      }
      if (s.counter >= limit) return true;
      const [,,,, branches, rules] = e.search_round(s, "both");
      for (let i = 0; i < branches.length; i++) {
        const [choice, next] = branches[i];
        history.push(choice);
        historyRules.push(rules[i]);
        const ok = visit(next);
        history.pop();
        historyRules.pop();
        if (!ok) return false;
      }
      return true;
    }
    if (!visit(p.start)) return null;
    return [...matches.values()].sort((a,b) => a.original_counter - b.original_counter)
      .map(({sums,...m}) => ({...m, distinct_S:sums.size}));
  }

  function budgetHint(e, options) {
    let best = 1, slot;
    options.forEach((v,i) => {
      const groups = new Map(), xs = v.flat();
      for (const x of xs) {
        const eff = e.effects[x.effect_id];
        const key = eff.color_grade + ":" + Nioh3.formatValue(eff.value_format, x.value);
        groups.set(key, (groups.get(key) || 0) + 1);
      }
      // Expected candidates left after observing a color/value pair.
      const ratio = xs.length ** 2 / [...groups.values()].reduce((n,k) => n + k*k, 0);
      if (ratio > best) { best = ratio; slot = i+1; }
    });
    return slot ? "优先补充槽位 " + slot + " 的数值或颜色，预计缩小约 " + best.toFixed(1) + " 倍。" :
      "请多填本轮候选或缩小最大洗练次数。";
  }

  function calibrate(e, body) {
    const start = performance.now();
    const matches = [], warnings = [];
    const correction = body.fixed_override;
    if (correction && !correction.name?.trim()) throw Error("槽位 1 请选择实机固定词条。");
    const rowGrace = !body.grace ? enteredGrace(e, body.rows) : "";
    const trials = correction ? fixedTrials(e, body.base_state, correction) : [];
    const candidates = origins(e, body.base_state).map(p => {
      if (!correction) return p;
      const same = trials.filter(t => t.id === p.id);
      if (same.length !== 1) return {...p, start:null};
      const t = same[0];
      if (t.start && (body.grace && t.grace !== body.grace || rowGrace && !t.grace && p.grace))
        return {...p, start:null};
      return {...p, defaultGrace:p.grace, shifted:!!t.start, legacy:t.draws != null,
        base:t.base, start:t.start, fill:t.fill, grace:t.grace ?? p.grace};
    }).filter(p =>
      (!body.origin || body.origin === "auto" || body.origin === p.id) &&
      (correction || !body.fixed || body.fixed === p.fixed) && (!body.grace || body.grace === p.grace));
    if (!candidates.length) throw Error("固定词条和恩宠与所选来源不符，请核对种子、层数和稀有度。");
    let paths = candidates;
    if (rowGrace) {
      const matched = candidates.filter(p => p.grace === rowGrace);
      if (matched.length) {
        paths = matched;
      } else {
        const expected = [...new Set(candidates.map(p => p.grace).filter(Boolean))];
        if (expected.length && !candidates.some(p => p.defaultGrace === rowGrace))
          warnings.push("实机恩宠「" + rowGrace + "」与种子默认推算（" + expected.join(" / ") + "）不一致，已按实机恩宠核对。");
      }
    }
    if (!correction && body.fixed_value != null && String(body.fixed_value).trim()) {
      paths = paths.filter(p => {
        if (Nioh3.parseValue(body.fixed_value, [fixedOption(e,p)]).length) return true;
        if (p.id !== "transfer") return false;
        warnings.push("合轴固定数值与底卷推算不符，仍保留合轴路径。");
        return true;
      });
      if (!paths.length) throw Error("槽位 1 固定数值与所选来源不符，请核对等级和来源。");
    }
    const mode = body.same_mode ?? body.retry_mode ?? "auto";
    if (!["auto","manual","all"].includes(mode)) throw Error("未知同名词条处理模式。");
    const raw = String(body.max_counter ?? 100).trim();
    if (!/^\+?\d+$/.test(raw) || +raw > 65535) throw Error("最大洗练次数需填写 0～65535 的整数。");
    const limit = +raw, rounds = body.rounds || [];
    const errors = [], reverse = [];
    let truncated = false, partial = false, searchedLayer = null;
    function record(p, hits, method) {
      for (const m of hits) {
        if (!correction && p.fill && m.state.slots.length >= 6 && !m.state.slots[4].grace) {
          const fifth = m.state.slots[4];
          const fill = p.fill;
          if (fifth.effect_id !== fill.effect_id || fifth.roll !== fill.roll || fifth.value !== fill.value) {
            const note = "第 5 槽与未添画底卷的初始补槽不同，可能已洗练。已添画 R4 合轴仍待实机核对。";
            if (!warnings.includes(note)) warnings.push(note);
          }
        }
        const label = correction ? p.label + " · 槽 1 已修正" : p.label;
        matches.push({...m, origin:p.id, label, method});
      }
    }
    function failed(p, err) {
      if (paths.length === 1) throw err;
      errors.push(err);
      warnings.push(p.label + " 未完成核对，" + err.message);
    }
    // Try complete corrected origins before parsing unrelated fallback layouts.
    if (correction) paths.sort((a,b) => Number(!!b.start) - Number(!!a.start));
    for (const p of paths) {
      if (correction && matches.length && !p.start) break;
      try {
        const fixed = correction && correctedSlots(e, p, correction);
        const sameMode = correction && !p.legacy && mode === "auto" ? "all" : mode;
        const parsed = Nioh3.parseRows(e, p.base, body.rows, p.id, !!body.flexible, sameMode, fixed);
        partial ||= !!parsed.locked.size;
        if (limit <= 5 && p.start && (!rowGrace || rowGrace === p.grace)) {
          const hits = forward(e, p, parsed, limit, rounds, body.special_rules ?? true, 100000);
          if (hits && (!correction || hits.length)) {
            record(p, hits, "forward");
            continue;
          }
        }
        reverse.push({origin:p.id, rounds, special_rules:body.special_rules, parsed, p, corrected:!!correction, budget:{work:40000000, checks:30000}});
      } catch (err) { failed(p, err); }
    }
    if (correction && matches.length) reverse.length = 0;
    const layers = Math.max(0, ...reverse.map(x => x.parsed.optional.size));
    for (let layer = 0; layer <= layers && reverse.length; layer++) {
      searchedLayer = layer;
      for (const job of reverse) {
        if (job.done || layer > job.parsed.optional.size) continue;
        try {
          const result = Nioh3.inferCounter(e, job.p.base, body.rows, limit, null,
            {...job, layer: mode === "auto" ? layer : null});
          record(job.p, result.matches, "reverse");
          if (result.truncated) {
            truncated = job.done = true;
            warnings.push(job.p.label + " 达到搜索预算，未搜全。" + budgetHint(e, job.parsed.options));
          }
        } catch (err) { job.done = true; failed(job.p,err); }
      }
      if (matches.length && layer < layers) {
        partial = true;
        warnings.push("自动判断已匹配，未继续搜索更多同名槽变化。");
        break;
      }
    }
    if (errors.length === paths.length && new Set(errors.map(x => x.message)).size === 1)
      throw errors[0];
    const complete = !partial && !warnings.length && !truncated;
    return {matches, warnings, complete, truncated, searched_layer:searchedLayer,
      confirmed_unique: complete && matches.length === 1 && !matches[0].ambiguous,
      elapsed_ms: Nioh3.elapsed(start)};
  }
  Object.assign(Nioh3, {psOrigins: origins, replayPS: replay, fixedOption, fixedPool, fixedOptions, fixedTrials, calibrate});
})();
