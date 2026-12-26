(() => {
  "use strict";

  const {
    ScrollEngine,
    ScrollState,
    SlotState,
    hex,
    buildEffectCatalog,
    scanReachable,
    planRerollSequence,
    inferCounter,
    readScrollsFromBytes
  } = Nioh3;
  const engine = new ScrollEngine();
  function targets(rows) {
    const result = [];
    for (const row of rows) {
      const ids = row.effect_ids ?? (row.effect_id != null ? [row.effect_id] : []);
      if (!ids.length) continue;
      const effect_ids = [...new Set(ids.map(Number))];
      const label = String(row.label || row.name || "").trim() || engine.effects[effect_ids[0]]?.name || hex(effect_ids[0]);
      result.push({
        label,
        effect_ids,
        min_roll: Math.max(0, Math.min(100, Math.trunc(row.min_roll ?? 0)))
      });
    }
    return result;
  }
  async function localApi(path, b = {}) {
    const e = engine,
      pres = Number(b.preservation_threshold ?? 0);
    const enabled = b.special_rules ?? true;
    if (typeof enabled !== "boolean") throw Error("特殊规则必须为布尔值");
    const predict = (s, p = pres, rules = enabled) => ({
      state: s.to_dict(e),
      prediction: e.predict_round(s, p, rules)
    });
    switch (path) {
      case "/api/meta":
        {
          const effect_catalog = buildEffectCatalog(e);
          return {
            ...e.gd.meta,
            server_version: "static",
            archive_dir: "",
            capabilities: ["save_reader", "slot_lock", "dynamic_grace_lock", "scan_slot_lock", "infer_counter", "infer_followup", "value_tiers", "maximize_values", "special_rules"],
            effect_catalog,
            star_families: effect_catalog.filter(x => x.star)
          };
        }
      case "/api/saves/scrolls":
        {
          let input = b.file ?? b;
          if (b.file_base64) input = Uint8Array.from(atob(b.file_base64), c => c.charCodeAt(0));
          if (typeof input.arrayBuffer === "function") input = await input.arrayBuffer();
          if (!(input instanceof ArrayBuffer) && !(input instanceof Uint8Array)) throw Error("请提供存档路径或上传存档文件");
          return readScrollsFromBytes(input, e);
        }
      case "/api/init":
        {
          if (b.record_hex?.trim()) return predict(e.parse_record_hex(b.record_hex));
          const raw = String(b.seed ?? 0).trim();
          if (!/^(?:[+-]?\d+|0x[0-9a-f]+)$/i.test(raw)) throw Error("无效的绘卷种子");
          const seed = Number(BigInt.asUintN(32, BigInt(raw)));
          let s = e.stage_generate(Number(b.item_id ?? 0xd523), seed, Number(b.rarity ?? 5), Math.max(1, Math.min(200, Math.trunc(b.level ?? 200))), Number(b.revision ?? 2), !!(b.calamity_extra ?? true), b.masterpiece ?? "auto");
          if ((b.stage_mode ?? "finalized") === "finalized") s = e.finalize_first_clear(s);
          return predict(s);
        }
      case "/api/ps_calibrate":
        return Nioh3.calibrate(e, b);
      case "/api/infer_counter":
        return inferCounter(e, ScrollState.from_dict(b.base_state), b.rows, b.max_counter, b.followup, null, enabled);
    }
    const locked = (b.lock_slot_indices ?? []).map(Number),
      protect = !!(b.lock_grace ?? true);
    if (b.lock_slot2) locked.push(1);
    const s = b.state && ScrollState.from_dict(b.state);
    switch (path) {
      case "/api/predict":
        return e.predict_round(s, 0, enabled);
      case "/api/step":
        {
          const nextRules = b.next_special_rules ?? enabled;
          if (typeof nextRules !== "boolean") throw Error("特殊规则必须为布尔值");
          const choice = b.choice == null ? null : Number(b.choice);
          const branch = e.predict_round(s, pres, enabled).branches.find(x => x.choice === choice);
          if (!branch) throw Error("无效的选择槽位: " + choice);
          return {
            applied_branch: branch,
            ...predict(ScrollState.from_dict(branch.next_state), pres, nextRules)
          };
        }
      case "/api/recalc":
        {
          const slots = s.slots.map(x => {
            if (!e.effects[x.effect_id] || x.is_grace || x.is_placeholder) return x;
            const y = e._make_slot(x.effect_id, x.roll, s.rarity, s.level, 1, x.eff_flags & ~4, x.slot_flag);
            return SlotState.from_dict({
              ...y,
              cat_flags: x.cat_flags & 192 | y.category
            });
          });
          return predict(s.with({
            slots
          }));
        }
      case "/api/finishing_touches":
        {
          const [next, result] = e.apply_finishing_touches(s);
          return {
            result,
            ...predict(next, 0)
          };
        }
      case "/api/scan":
        return scanReachable(e, s, b.max_depth, b.max_states_per_depth, locked, protect, b.rule_mode);
      case "/api/plan":
        {
          const specs = targets(b.targets ?? []);
          if (!specs.length) throw Error("请至少选择一个目标词条");
          return planRerollSequence(e, s, specs, b.max_rounds, b.beam_width, 3, b.lock_matched_slots, locked, protect, !!b.maximize_values, b.rule_mode);
        }
      default:
        throw Error("未找到接口");
    }
  }
  let worker,
    failed = false,
    id = 0;
  const pending = new Map();
  function fallback() {
    failed = true;
    worker?.terminate();
    for (const {
      resolve,
      path,
      body
    } of pending.values()) resolve(localApi(path, body));
    pending.clear();
  }
  function request(path, body = {}) {
    if (failed || typeof document === "undefined" || location.protocol === "file:" || typeof Worker === "undefined" || !["/api/plan", "/api/scan", "/api/infer_counter", "/api/ps_calibrate"].includes(path)) return localApi(path, body);
    return new Promise((resolve, reject) => {
      pending.set(++id, {
        resolve,
        reject,
        path,
        body
      });
      try {
        if (!worker) {
          worker = new Worker("js/worker.js");
          worker.onerror = event => {
            event.preventDefault();
            fallback();
          };
          worker.onmessageerror = fallback;
          worker.onmessage = ({
            data
          }) => {
            const job = pending.get(data.id);
            pending.delete(data.id);
            if (data.error) job.reject(Error(data.error));else job.resolve(data.result);
          };
        }
        worker.postMessage({
          id,
          path,
          body
        });
      } catch {
        fallback();
      }
    });
  }
  Object.assign(Nioh3, {
    engine,
    localApi,
    request
  });
})();
