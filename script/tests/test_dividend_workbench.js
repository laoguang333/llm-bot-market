"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ec = require("../common/vendor/echarts-5.6.0.min.js");
const replay = require("../dividend/replay/web/workbench-model.js");

const live = { period: 1200, opened: 1080, first: 0, last: 3479 };
const old = { ...live, opened: 960, last: 599759 };
for (const calendar of [live, old]) {
  const close = calendar.opened - 1;
  assert(replay.open(calendar, close));
  assert(!replay.open(calendar, close + 1));
  assert.equal(replay.step(calendar, close, 1), 1200);
  assert.equal(replay.step(calendar, 1200, -1), close);
  for (const w of [1, 5, 10, 60, 360, calendar.opened]) {
    assert.equal(replay.advance(calendar, close, 1, w), 1200 + w - 1);
    assert.equal(replay.advance(calendar, 1200 + w - 1, -1, w), close);
    assert.equal(replay.advance(calendar, 0, -1, w), 0);
    assert.equal(replay.advance(calendar, calendar.last, 1, w), calendar.last);
    for (let t = 0; t <= close; t++) {
      const range = replay.interval(calendar, t, w);
      assert(range.start <= t && t <= range.end && range.end <= close);
      assert.equal(replay.wall(calendar, replay.elapsed(calendar, t + 1200)), t + 1200);
    }
  }
}
assert.deepEqual(replay.interval(old, 959, 360), { start: 720, end: 959, size: 240 });
assert.deepEqual(replay.interval(live, 1079, 360), { start: 720, end: 1079, size: 360 });
assert.equal(replay.advance(live, 7, 1, 10), 9);
assert.equal(replay.advance(live, 1078, 1, 360), 1079);
assert.equal(replay.advance({ ...live, last: 1076 }, 719, 1, 360), 1076);
assert.equal(replay.lastIndex([[359], [719], [1079]], 1078), 1);
assert.equal(replay.lastIndex([], 0), -1);
const mark = { tick: 438402, price: 2397 };
const ten = [
  [438409, 0, 0, 2397],
  [438419, 0, 0, 2404],
];
assert.equal(replay.marker(old, ten, 10, mark), ten[0]);
assert.equal(replay.marker(old, [[438419, 0, 0, 2397]], 60, mark)[0], 438419);
assert.equal(replay.marker(old, [[438359, 0, 0, 2358]], 360, mark), null);
assert.equal(replay.marker(old, [[438719, 0, 0, 2385]], 360, mark), null);

const book = {
  first: 3,
  last: 34,
  people: [
    [0, 1, "rotation"],
    [1, 0, "fund_tide"],
    [2, null, null],
  ],
  events: {
    4: [[1, "hit", 102, 2, 0, 1]],
    10: [
      [2, "hit", 101, -3, 0, 1],
      [3, "hit", 101, 6, 0, 1],
    ],
    11: [
      [4, "post", 99, -100, 0, null],
      [5, "hit", 102, 8, 1, 0],
    ],
    23: [[6, "hit", 109, 7, 2, 0]],
    34: [[7, "hit", 103, -1, 0, 1]],
  },
};
const details = replay.details(live, book, 10);
assert.deepEqual([...details.keys()], [19, 29]);
assert.equal(details.get(19).low.seq, 2);
assert.deepEqual(replay.flow("direct", null, details.get(19)), [11, 6]);
assert.deepEqual(replay.flow("aggressive", null, details.get(19)), [11]);
assert.deepEqual(replay.flow("direct", null, details.get(29)), [null, null]);
assert.deepEqual(replay.flow("aggressive", null, details.get(39)), [null]);

// Use the actual vendored renderer, with no DOM, server or network.
const src = (name) => fs.readFileSync(path.join(__dirname, "../dividend/replay/web", name), "utf8");
const Panel = vm.compileFunction(src("workbench-chart.js") + "\nreturn CandlePanel", ["Replay"])(replay);
new vm.Script(src("workbench-model.js") + "\n" + src("workbench-chart.js") + "\n" + src("workbench.js"));
const panel = Object.create(Panel.prototype);
panel.width = 60;
panel.game = live;
panel.span = 76;
panel.detail = details;
panel.window = Array.from({ length: 12 }, (_, i) => [
  (i + 1) * 60 - 1,
  100 + i,
  112 + i,
  98 + i,
  104 + i,
  42,
  9,
  -10,
  7,
  -2,
  4,
  1.2,
  0.9,
  0.6,
  4.1,
  3.6,
  1,
  110,
  108,
]);
for (const w of [360, 630]) {
  const chart = ec.init(null, null, { renderer: "svg", ssr: true, width: w, height: 440 });
  try {
    for (const flow of ["net", "funds", "aggressive", "direct", "none"]) {
      panel.state = { flow, volume: true, macd: true, signal: 11, ma: true, preset: [24, 52, 9] };
      const options = panel.options(440, 11);
      assert.equal(options.grid.length, flow === "none" ? 3 : 4);
      assert.deepEqual(options.series[0].data[3], [1.03, 1.07, 1.01, 1.15]);
      chart.setOption(options, { notMerge: true });
      const svg = chart.renderToSVGString();
      assert(svg.includes("MACD") && svg.includes("成交量") && !svg.includes("NaN"));
    }
  } finally {
    chart.dispose();
  }
}
console.log(
  "Verified live and historical clocks, closed bars, event anchors, counterparties and ECharts panes.",
);
