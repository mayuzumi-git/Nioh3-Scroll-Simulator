// Run with node verify_ps_calibration.js. No game install or save is required.
"use strict";
const assert = require("node:assert/strict");
require("./web/data/scroll_data.js");
for (const script of ["scroll_sim","planner","counter_infer","ps_calibration","local_api"])
  require("./web/js/" + script);
const e = new Nioh3.ScrollEngine();
const base = (seed, grade, master = "auto") =>
  e.finalize_first_clear(e.stage_generate(0xd523, seed, grade, 200, 2, true, master));
const offers = s => e.predict_round(s).rerolls;
const names = s => offers(s).map(x => x.name);
function rows(s, painted = false) {
  const choices = offers(s);
  return s.to_dict(e).slots.map((x, i) => ({
    base_index: painted && i === s.slots.length - 2 ? null : i - Number(painted && x.grace),
    effect_name: x.rerollable ? x.name : "",
    cand_name: choices.find(c => c.slot === i)?.name
  }));
}
function run(s, first, rounds, extra = {}) {
  return Nioh3.calibrate(e, {base_state:s.to_dict(e), rows:rows(first), rounds, max_counter:25, ...extra});
}
const skip = s => e.predict_round_fast(s)[4][0][1];
const seed = 1070826639;
const fresh = base(seed, 4);
const failed = e.apply_finishing_touches(skip(fresh))[0];
const upgraded = e.apply_finishing_touches(skip(failed))[0];
const painted = skip(upgraded);
assert.deepEqual(painted.slots.map(x => x.effect_id), [46611,35802,64974,40610,52762,42813,20120]);
const history = [
  {finish:"failure", names:names(failed)},
  {finish:"success", names:names(upgraded)},
  {painting:e.effects[42813].name, names:names(painted)},
  {names:names(skip(painted))}
];
const restored = run(fresh, fresh, history).matches;
assert.equal(restored.length, 1);
assert.equal(restored[0].original_counter, 0);
assert.equal(restored[0].counter, 4);
assert.equal(restored[0].state.rarity, 5);
assert.ok(restored[0].state.painting_done && restored[0].state.finishing_done);
assert.deepEqual(restored[0].state.slots, painted.to_dict(e).slots);
assert.equal(run(fresh, fresh, [{finish:"success",names:names(upgraded)}]).matches.length, 0);
assert.equal(run(fresh, fresh, [...history, {names:["wrong","","","",""]}]).matches.length, 0);
assert.throws(() => run(fresh, fresh, [...history, history[2]]), /不能添画/);

const r5 = base(seed, 5);
const auto = run(r5, upgraded, history.slice(2));
assert.deepEqual(auto.matches.map(m => [m.origin, m.counter]), [["finish",4]]);
assert.equal(run(r5, painted, [], {rows:rows(painted,true),origin:"finish"}).matches[0].counter,3);
assert.throws(() => run(r5, upgraded, [], {origin:"finish",grace:"不匹配"}), /恩宠/);

// Synthetic R4 -> R5 transfer with a pre-existing R4 painting. Retain
// a roll of 81, then observe a new painting at R5.
const old = base(seed,4,"no").with({pity:5,counter:6});
const before = skip(old);
assert.equal(before.slots.length,6);
const transferred = before.with({rarity:5,pity:0,flags:0});
const next = skip(transferred);
const observed = [{painting:e.effects[next.slots[5].effect_id].name,names:names(next)}];
const match = run(r5, transferred, observed, {grace:e.effects[before.slots[5].effect_id].name}).matches;
assert.equal(match.length,1);
assert.equal(match[0].origin,"transfer");
assert.equal(match[0].counter,8);
assert.equal(match[0].state.slots[2].roll,81);
assert.ok(!match[0].state.finishing_done && match[0].state.painting_done);
assert.equal(run(r5, next, [], {rows:rows(next,true),origin:"transfer"}).matches[0].counter,8);

// Partial candidates and more than two skips. Later observations must
// test all initial possibilities, not just the first displayed result.
const legacy = base(42,5);
const sparse = rows(legacy);
for (const row of sparse.slice(2)) row.cand_name = "";
const opts = {rows:sparse,origin:"seed",max_counter:200};
assert.ok(run(legacy,legacy,[],opts).matches.length > 1);
const rounds = Array.from({length:4},(_,i)=>({names:names(legacy.with({counter:i+1}))}));
assert.deepEqual(run(legacy,legacy,rounds,opts).matches.map(m=>m.counter),[4]);
const wrap = legacy.with({counter:65535});
assert.ok(run(legacy,wrap,[{names:names(legacy)}],{origin:"seed",max_counter:65535})
  .matches.some(m=>m.original_counter===65535 && m.counter===0));
// Check the source selector across all five types, including early
// journeys where there is no grade-five Grace lottery.
for (const item of [54563, 56706, 58884, 20845, 7810]) {
  for (const grade of [3, 4, 5]) for (let seed = 0; seed < 12; seed++) {
    const s = e.finalize_first_clear(e.stage_generate(item, seed, grade, 200, 2, true));
    const paths = Nioh3.psOrigins(e, s.to_dict(e));
    assert.ok(paths.length);
    if (grade === 5 && !s.slots.some(x => x.is_grace))
      assert.deepEqual(paths.map(p => p.id), ["transfer"]);
    for (const p of paths.filter(x => x.id !== "transfer")) {
      const first = p.base.with({counter:7});
      assert.ok(run(s, first, [], {origin:p.id,max_counter:8}).matches.some(m => m.counter === 7));
    }
  }
}
console.log("PS calibration checks passed");
