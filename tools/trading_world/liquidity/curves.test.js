"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const directory = path.resolve(__dirname, "../../../docs/retail-curves");
const model = require(path.join(directory, "model.js"));
const evidence = fs.readFileSync(path.join(directory, "evidence.js"), "utf8");
const data = vm.runInNewContext(evidence + "\nCURVES", {});

test("offline price queries reproduce the audit on both paths and all clocks", () => {
  assert.equal(data.example.clocks.length, 4);
  for (const clock of data.example.clocks) {
    for (const branch of ["idle","shock"]) {
      for (const [t, price, buy, sell] of clock[branch + "_check"]) {
        const f = model.frame(clock, branch, t);
        assert.deepEqual(f.at(price).remaining, [buy, sell]);
      }
    }
  }
});

test("each leg uses only prior releases and local fills, with no price reversal", () => {
  for (const clock of data.example.clocks) {
    for (const branch of ["idle","shock"]) {
      for (const t of [0, Math.floor(clock.length/3), clock.length - 1]) {
        const f = model.frame(clock, branch, t);
        const prefix = {...clock, [branch]:clock[branch].filter(x => x[0] <= t)};
        const early = model.frame(prefix, branch, t);
        let last = [Infinity,0];
        for (let i = -f.radius; i <= f.radius; ++i) {
          const q = f.at(f.anchor + i);
          assert.deepEqual(q, early.at(f.anchor + i));
          assert.ok(last[0] >= q.remaining[0] && last[1] <= q.remaining[1]);
          for (const s of [0,1]) {
            assert.ok(q.remaining[s] >= 0 && q.remaining[s] <= q.capacity[s]);
            assert.ok(q.remaining[s] + f.used[s] <= f.due[s] && f.due[s] <= f.total[s]);
            if (t === clock.length - 1) assert.equal(f.due[s], f.total[s]);
          }
          last = q.remaining;
        }
      }
    }
  }
});

test("timing chart compares identical time grids and does not mix the two schedules", () => {
  for (const code of Object.keys(data.markets)) {
    for (const mode of ["tasks","curve","elastic"]) {
      for (const arm of ["pace500","pace2000"]) {
        const rows = data.timing[code][mode][arm];
        assert.deepEqual(Array.from(rows, row => row.second), [0,0.5,5,9.5,10,20,30,40,49.5,50,55,59.5]);
        for (const row of rows) {
          assert.equal(row.n, rows[0].n);
          assert.ok(Math.abs(row.impact - rows[0].impact - row.diff) < 0.00002);
          assert.ok(row.qty > 0 && row.qty <= (arm === "pace500" ? 500 : 2000));
        }
      }
    }
  }
});
