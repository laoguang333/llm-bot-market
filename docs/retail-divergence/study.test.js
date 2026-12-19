"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {clock, groupBars, read} = require("./study.js");
const text = fs.readFileSync(path.join(__dirname, "evidence.js"), "utf8");
const data = JSON.parse(text.replace(/^const study = /, "").trim().slice(0, -1));

test("all represented markets and rates are consistent across products", () => {
  const {all, ...products} = data.products;
  for (let g = 0; g < 2; g++) {
    const subset = Object.values(products).map(p => p[g]);
    assert.equal(subset.reduce((s, v) => s + v.n, 0), all[g].n);
    for (const [i, row] of all[g].rows.entries()) {
      assert.ok(row.down + row.flat <= 1);
      assert.ok(row.full <= row.half && row.half <= row.down);
      for (const key in row) {
        const total = subset.reduce((s, v) => s + v.n * v.rows[i][key], 0);
        assert.ok(Math.abs(row[key] - total / all[g].n) < 1e-8);
      }
    }
  }
});

test("all stored examples meet the observable signal and keep their exact time", () => {
  assert.equal(clock(150), "00:25:00");
  assert.equal(clock(2232), "06:12:00");
  assert.ok(data.cases.length);
  for (const s of data.cases) {
    const t = data.before, first = s.bars.slice(t - 6, t - 3), last = s.bars.slice(t - 3, t);
    assert.ok(first.reduce((a, b) => a + b[5], 0) >= 16);
    assert.ok(first.reduce((a, b) => a + b[6], 0) >= 12);
    assert.ok(last.every(b => b[5] === 0 && b[6] === 0));
    assert.ok(s.bars.slice(t - 6, t - 1).every(b => b[3] < last.at(-1)[3]));
    for (const row of s.bars) assert.ok(row[6] <= row[5]);
    assert.equal(Object.keys(s.forks).length, 4);
    for (const prices of Object.values(s.forks)) assert.equal(prices.length, 18);
  }
});

test("aggregation preserves OHLCV, separates all future bars and aligns the alternate path", () => {
  for (const s of data.cases) {
    const t = data.before;
    for (const step of [1, 3, 6]) {
      const visible = groupBars(s, t, step, true, "buy_chase");
      const cut = groupBars(s, t, step, false, "buy_chase");
      assert.equal(cut.at(-1).sec, 0);
      assert.ok(cut.every(r => r.alternative === null && r.sec <= 0));
      assert.equal(cut.at(-1).time, clock(s.at));
      assert.equal(visible.find(r => r.sec === 60).alternative, s.forks.buy_chase[5]);
      assert.equal(visible.at(-1).alternative, null);
      assert.equal(visible.at(-1).sec, 300);
      for (const [i, bar] of visible.entries()) {
        const part = s.bars.slice(i * step, (i+1) * step);
        assert.equal(bar.start, part[0][0]);
        assert.equal(bar.end, part.at(-1)[3]);
        assert.equal(bar.high, Math.max(...part.map(r => r[1])));
        assert.equal(bar.low, Math.min(...part.map(r => r[2])));
        assert.equal(bar.volume, part.reduce((a, r) => a + r[4], 0));
        assert.equal(bar.sold, part.reduce((a, r) => a + r[14], 0));
        assert.ok(!read(bar).includes("NaN"));
      }
    }
  }
});

test("surviving lots, decisions and hypothetical stops are separate from executions", () => {
  assert.equal(data.risk.all[60].n, data.products.all[0].n);
  const times = [0, 10, 30, 60, 180, 300];
  for (const risk of [...Object.values(data.risk), ...data.cases.map(s => s.risk)]) {
    assert.deepEqual(Object.keys(risk).map(Number), times);
    let count = risk[0].initial, prior = risk[0].initial, exited = 0;
    for (const t of times) {
      const r = risk[t];
      assert.equal(r.initial, count);
      assert.equal(r.held + r.sold, count);
      assert.ok(r.unseen <= prior && r.unseen <= r.held);
      assert.ok(r.loss <= r.held && r.loss_unseen <= r.unseen);
      assert.ok(r.stop <= r.loss && r.stop_unseen <= r.loss_unseen);
      assert.ok(r.stop_filled >= exited && r.stop_filled <= r.sold);
      assert.ok(r.stop_filled <= r.stop_asked);
      prior = r.unseen;
      exited = r.stop_filled;
    }
  }
  for (const s of data.cases) {
    const start = data.before;
    for (const t of times) {
      const r = s.risk[t], rows = s.bars.slice(start, start + t / 10);
      assert.equal(r.initial, s.held);
      assert.equal(r.sold, rows.reduce((n, row) => n + row[14], 0));
      assert.equal(r.n, 1);
    }
    assert.equal(s.risk[60].stop_filled, s.stopped);
  }
});
