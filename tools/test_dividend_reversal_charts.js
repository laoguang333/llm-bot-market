"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");
const folder = path.join(__dirname, "../docs/dividend-lab");
const { turnBars, turnTotals } = require(path.join(folder, "turns.js"));
if (!process.argv[2]) {
  const page = fs.readFileSync(path.join(folder, "turns.html"), "utf8");
  for (const [, target] of page.matchAll(/(?:src|href)="([^"#]+)"/g)) {
    assert.ok(fs.existsSync(path.join(folder, target)), "Missing local asset " + target);
  }
}
const pack = fs.readFileSync(process.argv[2] || path.join(folder, "turns-data.js"), "utf8");
const text = pack.match(/window.turnPack="([A-Za-z0-9+/=]+)";/)[1];
const { groups, data } = JSON.parse(zlib.gunzipSync(Buffer.from(text, "base64")));
const nil = [null, null, null, null, 0, 0, 0, 1.25, 0, 0, 0, 0, 0, 0, 0, 0];
const x = [105, 106, 97, 110, 1, 106, 1, 2, 7, -7, 0, 0, 3, 1, 3, 1];
const y = [103, 100, 98, 111, 3, 308, 2, 3, 3, -3, 0, 0, 3, 2, 3, 2];
const z = turnBars([nil, x, y, nil, nil, nil, nil, nil], 20);
assert.deepEqual(z[0].candle, [1.05, 1, 0.97, 1.11]);
assert.equal(z[0].mean, 1.035);
assert.equal(z[0].income, 10);
assert.equal(z[0].center, 1.25);
assert.equal(z[1].mean, null);
assert.equal(z[1].candle, null);
assert.equal(turnTotals(z).direct, 3);
assert.throws(() => turnBars([x, y], 20));

for (const [key, series] of Object.entries(data)) {
  const native = turnBars(series, 5);
  assert.ok([400, 1200].includes(series.length), key);
  for (const period of [20, 50]) {
    const rows = turnBars(series, period);
    assert.deepEqual(turnTotals(rows), turnTotals(native), key);
    for (const bar of rows) {
      assert.ok(bar.direct >= 0 && bar.sales >= bar.direct && bar.sales <= bar.volume, key);
      assert.ok(bar.direct <= bar.toIncome, key);
      if (!bar.volume) {
        assert.equal(bar.candle, null, key);
        continue;
      }
      const [o, c, l, h] = bar.candle;
      assert.ok(l <= Math.min(o, c) && h >= Math.max(o, c) && l > 0, key);
      assert.ok(bar.mean >= l - 1e-8 && bar.mean <= h + 1e-8, key);
    }
  }
}
for (const g of groups)
  for (const item of g.items) {
    const [left, right] = item.ids.map((k) => data[k]);
    assert.equal(left.length, right.length);
    for (const [i, lines] of item.lines.entries()) {
      for (const [tick] of lines) assert.ok(tick >= 0 && tick < left.length * 5, i);
    }
    if (g.left === "触发后止盈") {
      const n = (item.lines[0][0][0] + 1) / 5;
      assert.deepEqual(left.slice(0, n), right.slice(0, n));
      assert.equal(turnTotals(turnBars(right, 5)).sales, 0);
    }
    if (g.left === "分批上涨") {
      assert.deepEqual(left.slice(0, 100), right.slice(0, 100));
      assert.ok(Math.abs(left.at(-1)[7] - left[0][7] - 18) < 1e-7);
    }
  }
const example = data[groups[0].items[0].ids[0]];
assert.deepEqual(
  groups[0].items[0].lines[0].map((m) => m[0]),
  [779, 1159, 1239],
);
const bars = turnBars(example, 20);
assert.equal(bars[38].mean.toFixed(2), "12.39");
assert.equal(bars[57].mean.toFixed(2), "11.22");
const fall = turnTotals(bars.slice(39, 58));
assert.equal(fall.sales, 440);
assert.equal(fall.direct, 196);
assert.equal(fall.trend, -18602);
assert.equal(fall.income, 7015);
assert.equal(turnTotals(bars.slice(53, 58)).income, 7776);
assert.equal(turnTotals(bars.slice(58, 62)).trend, 3465);
const matched = groups.find((g) => g.left === "触发后止盈");
if (matched) {
  const first = matched.items[0];
  assert.deepEqual(
    first.lines[0].map((m) => m[0]),
    [299, 699],
  );
  const after = turnTotals(turnBars(data[first.ids[0]], 20).slice(15, 35));
  assert.equal(after.sales, 4309);
  assert.equal(after.direct, 1270);
}
console.log("Verified", Object.keys(data).length, "market series in", groups.length, "groups.");
