"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");
const root = path.join(__dirname, "../docs/dividend-lab");
const { pressureBars, totals, poolBins, restoreItem } = require(path.join(root, "pressure.js"));
const input = fs.readFileSync(process.argv[2] || path.join(root, "pressure-data.js"), "utf8");
const { fields, groups } = JSON.parse(input.trim().slice("window.pressurePack=".length, -1));
const data = {};
if (!process.argv[2]) {
  const html = fs.readFileSync(path.join(root, "pressure.html"), "utf8");
  for (const [, link] of html.matchAll(/(?:href|src)="([^#"]+)"/g))
    assert.ok(fs.existsSync(path.join(root, link)), link);
  for (const section of ["crest", "exit", "cost", "join", "diffusion", "long"])
    assert.ok(groups.find((g) => g.code === section));
}
const keys = new Set();
for (const group of groups) {
  assert.ok(group.items.length && group.arms.length >= 2);
  for (const x of group.items) {
    assert.ok(!keys.has(x.slug));
    keys.add(x.slug);
    assert.equal(x.paths.length, group.arms.length);
    assert.equal(x.marks.length, group.arms.length);
    const seq = restoreItem(x, JSON.parse(zlib.gunzipSync(Buffer.from(x.payload, "base64"))));
    assert.equal(seq.length, x.paths.length);
    for (const [i, d] of seq.entries()) {
      if (data[x.paths[i]]) assert.deepEqual(data[x.paths[i]], d);
      data[x.paths[i]] = d;
      assert.ok(d && d.length === seq[0].length && x.paths[i].endsWith("/S" + x.stock));
      if (x.tick != null) {
        const end = (x.tick + 1) / 5;
        assert.deepEqual(d.slice(0, end), seq[0].slice(0, end));
        assert.ok(d.length >= end + 40);
      }
      for (const [tick] of x.marks[i]) assert.ok(tick >= 0 && tick < d.length * 5);
    }
    if (x.bins) {
      const bins = poolBins(x.bins);
      const sum = (i) => bins.reduce((a, b) => a + b[i], 0);
      assert.equal(sum(1), pressureBars(seq[0], 20, fields)[(x.tick + 1) / 20 - 1].held);
      for (const i of [0, 2]) {
        const filled = pressureBars(seq[i], 5, fields)
          .slice((x.tick + 1) / 5, (x.tick + 1) / 5 + 40)
          .reduce((a, b) => a + b.release_filled, 0);
        assert.ok(filled >= sum(i === 0 ? 2 : 3));
      }
      assert.ok(bins.every((b) => b[1] >= b[2] && b[1] >= b[3]));
    }
  }
}
for (const [name, raw] of Object.entries(data)) {
  assert.ok([400, 1200].includes(raw.length));
  assert.ok(raw.every((r) => r.length === 16 + fields.length && r[4] >= 0));
  const native = pressureBars(raw, 5, fields);
  const sums = totals(native, 0, native.length - 1);
  for (const length of [20, 50]) {
    let units = length / 5;
    const combo = pressureBars(raw, length, fields);
    assert.deepEqual(totals(combo, 0, combo.length - 1), sums, name);
    for (const [i, r] of combo.entries()) {
      const chunk = native.slice(i * units, i * units + units);
      const t = totals(chunk, 0, units - 1);
      assert.equal(r.held, chunk.at(-1).held);
      assert.equal(r.basis, chunk.at(-1).basis);
      assert.equal(r.center, chunk.at(-1).center);
      assert.deepEqual(r.candle, t.volume ? [t.open, t.close, t.low, t.high] : null);
      assert.equal(r.mean, r.volume ? r.cents / r.volume / 100 : null);
      assert.equal(r.chase, t.chase);
      assert.equal(r.bid, r.samples ? r.bid_depth / r.samples : null);
      assert.ok(r.chase <= r.volume && r.release_filled + r.sprint_filled <= r.volume - r.buy_taker);
      for (const k of ["release_filled", "sprint_filled", "volume", "sales", "income", "chase_passive"])
        assert.equal(r[k], t[k]);
    }
  }
}
// Tie each published example to the actual rolling tape seen by the reader.
if (!process.argv[2]) {
  for (const [name, count] of Object.entries({
    crest: 7,
    slow: 23,
    exit: 72,
    high: 41,
    late: 14,
    "fresh-fixed": 16,
    "fresh-quiet": 16,
    join: 56,
    cost: 72,
    diffusion: 48,
    depth: 48,
    profit: 20,
    long: 10,
  })) {
    assert.equal(groups.find((g) => g.code === name).items.length, count, name);
  }
  const lookup = (slug, index = 0) => {
    const item = groups.flatMap((g) => g.items).find((x) => x.slug === slug);
    return pressureBars(data[item.paths[index]], 20, fields);
  };
  const means = (bars, ticks) => ticks.map((t) => +bars[(t + 1) / 20 - 1].mean.toFixed(2));
  const high = lookup("crest-982229213-8");
  assert.deepEqual(means(high, [1639, 1819, 1879, 1919]), [12.02, 12.54, 14.3, 12.33]);
  const rise = totals(high, 91, 93);
  assert.deepEqual([rise.chase, rise.chase_passive, rise.sales], [14780, 11978, 2951]);
  assert.equal(totals(high, 94, 95).sprint_filled, 6862);
  const cost = lookup("cost-899664957-9");
  assert.equal(cost[49].held, 16330);
  assert.equal(totals(cost, 50, 59).release_filled, 6511);
  assert.deepEqual(
    [1, 0, 2].map((i) => means(lookup("cost-899664957-9", i), [1199])[0]),
    [11.54, 11.29, 11.44],
  );
  const during = lookup("diffusion-1961358464-3");
  const wild = lookup("profit-630974221-7");
  assert.deepEqual(means(wild, [939, 999, 1039]), [13.36, 16.09, 12.46]);
  assert.equal(totals(wild, 47, 49).chase, 14143);
  assert.equal(totals(wild, 50, 51).sprint_filled, 8015);
  assert.deepEqual(means(during, [739, 799, 839]), [12.24, 14.64, 12.1]);
  assert.ok(during[41].center > during[39].center);
  const cycle = lookup("late-630974221-2");
  assert.deepEqual(means(cycle, [5659, 5719, 5759]), [13.46, 15.46, 13.11]);
  assert.deepEqual(
    [275, 285, 298].map((i) => cycle[i].held),
    [23770, 194, 33918],
  );
  assert.equal(totals(cycle, 283, 285).chase, 18449);
  assert.equal(totals(cycle, 286, 287).chase, 142);
  for (const [slug, tick, initial, fast, slow, sold] of [
    ["high-185820067-1", 1040, 12.88, 11.93, 12.41, 5058],
    ["high-233428127-9", 1700, 14.62, 12.2, 14.39, 8916],
  ]) {
    const immediate = lookup(slug);
    assert.deepEqual(means(immediate, [tick - 1, tick + 39]), [initial, fast]);
    assert.deepEqual(means(lookup(slug, 1), [tick - 1, tick + 39]), [initial, slow]);
    assert.equal(totals(immediate, tick / 20, tick / 20 + 1).sprint_filled, sold);
  }
}
const empty = [null, null, null, null, 0, 0, 0, 12, ...Array(8 + fields.length).fill(0)];
const a = pressureBars([empty, empty, empty, empty], 20, fields)[0];
assert.equal(a.candle, null);
assert.equal(a.bid, null);
assert.equal(a.basis, null);
assert.deepEqual(
  poolBins([
    [1201, 15, 3, 0],
    [1204, 30, 4, 1],
    [1210, 20, 0, 0],
  ]),
  [
    [1200, 45, 7, 1],
    [1205, 0, 0, 0],
    [1210, 20, 0, 0],
  ],
);
console.log("verified", keys.size, "paired views,", Object.keys(data).length, "market series");
