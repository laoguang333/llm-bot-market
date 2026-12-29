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
function harness(file) {
  const html = readFileSync(file, "utf8");
  const ids = Object.fromEntries([...html.matchAll(/ id="(\w+)"/g)].map((m) => [m[1], new Element()]));
  ids.panel.content = { cloneNode: () => new Element() };
  ids.clock = {};
  for (const [, id, payload] of html.matchAll(/id="(bars-[^"]+)">([^<]+)<\/script>/g))
    ids[id] = { textContent: payload };
  if (html.includes('data-paths="3"')) ids.paired.dataset.paths = "3";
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
  const read = (id) => JSON.parse(gunzipSync(Buffer.from(ids["bars-" + id].textContent, "base64")));
  const game = { period: 1200, opened: 1080 };
  const refs = new Map();
  function checkTape(r, arm, hold) {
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
  }
  return { vm, assert, html, ctx, ids, charts, events, WaveBoard, Replay, checkTape };
}
module.exports = harness;
