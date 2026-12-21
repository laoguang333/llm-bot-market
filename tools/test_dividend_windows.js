// Run with Node from any directory. Uses the same vendored ECharts as the offline page.
'use strict';
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const echarts = require('./debugger/vendor/echarts-5.6.0.min.js');
const folder = process.argv[2]
  ? path.resolve(process.argv[2])
  : path.resolve(__dirname, '../docs/dividend-lab');
const code = (name) => fs.readFileSync(path.join(folder, name), 'utf8');
for (const [, file] of code('index.html').matchAll(/(?:src|href)="([^"#]+)"/g)) {
  assert.ok(fs.existsSync(path.join(folder, file)), 'Missing local asset ' + file);
}
const ctx = vm.createContext({ window: {} });
vm.runInContext(code('window-data.js'), ctx);
vm.runInContext(code('windows.js'), ctx);
const { aggregate, chartOption, levelBounds } = ctx;
const data = ctx.window.WINDOW_RESULTS;
const seeds = Object.keys(data).filter((k) => /^\d+$/.test(k));
assert.deepEqual(seeds, ['73101', '81201']);
assert.equal(Object.keys(data['73101'].base).filter((k) => k.startsWith('time-')).length, 8);
assert.equal(Object.keys(data['73101'].quiet).filter((k) => k.startsWith('mark-')).length, 4);
let count = 0;
for (const seed of seeds)
  for (const variant of ['base', 'quiet'])
    for (const mode of Object.keys(data[seed][variant]).filter((k) => k !== 'center')) {
      const sample = data[seed][variant];
      for (let stock = 0; stock < 10; stock++)
        for (const period of [5, 10, 20, 50]) {
          const rows = aggregate(sample, mode, stock, period);
          assert.equal(rows.length, 2000 / period);
          let previous = 1200;
          for (const row of rows) {
            const first = row.first / 5,
              end = (row.last + 1) / 5;
            const segments = sample[mode].candles[stock].slice(first, end).filter((a) => a[3] != null);
            const heads = sample[mode].activity.slice(first, end);
            assert.equal(row.previous, previous);
            assert.equal(
              row.volume,
              segments.reduce((s, v) => s + v[4], 0),
            );
            assert.equal(
              row.trades,
              segments.reduce((s, v) => s + v[5], 0),
            );
            assert.equal(row.active, heads.reduce((s, v) => s + v[0], 0) / period);
            assert.equal(row.entered, heads.reduce((s, v) => s + v[1], 0) / period);
            assert.equal(row.center, sample.center[stock][end - 1][0]);
            assert.equal(row.fraction, sample.center[stock][end - 1][1]);
            if (segments.length) {
              assert.equal(row.open, segments[0][0]);
              assert.equal(row.close, segments.at(-1)[3]);
              assert.equal(row.high, Math.max(...segments.map((a) => a[1])));
              assert.equal(row.low, Math.min(...segments.map((a) => a[2])));
              previous = row.close;
            } else assert.equal(row.close, null);
            count++;
          }
        }
    }
const empty = [null, null, null, null, 0, 0];
const synthetic = {
  center: [Array(4).fill([10, 20])],
  test: {
    candles: [[empty, empty, [1200, 1234, 1180, 1220, 5, 2], empty]],
    activity: Array(4).fill([10, 3, 1, 0]),
  },
};
const sparse = aggregate(synthetic, 'test', 0, 10);
assert.equal(sparse[0].open, null);
assert.equal(sparse[0].close, null);
assert.equal(sparse[1].close, 1220);
assert.equal(sparse[1].previous, 1200);
assert.equal(sparse[1].volume, 5);
const audit = data.example.decisions;
const byTick = (t) => audit.find((r) => r.tick === t);
assert.equal(audit.length, 1000);
assert.equal(byTick(70).ask, null);
assert.equal(byTick(70).ticks_left, 19);
assert.equal(byTick(70).actions[0].Limit.qty, 6);
assert.equal(byTick(71).actions.length, 0);
assert.equal(byTick(71).live.order_id, byTick(72).received[0].order_id);
assert.equal(byTick(72).received[0].tick, 71);
assert.equal(byTick(72).received[0].qty, 6);
for (const period of [5, 10, 20, 50]) {
  const rows = aggregate(data['73101'].base, 'group-follow', 2, period);
  const from = 1500 / period,
    to = rows.length - 1;
  const chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width: 770, height: 550 });
  try {
    const opt = chartOption(rows, [800, 860, 1100], from, to, levelBounds([rows], from, to), 550, 770);
    chart.setOption(opt);
    assert.equal(chart.getOption().dataZoom[0].startValue, from);
    const svg = chart.renderToSVGString();
    assert.ok(!/NaN|undefined|Infinity/.test(svg));
    assert.ok(svg.includes('成交价'));
    const cell = opt.series[0].data[from];
    assert.deepEqual(
      Array.from(cell),
      ['open', 'close', 'low', 'high'].map((k) => rows[from][k] / 100),
    );
  } finally {
    chart.dispose();
  }
}
console.log(
  'Verified ' + count + ' candles, missing bars, volume, synchronized tick ranges and the sample order.',
);
