"use strict";

// Run the chart's controls with in-memory inputs. The bundled ECharts renderer
// produces actual SVGs, without starting a browser or serving any files.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { setImmediate: nextTurn } = require("node:timers/promises");
const echarts = require("./debugger/vendor/echarts-5.6.0.min.js");
const root = path.join(__dirname, "../docs/dividend-lab");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const html = read("pressure.html");
class Control {
  constructor(label, value) {
    this.value = value;
    this.textContent = label;
    this.entries = [];
    this.selectedIndex = 0;
  }
  replaceChildren(...items) {
    this.entries = items;
  }
  add(item) {
    this.entries.push(item);
  }
  querySelectorAll(tag) {
    assert.equal(tag, "button");
    return this.entries;
  }
  setAttribute(key, value) {
    this[key] = value;
  }
}
const el = Object.fromEntries(Array.from(html.matchAll(/\bid="([^"]+)"/g), ([, key]) => [key, new Control()]));
for (const key of ["mode", "period"]) {
  const group = html.split('id="' + key + '"')[1].split("</div>")[0];
  for (const [, value] of group.matchAll(/button value="([^"]+)"/g)) el[key].add(new Control("", value));
}
el.overlay.checked = true;
const events = {},
  charts = [],
  location = { hash: "" };
const test = vm.createContext({
  atob,
  Blob,
  DecompressionStream,
  Response,
  location,
  Option: Control,
  document: { getElementById: (id) => el[id], createElement: () => new Control() },
  history: {
    replaceState: (_, __, hash) => {
      location.hash = hash;
    },
  },
  window: {
    addEventListener: (name, fn) => {
      events[name] = fn;
    },
  },
  echarts: {
    init(node) {
      const c = echarts.init(null, null, {
        ssr: true,
        renderer: "svg",
        width: 1250,
        height: node === el.chart ? 720 : 290,
      });
      // In the page the DOM supplies the dimensions for resize(). In SSR
      // the test has to supply them again on each resize without arguments.
      const resize = c.resize.bind(c);
      c.resize = (box) => resize(box || { width: c.getWidth(), height: c.getHeight() });
      charts.push(c);
      return c;
    },
  },
});
async function ready() {
  const end = Date.now() + 10000;
  while (el.study.inert && Date.now() < end) await nextTurn();
  await nextTurn();
  assert.equal(el.loading.hidden, true, el.loading.textContent);
  assert.equal(el.study.inert, false);
}
function render(chart) {
  const svg = chart.renderToSVGString();
  assert.match(svg, /<path /);
  assert.doesNotMatch(svg, /\b(?:NaN|Infinity|undefined)\b/);
  return svg;
}
async function run() {
  vm.runInContext(read("shared-bars.js"), test);
  const buf = process.argv[2] ? fs.readFileSync(process.argv[2], "utf8") : read("pressure-data.js");
  const pack = JSON.parse(buf.trim().slice("window.pressurePack=".length, -1));
  test.window.pressurePack = pack;
  vm.runInContext(read("pressure.js"), test);
  await ready();
  const [chart] = charts;
  for (const group of pack.groups) {
    const item = group.items[0];
    location.hash = "#" + item.slug;
    events.hashchange();
    await ready();
    assert.ok(el.source.textContent.startsWith(item.paths[0]));
    assert.equal(el.stats.innerHTML.match(/<tr /g).length, group.arms.length);
    assert.equal(el.hist.hidden, !item.bins);
    assert.match(render(chart), /成交量/);
    if (item.bins) assert.match(render(charts[1]), /原有被套股数/);
    if (item.tick != null) {
      el.pair.onclick();
      assert.ok(
        el.interval.textContent.startsWith("tick " + (item.tick + 1) + " – " + (item.tick + 200) + "　"),
      );
    }
    el.strategies.entries[1].onclick();
    assert.ok(el.source.textContent.startsWith(item.paths[1]));
    if (group.items.length > 1) {
      el.next.onclick();
      await ready();
      assert.equal(location.hash, "#" + group.items[1].slug);
    }
  }
  chart.resize({ width: 680, height: 670 });
  events.resize();
  el.overlay.checked = false;
  el.overlay.onchange();
  assert.equal(el.compare.disabled, true);
  for (const key of ["period", "mode"])
    for (const button of el[key].entries) {
      button.onclick();
      assert.equal(button["aria-pressed"], "true");
      const options = chart.getOption();
      const tip = options.tooltip[0].formatter([{ dataIndex: 10 }]);
      assert.match(tip, /成交均价/);
      assert.doesNotMatch(tip, /undefined|NaN/);
      render(chart);
    }
  chart.dispatchAction({ type: "dataZoom", start: 40, end: 60 });
  const zoom = el.interval.textContent;
  el.reset.onclick();
  assert.notEqual(el.interval.textContent, zoom);
  console.log(pack.groups.length, "groups rendered with ECharts", echarts.version);
}
run()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => charts.forEach((c) => c.dispose()));
