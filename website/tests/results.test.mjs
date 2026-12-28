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
  const {sets, judged, groups, runs} = summarize(sample,"forward",5);
  assert.equal(sets.ahead.length,2);
  assert.equal(sets.wrong.length,3);
  assert.equal(judged,3);
  assert.equal(runs,2);
  assert.deepEqual(groups,[{count:1,mean:-2},{count:0,mean:null},{count:2,mean:20}]);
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
