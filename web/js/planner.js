(() => {
  "use strict";

  const {
    hex,
    cmp,
    actionLabel,
    value_level
  } = Nioh3;
  const sorted = a => Array.from(a).sort((a, b) => a - b);
  const clamp = (v, l, h) => Math.min(h, Math.max(l, Math.trunc(v)));
  function compare(a, b) {
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i];
    return 0;
  }
  function buildEffectCatalog(e) {
    const names = new Map();
    for (const x of e._scroll_rows) {
      if (!names.has(x.name)) names.set(x.name, []);
      names.get(x.name).push(x.id);
    }
    return Array.from(names, ([name, ids]) => {
      const effect_ids = sorted(ids),
        effects = effect_ids.map(id => e.effects[id]),
        first = effects[0];
      return {
        name,
        effect_ids,
        effect_hexes: effect_ids.map(id => hex(id)),
        star: first.is_star,
        special: !!first.is_special,
        category: first.category,
        weights: first.scroll_weights,
        group_keys: sorted(new Set(effects.map(x => x.group_key))),
        variants: effects.map(({
          id,
          group_key,
          category,
          conflict_lo,
          conflict_hi
        }) => ({
          effect_id: id,
          group_key,
          category,
          conflict_lo,
          conflict_hi
        }))
      };
    }).sort((a, b) => a.special - b.special || b.star - a.star || cmp(a.name, b.name));
  }
  const grace = (e, x) => x.is_grace || !!e.effects[x.effect_id]?.is_grace;
  function locks(e, s, indices) {
    return new Set(sorted(indices).filter(i => {
      const x = s.slots[i];
      return x && !x.is_locked && !x.is_placeholder && !grace(e, x);
    }));
  }
  const blocked = (e, node, i, protect) => i !== null && (node.locked.has(i) || protect && grace(e, node.state.slots[i]));
  function shift(locked, state, added) {
    if (!added || !locked.size) return locked;
    const index = state.slots.indexOf(added);
    return new Set(Array.from(locked, i => i + Number(i >= index)));
  }
  const key = (s, locked) => locked.size ? s.dedup_key() + "|" + Array.from(locked) : s.dedup_key();
  const elapsed = start => Math.round((performance.now() - start) * 10) / 10;
  function validateTargets(e, s, targets, indices = [], protect = true) {
    const errors = [],
      warnings = [],
      user = locks(e, s, indices),
      pool = [...e.candidates(s, true), ...e.candidates(s, true, s.rarity, [false, true])];
    const fixed = Array.from(s.slots.entries()).filter(([i, x]) => x.is_locked || user.has(i));
    const label = ([i, x]) => "槽位" + (i + 1) + "「" + (e.effects[x.effect_id]?.name ?? hex(x.effect_id)) + "」(" + (x.is_locked ? "固定" : "已保护") + ")";
    const match = t => fixed.find(([, x]) => t.effect_ids.includes(x.effect_id) && x.roll >= t.min_roll);
    const slots = s.slots.filter((x, i) => !x.is_locked && !user.has(i) && !x.is_placeholder && !x.is_grace && !(protect && grace(e, x)));
    const guides = slots.filter(x => x.is_special_slot).length,
      free = slots.length - guides,
      upgraded = s.rarity === 4 && s.revision > 1 && e.finishing_eligible(s),
      future = Number(e.painting_eligible(upgraded ? s.with({rarity: 5}) : s)),
      unmet = targets.filter(t => !match(t)),
      specialNeed = unmet.filter(t => t.effect_ids.some(id => e.effects[id]?.is_special)).length,
      need = unmet.length - specialNeed;
    if (specialNeed > guides) errors.push(`指引目标 (${specialNeed}) 超过未锁定指引槽数量 (${guides})。请取消锁槽2或更换战界绘卷。`);
    const note = user.size ? "，已额外锁定 " + user.size + " 个槽位" : "";
    if (need > free + future) errors.push("待洗普通目标数量 (" + need + ") 超过可用可洗词条槽位上限 (" + (free + future) + "，当前可洗 " + free + " + 可添画 " + future + note + ")。");
    const caps = e.capacities(s.rarity),
      counts = new Map();
    for (const [, x] of fixed) if (!(x.eff_flags & 3) && caps[x.category] > 0) caps[x.category]--;
    const options = targets.map(t => {
      const hit = match(t),
        name = "「" + t.label + "」",
        valid = pool.filter(c => t.effect_ids.includes(c.id));
      const remaining = valid.filter(c => !fixed.some(([, x]) => e.conflict(c, x)));
      if (!valid.length) {
        if (hit) warnings.push(name + "已由" + label(hit) + "满足。");else errors.push(name + "不在当前绘卷的洗词条候选池中（请核对绘卷类型和稀有度）。");
      } else if (!remaining.length) {
        if (hit) warnings.push(name + "已由" + label(hit) + "提供，无需再洗。");else errors.push(name + "与" + fixed.filter(([, x]) => valid.some(c => e.conflict(c, x))).map(label).join("、") + "互斥，无法同时存在。");
      } else if (remaining.every(c => c.category === remaining[0].category)) {
        const cat = remaining[0].category;
        counts.set(cat, (counts.get(cat) || 0) + 1);
      }
      return remaining;
    });
    options.forEach((a, i) => {
      for (let j = i + 1; j < options.length; j++) {
        const b = options[j];
        if (a.length && b.length && a.every(x => b.every(y => e.conflict(x, y)))) errors.push("「" + targets[i].label + "」与「" + targets[j].label + "」同组或互斥，无法同时出现。");
      }
    });
    for (const [cat, n] of counts) if (n > caps[cat]) warnings.push("分类 " + cat + " 的目标数 (" + n + ") 可能超过剩余容量上限 (" + caps[cat] + ")。");
    return {
      ok: !errors.length,
      errors,
      warnings
    };
  }
  function scanReachable(e, s, max_depth = 4, limit = 600, indices = [], protect = true, ruleMode = "both") {
    const start = performance.now(),
      locked = locks(e, s, indices),
      hits = new Map(),
      seen = new Set([key(s, locked)]);
    max_depth = clamp(max_depth, 1, 6);
    limit = clamp(limit, 50, 2500);
    let frontier = [{
        state: s,
        locked,
        path: []
      }],
      states_explored = 0,
      truncated = false;
    function makePath(basePath, round, choice, special_rules) {
      return basePath.concat({
        round,
        choice,
        special_rules,
        label: choice === null ? "不替换" : "换槽位" + (choice + 1)
      });
    }
    function hit(x, rnd, basePath, choice, source, enabled) {
      const id = x.effect_id,
        old = hits.get(id);
      if (!old) hits.set(id, {
        effect_id: id,
        earliest_round: rnd,
        best_roll: x.roll,
        best_value: x.value,
        hit_count: 1,
        source,
        path: makePath(basePath, rnd, choice, enabled)
      });else {
        old.hit_count++;
        if (x.roll > old.best_roll || x.roll === old.best_roll && rnd < old.earliest_round) {
          old.best_roll = x.roll;
          old.best_value = x.value;
          if (rnd <= old.earliest_round) {
            old.path = makePath(basePath, rnd, choice, enabled);
            old.source = source;
          }
        }
      }
    }
    for (let round = 1; round <= max_depth && frontier.length; round++) {
      const next = [];
      if (frontier.length > limit) truncated = true;
      for (const node of frontier.slice(0, limit)) {
        const offersOnly = round === max_depth && !e.finishing_eligible(node.state) && !e.painting_eligible(node.state);
        const [choices,,,, branches, rules] = e.search_round(node.state, ruleMode, offersOnly);
        if (!offersOnly && !branches.length) truncated = true;
        states_explored++;
        for (const [j, [i, x]] of choices.entries())
          if (!blocked(e, node, i, protect)) hit(x, round, node.path, i, "洗出", rules[j + 1]);
        for (const [j, [i, state, added]] of branches.entries()) {
          if (blocked(e, node, i, protect)) continue;
          if (added) hit(added, round, node.path, i, "添画", rules[j]);
          if (round === max_depth) continue;
          const locked = shift(node.locked, state, added),
            k = key(state, locked);
          if (!seen.has(k)) {
            seen.add(k);
            next.push({
              state,
              locked,
              path: makePath(node.path, round, i, rules[j])
            });
          }
        }
      }
      frontier = next;
    }
    const reachable = Array.from(hits, ([id, info]) => {
      const {
        name,
        is_star: star,
        is_special: special,
        color_grade,
        category
      } = e.effects[id];
      return {
        ...info,
        effect_hex: hex(id),
        name,
        star,
        special,
        color_grade,
        category
      };
    }).sort((a, b) => b.star - a.star || a.earliest_round - b.earliest_round || b.best_roll - a.best_roll || cmp(a.name, b.name));
    const theoretical_pool = e.get_theoretical_reroll_pool(s, locked, ruleMode !== "off");
    if (ruleMode === "both") {
      const off = new Map(e.get_theoretical_reroll_pool(s, locked, false).map(x => [x.effect_id, x]));
      for (const row of theoretical_pool) {
        const other = off.get(row.effect_id);
        row.off_weight = other.weight;
        row.off_prob_pct = other.base_prob_pct;
      }
    }
    return {
      max_depth,
      states_explored,
      truncated,
      elapsed_ms: elapsed(start),
      protection: {
        locked_slot_indices: [...locked],
        lock_grace: protect
      },
      reachable_count: reachable.length,
      reachable_star_count: reachable.filter(x => x.star).length,
      reachable,
      theoretical_pool_count: theoretical_pool.length,
      theoretical_pool
    };
  }
  function targetValues(e, s, targets, available) {
    const level = value_level(s.rarity, s.level),
      {
        lo,
        hi
      } = e.gd.rarity_roll_rows[s.rarity];
    const lower = new Set(),
      maxima = new Map();
    for (const t of targets) {
      const effects = t.effect_ids.map(i => e.effects[i]);
      if (effects.some(x => !x || x.is_star || x.is_special || x.name !== effects[0].name)) continue;
      const scores = new Map(),
        possible = new Set();
      for (const x of effects) {
        const values = [];
        for (let r = Math.max(lo, t.min_roll); r <= hi; r++) {
          const v = e.normalize_slot(x.id, r, level)[2];
          values.push(v);
          if (available.has(x.id)) possible.add(v);
        }
        if (values.length) scores.set(x.id, [Math.max(...values), values.reduce((a, b) => a + b, 0)]);
      }
      const best = [...scores.values()].sort(compare).pop();
      for (const [id, score] of scores) if (compare(score, best) < 0) lower.add(id);
      if (possible.size > 1 && Math.max(...possible) > 0) maxima.set(t, Math.max(...possible));
    }
    return {
      lower,
      maxima
    };
  }
  function isLower(slot, lower) {
    // A saved pre-3.01.01 green Life can be below the new base value of 400.
    return lower.has(slot.effect_id) || (slot.effect_id === 0xe618 && lower.has(0xa73d) && slot.value < 400);
  }
  function matchTargets(slots, targets, lower) {
    const found = new Map();
    let usedMask = 0,
      drops = 0,
      sum = 0;
    for (let ti = 0; ti < targets.length; ti++) {
      const t = targets[ti],
        ids = t.effect_ids;
      let best = -1,
        bestPref = -1,
        bestRoll = -1;
      for (let i = 0; i < slots.length; i++) {
        if (usedMask & 1 << i) continue;
        const x = slots[i];
        if (x.roll < t.min_roll || (ids.length === 1 ? x.effect_id !== ids[0] : !ids.includes(x.effect_id))) continue;
        const pref = +!isLower(x, lower);
        if (best < 0 || pref > bestPref || pref === bestPref && x.roll > bestRoll) {
          bestPref = pref;
          bestRoll = x.roll;
          best = i;
        }
      }
      if (best >= 0) {
        usedMask |= 1 << best;
        found.set(best, t);
        sum += bestRoll;
        drops += 1 - bestPref;
      }
    }
    return {
      found,
      drops,
      sum,
      count: found.size
    };
  }
  function planRerollSequence(e, s, targets, max_rounds = 12, beam_width = 350, maxSolutions = 3, lockMatched = true, indices = [], protect = true, maximize_values = false, ruleMode = "both") {
    const start = performance.now(),
      locked = locks(e, s, indices);
    const protection = {
        locked_slot_indices: [...locked],
        lock_grace: protect
      },
      validation = validateTargets(e, s, targets, locked, protect);
    if (!validation.ok) return {
      found: false,
      validation,
      protection,
      solutions: [],
      states_explored: 0,
      elapsed_ms: 0
    };
    max_rounds = clamp(max_rounds, 1, 25);
    beam_width = clamp(beam_width, 50, 1500);
    const available = new Set([...s.slots, ...e.candidates(s, true), ...e.candidates(s, false)].map(x => x.effect_id));
    if (s.slots.some((x, i) => !locked.has(i) && !x.is_locked && x.is_special_slot))
      for (const c of e.candidates(s, true, s.rarity, [false, true])) available.add(c.id);
    const {
        lower,
        maxima
      } = targetValues(e, s, targets, available),
      initial = matchTargets(s.slots, targets, lower);
    const optimize = maximize_values && maxima.size > 0,
      unit = 1000000,
      forced = new Set();
    const points = (x, t) => Math.floor(x.value * unit / maxima.get(t));
    function scoreValues(slots, found) {
      let total = 0;
      if (optimize) for (const [i, t] of found) if (maxima.has(t)) total += points(slots[i], t);
      return total;
    }
    let ceiling = optimize ? unit * maxima.size : 0;
    for (const [i, t] of initial.found) if (locked.has(i) || s.slots[i].is_locked) {
      if (isLower(s.slots[i], lower)) forced.add(t);
      if (optimize && maxima.has(t)) ceiling -= unit - points(s.slots[i], t);
    }
    const minDrops = targets.filter(t => forced.has(t) || !t.effect_ids.some(id => !lower.has(id) && available.has(id))).length;
    const root = {
        state: s,
        locked,
        id: 0
      },
      seen = new Set([key(s, locked)]),
      complete = [];
    let bestTier = [targets.length + 1, 0, max_rounds + 1],
      partial = [initial.count, initial.sum],
      bestNode = null;
    if (initial.count === targets.length) {
      bestTier = [initial.drops, -scoreValues(s.slots, initial.found), 0];
      complete.push([-initial.sum, root]);
    }
    const optimal = () => bestTier[0] === minDrops && bestTier[1] === -ceiling;
    let beam = [root],
      states_explored = 0;
    for (let round = 1; round <= max_rounds && beam.length && !optimal(); round++) {
      const next = [],
        detours = [];
      for (const parent of beam) {
        const st = parent.state,
          [, success, draw, threshold, branches, rules] = e.search_round(st, ruleMode);
        if (!branches.length) {
          validation.warnings.push("缺少 R5 恩宠数据，无法推算点睛后的状态。");
          break;
        }
        states_explored++;
        const matched = lockMatched && !optimize ? matchTargets(st.slots, targets, lower).found : null;
        for (const [j, [choice, state, added]] of branches.entries()) {
          if (blocked(e, parent, choice, protect)) continue;
          if (matched?.has(choice)) {
            const old = st.slots[choice],
              x = state.slots[choice];
            if (!isLower(old, lower) && (!matched.get(choice).effect_ids.includes(x.effect_id) || isLower(x, lower) || x.roll <= old.roll)) continue;
          }
          const locked = shift(parent.locked, state, added), k = key(state, locked);
          if (seen.has(k)) continue;
          const {
              found,
              drops,
              sum,
              count
            } = matchTargets(state.slots, targets, lower),
            done = count === targets.length;
          if (optimal() && !(done && drops === minDrops)) continue;
          const node = {
            parent,
            state,
            locked,
            round,
            choice,
            special_rules: rules[j],
            success,
            draw,
            threshold,
            added,
            id: seen.size
          };
          seen.add(k);
          if (compare([count, sum], partial) > 0) {
            partial = [count, sum];
            bestNode = node;
          }
          const value = scoreValues(state.slots, found);
          if (done) {
            const tier = [drops, -value, round];
            if (compare(tier, bestTier) < 0) {
              bestTier = tier;
              complete.length = 0;
            }
            if (!compare(tier, bestTier)) complete.push([optimize ? 0 : -sum, node]);
          }
          if (optimize) {
            node.score = ((count - drops) * 10 + count) * 10 * unit + value;
            if (!done) detours.push([value, count - drops, count, node.id]);
          } else {
            node.score = (count - drops) * 100000 + count * 10000 + sum * 10 + (state.slots.length > s.slots.length ? 200 : 0) + state.pity * 5;
          }
          next.push(node);
        }
      }
      next.sort((a, b) => b.score - a.score);
      beam = next.slice(0, beam_width);
      // Reserve a quarter of the beam for temporary losses during value optimization.
      if (detours.length && next.length > beam_width) {
        const reserve = new Set(detours.sort((a, b) => compare(b, a)).slice(0, beam_width >> 2).map(x => x[3]));
        const extras = next.filter(n => reserve.has(n.id));
        beam = next.filter(n => !reserve.has(n.id)).slice(0, beam_width - extras.length).concat(extras);
      }
    }
    function reconstruct(node) {
      const steps = [],
        final = node.state;
      for (let n = node; n.parent; n = n.parent) {
        const {
            round,
            choice,
            special_rules,
            added,
            state,
            parent
          } = n,
          before = parent.state;
        const offered = e._alternatives(before, before.counter, false, special_rules).map(([i, x]) => x.to_dict(i, e));
        const step = {
          round,
          counter_before: before.counter,
          counter_after: state.counter,
          choice,
          special_rules,
          action_label: actionLabel(choice),
          chosen_effect: offered.find(x => x.slot === choice) ?? null,
          offered,
          painting_success: n.success,
          painting_draw: n.draw,
          painting_threshold: n.threshold,
          painting_effect: added ? added.to_dict(state.slots.indexOf(added), e) : null,
          state_after: state.to_dict(e)
        };
        if (added) {
          const from = before.slots.findIndex(x => grace(e, x)),
            to = state.slots.findIndex(x => grace(e, x));
          if (from >= 0 && to >= 0 && from !== to) step.grace_shifted = {
            from,
            to
          };
        }
        steps.unshift(step);
      }
      const {
        found,
        count,
        sum
      } = matchTargets(final.slots, targets, lower);
      return {
        rounds: steps.length,
        matched_count: count,
        downgraded: [...found].filter(([i]) => isLower(final.slots[i], lower)).map(([, t]) => t.label),
        target_slots: Array.from(found, ([i, t]) => ({
          ...final.slots[i].to_dict(i, e),
          max_value: maxima.get(t) ?? null
        })),
        roll_sum: sum,
        steps,
        final_state: final.to_dict(e)
      };
    }
    const solutions = complete.sort((a, b) => a[0] - b[0] || a[1].id - b[1].id).slice(0, clamp(maxSolutions, 1, 5)).map(([, n]) => reconstruct(n));
    return {
      found: !!solutions.length,
      already_satisfied: bestTier[2] === 0,
      maximize_values,
      numeric_targets: maxima.size,
      validation,
      protection,
      solutions,
      best_partial: !solutions.length && bestNode ? reconstruct(bestNode) : null,
      max_rounds,
      beam_width,
      states_explored,
      elapsed_ms: elapsed(start)
    };
  }
  Object.assign(Nioh3, {
    buildEffectCatalog,
    validateTargets,
    scanReachable,
    planRerollSequence,
    elapsed
  });
})();
