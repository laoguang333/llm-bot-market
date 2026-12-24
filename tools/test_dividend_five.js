"use strict";
// Verify aggregates independently and drive the local controls with the
// project's real ECharts SVG renderer. No browser process or network access.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { setImmediate: nextTurn } = require("node:timers/promises");
const ec = require("./debugger/vendor/echarts-5.6.0.min.js");
const base = path.resolve(__dirname, "../docs/dividend-lab");
const source = path.resolve(process.argv[2] || path.join(base, "five"));
const read = (name) => fs.readFileSync(path.join(base, name), "utf8");
const pack = JSON.parse(
  fs.readFileSync(path.join(source, "data.js"), "utf8").trim().slice("window.fivePack=".length, -1),
);
const caseSource = fs.readFileSync(path.join(source, "cases.js"), "utf8").trim();
const records = JSON.parse(caseSource.slice("window.fiveCases=".length, -1));
assert.deepEqual(Object.keys(records), pack.keys);
const app = require(path.join(base, "five.js"));
const html = read("five.html");
if (process.argv[3]) {
  const portable = fs.readFileSync(path.resolve(process.argv[3]), "utf8").replaceAll("\r\n", "\n");
  assert.doesNotMatch(portable, /<script\s+src=|<link\s+rel="stylesheet"/i);
  const inline = Array.from(portable.matchAll(/<script>([\s\S]*?)<\/script>/gi), (m) => m[1]);
  assert.equal(inline.length, 4);
  const embedded = (source) => source.replaceAll("\r\n", "\n").replaceAll("</script>", "<\\/script>");
  assert.ok(inline[0] === embedded(read("../../tools/debugger/vendor/echarts-5.6.0.min.js")));
  assert.ok(inline[1] === fs.readFileSync(path.join(source, "data.js"), "utf8").trim());
  assert.ok(inline[2] === embedded(caseSource));
  assert.ok(inline[3] === embedded(read("five.js")));
  assert.ok(portable.includes("<style>" + read("five.css").replaceAll("\r\n", "\n") + "</style>"));
  console.log("Verified self-contained HTML against all five local resources");
}

async function evidence() {
  let bars = 0;
  for (const key of pack.keys) {
    const market = pack.markets[key];
    const row = market.row;
    const raw = await app.inflate(market.tape);
    const book = records[key];
    assert.equal(book.complete, row.entries);
    assert.ok(book.opening.length === 5 && book.opening.every((x) => x > 0));
    assert.equal(book.examples.length > 0, book.complete > 0);
    const visited = new Set();
    for (const c of book.examples) {
      const id = c.account + "-" + c.generation;
      assert.ok(!visited.has(id));
      visited.add(id);
      const { stop, exit, entry } = c;
      assert.ok(c.entered <= c.reviewed && c.reviewed <= c.breached && c.breached < stop.tick);
      assert.ok(stop.tick < exit.tick && exit.tick < entry.tick && entry.tick < row.ticks);
      assert.ok(exit.tick < exit.deadline && exit.deadline <= entry.tick);
      assert.ok(raw.people[Math.floor(exit.tick / 5)][3] > 0 && raw.people[Math.floor(entry.tick / 5)][4] > 0);
      assert.ok(stop.equity < c.entry_equity || (stop.equity < c.review_equity && stop.equity < c.reference));
      if (c.tag === "first_sale") assert.ok(exit.sold >= 10);
      if (c.tag === "again") assert.ok(c.generation > 0);
      if (c.tag === "recent") assert.ok(stop.equity >= c.entry_equity);
      if (!row.liquidations) assert.deepEqual(exit.shares, entry.shares);
      for (const e of [stop, exit, entry])
        assert.ok(e.shares.length === 5 && e.shares.every(Number.isSafeInteger));
    }
    assert.equal(raw.series.length, 5);
    assert.equal(raw.people.length, Math.ceil(row.ticks / 5));
    bars += raw.people.length * 5;
    assert.equal(
      raw.people.reduce((v, b) => v + b[3], 0),
      row.exits,
    );
    assert.equal(
      raw.people.reduce((v, b) => v + b[4], 0),
      row.entries,
    );
    assert.equal(Math.min(...raw.people.map((b) => b[5])), row.min_trading);
    for (const [i, h] of raw.holdings.entries()) {
      assert.equal(h[0], Math.min(50 * (i + 1), row.ticks) - 1);
      assert.ok(h[1] >= 0 && h[2] >= 0);
    }
    if (row.arm === "none") assert.equal(raw.holdings.length, 0);
    for (const p of [5, 20, 50, 100, 250, 500]) {
      const view = app.aggregate(raw, p, row.ticks);
      assert.equal(view.length, Math.ceil(row.ticks / p));
      const [lo, hi] = app.stressWindow(view);
      assert.equal(Math.min(...view.slice(lo, hi + 1).map((x) => x.minimum)), row.min_trading);
      let n = 0;
      for (const [i, v] of view.entries()) {
        assert.equal(v.start, i * p);
        assert.equal(v.end, Math.min(row.ticks, (i + 1) * p) - 1);
        assert.ok(v.at >= v.start && v.at <= v.end);
        const available = raw.holdings.findLast((h) => h[0] <= v.end);
        assert.deepEqual(v.pairs, available || null);
        assert.equal(v.average, raw.series.reduce((total, s) => total + s[Math.floor(v.end / 5)][7], 0) / 5);
        assert.equal(v.observed, raw.series.reduce((total, s) => total + s[Math.floor(v.end / 5)][8], 0) / 5);
        assert.equal(v.empty + v.trading + v.closing, row.ordinary);
        assert.ok(v.minimum >= row.floor && v.trading >= v.minimum);
        const a = v.start / 5,
          z = Math.floor(v.end / 5) + 1;
        assert.equal(v.trading, raw.people[z - 1][0]);
        for (let s = 0; s < 5; s++) {
          const r = v.stocks[s],
            data = raw.series[s].slice(a, z),
            traded = data.filter((x) => x[4]);
          assert.equal(
            r.volume,
            data.reduce((total, x) => total + x[4], 0),
          );
          assert.equal(r.center, data.at(-1)[7]);
          assert.equal(
            r.income,
            data.reduce((total, x) => total + x[9], 0),
          );
          if (traded.length) {
            assert.deepEqual(
              r.candle,
              [
                traded[0][0],
                traded.at(-1)[1],
                Math.min(...traded.map((x) => x[2])),
                Math.max(...traded.map((x) => x[3])),
              ].map((x) => x / 100),
            );
          } else assert.equal(r.candle, null);
          n += r.count;
        }
      }
      assert.equal(n, row.trades);
    }
  }
  const stub = {
    series: Array(5).fill([[null, null, null, null, 0, 0, 0, 1, 2, 0, 0, 0]]),
    people: [[99, 1, 0, 0, 0, 96, 1]],
  };
  const empty = app.aggregate(stub, 20, 3)[0];
  assert.equal(empty.stocks[0].candle, null);
  assert.equal(empty.end, 2);
  assert.equal(empty.at, 1);
  console.log("Checked", pack.keys.length, "markets and", bars, "base candles at six periods");
}

class Element {
  constructor() {
    this.value = "";
    this.items = [];
    this.textContent = "";
    this.hidden = true;
  }
  set innerHTML(text) {
    this.html = text;
    const choices = Array.from(text.matchAll(/<option value="([^"]+)"/g), (m) => m[1]);
    if (choices.length) this.value = choices[0];
    this.items = Array.from(text.matchAll(/<button[^>]*data-(key|i)="([^"]+)"/g), (m) => ({
      dataset: { [m[1]]: m[2] },
    }));
  }
  get innerHTML() {
    return this.html;
  }
  querySelectorAll(selector) {
    assert.equal(selector, "button");
    return this.items;
  }
}

async function exercise(mobile) {
  const el = Object.fromEntries(Array.from(html.matchAll(/\bid="([^"]+)"/g), (m) => [m[1], new Element()]));
  const width = mobile ? 357 : 1280;
  const chart = ec.init(null, null, { ssr: true, renderer: "svg", width, height: mobile ? 660 : 745 });
  let count = 0;
  const set = chart.setOption.bind(chart);
  chart.setOption = (o, ...args) => {
    set(o, ...args);
    count++;
  };
  const ctx = vm.createContext({
    atob,
    Blob,
    Response,
    DecompressionStream,
    document: { getElementById: (id) => el[id] },
    window: { fivePack: pack, fiveCases: records, innerWidth: width, addEventListener: () => {} },
    echarts: { init: () => chart },
  });
  async function check(fn) {
    const before = count;
    fn();
    const end = Date.now() + 10000;
    while (count === before && el.problem.hidden && Date.now() < end) await nextTurn();
    assert.equal(el.problem.hidden, true, el.problem.textContent);
    assert.ok(count > before, "chart failed to refresh");
    const svg = chart.renderToSVGString();
    assert.match(svg, /成交价/);
    assert.match(svg, /普通交易员/);
    assert.doesNotMatch(svg, /\b(?:NaN|undefined|Infinity)\b/);
  }
  try {
    await check(() => vm.runInContext(read("five.js"), ctx));
    assert.equal(el.stocks.items.length, 5);
    assert.match(el.status.innerHTML, /S1/);
    assert.match(el.ledger.innerHTML, /全知席/);
    assert.match(el.exitNote.textContent, /在岗下限|固定人员/);
    const first = records[pack.keys[0]];
    assert.equal(el.handoff.hidden, !first.complete);
    for (const [index, c] of first.examples.entries()) {
      el.example.value = String(index);
      el.example.onchange();
      assert.ok(el.trigger.innerHTML.includes(c.account + " 号账户"));
      assert.match(el.transfer.innerHTML, /确认停手.*完成离场.*新人接手/);
      assert.doesNotMatch(el.trigger.innerHTML + el.transfer.innerHTML + el.custody.textContent, /NaN|undefined/);
      el.locate.onclick();
      const zoom = chart.getOption().dataZoom[0];
      assert.ok(zoom.startValue <= Math.floor(c.breached / 20) && zoom.endValue >= Math.floor(c.entry.tick / 20));
      el.reset.onclick();
    }
    await check(() => el.stocks.items[4].onclick());
    assert.match(el.status.innerHTML, /S5/);
    el.period.value = "100";
    await check(el.period.onchange);
    el.sample.checked = true;
    await check(el.sample.onchange);
    assert.ok(chart.getOption().series.some((s) => s.name === "样本均值"));
    el.metric.value = "average";
    await check(el.metric.onchange);
    assert.ok(chart.getOption().series.some((s) => s.name === "五股均值"));
    assert.match(el.note.textContent, /五股等权/);
    await check(() => el.stocks.items[2].onclick());
    assert.equal(el.metric.value, "average");
    if (!el.pairChoice.disabled) {
      el.metric.value = "pairs";
      await check(el.metric.onchange);
      assert.ok(el.sample.disabled);
      assert.ok(chart.getOption().series.some((s) => s.name === "S1+S2 奖励"));
      assert.ok(!chart.getOption().series.some((s) => s.name === "样本均值"));
      if (el.controls.items.some((b) => b.dataset.key === "blind"))
        assert.ok(chart.getOption().series.some((s) => s.name === "忽略关联估值S3+S4 扣款"));
      const none = el.controls.items.find((b) => b.dataset.key === "none");
      if (none) {
        await check(none.onclick);
        assert.ok(el.pairChoice.disabled && !el.sample.disabled);
        assert.equal(el.metric.value, "centers");
      }
    }
    const fixed = el.controls.items.find((btn) => btn.dataset.key === "fixed");
    if (fixed) {
      await check(() => fixed.onclick());
      assert.equal(el.arm.value, "fixed");
      assert.match(el.exitNote.textContent, /固定人员/);
      assert.ok(el.handoff.hidden);
      assert.ok(chart.getOption().series.some((s) => s.name === "基准收盘"));
    }
    for (const k of ["learn-maker", "learn-spread", "learn"]) {
      const btn = el.controls.items.find((b) => b.dataset.key === k);
      if (btn) {
        await check(btn.onclick);
        assert.equal(el.arm.value, k);
        assert.match(el.controls.innerHTML, /调整报价/);
      }
    }
    el.stress.onclick();
    el.reset.onclick();
    assert.equal(chart.getOption().dataZoom[0].start, 0);
    el.seed.value = String(pack.markets[pack.keys.at(-1)].row.seed);
    await check(el.seed.onchange);
    assert.ok(el.caption.textContent.includes("tick"));
    console.log("Chart interactions and SVG OK at", width);
  } finally {
    chart.dispose();
  }
}
(async () => {
  await evidence();
  await exercise(false);
  await exercise(true);
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
