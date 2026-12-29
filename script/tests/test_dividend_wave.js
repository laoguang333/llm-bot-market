// Exercise the exported reports in Node without loading files from a web server.
// node script/tests/test_dividend_wave.js docs/dividend/research/wave/index.html
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const { gunzipSync } = require("node:zlib");
const ec = require("../common/vendor/echarts-5.6.0.min.js");

class Element {
  options = [];
  selectedIndex = -1;
  style = {};
  dataset = {};
  clientWidth = 960;
  clientHeight = 300;
  replaceChildren(...nodes) {
    this.options = nodes;
    this.selectedIndex = nodes.length ? 0 : -1;
    this.innerHTML = this.textContent = "";
  }
  get value() {
    return this.options[this.selectedIndex]?.value || "";
  }
  set value(v) {
    this.selectedIndex = this.options.findIndex((x) => x.value === String(v));
  }
  add(option) {
    this.options.push(option);
  }
  querySelector() {
    return new Element();
  }
  querySelectorAll() {
    return [];
  }
  addEventListener() {}
  appendChild() {}
  setAttribute() {}
}
const html = readFileSync(process.argv[2], "utf8");
const ids = Object.fromEntries([...html.matchAll(/ id="(\w+)"/g)].map((m) => [m[1], new Element()]));
ids.panel.content = { cloneNode: () => new Element() };
ids.clock = {};
for (const [, id, payload] of html.matchAll(/id="(bars-[^"]+)">([^<]+)<\/script>/g))
  ids[id] = { textContent: payload };
ids.filter.replaceChildren(...["all", "any", "ok", "fail", "keep", "lost"].map((value) => ({ value })));
ids.filter.value = "any";
ids.side.replaceChildren({ value: "1" }, { value: "-1" });
const charts = [];
const events = {};
const ctx = vm.createContext({
  document: { getElementById: (id) => ids[id] },
  location: { hash: "" },
  window: { addEventListener: (name, handler) => (events[name] = handler) },
  Blob,
  Response,
  DecompressionStream,
  Uint8Array,
  atob,
  ResizeObserver: class {
    observe() {}
  },
  Option: class {
    constructor(t, v) {
      this.text = t;
      this.value = String(v);
      this.dataset = {};
    }
  },
  cancelAnimationFrame() {},
  requestAnimationFrame(f) {
    f();
  },
  echarts: {
    init(host) {
      const chart = ec.init(null, null, {
        renderer: "svg",
        ssr: true,
        width: host.clientWidth,
        height: host.clientHeight,
      });
      charts.push(chart);
      return chart;
    },
  },
});
vm.runInContext(html.match(/<script id="workbench">([\s\S]*?)<\/script>/)[1], ctx);
const { WaveBoard, Replay } = vm.runInContext("({WaveBoard,Replay})", ctx);
let selected;
const loadPair = WaveBoard.load;
WaveBoard.load = (r, arm, hold) => {
  selected = r;
};
vm.runInContext(html.match(/<script id="wave">([\s\S]*?)<\/script>/)[1], ctx);
const { data, hold } = vm.runInContext("({data,hold})", ctx);
assert(selected);
for (const arm of data.arms) {
  const example = arm.rows.at(-1);
  ctx.location.hash = vm.runInContext("caseLink", ctx)(arm, example);
  events.hashchange();
  assert.equal(selected, example);
  assert.equal(ids.caseLink.href, ctx.location.hash);
  assert.equal(ids.side.value, String(arm.d));
  assert.equal(ids.kind.value, example.kind);
}
let views = 0;
for (const p of ids.pop.options)
  for (const side of ids.side.options) {
    ids.pop.value = p.value;
    ids.side.value = side.value;
    ids.side.onchange();
    for (const mode of ids.mode.options) {
      ids.mode.value = mode.value;
      ids.mode.onchange();
      for (const kind of ids.kind.options) {
        ids.kind.value = kind.value;
        ids.kind.onchange();
        assert.doesNotMatch(ids.states.innerHTML, /NaN|undefined|Infinity/);
        for (const f of ids.filter.options) {
          ids.filter.value = f.value;
          ids.filter.onchange();
          if (!ids.which.options.length) {
            assert(!["all", "any"].includes(f.value));
            assert(ids.prev.disabled && ids.next.disabled && !selected);
            continue;
          }
          const start = ids.which.selectedIndex;
          if (!ids.next.disabled) {
            ids.next.onclick();
            assert(!ids.prev.disabled);
            ids.prev.onclick();
            assert.equal(ids.which.selectedIndex, start);
          }
          if (f.value === "all") {
            assert.match(ids.chart.innerHTML, /polyline/);
            assert(!selected && !ids.lineView.hidden);
          } else {
            assert.equal(selected.kind, kind.value);
            assert(ids.lineView.hidden);
          }
          assert.doesNotMatch(
            ids.chart.innerHTML + ids.stats.innerHTML + ids.ledger.textContent,
            /NaN|undefined|Infinity/,
          );
          views++;
        }
      }
    }
  }

const read = (id) => JSON.parse(gunzipSync(Buffer.from(ids["bars-" + id].textContent, "base64")));
const game = { period: 1200, opened: 1080 };
const refs = new Map();
let cases = 0;
for (const arm of data.arms)
  for (const r of arm.rows) {
    const key = [r.seed, r.stock].join("-");
    if (!refs.has(key)) refs.set(key, read(key));
    const history = refs.get(key);
    const tail = read([key, r.at, arm.q * arm.d, arm.s].join("-"));
    const end = Replay.wall(game, Replay.elapsed(game, r.at) + hold + 300);
    for (const w of [10, 60, 360]) {
      const times = history[w][0];
      const pos = times.indexOf(tail[w][0][0]);
      assert(pos > 0 && times[pos - 1] <= r.at && times[pos] > r.at);
      if (w === 10) {
        assert.equal(times[pos - 1], r.at);
        assert.equal(history[w][4][pos - 1], r.price);
      }
      const next = pos + tail[w][0].length;
      assert.deepEqual(times.slice(pos, next), tail[w][0]);
      assert(times[next - 1] <= end && (next === times.length || times[next] > end));
      assert.equal(tail[w].length, 15);
      for (const c of tail[w]) assert.equal(c.length, tail[w][0].length);
    }
    cases++;
  }

async function smoke() {
  const arm = data.arms[0],
    r = arm.rows[0];
  await loadPair(r, arm, hold);
  assert.equal(charts.length, 2, ids.loadstatus.textContent);
  const opt = () => charts.map((c) => c.getOption());
  assert.equal(ids.clock.value, hold + 120);
  assert.match(ids.spread.textContent, /收盘差/);
  ids.jumpStart.onclick();
  const [a, b] = opt();
  assert.deepEqual(a.series[0].data, b.series[0].data);
  assert.equal(+a.xAxis[0].data.at(-1), r.at);
  ids.jumpStop.onclick();
  assert.equal(ids.clock.value, 120);
  ids.back.onclick();
  assert.equal(ids.clock.value, 110);
  ids.forth.onclick();
  assert.equal(ids.clock.value, 120);
  ids.ma.onclick();
  ids.preset.onchange({ target: { value: "12,26,9" } });
  ids.whole.onclick();
  assert.equal(ids.clock.value, hold + 300);
  for (const w of [10, 60, 360]) {
    ids.periods.onclick({ target: { value: String(w) } });
    const [left, right] = opt();
    assert.deepEqual(left.xAxis[0].data, right.xAxis[0].data);
    for (let i = 0; i < 3; i++)
      for (const limit of ["min", "max"]) {
        assert(Number.isFinite(left.yAxis[i][limit]));
        assert.equal(left.yAxis[i][limit], right.yAxis[i][limit]);
      }
    for (const c of charts) {
      const svg = c.renderToSVGString();
      assert.match(svg, /MACD.*12 \/ 26 \/ 9/);
      assert.match(svg, /开始|操作段/);
      assert.doesNotMatch(svg, /NaN|Infinity/);
    }
  }
  await loadPair(null);
  assert(ids.paired.hidden);
  console.log(
    "Verified",
    views,
    "views,",
    cases,
    "paired cases, clocks, axes, controls and ECharts rendering.",
  );
}
smoke()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => charts.forEach((c) => c.dispose()));
