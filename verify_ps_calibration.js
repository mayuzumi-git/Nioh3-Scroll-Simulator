// Run with node verify_ps_calibration.js. No game install or save is required.
"use strict";
const assert = require("node:assert/strict");
require("./web/data/scroll_data.js");
for (const script of ["scroll_sim","planner","counter_infer","ps_calibration","local_api"])
  require("./web/js/" + script);
const e = new Nioh3.ScrollEngine();
let workerRequest, correctedRequest;
async function checkWorker(body) {
  // Run the actual classic worker entry point with the browser messaging
  // primitives adapted to a Node worker thread.
  const {Worker} = require("node:worker_threads");
  const {once} = require("node:events");
  const worker = new Worker(`
    const {parentPort,workerData} = require("node:worker_threads");
    const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
    globalThis.onmessage = null;
    globalThis.postMessage = data => parentPort.postMessage(data);
    globalThis.importScripts = (...scripts) => {
      for (const file of scripts)
        vm.runInThisContext(fs.readFileSync(path.join(workerData,file),"utf8"),{filename:file});
    };
    importScripts("worker.js");
    parentPort.on("message",data => onmessage({data}));
  `,{eval:true,workerData:require("node:path").join(__dirname,"web/js")});
  try {
    const path = "/api/ps_calibrate";
    worker.postMessage({id:1,path,body:{...body,max_counter:-1}});
    assert.match((await once(worker,"message"))[0].error,/最大洗练次数/);
    worker.postMessage({id:2,path,body});
    const [reply] = await once(worker,"message");
    assert.equal(reply.id,2);
    assert.deepEqual(reply.result.matches.map(m=>m.counter),[5]);
    assert.deepEqual(reply.result.matches,(await Nioh3.request(path,body)).matches);
    worker.postMessage({id:3,path,body:correctedRequest});
    const [corrected] = await once(worker,"message");
    assert.deepEqual(corrected.result.matches, Nioh3.calibrate(e,correctedRequest).matches);
  } finally {
    await worker.terminate();
  }
}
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
// SAVEDATA02 #13: replace slots 5 and 4, then skip the successful clear.
let scroll = e.finalize_first_clear(e.stage_generate(0xd523, 0x147cca62, 4, 186, 2, false, "yes"));
const pair = x => [x.effect_id, x.roll];
assert.equal(scroll.slots.length, 6);
assert.deepEqual(scroll.slots.slice(-2).map(pair), [[0x47d2, 96], [1, 0]]);
for (const [choice, draw, threshold] of [[4,7210,1999], [3,5271,2999], [null,2394,3999]]) {
  const pred = e.predict_round(scroll);
  assert.ok(!pred.painting.eligible && !pred.painting.success);
  if (choice === null) assert.deepEqual(pred.rerolls.map(pair),
    [[0x5a80,91], [0xac3c,86], [0xa031,92], [0x3f41,95]]);
  const branch = pred.branches.find(b => b.choice === choice);
  const ft = branch.finishing_touches_result;
  assert.deepEqual([ft.draw, ft.threshold, ft.success], [draw, threshold, choice === null]);
  scroll = Nioh3.ScrollState.from_dict(branch.next_state);
  assert.ok(!branch.next_state.painting_done && scroll.pity === 0);
  if (choice !== null) {
    assert.deepEqual(pair(scroll.slots[choice]), choice === 4 ? [0xcb25,89] : [0xd40a,86]);
    assert.deepEqual(pair(scroll.slots.at(-1)), [1, choice === 4 ? 1 : 2]);
  }
}
assert.ok(scroll.to_dict(e).finishing_done && scroll.slots.at(-1).is_grace && scroll.rarity === 5);
assert.ok(e.predict_round(scroll).painting.eligible && skip(scroll).to_dict(e).painting_done);

const seed = 1070826639;
const fresh = base(seed, 4);
const failed = skip(fresh);
const upgraded = skip(failed);
assert.equal(failed.slots.at(-1).roll, 1);
assert.equal(upgraded.rarity, 5);
assert.ok(upgraded.slots.at(-1).is_grace);
for (const s of [failed, upgraded]) {
  assert.equal(s.pity, 0);
  assert.equal(s.slots.length, 6);
  assert.ok(!s.to_dict(e).painting_done);
}
const painted = skip(upgraded);
assert.deepEqual(painted.slots.map(x => x.effect_id), [46611,35802,64974,40610,52762,42813,20120]);
assert.equal(painted.slots[5].roll, 95);
const history = [
  {finish:"failure", names:names(failed)},
  {finish:"success", names:names(upgraded)},
  {painting:e.effects[42813].name, names:names(painted)},
  {names:names(skip(painted))}
];
const inferred = [{names:names(failed)}, {finish:"none", names:names(upgraded)}, history[2]];
assert.deepEqual(run(fresh, fresh, inferred).matches[0].state.slots, painted.to_dict(e).slots);
assert.throws(() => run(fresh, fresh, [{...history[0], painting:"体力"}]), /不能添画/);
assert.throws(() => run(fresh, fresh, [history[0], {...history[1], painting:"体力"}]), /不能添画/);
assert.equal(run(fresh, fresh, [history[0], {...history[1], finish:"failure"}]).matches.length, 0);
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
const synthetic = run(r5, transferred, observed, {grace:e.effects[before.slots[5].effect_id].name});
assert.ok(!synthetic.confirmed_unique && synthetic.warnings.some(w=>w.includes("已添画 R4")));
const match = synthetic.matches;
assert.equal(match.length,1);
assert.equal(match[0].origin,"transfer");
assert.equal(match[0].counter,8);
assert.equal(match[0].state.slots[2].roll,81);
assert.ok(!match[0].state.finishing_done && match[0].state.painting_done);
assert.equal(run(r5, next, [], {rows:rows(next,true),origin:"transfer"}).matches[0].counter,8);

// Partial candidates and more than two skips. Later observations must
// test all initial possibilities, not just the first displayed result.
const legacy = base(42,5);
// For each offer slot, exercise the longest skip plus both ticket draws.
for (const {slot} of offers(legacy)) {
  const counter = 31 - slot;
  const result = run(legacy, legacy.with({counter}), [], {origin:"seed",max_counter:31});
  assert.ok(result.matches.some(m => m.counter === counter), "missing counter " + counter);
}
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
    if (grade < 4 || !e.grace_pool(item,grade,Nioh3.grace_mask(item,s.seed)).length) {
      const probe = e.stage_generate(item,seed,grade,200,2,true,"auto",{preferredGraceMiss:true});
      assert.deepEqual(e.finalize_first_clear(probe),s);
    }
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
// Flexible 7-slot PS UI rows: slot 1 fixed, slots 2..7 freely entered
// (including Grace / Unfinished Masterpiece and trailing blanks).
function flexRows(s) {
  const choices = offers(s);
  const out = s.to_dict(e).slots.map((x, i) => ({
    fixed: i === 0,
    effect_name: i === 0 ? "" : x.name,
    cand_name: x.rerollable ? (choices.find(c => c.slot === i)?.name || "") : "",
    retry_same: false
  }));
  while (out.length < 7) out.push({effect_name: "", cand_name: "", retry_same: false});
  return out;
}

// The prior replacement required rules off. The observed round uses rules on.
{
  const s = base(5,5);
  const after = e.predict_round_fast(s,false,false)[4].find(([i])=>i===3)[1];
  const r = run(s,after,[],{origin:"seed",max_counter:1});
  assert.deepEqual(r.matches.map(m=>[m.counter,m.history,m.history_rules]),[[1,[3],[false]]]);

  // A skip may be followed by a different rule without changing the skip itself.
  const next = skip(s);
  const check = {names:e.predict_round(next,0,false).rerolls.map(x=>x.name),special_rules:false};
  for (const max_counter of [1,10]) {
    const options = {origin:"seed",max_counter};
    assert.ok(run(s,s,[check],options).matches.some(m=>m.counter===1));
    assert.ok(!run(s,s,[{...check,special_rules:true}],options).matches.some(m=>m.counter===1));
  }
}

// SAVEDATA02 #1 and #8 after transfer and reveal. Only c=0 is from PC.
for (const [seed,g,level,fixed,slots,expected] of [
  [319284114,4,188,"+11",[
    [0x3f41,84,11,0x46,0,0],[0x5a80,78,0,13,0,1],[0xdb20,68,47,3,0,0],
    [0x92e0,73,86,9,0,0],[0x590c,0,0,12,0x82,0]
  ],[[0xc21e,91,0],[0xa051,90,9],[0xa031,88,72]]],
  [355791663,5,187,"-4.7%",[
    [0xd40a,91,47,0x45,0,0],[0xba1c,92,0,13,0,1],[0x3097,94,150,13,4,0],
    [0xd411,89,65,28,0,0],[0x2efc,93,77,27,0,0],[0x4fa3,0,0,12,2,0]
  ],[[0xe2e1,94,0],[0x774f,92,135],[0x190a,92,96],[0x3f41,95,11]]]
]) {
  const loaded = e.finalize_first_clear(e.stage_generate(0xd523,seed,g,level,2,false,"no"));
  const p = Nioh3.psOrigins(e,loaded).find(x=>x.id==="transfer");
  assert.equal(Nioh3.fixedOption(e,p).display_value,fixed);
  const initial = p.base.slots.slice();
  if (g===5) initial.splice(4,0,p.fill);
  const first = p.base.with({slots:initial});
  assert.deepEqual(initial.map(x=>x.key_tuple()),slots);
  assert.deepEqual(offers(first).map(x=>[x.effect_id,x.roll,x.value]),expected);
  function input(s) {
    const rows = flexRows(s);
    s.slots.forEach((x,i)=>{
      if (i && !x.is_grace) rows[i].value = Nioh3.formatValue(e.effects[x.effect_id].value_format,x.value);
    });
    return rows;
  }
  const args = {origin:"transfer",same_mode:"all",fixed_value:fixed,rows:input(first),max_counter:0};
  if (seed === 355791663) {
    // PC #8, transferred and revealed, special rules disabled.
    const disabled = e.predict_round(first, 0, false).rerolls;
    assert.deepEqual(disabled.map(x=>[x.name,x.value]), [
      ["通往饿鬼道的指引",0], ["一难的解除时间延长",135], ["对妖战术",9], ["属性攻击伤害降低",11]
    ]);
    const offRows = input(first);
    for (const x of disabled) offRows[x.slot].cand_name = x.name;
    const result = run(loaded,first,[],{...args,rows:offRows,special_rules:false});
    assert.ok(result.matches.some(m=>m.counter===0));
    assert.equal(run(loaded,first,[],{...args,rows:offRows}).matches.length,0);
  }
  const repaired = run(loaded,first,[],{...args,fixed_override:{name:p.fixed,value:fixed}});
  assert.ok(repaired.matches.some(m=>m.state.slots[0].roll===first.slots[0].roll));
  const auto = run(loaded,first,[],{rows:flexRows(first),origin:"auto",fixed:p.fixed,max_counter:0});
  assert.ok(auto.matches.some(m=>m.origin==="transfer" && m.counter===0));
  if (g===4) {
    const old = e.finalize_first_clear(e.stage_generate(0xd523,seed,3,186,2,false,"no"));
    assert.deepEqual(initial.slice(0,4),old.slots);
    const tooMany = flexRows(skip(first));
    tooMany[6].effect_name = "体力";
    assert.throws(()=>Nioh3.parseRows(e,p.base,tooMany,"transfer",true),/5～6/);
  }
  if (g===5) {
    assert.deepEqual(Nioh3.parseRows(e,p.base,flexRows(p.base),"transfer",true).order,[0,1,2,3,4]);
    assert.equal(args.rows[3].value,"-6.5%");
    for (const [name,id,roll,raw] of [
      [args.rows[3].effect_name,0xd411,89,65],[args.rows[3].effect_name,0xd411,93,67],
      ["体力",0xa73d,91,355],["体力",0xa73d,91,374]
    ]) {
      const value = Nioh3.formatValue(e.effects[id].value_format,raw);
      const opts = e.valueOptions(name,g,level,4);
      assert.ok(Nioh3.parseValue(value,opts).some(o=>o.candidates.some(c=>c.effect_id===id && c.roll===roll)));
      const rows = input(first);
      rows[3] = {...rows[3],effect_name:name,value};
      const parsed = Nioh3.parseRows(e,p.base,rows,"transfer",true,"all");
      assert.ok(parsed.options[3].flat().some(x=>x.effect_id===id && x.roll===roll && x.value===raw));
    }
  }
  const result = run(loaded,first,[],args);
  assert.deepEqual(result.matches.map(m=>[m.origin,m.counter]),[["transfer",0]]);
  assert.deepEqual(result.matches[0].state.slots,first.to_dict(e).slots);
  assert.equal(result.confirmed_unique,true);
  const after = skip(first), later = skip(after);
  assert.equal(after.slots.length,g+2);
  const rounds = [{painting:e.effects[after.slots.at(-2).effect_id].name,names:names(after)}, {names:names(later)}];
  const replay = run(loaded,first,rounds,args).matches[0];
  assert.equal(replay.counter,2);
  assert.deepEqual(replay.state.slots,later.to_dict(e).slots);
  const replaced = e.predict_round_fast(after)[4].find(([choice])=>choice===2)[1];
  const hit = run(loaded,replaced,[{names:names(skip(replaced))}],{
    ...args,rows:input(replaced),max_counter:3,same_mode:"auto"
  }).matches.find(m=>m.original_counter===2);
  assert.ok(hit.state.painting_done && hit.counter===3);
  assert.deepEqual(hit.state.slots,skip(replaced).to_dict(e).slots);
}

// A level-sensitive R3 slot, unlike the four in #1, changes at Lv.188.
{
  const loaded = e.finalize_first_clear(e.stage_generate(0xd523,23,4,188,2,false,"no"));
  const p = Nioh3.psOrigins(e,loaded).find(x=>x.id==="transfer");
  const old = e.finalize_first_clear(e.stage_generate(0xd523,23,3,186,2,false,"no"));
  const first = p.base.with({slots:[...old.slots,p.base.slots[4]]});
  const rows = flexRows(first), original = p.base.slots[3];
  assert.deepEqual([old.slots[3].value,original.value],[236,238]);
  rows[3].value = "+236";
  const opts = e.valueOptions(rows[3].effect_name,4,188,3,false,null,original);
  assert.ok(Nioh3.parseValue("+236",opts).some(o=>o.candidates.some(c=>c.roll===69)));
  const result = run(loaded,first,[],{origin:"transfer",rows,max_counter:0});
  assert.deepEqual(result.matches[0].state.slots,first.to_dict(e).slots);
}

// Actual zh-CN templates, including duplicate values across colors and rolls.
{
  const options = name => e.valueOptions(name,5,186);
  const parse = Nioh3.parseValue;
  const life = e.valueOptions("体力",5,200);
  const green = e.gd.meta.table_version === "3.01.01" ? 516 : 230;
  for (const [label,id] of [["绿 +" + green,0xe618],["白 +415",0xa73d]])
    assert.ok(parse(label,life).some(o=>o.candidates.some(c=>c.effect_id===id && c.roll===98)));
  assert.equal(e.gd.effects_in_order.filter(x => x.is_grace).length,36);
  assert.deepEqual(new Set(e._scroll_rows.map(x => x.value_format)),
    new Set(["percent_plus","percent_minus","integer_plus","integer","special"]));
  for (const [name,input,raw,display] of [
    ["速攻击伤害","＋１４．６％",146,"+14.6%"], ["冲刺精力消耗降低","－１０．１％",101,"-10.1%"],
    ["体力","379",379,"+379"], ["幸运","+49",49,"+49"]
  ]) {
    const opts = options(name), hits = parse(input,opts);
    assert.ok(hits.length);
    assert.ok(hits.every(o => o.raw_value === raw && o.display_value === display));
    assert.deepEqual(parse(String(raw),opts),hits);
    assert.deepEqual(parse(display.replace(/[+%−-]/g,""),opts),hits);
  }
  assert.equal(parse("绿 +49",options("幸运"))[0].candidates.length,10);
  assert.equal(parse("黄 +49",options("幸运")).length,0);
  assert.equal(parse("+10.1%",options("冲刺精力消耗降低")).length,0);
  const overlap = options("九十九化身持续时间延长");
  assert.deepEqual(parse("6.9%",overlap).map(o=>o.color_grade),[2,4]);
  assert.deepEqual(parse("6.9",overlap,4).map(o=>o.color_grade),[4]);
  assert.ok(options("精髓并存（共通）").every(o=>o.display_value === ""));
  assert.equal(parse("0",options("精髓并存（共通）")).length,0);
  assert.equal(Nioh3.formatValue("integer",20),"20");
}

// Force a different roll behind an unchanged name. Reverse search must
// progressively release just that slot, including in manual mode with evidence.
{
  const slots = legacy.slots.slice();
  slots[2] = e._make_slot(slots[2].effect_id,100,5,200,2);
  const target = legacy.with({slots,counter:6}), input = flexRows(target);
  const search = (mode,rows=input) => run(legacy,target,[],{
    rows, origin:"seed", max_counter:6, same_mode:mode
  });
  assert.equal(search("manual").matches.length,0);
  const auto = search("auto");
  assert.equal(auto.searched_layer,1);
  assert.equal(auto.confirmed_unique,false);
  assert.deepEqual(auto.matches.map(m=>m.counter),[6]);
  for (const field of [{retry_same:true},{value:slots[2].value}]) {
    const result = search("manual",input.map((x,i)=>i===2 ? {...x,...field} : x));
    assert.deepEqual(result.matches.map(m=>m.counter),[6]);
  }
  const blue = e.valueOptions("不消耗使役符",5,200).find(o=>o.color_grade===2);
  slots[2] = e._make_slot(blue.candidates[0].effect_id,95,5,200,2);
  const changedColor = flexRows(legacy.with({slots,counter:6}));
  changedColor[2].color_grade = 2;
  assert.deepEqual(search("manual",changedColor).matches.map(m=>m.counter),[6]);
  const transfer = run(r5,transferred,observed,{origin:"transfer",fixed_value:"+9999"});
  assert.equal(transfer.matches[0].counter,8);
  assert.ok(transfer.warnings.some(w=>w.includes("合轴固定数值")));
  assert.equal(transfer.confirmed_unique,false);
}

// Real SAVEDATA02 #13 (seed 343722594, R4 masterpiece -> R5, painted, 7 slots, c=5).
{
  const baseR5 = e.finalize_first_clear(e.stage_generate(0xd523, 343722594, 5, 186, 2, false, "auto"));
  const rows13 = [
    {fixed: true, effect_name: "", retry_same: false},
    {effect_name: "通往欲界的指引", cand_name: "通往修罗道的指引", retry_same: false},
    {effect_name: "速攻击伤害", cand_name: "咒之深奥", retry_same: false},
    {effect_name: "冲刺精力消耗降低", cand_name: "属性攻击伤害降低", retry_same: false},
    {effect_name: "精髓并存（共通）", cand_name: "武技精力消耗降低", retry_same: false},
    {effect_name: "幸运", cand_name: "近距离攻击精力伤害", retry_same: false},
    {effect_name: "天钿女的恩宠", cand_name: "", retry_same: false}
  ];
  const request = {base_state:baseR5.to_dict(e),rows:rows13,flexible:true,rounds:[],
    max_counter:5, origin:"auto", same_mode:"all"};
  workerRequest = request;
  const finish = Nioh3.psOrigins(e,request.base_state).find(p=>p.id==="finish");
  const reverse = Nioh3.inferCounter(e,finish.base,rows13,5,null,
    {origin:"finish",flexible:true,mode:"all",rounds:[]});
  assert.ok(reverse.combos > 1000000 && !reverse.truncated);
  assert.deepEqual(reverse.matches.map(m=>[m.counter,m.ambiguous]),[[5,false]]);
  const valued = rows13.map((r,i) => ({...r,...({
    2:{value:"+14.6%",color_grade:4}, 3:{value:"-10.1%"}, 5:{value:"绿 +49"}
  }[i])}));
  for (const body of [request,{...request,rows:valued},{...request,fixed_value:"+379"}]) {
    const result = Nioh3.calibrate(e,body);
    assert.equal(result.confirmed_unique,true);
    assert.deepEqual(result.matches.map(x=>[x.origin,x.counter,x.method]),[["finish",5,"forward"]]);
    assert.deepEqual(result.matches[0].history,[4,3,null,3,5]);
  }
  assert.deepEqual(Nioh3.calibrate(e,{...request,max_counter:4}).matches,[]);
  assert.throws(()=>Nioh3.calibrate(e,{...request,origin:"seed",fixed_value:"+379"}),/固定数值/);
  const parsed = Nioh3.parseRows(e,Nioh3.psOrigins(e,request.base_state)[0].base,valued,"finish",true,"all");
  assert.equal(parsed.options[5].flat().length,10);
  const badColor = valued.map((r,i)=>i===2 ? {...r,color_grade:0} : r);
  assert.throws(()=>Nioh3.calibrate(e,{...request,rows:badColor,origin:"finish"}),/槽位 3/);
  const large = Nioh3.calibrate(e,{...request,origin:"finish",max_counter:100});
  assert.ok(large.truncated && !large.confirmed_unique);
  assert.ok(large.warnings.some(w=>/优先补充槽位 [2-6]/.test(w)));
  const res = Nioh3.calibrate(e, {
    base_state: baseR5.to_dict(e), rows: rows13, flexible: true, rounds: [], max_counter: 100, origin: "auto"
  });
  assert.equal(res.matches.length, 1);
  assert.equal(res.matches[0].origin, "finish");
  assert.equal(res.matches[0].counter, 5);
  assert.equal(res.matches[0].state.slots.length, 7);
  assert.ok(res.matches[0].state.painting_done && res.matches[0].state.finishing_done);
  assert.deepEqual(res.matches[0].state.slots.map(x => x.roll), [94, 95, 95, 96, 91, 97, 0]);
  // Multi-round check after skipping once from counter 5 -> 6.
  const state5 = Nioh3.ScrollState.from_dict(res.matches[0].state);
  const state6 = skip(state5);
  const continued = Nioh3.calibrate(e,{...request,rounds:[{names:names(state6)}]});
  assert.deepEqual(continued.matches.map(m=>[m.original_counter,m.counter]),[[5,6]]);
  const res2 = Nioh3.calibrate(e, {
    base_state: baseR5.to_dict(e), rows: rows13, flexible: true,
    rounds: [{names: names(state6)}], max_counter: 100, origin: "auto"
  });
  assert.equal(res2.matches.length, 1);
  assert.equal(res2.matches[0].original_counter, 5);
  assert.equal(res2.matches[0].counter, 6);
  // Custom Grace entered in slot 7 still calibrates with a warning and preserves the Grace.
  const customGraceRows = rows13.map((r, i) => i === 6 ? {...r, effect_name: "稻荷神的恩宠"} : r);
  const resCustom = Nioh3.calibrate(e, {
    base_state: baseR5.to_dict(e), rows: customGraceRows, flexible: true, rounds: [], max_counter: 20, origin: "finish"
  });
  assert.equal(resCustom.matches.length, 1);
  assert.equal(resCustom.matches[0].counter, 5);
  assert.equal(resCustom.matches[0].state.slots[6].name, "稻荷神的恩宠");
  assert.ok(resCustom.warnings.some(w => w.includes("稻荷神的恩宠")));
  // Loading R4 masterpiece for a 7-slot R5 scroll gives an actionable error.
  const baseR4mp = e.finalize_first_clear(e.stage_generate(0xd523, 343722594, 4, 186, 2, false, "auto"));
  assert.throws(() => Nioh3.calibrate(e, {
    base_state: baseR4mp.to_dict(e), rows: rows13, flexible: true, rounds: [], max_counter: 20, origin: "auto"
  }), /R5 神宝/);
}

// 5-slot (R4 unpainted) & 6-slot (R4 painted, R5 unpainted, R4 masterpiece) with trailing blanks.
{
  const r3 = base(42,3,"no");
  assert.equal(r3.slots.length,4);
  assert.equal(run(r3,r3,[],{rows:flexRows(r3),max_counter:0}).matches[0].counter,0);
  const r4plain = base(332968808, 4, "no").with({counter: 2});
  assert.equal(r4plain.slots.length, 5);
  const m5 = Nioh3.calibrate(e, {
    base_state: base(332968808, 4, "no").to_dict(e), rows: flexRows(r4plain), flexible: true, rounds: [], max_counter: 10
  }).matches;
  assert.ok(m5.some(m => m.counter === 2 && m.state.slots.length === 5 && !m.state.painting_done));

  const r4painted = skip(r4plain.with({pity: 100}));
  assert.equal(r4painted.slots.length, 6);
  const m6 = Nioh3.calibrate(e, {
    base_state: base(332968808, 4, "no").to_dict(e), rows: flexRows(r4painted), flexible: true, rounds: [], max_counter: 10
  }).matches;
  assert.ok(m6.some(m => m.counter === 3 && m.state.slots.length === 6 && m.state.painting_done));

  // R5 unpainted (6 slots, slot 7 left blank).
  const r5unpainted = base(343722594, 5);
  const mR5_6 = Nioh3.calibrate(e, {
    base_state: r5unpainted.to_dict(e), rows: flexRows(r5unpainted), flexible: true, rounds: [], max_counter: 5, origin: "seed"
  }).matches;
  assert.equal(mR5_6[0].counter, 0);
  assert.equal(mR5_6[0].state.slots.length, 6);
  assert.ok(!mR5_6[0].state.painting_done);

  // R4 masterpiece (6 slots with 未完成的杰作, slot 7 left blank).
  const mR4mp = Nioh3.calibrate(e, {
    base_state: fresh.to_dict(e), rows: flexRows(fresh), flexible: true, rounds: history, max_counter: 10
  }).matches;
  assert.equal(mR4mp.length, 1);
  assert.equal(mR4mp[0].counter, 4);
  assert.equal(mR4mp[0].state.slots.length, 7);

  // Middle blank row is rejected.
  const gapped = flexRows(r4plain);
  gapped[5] = gapped[4];
  gapped[4] = {effect_name: "", cand_name: "", retry_same: false};
  assert.throws(() => Nioh3.calibrate(e, {
    base_state: base(332968808, 4, "no").to_dict(e), rows: gapped, flexible: true, rounds: [], max_counter: 5
  }), /槽位 5 当前词条不能为空/);
}

// A manual correction must not invent an origin by forcing or suppressing a star.
for (const [seed,g,level,extra,name,value] of [
  [318355534,3,188,false,"属性攻击伤害",58],
  [1022506807,4,190,true,"绝妙追杀",5],
  [805306377,4,190,true,"刚之深奥","绿"],
  [826881080,5,190,true,"武技精力消耗降低",73]
]) {
  const normal = e.finalize_first_clear(e.stage_generate(0xd523,seed,g,level,2,extra,"no"));
  assert.deepEqual(Nioh3.fixedTrials(e,normal,{name,value}),[]);
}

// A native star on the shifted R4 drop must not bypass the first-clear reveal.
{
  const args = [0xd523,805306374,4,190,2,true,"no"];
  const normal = e.finalize_first_clear(e.stage_generate(...args));
  const drop = e.stage_generate(...args,{preferredGraceMiss:true});
  assert.ok(drop.slots[0].is_star);
  assert.equal(drop.slots[2].effect_id,0x92e0);
  const correction = {name:"精髓并存（忍者）",value:"绿"};
  const trials = Nioh3.fixedTrials(e,normal,correction);
  assert.deepEqual(trials.map(t=>t.id),["seed"]);
  const revealed = trials[0].base;
  assert.deepEqual(revealed.slots.map(pair),[[0xcc9f,85],[0x8bda,91],[0x821b,91],[0xa73d,94],[0x5012,0]]);
  assert.deepEqual(revealed.slots[1],drop.slots[1]);
  const result = run(normal,revealed,[],{rows:flexRows(revealed),max_counter:0,
    origin:"seed",fixed_override:correction});
  assert.deepEqual(result.matches.map(m=>[m.method,m.counter]),[["forward",0]]);
}

// Non-Calamity slot 2 remains eligible for an ordinary first-clear star.
{
  const drop = e.stage_generate(0xdd82,208320368,4,185,2,false,"no");
  assert.equal(drop.slots[1].effect_id,0x1a67);
  const second = e.finalize_first_clear(drop).slots[1];
  assert.equal(second.effect_id,0x821b);
  assert.ok(second.is_star && !second.is_special_slot);
}

// PC co-op inv#14. Only the drop is observed. Calibration offers are synthetic.
{
  const args = [0xd523,337013313,4,182,2,false];
  const normal = e.finalize_first_clear(e.stage_generate(...args));
  const draws = [], index = Nioh3.Stream.prototype.index;
  let drop, stream;
  try {
    Nioh3.Stream.prototype.index = function(n) {
      if (!this.draws && this.state === 68577857 && n === 10000) stream = this;
      const result = index.call(this,n);
      if (this === stream) draws.push([n,Nioh3.Stream.index_from_word(this.state >>> 16,10000)]);
      return result;
    };
    drop = e.stage_generate(...args,"auto",{preferredGraceMiss:true});
  } finally {
    Nioh3.Stream.prototype.index = index;
  }
  assert.deepEqual(draws.slice(0,3),[[10000,8265],[21001,6207],[10000,1720]]);
  assert.deepEqual(draws.slice(3,10).map(x=>x[0]),Array(7).fill(7));
  assert.equal(draws.filter(([n])=>n===7).length,7);
  assert.deepEqual(drop.to_dict(e).slots.map(x=>[x.name,x.roll]),[
    ["合轴可继承稀有度",83],["通往畜生道的指引",88],["冲刺精力消耗降低",93],
    ["强攻击伤害",89],["未完成的杰作",0]]);
  const actual = e.finalize_first_clear(drop);
  const result = run(normal,actual,[],{rows:flexRows(actual),max_counter:5,
    fixed_override:{name:"合轴可继承稀有度",value:"蓝"}});
  assert.deepEqual(result.matches.map(m=>[m.method,m.counter]),[["forward",0]]);
  assert.deepEqual(result.matches[0].state.slots,actual.to_dict(e).slots);
  // A same-name change at counter zero must survive a failed forward search.
  const slots = actual.slots.slice();
  slots[1] = Nioh3.SlotState.from_dict({...slots[1],roll:89});
  const changed = actual.with({slots});
  const input = flexRows(changed);
  for (const x of offers(changed)) {
    input[x.slot].cand_value = x.value;
    input[x.slot].value = slots[x.slot].value;
  }
  const fallback = run(normal,changed,[],{origin:"seed",rows:input,max_counter:0,
    fixed_override:{name:"合轴可继承稀有度"}});
  assert.equal(fallback.matches[0].method,"reverse");
  assert.deepEqual(fallback.matches[0].state.slots,changed.to_dict(e).slots);
}

// PS screenshot. Offers and hidden rolls are synthetic, not player observations.
{
  const s = e.stage_generate(0xd523,826881080,5,190,2,true);
  const original = s.to_dict(e);
  const correction = {name:"一难的解除时间延长",value:"蓝 +13.7%"};
  assert.equal(original.slots[0].effect_id,0x1f63);
  assert.deepEqual(Nioh3.fixedTrials(e,s,correction).map(p=>p.id),["finish","seed"]);
  assert.ok(!Nioh3.fixedTrials(e,s,{name:correction.name,value:"蓝"}).some(p=>p.start));
  const [finish,transfer] = Nioh3.fixedTrials(e,s);
  assert.deepEqual(finish.base.to_dict(e).slots.map(x=>[x.name,x.roll,x.value]),[
    ["一难的解除时间延长",96,137],["通往修罗道的指引",93,0],["体力",95,504],
    ["武之深奥",93,150],["智之深奥",96,150],["牛头天王的恩宠",0,0]]);
  const first = skip(skip(finish.start));
  assert.deepEqual(first.slots,finish.base.slots);
  for (const [value,limit,method] of [[504,5,"forward"],[504,6,"reverse"],[509,5,"reverse"]]) {
    const input = flexRows(first);
    input[2].value = "+" + value;
    const result = run(s,first,[],{rows:input,max_counter:limit,fixed_override:correction});
    assert.deepEqual(result.matches.map(m=>[m.origin,m.method,m.counter]),[["finish",method,2]]);
    assert.ok(result.confirmed_unique);
    const expected = first.to_dict(e).slots;
    expected[2].value = value;
    assert.deepEqual(result.matches[0].state.slots,expected);
  }
  const t = transfer.start;
  assert.equal(t.slots[4],transfer.fill);
  const result = run(s,t,[],{rows:flexRows(t),max_counter:1,
    fixed_override:{name:transfer.fixed,value:"蓝 +13.4%"}});
  assert.deepEqual(result.matches.map(m=>[m.origin,m.method,m.counter]),[["transfer","forward",0]]);
  const finished = Nioh3.parseValue(correction.value,Nioh3.fixedOptions(e,finish,correction.name));
  assert.deepEqual([...new Set(finished.flatMap(o=>o.candidates.map(c=>c.roll)))],[96]);
  for (const roll of [95,96]) {
    const pairs = [[0x774f,roll],[0xcf2b,94],[0xe618,95],[0xdff0,95],[0xf9be,96],[0xc731,91]];
    const slots = pairs.map(([id,r],i)=>e._make_slot(id,r,5,190,i,0,+(i===1)));
    const observed = s.with({slots:[...slots,s.slots.at(-1)],counter:4,flags:0x20000000});
    const input = flexRows(observed);
    for (const i of [2,5]) input[i].value = slots[i].value;
    const body = {base_state:original,origin:"seed",fixed_override:correction,
      rows:input,flexible:true,max_counter:5};
    const result = Nioh3.calibrate(e,body);
    assert.ok(result.confirmed_unique);
    assert.equal(result.matches[0].counter,4);
    assert.deepEqual(result.matches[0].state.slots,observed.to_dict(e).slots);
    const next = skip(observed);
    const replay = Nioh3.calibrate(e,{...body,rounds:[{names:names(next)}]});
    assert.equal(replay.matches[0].counter,5);
    assert.deepEqual(replay.matches[0].state.slots,next.to_dict(e).slots);
    correctedRequest = body;
  }
  const check = fixed_override=>Nioh3.calibrate(e,{...correctedRequest,fixed_override});
  for (const name of ["","通往修罗道的指引","牛头天王的恩宠","未完成的杰作"])
    assert.throws(()=>check({name}),/槽位 1/);
  assert.throws(()=>check({...correction,value:"绿 +13.7%"}),/数值或颜色/);
  assert.throws(()=>check({name:"体力"}),/重复或互斥/);
  assert.throws(()=>Nioh3.calibrate(e,{...correctedRequest,rows:correctedRequest.rows.map(
    (r,i)=>i ? r : {...r,cand_name:"体力"})}),/固定槽/);
  assert.deepEqual(s.to_dict(e),original);
  assert.deepEqual(e.stage_generate(0xd523,826881080,5,190,2,true).to_dict(e),original);
}

checkWorker(workerRequest).then(() => console.log("PS calibration and worker checks passed"))
  .catch(error => { console.error(error); process.exitCode = 1; });
