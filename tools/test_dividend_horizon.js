"use strict";
// Verify all packed tapes and the chart against independent EMA recurrences.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { setImmediate: nextTurn } = require("node:timers/promises");
const echarts = require("./debugger/vendor/echarts-5.6.0.min.js");
const base = path.join(__dirname, "../docs/dividend-lab");
const read = (file) => fs.readFileSync(path.join(base, file), "utf8");
const html = read("horizon.html");
for (const [, link] of html.matchAll(/(?:href|src)="([^#"]+)"/g)) {
  assert.ok(fs.existsSync(path.join(base, link)), link);
}
const { inflate, compute, PERIODS, refAt, byTick, CASES } = require(path.join(base, "horizon.js"));
const pack = JSON.parse(read("horizon/data.js").trim().slice("window.horizonPack=".length, -1));
function near(a, b, epsilon = 1e-9) {
  assert.ok(Math.abs(a - b) < epsilon, `${a} differs from ${b}`);
}
async function checkData() {
  assert.equal(Object.keys(pack.data).length, 100);
  assert.equal(pack.windows.length, 1500);
  assert.equal(pack.meta.audited_ticks, 0);
  assert.equal(pack.meta.skipped, 0);
  let total = 0;
  const [head, ...csv] = read("horizon/triggers.csv")
    .trim()
    .replace(/^\uFEFF/, "")
    .split(/\r?\n/)
    .map((s) => s.split(","));
  const triggers = csv.map((line) => Object.fromEntries(head.map((k, i) => [k, Number(line[i])])));
  for (const key of Object.keys(pack.data)) {
    const raw = await inflate(pack.data[key]);
    assert.equal(raw.length, 3000);
    total += raw.reduce((s, b) => s + b[6], 0);
    for (const p of PERIODS) {
      const n = p / 5,
        series = compute(raw, p);
      assert.equal(series.length, 15000 / p);
      let fast = series[0].candle[1],
        slow = fast,
        ema = 0;
      for (const [i, b] of series.entries()) {
        const rows = raw.slice(i * n, (i + 1) * n);
        const close = rows.at(-1)[1] / 100;
        assert.equal(b.start, p * i);
        assert.equal(b.end, (i + 1) * p - 1);
        assert.deepEqual(b.candle, [
          rows[0][0] / 100,
          close,
          Math.min(...rows.map((r) => r[2])) / 100,
          Math.max(...rows.map((r) => r[3])) / 100,
        ]);
        for (const [k, j] of [
          ["volume", 4],
          ["cents", 5],
          ["trades", 6],
          ["income", 8],
          ["chase", 16],
          ["exit", 17],
        ])
          assert.equal(
            b[k],
            rows.reduce((s, r) => s + r[j], 0),
          );
        assert.equal(b.held, rows.at(-1)[18]);
        assert.equal(b.center, rows.at(-1)[7]);
        assert.ok(b.held >= 0 && b.held <= 402000);
        fast = (11 * fast + 2 * close) / 13;
        slow = (25 * slow + 2 * close) / 27;
        const dif = fast - slow;
        ema = (8 * ema + 2 * dif) / 10;
        near(b.dif, dif);
        near(b.dea, ema);
        near(b.hist, 2 * (dif - ema));
        if (i < 19) assert.equal(b.ma20, null);
        else near(b.ma20, series.slice(i - 19, i + 1).reduce((s, u) => s + u.candle[1], 0) / 20);
      }
      const end = series[9].end;
      assert.equal(byTick(series, p, end - 1), series[8]);
      assert.equal(byTick(series, p, end), series[9]);
      assert.equal(byTick(series, p, p - 2), null);
      assert.deepEqual(compute(raw.slice(0, n * 10), p), series.slice(0, 10));
      if ([5, 20, 100].includes(p)) {
        for (const t of triggers.filter((t) => t.seed + "-" + t.stock === key)) {
          const active = series[refAt(p, t.tick)];
          near((100 * active.hist) / active.candle[1], t["hist" + p], 1e-6);
        }
      }
    }
  }
  assert.equal(total, pack.meta.trades);
  assert.equal(triggers.length, pack.surges.filter((r) => r.stock !== 5).length);
  const stub = [100, 100, 100, 100, 1, 100, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5];
  const empty = [null, null, null, null, 0, 0, 0, ...stub.slice(7)];
  const tiny = compute([stub, empty, stub, stub], 5);
  assert.equal(tiny[1].candle, null);
  assert.equal(tiny[1].hist, null);
  assert.equal(tiny[2].hist, 0);
  console.log("Verified 100 stocks, 300,000 base bars, all six periods and Python MACD comparison");
}
class El {
  constructor(label = "", value = "") {
    this.textContent = label;
    this.value = value;
    this.items = [];
    this.classList = {
      toggle: (name, on) => {
        this[name] = on;
      },
    };
  }
  setAttribute(k, v) {
    this[k] = v;
  }
  add(item) {
    this.items.push(item);
  }
  append(...items) {
    this.items.push(...items);
  }
  replaceChildren(...items) {
    this.items = items;
  }
  click() {
    if (!this.disabled) this.onclick();
  }
  querySelectorAll(k) {
    assert.equal(k, "button");
    return this.items;
  }
}
const elements = Object.fromEntries(Array.from(html.matchAll(/\bid="([^"]+)"/g), (m) => [m[1], new El()]));
const e = elements;
e.attribute.value = "rush";
e.avg.checked = true;
e.centers.checked = true;
e.directory.hidden = true;
const location = { hash: "" },
  charts = [],
  events = {};
const context = vm.createContext({
  Blob,
  atob,
  DecompressionStream,
  Response,
  location,
  Option: El,
  setTimeout,
  clearTimeout,
  history: {
    replaceState: (_, __, h) => {
      location.hash = h;
    },
  },
  window: {
    horizonPack: pack,
    addEventListener: (k, fn) => {
      events[k] = fn;
    },
  },
  document: { getElementById: (id) => e[id], createElement: () => new El() },
  echarts: {
    init(node) {
      const large = node === e.chart0;
      const x = echarts.init(null, null, {
        renderer: "svg",
        ssr: true,
        width: large ? 900 : 510,
        height: large ? 526 : 230,
      });
      const resize = x.resize.bind(x);
      x.resize = (extra) => resize(extra || { width: x.getWidth(), height: x.getHeight() });
      charts.push(x);
      return x;
    },
  },
});
async function ready() {
  const limit = Date.now() + 20000;
  while (e.study.inert && Date.now() < limit) await nextTurn();
  await nextTurn();
  assert.equal(e.study.inert, false, e.loading.textContent);
  assert.equal(e.loading.hidden, true, e.loading.textContent);
}
function draw(chart) {
  const s = chart.renderToSVGString();
  assert.ok(s.includes("MACD") && s.includes("<path"));
  assert.doesNotMatch(s, /\b(?:NaN|undefined|Infinity)\b/);
  return s;
}
async function screen() {
  vm.runInContext(read("shared-bars.js"), context);
  vm.runInContext(read("horizon.js"), context);
  await ready();
  assert.equal(location.hash, "#37200006-2-13259-20");
  assert.equal(e.universe.items.length, 11);
  assert.equal(e.segments.items.length, 15);
  assert.equal(e.stocks.items.length, 10);
  assert.equal(e.periods.items.length, 6);
  const [chart, small, large] = charts;
  for (const c of charts) draw(c);
  assert.match(e.read2.innerHTML, /T 13199/);
  assert.match(e.read0.innerHTML, /T 13259/);
  assert.match(e.read0.innerHTML, /分红中心/);
  const centerSeries = () => chart.getOption().series.filter((s) => s.name === "分红中心");
  const allS2 = await inflate(pack.data["37200006-2"]);
  assert.equal(centerSeries().length, 1);
  assert.equal(centerSeries()[0].data[662], allS2[2651][7]);
  assert.equal(chart.getOption().grid.length, 5);
  assert.match(draw(chart), /分红中心/);
  assert.ok(chart.getOption().series.some((s) => s.name === "追价"));
  e.centers.checked = false;
  e.centers.onchange();
  assert.equal(centerSeries().length, 0);
  assert.equal(chart.getOption().grid.length, 4);
  e.centers.checked = true;
  e.centers.onchange();
  assert.equal(e.period1.items.length, 5);
  assert.equal(e.period2.items.length, 5);
  assert.ok(e.period1.items.every((x) => x.value !== "20"));
  e.period1.value = "50";
  e.period1.onchange();
  e.period2.value = "250";
  e.period2.onchange();
  assert.equal(location.hash, "#37200006-2-13259-20-50-250");
  await events.hashchange();
  await ready();
  assert.equal(small.getOption().xAxis[0].data.length, 300);
  assert.equal(large.getOption().xAxis[0].data.length, 60);
  assert.match(e.read2.innerHTML, /T 13249/);
  e.period2.value = "50";
  e.period2.onchange();
  assert.equal(e.period1.value, "250");
  e.promote1.click();
  assert.equal(location.hash, "#37200006-2-13259-250-20-50");
  e.stocks.items[2].click();
  await ready();
  assert.equal(location.hash, "#37200006-3-13259-250-20-50");
  e.stocks.items[1].click();
  await ready();
  e.periods.items[1].click();
  assert.equal(location.hash, "#37200006-2-13259-20");
  e.asof.checked = true;
  e.asof.onchange();
  assert.equal(large.getOption().xAxis[0].data.at(-1), "13199");
  assert.equal(chart.getOption().xAxis[0].data.at(-1), "13259");
  assert.equal(centerSeries()[0].data.length, 663);
  assert.doesNotMatch(e.note.textContent, /最低/);
  e.at.value = "4";
  e.at.onchange();
  assert.match(e.read0.innerHTML, /尚未收线/);
  assert.match(e.read1.innerHTML, /T 4</);
  e.whole.click();
  e.asof.checked = false;
  e.asof.onchange();
  e.at.value = "13259";
  e.at.onchange();
  e.whole.click();
  assert.equal(chart.getOption().dataZoom[0].startValue, 0);
  e.fit.click();
  assert.ok(chart.getOption().dataZoom[0].startValue > 0);
  for (const [i, button] of e.periods.items.entries()) {
    button.click();
    assert.equal(button["aria-pressed"], "true");
    assert.equal(chart.getOption().xAxis[0].data.length, 15000 / PERIODS[i]);
    assert.ok(location.hash.endsWith("-" + PERIODS[i]));
    for (const c of charts) draw(c);
  }
  e.periods.items[1].click();
  for (const mode of ["rush", "inventory", "income", "dividend"]) {
    e.attribute.value = mode;
    e.attribute.onchange();
    assert.match(draw(chart), /研究归因/);
    assert.equal(centerSeries().length, 1);
    assert.equal(chart.getOption().grid.length, mode === "dividend" ? 4 : 5);
  }
  e.centers.checked = false;
  e.centers.onchange();
  assert.equal(e.attribute.value, "rush");
  assert.equal(centerSeries().length, 0);
  e.centers.checked = true;
  e.centers.onchange();
  e.avg.checked = false;
  e.avg.onchange();
  assert.ok(!chart.getOption().series.some((s) => s.name === "MA20"));
  e.single.click();
  assert.ok(e.board.solo);
  e.single.click();
  assert.ok(!e.board.solo);
  e.promote1.click();
  assert.ok(location.hash.endsWith("-5"));
  events.keydown({ key: "ArrowRight", preventDefault() {} });
  assert.equal(e.at.value, "13264");
  events.keydown({ key: "ArrowLeft", preventDefault() {} });
  assert.equal(e.at.value, "13259");
  e.prev.click();
  assert.ok(+e.at.value < 13259);
  e.next.click();
  assert.equal(e.at.value, "13259");
  e.segments.items[12].click();
  assert.match(e.note.textContent, /12000/);
  e.events.value = "0";
  e.events.onchange();
  assert.ok(+e.at.value < 2000);
  e.matrix.click();
  assert.equal(e.directory.hidden, false);
  e.universe.items[1].items[5].items[0].click();
  await ready();
  assert.equal(e.subject.textContent, "S5");
  e.seed.value = "37200010";
  e.seed.onchange();
  await ready();
  e.stocks.items[9].click();
  await ready();
  assert.match(location.hash, /^#37200010-10-/);
  for (let i = 0; i < CASES.length; i++) {
    e.cases.value = String(i);
    e.cases.onchange();
    await ready();
    assert.equal(location.hash, "#" + CASES[i].slice(1).join("-"));
    draw(chart);
  }
  location.hash = "#37200004-8-13499-20";
  await events.hashchange();
  await ready();
  const i = 652,
    px = chart.convertToPixel({ xAxisIndex: 0 }, i);
  const evt = { offsetX: px, offsetY: 45, target: null };
  chart.getZr().trigger("mousemove", evt);
  assert.match(e.read0.innerHTML, /T 13059</);
  assert.match(e.read2.innerHTML, /T 12999</);
  chart.getZr().trigger("click", evt);
  assert.equal(e.at.value, "13059");
  chart.getZr().trigger("globalout", {});
  e.whole.click();
  chart.dispatchAction({ type: "dataZoom", dataZoomIndex: 0, startValue: 600, endValue: 690 });
  assert.equal(chart.getOption().dataZoom[0].startValue, 600);
  for (const c of charts) c.resize({ width: 342, height: c === chart ? 480 : 219 });
  e.fit.click();
  for (const c of charts) draw(c);
  console.log("ECharts SVG, zoom, timeline, switches, synchronized cursor and as-of cutoff verified.");
}
(async () => {
  await checkData();
  await screen();
})()
  .catch((err) => {
    process.exitCode = 1;
    console.error(err);
  })
  .finally(() => {
    for (const c of charts) c.dispose();
  });
