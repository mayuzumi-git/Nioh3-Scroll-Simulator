(() => {
  "use strict";
  const {ScrollState, insertAt} = Nioh3;

  // Origins are hypotheses about the first observation. Never run upgrade
  // attempts against the player's live counter to construct a seed template.
  function origins(e, loaded) {
    const s = ScrollState.from_dict(loaded);
    const paths = [];
    function add(id, label, base, note) {
      paths.push({id, label, base, note, fixed: e.effects[base.slots[0].effect_id].name,
        grace: e.effects[base.slots.find(x => x.is_grace)?.effect_id]?.name || ""});
    }
    function previous(grade, masterpiece) {
      return e.finalize_first_clear(e.stage_generate(s.item_id, s.seed, grade, s.level,
        s.revision, s.calamity_extra, masterpiece));
    }
    const unfinished = s.slots.some(x => x.is_placeholder);
    const hasGrace = s.slots.some(x => x.is_grace);
    if (!unfinished && hasGrace && (s.rarity === 4 || s.rarity === 5 && s.revision > 1)) {
      let before = previous(s.rarity - 1, "yes");
      // The successful ticket determines eligibility, not the player's
      // elapsed clears. Failure only increments the placeholder roll.
      for (let i = 0; i <= 100; i++) {
        const [after, info] = e.apply_finishing_touches(before);
        if (info.success) {
          add("finish", "杰作点睛 R" + before.rarity + " → R" + s.rarity, after,
            "按首通后未换词条的底卷回放。点睛替换杰作，升 R5 时提升较低分位。");
          break;
        }
        before = after;
      }
    }
    if (s.rarity === 5 && s.revision > 1) {
      const old = previous(4, "no");
      if (old.slots.length === 5 && old.slots.at(-1).is_grace) {
        // 0x24FFE78 clears painting for R5. Do not fabricate a sixth
        // effect: parseRows will enumerate the observed extra normal slot.
        add("transfer", "合轴 R4 → R5（推测）", old.with({
          rarity: 5, flags: (old.flags & ~0x20000000) >>> 0, pity: 0
        }), "按普通 R4 底卷、保留原恩宠推算。第 5 槽按实机填，可能来自旧添画或合轴补槽。升阶后可再次添画。");
      }
    }
    // Some early scroll types have no R5 Grace lottery. The direct
    // generator has six ordinary slots and cannot share a Grace layout.
    if (!hasGrace && paths.length) {
      paths[0].note += " 本类卷缺少 R5 恩宠池，仅核对保留 R4 恩宠的合轴假设。";
      return paths;
    }
    add("seed", s.rarity === 5 ? "直接按 R5 生成（兼容）" : "按载入的种子状态", s,
      s.rarity === 5 ? "用于对照旧模拟器或生成器，不代表实机直接掉落 R5。" :
        unfinished ? "核对点睛已失败次数。每次失败都会改变杰作槽的隐藏值。" : "按顶部载入的状态反推。");
    return paths;
  }

  // One observation per actual skip. Compare in visible rerollable order,
  // since a successful finishing attempt moves Grace past the temporary fill.
  function replay(e, initial, rounds) {
    let state = initial;
    for (const [j, round] of rounds.entries()) {
      const label = "第 " + (j + 2) + " 轮";
      state = state.with({counter: (state.counter + 1) & 65535});
      const unfinished = state.slots.some(x => x.is_placeholder);
      if (round.finish && round.finish !== "none") {
        if (!unfinished || !["success", "failure"].includes(round.finish))
          throw Error(label + " 无法点睛，请核对前一轮状态。");
        const [next, info] = e.apply_finishing_touches(state);
        if (!info.eligible || info.success !== (round.finish === "success")) return null;
        state = next;
      }
      if (round.painting) {
        if (!e.painting_eligible(state)) throw Error(label + " 不能添画，请检查槽数和前面的记录。");
        const slot = e.replace_slot(state, state.slots.length, state.counter, [], false);
        if (e.effects[slot.effect_id].name !== round.painting) return null;
        const slots = state.slots.slice();
        slots.splice(insertAt(slots), 0, slot);
        state = state.with({slots, flags: (state.flags | 0x20000000) >>> 0});
      } else if (e.painting_eligible(state) && round.finish !== "success") {
        // Initial painting pity is unknown. Only count observed failures.
        state = state.with({pity: Math.min(255, state.pity + 1)});
      }
      const offers = e._alternatives(state, state.counter, false);
      if (!Array.isArray(round.names) || round.names.length !== offers.length || !round.names.some(Boolean))
        throw Error(label + " 请按可洗槽位顺序至少填写一个候选。");
      if (offers.some(([, x], i) => round.names[i] && round.names[i] !== e.effects[x.effect_id].name))
        return null;
    }
    return state;
  }

  function calibrate(e, body) {
    const start = performance.now();
    const matches = [], warnings = [];
    const paths = origins(e, body.base_state).filter(p =>
      (!body.origin || body.origin === "auto" || body.origin === p.id) &&
      (!body.fixed || body.fixed === p.fixed) && (!body.grace || body.grace === p.grace));
    if (!paths.length) throw Error("固定词条和恩宠与所选来源不符，请核对种子、层数和稀有度。");
    for (const p of paths) {
      try {
        const result = Nioh3.inferCounter(e, p.base, body.rows, body.max_counter, null,
          {origin: p.id, rounds: body.rounds || []});
        for (const m of result.matches) matches.push({...m, origin: p.id, label: p.label});
      } catch (err) {
        if (paths.length === 1) throw err;
        warnings.push(p.label + " 未完成核对，" + err.message);
      }
    }
    return {matches, warnings, elapsed_ms: Nioh3.elapsed(start)};
  }
  Object.assign(Nioh3, {psOrigins: origins, replayPS: replay, calibrate});
})();
