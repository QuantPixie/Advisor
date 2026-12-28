import assert from "node:assert/strict";
import { test } from "node:test";
import { initial, summarize } from "../readonly/outcomes.js";
import { validView } from "../view.mjs";

const date = Math.floor(Date.now()/1000);
const result = (id, stance, stock, spy, changes = {}) => ({
  id, symbol:"NVDA", written:date-40*86400, stance, confirmed:date-39*86400,
  windows:[["2026-08-03","2026-08-10",stock,spy,false], null, null], ...changes,
});
const record = {
  asof:date, since:date-43*86400, absent:{
    history:{total:0, paired:[0,0,0], behind:[0,0,0]},
    forward:{total:1, paired:[1,0,0], behind:[1,0,0]},
  }, rows:[
    result(1,"buy", 2, 3),
    result(2,"reduce", -2, 0),
    result(3,"hold", 1, 0),
    result(4,"avoid", 0, 0),
    result(5,"accumulate", 0, 0.000001),
    result(6,"buy", 1, null),
    result(7,"buy", null, 1),
    result(8,"watch", null, null, {windows:[null,null,null]}),
    result(9,"avoid", 1, 2, {windows:[["2026-08-03","2026-08-10",1,2,true],null,null]}),
    result(10,"hold", -5, 0, {symbol:"TSLA",confirmed:null,written:date-45*86400}),
    result(11,"watch", 1, 2, {confirmed:0,windows:[]}),
  ],
};

test("negative excess is distinct from an incorrect direction, pending, neutral, and missing", () => {
  assert.equal(initial(record), "forward");
  const {sets, matched, groups, judged} = summarize(record,"forward",5);
  assert.equal(sets.all.length, 10);
  assert.equal(matched, 5);
  assert.ok(Math.abs(groups[0].mean - (-1.000001/2)) < 1e-9);
  assert.equal(groups[1].mean, 1);
  assert.equal(groups[2].mean, -1);
  assert.equal(judged, 3);
  const ids = rows => rows.map(item => item.row.id);
  assert.deepEqual(ids(sets.behind), [5,2,1]);
  assert.deepEqual(ids(sets.wrong), [5,1]);
  assert.deepEqual(ids(sets.tie), [4]);
  assert.deepEqual(ids(sets.pending), [11,8]);
  assert.deepEqual(ids(sets.missing), [9,7,6]);
  const older = summarize(record,"history",5,"TSLA");
  assert.equal(older.judged, 0);
  assert.deepEqual(ids(older.sets.behind), [10]);
  const later = summarize(record,"forward",20);
  assert.ok(later.groups.every(group => !group.count && group.mean === null));
  assert.equal(later.sets.pending.length, 10);
});

test("two rising stocks can still leave every directional call wrong", () => {
  const sample = {...record, rows:[result(1,"avoid",20,0), result(2,"reduce",20,0), result(3,"buy",-2,0)]};
  const {sets, judged, groups} = summarize(sample,"forward",5);
  assert.equal(sets.ahead.length,2);
  assert.equal(sets.wrong.length,3);
  assert.equal(judged,3);
  assert.deepEqual(groups,[{count:1,mean:-2},{count:0,mean:null},{count:2,mean:20}]);
});

const read = (rows, key, basis = "forward", period = 5) =>
  summarize({...record, rows}, basis, period).methods.find(m => m.key === key);
const at = (id, stance, stock, spy, hours, changes = {}) =>
  result(id, stance, stock, spy, {written:date-40*86400+hours*3600, confirmed:date-39*86400+hours*3600, ...changes});
const later = {windows:[["2026-08-04","2026-08-11",3,1,false],null,null]};

test("trailing SPY splits into neutral, defended and wrong, with wrong calls that beat SPY apart", () => {
  const {sets} = summarize({...record, rows:[at(1,"hold",-1,0,0), at(2,"reduce",-1,0,1), at(3,"buy",-1,0,2), at(4,"avoid",1,0,3), at(5,"buy",1,0,4)]},"forward",5);
  const ids = key => sets[key].map(r => r.row.id);
  assert.deepEqual(["neutral","defended","behindWrong","aheadWrong"].map(ids), [[1],[2],[3],[4]]);
  assert.equal(sets.behind.length, 3);
  assert.deepEqual(ids("wrong"), [4,3]);
});

test("a window is one vote however many reports it holds, and every report stays listed", () => {
  const rows = [at(1,"buy",-2,0,0), at(2,"hold",-2,0,1), at(3,"reduce",-2,0,2), at(4,"reduce",-2,0,3), at(5,"buy",3,1,9,later)];
  const each = read(rows,"each"), equal = read(rows,"equal");
  assert.deepEqual([each.behind,each.units,each.correct,each.judged], [4,5,3,4]);
  assert.deepEqual([equal.behind,equal.units,equal.judged], [1,2,2]);
  assert.ok(Math.abs(equal.correct - (2/3 + 1)) < 1e-9);
  assert.equal(equal.ids.size, 5);
  assert.deepEqual([equal.share.get(1), equal.share.get(5)], [4,1]);
});

test("the last and first directions skip neutral advice and follow confirmation before writing", () => {
  const rows = [at(1,"buy",-2,0,0), at(2,"reduce",-2,0,1), at(3,"hold",-2,0,2)];
  assert.deepEqual([...read(rows,"last").ids], [2]);
  assert.deepEqual([...read(rows,"first").ids], [1]);
  // Written first, confirmed last.
  rows[0].confirmed = date-39*86400+5*3600;
  assert.deepEqual([...read(rows,"last").ids], [1]);
  assert.equal(read(rows,"last").correct, 0);
  const past = rows.map(row => ({...row, confirmed:null}));
  assert.deepEqual([...read(past,"last","history").ids], [2]);
});

test("conflicts, ties, gaps and unconfirmed reports never get a guessed direction", () => {
  const clash = [at(1,"buy",-2,0,0), at(2,"buy",-2,0,1), at(3,"reduce",-2,0,1)];
  const last = read(clash,"last");
  assert.deepEqual([last.units,last.judged,last.unclear], [0,0,1]);
  assert.equal(read(clash,"first").judged, 1);
  assert.equal(read(clash,"runs").unclear, 1);
  const level = read([at(1,"buy",1,1,0)],"last");
  assert.deepEqual([level.units,level.judged], [1,0]);
  const holes = [at(1,"buy",null,1,0), at(2,"buy",1,2,1,{windows:[["2026-08-03","2026-08-10",1,2,true],null,null]}),
    at(3,"reduce",0,0,2,{confirmed:0,windows:[]})];
  for (const key of ["equal","last","first"]) assert.equal(read(holes,key).units, 0, key);
  assert.ok(!read(holes,"runs").ids.has(3));
});

test("a run is scored by the report that opened it, and neutral advice ends it", () => {
  const rows = [at(1,"buy",-2,0,0), at(2,"accumulate",-2,0,1), at(3,"hold",-2,0,2), at(4,"buy",3,1,3,later),
    at(5,"reduce",0,0,4,{windows:[null,null,null]}), at(6,"avoid",3,1,5,later), at(7,"buy",3,1,0,{symbol:"TSLA"})];
  const runs = read(rows,"runs");
  assert.deepEqual([...runs.ids].sort(), [1,4,5,7]);
  assert.deepEqual([runs.units,runs.judged,runs.correct,runs.waiting], [3,3,2,1]);
});

test("only complete typed result rows can enter either signed scorecard", () => {
  for (const name of ["zh-scorecard","en-scorecard"]) {
    assert.ok(validView(name,{record}));
    assert.ok(validView(name,{groups:[]}));
    assert.ok(!validView(name,{record:{...record, free_text:"extra"}}));
    assert.ok(!validView(name,{record:{...record, absent:{...record.absent,forward:{total:1,paired:[0,0,0],behind:[1,0,0]}}}}));
    assert.ok(validView("results-1",record));
    assert.ok(!validView("results-1",{...record,secret:"hidden"}));
    assert.ok(!validView(name,{record:{...record, rows:[...record.rows,record.rows[0]]}}));
    for (const patch of [{id:-1},{symbol:"XXXX"},{reason:"text"},{stance:"short"},{confirmed:date+1},
      {confirmed:null},{confirmed:1},{windows:[["2026-08-03","2026-08-10","text",null,false],null,null]},
      {windows:[["2026-08-10","2026-08-03",0,null,false],null,null]},{windows:[]}]) {
      assert.ok(!validView(name,{record:{...record,rows:[{...record.rows[0],...patch}]}}), JSON.stringify(patch));
    }
  }
});

test("publication batches keep the order in which advice was written", () => {
  const batch=[at(1,"buy",2,0,1),at(2,"avoid",2,0,2)];
  batch[0].confirmed=batch[1].confirmed;
  assert.deepEqual([...read(batch,"first").ids],[1]);
  assert.deepEqual([...read(batch,"last").ids],[2]);
  assert.equal(read(batch,"runs").units,2);
});

test("a signed record accepts only complete, consistent numerical forecasts", () => {
  const shown = {prediction:[62,-2,1,5,-4,6],update:false};
  const accepts = patch => validView("zh-scorecard",{record:{...record, rows:[{...record.rows[0],...patch}]}});
  assert.ok(accepts(shown));
  for (const patch of [{update:1},{prediction:[100,-2,1,5,-4,6]},{prediction:[0,-3,1,5,-4,6]},
      {prediction:[50,-1,4,2,-3,2]},{prediction:[0]},{memo:"hidden"},{material:"private"}])
    assert.ok(!accepts({...shown,...patch}));
  assert.ok(!validView("zh-scorecard",{record,assessment:{history:{all:{last:{right:999,judged:1}}},forward:{}}}));
});
