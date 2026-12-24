"use strict";
// Decode all local data, independently rebuild trades and exercise the real
// ECharts renderer plus the UI's switches without a browser or a network.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const ec = require("./debugger/vendor/echarts-5.6.0.min.js");
const app = require("../docs/dividend-lab/cycle.js");
const view = path.resolve(__dirname, "../docs/dividend-lab");
const file = process.argv[2] || path.join(view, "cycle", "data.js");
const read = (f) => fs.readFileSync(f, "utf8").replaceAll("\r\n", "\n");
const js = read(file).trim();
assert.ok(js.startsWith("window.cycleStudy="));
const data = JSON.parse(js.slice("window.cycleStudy=".length, -1));
const { markets, book, pairs } = data;
const html = read(path.join(view, "cycle.html"));

function verifyPortable(portable) {
  assert.doesNotMatch(portable, /<script\s+src=|<link\s+rel="stylesheet"/i);
  const resources = Array.from(portable.matchAll(/<script>([\s\S]*?)<\/script>/gi), (m) => m[1]);
  assert.equal(resources.length, 3);
  const escape = (s) => s.replaceAll("</script>", "<\\/script>");
  assert.ok(resources[0] === escape(read(path.join(view, "../../tools/debugger/vendor/echarts-5.6.0.min.js"))));
  assert.ok(resources[1] === escape(js));
  assert.ok(resources[2] === escape(read(path.join(view, "cycle.js"))));
  assert.ok(portable.includes("<style>" + read(path.join(view, "cycle.css")) + "</style>"));
}

async function evidence() {
  assert.equal(markets.length, 2 * pairs.length);
  for (const m of markets) {
    const raw = await app.inflate(m.candles),
      b = await app.inflate(m.balances);
    assert.equal(raw.length, Math.ceil(m.ticks / m.width));
    for (const seat of m.groups.filter((g) => g.margin != null)) {
      assert.ok(seat.below_pct >= 0 && seat.below_pct <= 100.0000001);
      assert.ok(seat.below_before_cost_pct >= 0 && seat.below_before_cost_pct <= seat.below_pct + 1e-9);
      assert.ok(seat.mean_focus >= 0);
      assert.ok(
        Math.abs(
          seat.margin -
            (seat.initial / 2 + seat.capital - seat.saved + seat.paid + seat.trading_net + seat.bad_debt),
        ) < 1e-6,
      );
    }
    assert.equal(b[b.length - 1][0], m.ticks - 1);
    assert.equal(raw.at(-1)[7], m.multiple * 25);
    const calendar = m.growth_ticks || m.ticks;
    assert.ok(raw.filter((r) => r[0] >= Math.floor(calendar * 0.95)).every((r) => r[7] === m.multiple * 25));
    assert.equal(Math.max(...raw.slice(-5).map((r) => r[0])), m.ticks - 1);
    assert.equal(
      raw.reduce((sum, r) => sum + r[5], 0),
      m.stock.volume,
    );
    assert.equal(
      raw.reduce((sum, r) => sum + r[10], 0),
      m.stock.trades,
    );
    assert.ok(raw.flatMap((r) => [r[9]]).every((q) => q >= 0 && q <= m.supply));
    const tail = raw.filter((r, i) => i * m.width >= m.ticks * 0.95);
    if (tail.length && (m.ticks * 0.95) % m.width === 0 && m.market.focus_tail) {
      const price = tail.reduce((t, r) => t + r[6], 0) / tail.reduce((t, r) => t + r[5], 0) / 100;
      assert.ok(Math.abs(price - m.market.focus_tail) < 1e-8);
    }
    for (const width of [50, 500, 1000, 5000]) {
      if (width < m.width) continue;
      const bars = app.aggregate(raw, m.width, width);
      assert.equal(bars.length, Math.ceil(m.ticks / width));
      for (let i = 0; i < bars.length; i++) {
        const n = width / m.width;
        const part = raw.slice(i * n, (i + 1) * n);
        const trades = part.filter((r) => r[10]);
        const row = bars[i];
        assert.equal(row[0], Math.min((i + 1) * width, m.ticks) - 1);
        assert.equal(row[7], part.at(-1)[7]);
        assert.equal(row[9], part.at(-1)[9]);
        for (const k of [5, 6, 10, 12, 13, 14, 15])
          assert.equal(
            row[k],
            part.reduce((sum, r) => sum + r[k], 0),
          );
        assert.equal(row[1], trades[0]?.[1] || 0);
        assert.equal(row[2], trades.at(-1)?.[2] || 0);
        assert.equal(row[3], trades.length ? Math.min(...trades.map((r) => r[3])) : 0);
        assert.equal(row[4], trades.length ? Math.max(...trades.map((r) => r[4])) : 0);
      }
    }
  }
  for (const pair of pairs) {
    const [a, b] = app.selectPair(markets, pair.ticks, pair.seed, pair.policy, 10);
    assert.equal(b.multiple, 1);
    assert.equal(a.width, b.width);
    assert.ok(Math.abs(a.market.focus_tail / b.market.focus_tail - pair.tail_ratio) < 1e-8);
    const first = await app.inflate(a.candles),
      second = await app.inflate(b.candles);
    for (let i = 0; i < first.length && first[i][0] < Math.floor((a.growth_ticks || a.ticks) / 10); i++)
      assert.deepEqual(first[i], second[i]);
  }
  for (const c of book.cases) {
    const points = await app.inflate(book.points[c.arm]);
    assert.equal(points.length, 375);
    assert.equal(points[174][1], c.at_5374);
    assert.equal(points.at(-1)[1], c.at_5574);
    assert.ok(app.filters[c.arm]);
  }
  for (const b of data.events || []) {
    const raw = await app.inflate(b.points.replay);
    assert.equal(b.stages.length, 5);
    assert.equal(b.stages[2].end, b.tick);
    for (const c of b.cases) {
      const pts = await app.inflate(b.points[c.arm]);
      assert.ok(app.filters[c.arm]);
      assert.equal(pts.length, 290);
      assert.equal(pts[0][0], b.tick - 89);
      assert.equal(pts[89][1], c.trigger_cent);
      assert.equal(pts[139][1], c.at50_cent);
      assert.equal(pts[289][1], c.at200_cent);
      const same = c.first_change == null ? pts.length : c.first_change - pts[0][0];
      assert.deepEqual(pts.slice(0, same), raw.slice(0, same));
      assert.equal(c.first_change === null, !c.changed);
      if (c.lowest_cent !== null) assert.ok(c.lowest_cent <= Math.min(c.trigger_cent, c.at50_cent, c.at200_cent));
    }
  }
  for (const b of [book, ...(data.events || [])]) {
    assert.equal(b.inventory.length, b.flow.length);
    for (const pos of b.inventory) {
      const item = b.flow.find((r) => r.stage === pos.stage && r.group === pos.group);
      assert.equal(pos.net, item.net);
      assert.equal(pos.cancel_qty, item.cancel_bid);
      assert.ok(pos.cancel_under12 <= pos.cancel_qty);
      assert.ok(pos.sold_core_taker <= pos.sold_taker && pos.sold_taker <= item.active_sell);
    }
  }
  const dry = [4, 0, 0, 0, 0, 0, 0, 25, 21, 90, 0, 0, 0, 0, 0, 0];
  const wet = [9, 100, 95, 90, 102, 7, 665, 27, 19, 95, 1, 50, -5, 0, 0, 0];
  assert.deepEqual(app.aggregate([dry, wet], 5, 10)[0], [...wet.slice(0, 8), 20, ...wet.slice(9)]);
  assert.deepEqual(
    app.aggregate([dry, dry.map((x, k) => (k === 0 ? 9 : x))], 5, 10)[0].slice(1, 7),
    [0, 0, 0, 0, 0, 0],
  );
  console.log("Verified all OHLC, volume, matched prefixes, terminal centers and book interventions.");
}

function render(v, width, save) {
  const mock = global.document;
  delete global.document;
  const chart = ec.init(null, null, { renderer: "svg", ssr: true, width, height: 545 });
  try {
    const config = app.option(v, width < 650);
    assert.equal(config.grid.length, 3);
    chart.setOption(config);
    const svg = chart.renderToSVGString();
    assert.doesNotMatch(svg, /font-family:"/);
    assert.ok(svg.includes("<path") && svg.includes("<text") && !/NaN|Infinity|undefined/.test(svg));
    if (save) fs.writeFileSync(save, svg);
  } finally {
    chart.dispose();
    global.document = mock;
  }
}
class El {
  constructor(data = {}) {
    this.dataset = data;
    this.value = "";
    this.checked = false;
    this.listeners = {};
    this.hidden = false;
    this.clientWidth = 1100;
    this.textContent = "";
    this.innerHTML = "";
    this.attrs = {};
  }
  setAttribute(k, v) {
    this.attrs[k] = v;
  }
  addEventListener(k, cb) {
    this.listeners[k] = cb;
  }
}
async function controls() {
  const nodes = {};
  for (const m of html.matchAll(/\bid="([^"]+)"/g)) nodes[m[1]] = new El();
  const pages = Array.from(html.matchAll(/data-page="([^"]+)"/g), (m) => new El({ page: m[1] }));
  const ranges = Array.from(html.matchAll(/data-range="([^"]+)"/g), (m) => new El({ range: m[1] }));
  let resize;
  global.ResizeObserver = class {
    constructor(cb) {
      resize = cb;
    }
    observe() {}
  };
  global.document = {
    body: new El(),
    getElementById: (id) => nodes[id],
    querySelector: () => new El(),
    querySelectorAll: (key) => (key === "[data-page]" ? pages : ranges),
  };
  nodes.metric.value = "volume";
  nodes.arm.value = "10";
  nodes.population.value = "public";
  const handlers = {};
  let config;
  const fake = {
    init: () => ({
      on: (name, fn) => {
        handlers[name] = fn;
      },
      resize() {},
      dispatchAction: (e) => handlers.datazoom(e),
      setOption: (o) => {
        config = o;
      },
    }),
  };
  const machine = app.mount(data, fake);
  await machine.ready;
  const check = () => {
    assert.ok(nodes.problem.hidden, nodes.problem.textContent);
    for (const id of ["numbers", "readout", "legend", "tableA", "tableB"]) {
      assert.ok(nodes[id].innerHTML.length > 10, id);
      assert.doesNotMatch(nodes[id].innerHTML, /NaN|undefined|Infinity/);
    }
    if (!nodes.positions.hidden) {
      assert.match(nodes.tableE.innerHTML, /其中动用原仓/);
      assert.doesNotMatch(nodes.tableE.innerHTML, /NaN|undefined|Infinity/);
    }
    if (!nodes.comparison.hidden) {
      assert.ok(nodes.tableC.innerHTML.includes("S5 价格比"));
      assert.doesNotMatch(nodes.tableC.innerHTML, /NaN|undefined|Infinity/);
    }
    assert.ok(config.series.length >= 3);
    return machine.state();
  };
  const select = async (id, val) => {
    nodes[id].value = String(val);
    await nodes[id].listeners.change();
    return check();
  };
  let v = check();
  const svg = process.argv[4];
  const pathFor = (page) => (svg ? path.join(svg, page + ".svg") : undefined);
  if (svg) fs.mkdirSync(svg, { recursive: true });
  render(v, 1220, pathFor("price"));
  render(v, 400, pathFor("small"));
  assert.equal(v.page, "price");
  handlers.updateAxisPointer({ axesInfo: [{ axisDim: "x", value: 0 }] });
  assert.ok(nodes.readout.innerHTML.includes("涨跌"));
  handlers.datazoom({ batch: [{ start: 10, end: 15 }] });
  const span = machine.state().zoom.slice();
  v = await select("width", 250);
  assert.deepEqual(v.zoom, span);
  for (const k of ["public", "relative", "quotes", "private_net", "volume"]) {
    v = await select("metric", k);
    assert.equal(v.metric, k);
  }
  nodes.others.checked = true;
  await nodes.others.listeners.change();
  assert.ok(config.series.some((s) => s.name === "其他四股均价"));
  for (const k of ["draw", "tail", "start", "all"]) {
    ranges.find((e) => e.dataset.range === k).listeners.click();
    assert.ok(machine.state().zoom[0] <= machine.state().zoom[1]);
  }
  v = await select("arm", "1");
  assert.equal(v.b.multiple, 10);
  for (const p of [pairs.at(-1), pairs[0]]) {
    await select("ticks", p.ticks);
    await select("seed", p.seed);
    v = await select("policy", p.policy);
    assert.equal(v.a.seed, p.seed);
    assert.equal(v.a.policy, p.policy);
  }
  const overlayPair = pairs.find(
    (pair) =>
      pair.policy === "baseline" &&
      pairs.some(
        (other) => other.ticks === pair.ticks && other.seed === pair.seed && other.policy !== pair.policy,
      ),
  );
  if (overlayPair) {
    const other = pairs.find(
      (r) => r.ticks === overlayPair.ticks && r.seed === overlayPair.seed && r.policy !== "baseline",
    );
    await select("ticks", other.ticks);
    await select("seed", other.seed);
    await select("policy", "baseline");
    await select("arm", "10");
    await select("width", 5);
    await select("metric", "relative");
    v = await select("overlay", other.policy);
    assert.equal(v.b.policy, other.policy);
    assert.equal(v.a.multiple, v.b.multiple);
    assert.equal(v.rows.length, v.control.length);
    assert.equal(v.rows.at(-1)[0], v.control.at(-1)[0]);
    assert.ok(v.width >= Math.max(v.a.width, v.b.width));
    const series = config.series.find((s) => s.name === "对照价格比");
    const last = v.control.at(-1);
    assert.equal(series.data.at(-1), last[2] && last[11] ? last[2] / last[11] : null);
    assert.ok(nodes.readout.innerHTML.includes("价格比"));
    render(v, 1200, pathFor("overlay"));
    v = await select("policy", other.policy);
    assert.equal(v.b.policy, v.a.policy);
    assert.equal(v.b.multiple, 1);
  }
  const page = async (name) => {
    pages.find((e) => e.dataset.page === name).listeners.click();
    for (let i = 0; i < 1000 && machine.state().page !== name && nodes.problem.hidden; i++)
      await new Promise((resolve) => setTimeout(resolve, 5));
    assert.equal(check().page, name);
  };
  await page("funds");
  v = await select("population", "private");
  assert.deepEqual(v.visible, app.roles.slice(0, 4));
  if (v.a.timeline?.length) {
    assert.equal(nodes.turnover.hidden, false);
    assert.match(nodes.tableD.innerHTML, /本段注资/);
    assert.doesNotMatch(nodes.tableD.innerHTML, /NaN|undefined|Infinity/);
    const windows = v.a.timeline;
    assert.equal(windows.length, 20);
    assert.equal(
      windows.reduce((s, w) => s + w.entries, 0),
      v.a.market.entries,
    );
    assert.equal(
      windows.reduce((s, w) => s + w.selloffs, 0),
      v.a.market.events,
    );
    assert.equal(
      windows.reduce((s, w) => s + w.entries * v.a.market.subscription, 0),
      v.a.market.subscriptions,
    );
  }
  assert.equal(config.yAxis[1].axisLabel.formatter(10000), "10,000");
  render(v, 1210, pathFor("funds"));
  await page("shock");
  assert.equal(nodes.turnover.hidden, true);
  await select("filter", "keep");
  v = await select("stage", "recovery");
  assert.equal(v.stage.start, 5375);
  render(v, 1210, pathFor("shock"));
  for (const b of data.events || []) {
    v = await select("event", b.key);
    assert.deepEqual(v.zoom, [b.tick - 89, b.tick + 200]);
    assert.equal(v.stage.stage, "fall");
    v = await select("filter", b.points.skip ? "skip" : b.points.trend ? "trend" : "post");
    assert.equal(v.a.key, b.key);
    assert.equal(v.rows[89][1], b.cases.find((r) => r.arm === v.selected).trigger_cent);
    assert.equal(v.control[89][1], b.cases.find((r) => r.arm === "replay").trigger_cent);
    ranges.find((e) => e.dataset.range === "collapse").listeners.click();
    assert.deepEqual(v.zoom, [b.tick - 64, b.tick + 66]);
    if (b === data.events[0]) render(v, 1210, pathFor("first"));
    v = await select("stage", "after");
    assert.deepEqual(v.zoom, [b.tick + 39, b.tick + 200]);
  }
  await select("event", "original");
  assert.equal(check().control[174][0], 5374);
  nodes.plot.clientWidth = 375;
  resize();
  assert.ok(config.grid[0].left < 60);
  await page("price");
  check();
  console.log(
    "Switched seed, policy, period, metric, zoom and all three pages. Real ECharts SVG output verified.",
  );
}
(async () => {
  if (process.argv[3]) verifyPortable(read(process.argv[3]));
  await evidence();
  await controls();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
