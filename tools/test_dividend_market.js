"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const ec = require("./debugger/vendor/echarts-5.6.0.min.js");
const app = require("../docs/dividend-lab/market.js");
const root = path.resolve(process.argv[2] || path.join(__dirname, "../docs/dividend-lab"));
const read = (f) => fs.readFileSync(path.join(root, f), "utf8").replaceAll("\r\n", "\n");
const catalog = read("market/index.js").trim();
assert(catalog.startsWith("window.marketIndex="));
const data = JSON.parse(catalog.slice("window.marketIndex=".length, -1));
assert.equal(data.version, 1);
const known = new Map(data.markets.map((m) => [m.key, m]));
assert.equal(known.size, data.markets.length);
assert.deepEqual(
  app.accessGaps(
    [
      { s: 0, bands: [[0, 10]] },
      { s: 1, bands: [[10, 20]] },
    ],
    20,
  ),
  { missing: 0, losses: [] },
);
assert.deepEqual(
  app.accessGaps(
    [
      {
        s: 0,
        bands: [
          [2, 10],
          [15, 16],
        ],
      },
    ],
    20,
  ),
  {
    missing: 10,
    losses: [
      { start: 10, end: 15, lost: 0, gained: 0 },
      { start: 16, end: 20, lost: 0, gained: null },
    ],
  },
);
const get = async (m) => {
  const js = read("market/tape-" + m.key + ".js").trim();
  assert.equal(m.bytes, js.length + 1);
  assert(js.startsWith("window.marketTape(") && js.endsWith(");"));
  const [key, header, b64, desks] = JSON.parse("[" + js.slice("window.marketTape(".length, -2) + "]");
  assert.equal(key, m.key);
  await verifyPersonal(m, desks);
  return app.unpack(m, header, b64);
};
async function verifyPersonal(m, raw) {
  if (!m.traced) {
    assert.equal(raw, undefined);
    return;
  }
  const desks = await app.personal(m, raw),
    n = desks[0].length;
  assert.equal(n, m.earners + m.public + m.research);
  if (m.key === "rolling-10x-601501" && m.ticks === 600000) {
    const view = [0, 1, 2, 3, 4].map((s) => app.contract(desks, 4, s, 28412, m.ticks));
    assert(view.every((q) => !q.active));
    const { missing, losses } = app.accessGaps(view, m.ticks);
    assert.equal(missing, 8874);
    assert.equal(losses.length, 5);
    assert.deepEqual(losses[0], { start: 28412, end: 29314, lost: 0, gained: 1 });
  }
  const slots = Array(5).fill(0),
    close = Array(5).fill(0),
    cash = Array(5).fill(0);
  let swaps = 0;
  for (let id = 0; id < n; id++) {
    for (let s = 0; s < 5; s++) {
      const c = app.contract(desks, id, s, m.ticks - 1, m.ticks);
      assert.equal(
        c.bands.reduce((v, [start, end]) => v + end - Math.max(1, start), 0),
        c.duration,
      );
      assert.equal(c.next, null);
      if (c.active) {
        slots[s]++;
        close[s] += c.closing;
      }
      cash[s] += c.paid;
      swaps += c.count;
      if (desks[0][id][0] < 0) assert.equal(Math.abs(c.paid) + c.duration, 0);
      if (c.count > 0) {
        const t = desks[1][id][s][0];
        const start = app.contract(desks, id, s, t - 1, m.ticks),
          end = app.contract(desks, id, s, t, m.ticks);
        assert.equal(start.next.time, t);
        assert.equal(end.prev.time, t);
        assert.notEqual(start.active, end.active);
      }
    }
  }
  assert.equal(swaps, m.switches * 2);
  assert.deepEqual(slots, Array(5).fill(m.recipients));
  assert.deepEqual(
    close,
    m.stocks.map((v) => v.eligible),
  );
  assert.deepEqual(
    cash,
    m.stocks.map((v) => v.income),
  );
}
function render(g, mode, t, other = null) {
  const chart = ec.init(null, null, { renderer: "svg", ssr: true, width: 560, height: 584 });
  try {
    const cfg = app.plot(g, mode, 584, t, 4, other);
    assert.equal(cfg.grid.length, 5);
    assert.equal(cfg.xAxis.length, 5);
    chart.setOption(cfg);
    const svg = chart.renderToSVGString();
    assert.match(svg, /<path/);
    assert.doesNotMatch(svg, /NaN|undefined|Infinity/);
    if (!g.full) {
      chart.dispatchAction({
        type: "dataZoom",
        startValue: Math.max(g.pos - 10, 0),
        endValue: Math.min(g.pos + 20, g.times.length - 1),
      });
      assert.doesNotMatch(chart.renderToSVGString(), /NaN|Infinity/);
    }
  } finally {
    chart.dispose();
  }
}

async function test() {
  let checked = 0,
    verified = 0;
  for (const m of data.markets) {
    const rows = await get(m);
    assert.equal(m.stocks.length, 5);
    assert.equal(rows.length, 5);
    const pilot = m.ticks === 6500;
    const count = m.ticks / m.width;
    assert.equal(m.earners + m.public, pilot ? 400 : 4000);
    assert.equal(m.research, 4);
    assert.ok(app.policyNames[m.policy]);
    for (const [s, r] of rows.entries()) {
      assert.equal(r.close.length, count);
      assert.equal(m.stocks[s].name, "S" + (s + 1));
      assert.equal(r.center.at(-1), m.stocks[s].endCenter);
      assert.equal(
        r.volume.reduce((a, b) => a + b, 0),
        m.stocks[s].volume,
      );
      assert.equal(r.close.at(-1), m.stocks[s].close);
      assert.ok(m.stocks[s].mark20 > 0);
      if (m.traced) {
        assert.equal(r.sellers_30.length, count);
        assert.equal(r.sellers_5.length, count);
        assert.equal(
          r.taken.reduce((a, b) => a + b, 0),
          m.stocks[s].profit,
        );
        assert.equal(
          r.active_gain.reduce((a, b) => a + b, 0),
          m.stocks[s].gain,
        );
        assert.equal(r.rights_held.at(-1), m.stocks[s].eligible);
        assert(m.stocks[s].eligible <= m.stocks[s].float);
        assert(m.stocks[s].ever >= m.recipients);
      } else {
        assert.equal(app.locate(m, rows, s, "profit", 5), null);
      }
      for (let i = 0; i < count; i++) {
        assert.ok(
          r.low[i] > 0 &&
            r.low[i] <= Math.min(r.close[i], r.open[i]) &&
            r.high[i] >= Math.max(r.open[i], r.close[i]),
        );
        assert.ok(r.volume[i] > 0);
        if (m.traced)
          assert.ok(
            r.sellers_5[i] <= r.taken[i] &&
              r.sellers_5[i] <= r.sellers_30[i] &&
              r.taken[i] <= r.active[i] &&
              r.active_gain[i] <= r.active[i] &&
              r.active[i] <= r.volume[i] &&
              r.rights_held[i] >= 0 &&
              r.rights_held[i] <= m.stocks[s].float,
          );
        if (s === 4 && (i + 1) * m.width - 1 >= m.calendar * 0.95) assert.equal(r.center[i], 2500000 * m.multiple);
      }
      for (const mode of ["drop", "profit", "cluster", "trail", "gain", "trough", "loss", "plateau"]) {
        const t = app.locate(m, rows, s, mode, 50);
        if (t == null) {
          assert.ok(!["drop", "trough", "plateau"].includes(mode));
          continue;
        }
        const a = app.snapshot(m, rows, t)[s];
        const seq = app.chronology(m, r, t, s);
        assert.equal(seq.body.split("<tr>").length, 7);
        assert.doesNotMatch(seq.body + seq.title, /NaN|undefined|Infinity/);
        assert(a.p0 > 0 && a.p1 > 0 && a.volume > 0);
        const i = Math.floor(t / m.width),
          span = app.interval(m) / m.width;
        assert.equal(
          a.volume,
          r.volume.slice(i + 1, i + span + 1).reduce((x, y) => x + y, 0),
        );
        if (mode === "loss") assert.ok(m.rights?.tenure > 0 && a.loss > 0);
        if (mode === "drop") assert.ok(a.ret <= 0);
        if (mode === "profit") assert.ok(a.tagged > 0);
        if (mode === "cluster") {
          assert.ok(a.actors >= 5 && a.tagged > 0);
          for (let h = span; h < count; h++) {
            if (r.sellers_30[h] < 5) continue;
            let tp = 0,
              active = 0;
            for (let j = h - span + 1; j <= h; j++) {
              tp += r.taken[j];
              active += r.active[j];
            }
            assert.ok(tp * a.active <= active * a.tagged);
          }
        }
        if (mode === "trail")
          assert.ok(
            a.trailing > 0 &&
              a.trailing <= a.tagged &&
              ["trailing", "swing", "draw", "selection", "inflow", "withdraw90", "refund100", "both90"].includes(
                m.policy,
              ),
          );
        assert.equal(t % m.width, m.width - 1);
        assert.ok(t >= 0 && t + app.interval(m) < m.ticks);
      }
    }
    if (m.segments) {
      assert.equal(m.calendar, 600000);
      assert.equal(m.segments.knots.at(-1), 25 * m.multiple);
      assert.ok(m.segments.vwap.every((v) => v.length === 5 && v.every((p) => p > 0)));
      const table = app.stageTable(m, 4, 80000);
      assert.equal(table.split("<button").length, 41);
      assert.equal(table.split('aria-pressed="true"').length, 2);
      assert.doesNotMatch(table, /NaN|Infinity|undefined/);
      if (
        m.multiple === 10 &&
        ["waves", "swing", "draw", "selection", "inflow", "withdraw90", "refund100", "both90"].includes(m.policy)
      )
        assert.deepEqual(m.segments.knots, [25, 100, 100, 50, 137.5, 225, 175, 175, 250]);
    }
    const anchor = app.locate(m, rows, 4, "drop", 0);
    const width = Math.ceil(m.ticks / 400 / m.width) * m.width;
    const all = app.bars(m, rows, width, anchor, true);
    for (const [s, rr] of all.rows.entries()) {
      assert.equal(rr[0].o, rows[s].open[0]);
      assert.equal(rr.at(-1).c, rows[s].close.at(-1));
      assert.equal(
        rr.reduce((a, b) => a + b.v, 0),
        m.stocks[s].volume,
      );
      const lim = rows[s].high.reduce((a, b) => Math.max(a, b), 0);
      assert.equal(Math.max(...rr.map((x) => x.hi)), lim);
      checked++;
    }
    if (m.traced) verified++;
    if (!pilot && m.key === "baseline-10x-601501") {
      assert.equal(anchor, 188624);
      if (m.traced) {
        for (const [phase, tick] of Object.entries({
          full: 21874,
          lift: 83809,
          late: 262449,
          last40: 392959,
          plateau: 599489,
        })) {
          assert.equal(app.locate(m, rows, 4, "profit", 0, phase), tick);
          const [lo, hi] = app.bounds(m, phase);
          for (const mode of ["cluster", "drop", "trough", "profit", "gain"]) {
            const at = app.locate(m, rows, 4, mode, 0, phase);
            if (at !== null) assert.ok(at >= lo * m.width && at + 30 < hi * m.width);
          }
        }
      }
      const stats = app.snapshot(m, rows, anchor);
      assert.deepEqual(
        stats.map((v) => v.p0),
        [4415, 4741, 3299, 3873, 5709],
      );
      assert.deepEqual(
        stats.map((v) => v.p1),
        [4441, 4719, 3286, 3868, 4983],
      );
      assert.equal(stats[4].volume, 9233);
      assert.equal(stats[4].after, 5628);
      assert.equal(stats[4].net, -653);
      const fine = app.bars(m, rows, 5, anchor, false);
      const ref = known.get("baseline-1x-601501");
      const other = await get(ref);
      const large = app.comparison(all, { m: ref, rows: other });
      const small = app.comparison(fine, { m: ref, rows: other });
      assert.equal(small[4][fine.pos], 36.14);
      assert.match(app.readout(fine, 4, fine.pos, "price", small), /57.09/);
      assert.match(app.describe(m, stats[4]), /-12.72%/);
      assert.equal(app.flowTable(stats, 4).split("<tr ").length, 6);
      assert.equal(app.dataTable(m, 4).split("<tr ").length, 6);
      assert.equal(fine.times[fine.pos], anchor);
      render(all, "price", anchor, large);
      render(fine, "price", anchor, small);
      render(all, "center", anchor);
      render(all, "drawdown", anchor);
      render(all, "relative", anchor);
      assert.equal(fine.rows[4][fine.pos].relative, (4 * 5709) / (4415 + 4741 + 3299 + 3873));
      assert.match(app.readout(fine, 4, fine.pos, "relative"), /四股均价的 1\.399 倍/);
      render(fine, "volume", anchor);
      render(fine, "trend", anchor);
      for (const w of [5, 50, 500, 1000, 6000]) {
        const g = app.bars(m, rows, w, anchor, false);
        assert.ok(g.first[g.pos] <= anchor && anchor <= g.times[g.pos]);
      }
    }
    if (!pilot && m.key === "trailing-10x-601501") {
      assert.deepEqual(app.clusters(m, rows[4]), { n: 6, groups: 2, down: 1, falls: 1, at: 24394 });
      assert.equal(app.locate(m, rows, 4, "burst", 0, "full"), 24394);
      assert.equal(app.locate(m, rows, 4, "burst", 0, "lift"), null);
      assert.equal(app.locate(m, rows, 3, "burst", 0, "lift"), 103099);
      assert.equal(app.clusters(m, rows[3], "full").falls, 12);
    }
    if (m.key === "rolling-10x-601501") {
      assert.equal(m.recipients, pilot ? 120 : 1200);
      if (!pilot) {
        assert.deepEqual(
          m.stocks.map((v) => v.close),
          [8464, 8077, 7104, 6742, 14040],
        );
        assert.deepEqual(
          m.stocks.map((v) => v.mark20),
          [8427, 8077, 7093, 6731, 14097],
        );
        assert.equal(anchor, 120984);
        assert.equal(app.locate(m, rows, 4, "burst", 0), null);
        const sell = app.locate(m, rows, 4, "profit", 0, "lift");
        assert.equal(sell, 84369);
        assert.equal(app.snapshot(m, rows, sell)[4].tagged, 1435);
        assert.equal(app.snapshot(m, rows, anchor)[4].tagged, 0);
      }
      assert.ok(m.switches > (pilot ? 5000 : 100000));
      const fine = app.bars(m, rows, 5, anchor, false);
      for (const mode of ["pressure", "tag"]) render(fine, mode, anchor);
      render(all, "shares", anchor);
      assert.ok(m.stocks.every((stock) => stock.changes > 0));
    }
    if (!pilot && m.multiple === 10) {
      const control = known.get(
        m.key.replace("waves-", "rolling-").replace("swing-", "trailing-").replace("-10x-", "-1x-"),
      );
      if (!control && m.policy === "waves") {
        // This opening is a standalone path. No matched price counterfactual.
        assert.equal(m.seed, 603002);
        assert.equal(m.recipients, 1200);
        assert.equal(rows[4].center.at(-1), 25_000_000);
        const source = known.get("baseline-1x-" + m.seed);
        if (source) {
          // Different pool sizes round the same background dividend schedule
          // separately. Cross-check centers, not trades or private entitlements.
          const reference = await get(source);
          const step = Math.max(m.width, source.width);
          const tol = Math.ceil(1e5 * (1 / m.recipients + 1 / source.recipients)) + 1;
          for (let t = step - 1; t < m.ticks; t += step) {
            const a = Math.floor(t / m.width),
              b = Math.floor(t / source.width);
            const x = Math.min(8, Math.max(0, t / (m.calendar / 10) - 1));
            const j = Math.min(7, Math.floor(x));
            const v = m.segments.knots;
            const rise = (v[j] + (v[j + 1] - v[j]) * (x - j) - v[0]) * 100000;
            for (let s = 0; s < 5; s++) {
              const delta = rows[s].center[a] - reference[s].center[b];
              assert.ok(Math.abs(delta - (s === 4 ? rise : 0)) <= (s === 4 ? tol * 2 : tol));
            }
          }
        }
        continue;
      }
      assert.ok(control);
      const other = await get(control);
      const multiple = Math.max(m.width, control.width);
      for (let t = multiple - 1; t < m.ticks; t += multiple) {
        const i = Math.floor(t / m.width),
          j = Math.floor(t / control.width);
        for (let s = 0; s < 5; s++) {
          if (s !== 4) assert.equal(rows[s].center[i], other[s].center[j]);
          if (t < m.calendar / 10) assert.equal(rows[s].close[i], other[s].close[j]);
        }
      }
    }
  }
  console.log(
    data.markets.length,
    "markets",
    checked,
    "stocks",
    verified,
    "receipt studies, ECharts SVG and dataZoom checked",
  );
}
test().catch((e) => {
  console.error(e.stack?.slice(0, 1500) || e);
  process.exitCode = 1;
});
