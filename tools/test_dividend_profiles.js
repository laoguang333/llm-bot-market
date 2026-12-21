// Check the actual compressed data, all candle periods and an offline ECharts render.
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
const ctx = vm.createContext({ window: {}, atob, Blob, DecompressionStream, Response });
for (const file of ['profile-data.js', 'windows.js', 'profiles.js']) vm.runInContext(code(file), ctx);

async function verify() {
  const full = !process.argv.includes('--preview');
  if (full) {
    for (const [, file] of code('profiles.html').matchAll(/(?:src|href)="([^"#]+)"/g)) {
      if (!file.startsWith('file:')) assert.ok(fs.existsSync(path.join(folder, file)), file);
    }
    assert.deepEqual(Object.keys(ctx.window.PROFILE_PACKS), ['83101', '83102']);
  }
  let count = 0;
  for (const [seed, raw] of Object.entries(ctx.window.PROFILE_PACKS)) {
    const cases = await ctx.unpackProfile(raw);
    assert.deepEqual(Object.keys(cases).sort(), ['base', 'quiet']);
    for (const [kind, sample] of Object.entries(cases)) {
      if (full) assert.equal(Object.keys(sample).length, kind === 'base' ? 19 : 11);
      for (const [mode, data] of Object.entries(sample)) {
        const group = data.styles.find((s) => s.style === 'public');
        assert.equal(group?.n ?? 0, data.market.trading_only);
        for (let stock = 0; stock < 10; stock++) {
          for (const period of [5, 10, 20, 50]) {
            const rows = ctx.aggregate(sample, mode, stock, period);
            assert.equal(rows.length, 2000 / period);
            const total = Array(13).fill(0);
            for (const r of rows) {
              const left = r.first / 5,
                right = (r.last + 1) / 5;
              const candles = data.candles[stock].slice(left, right).filter((x) => x[3] != null);
              assert.equal(r.open, candles[0]?.[0] ?? null);
              assert.equal(r.close, candles.at(-1)?.[3] ?? null);
              assert.equal(r.high, candles.length ? Math.max(...candles.map((x) => x[1])) : null);
              assert.equal(r.low, candles.length ? Math.min(...candles.map((x) => x[2])) : null);
              assert.equal(
                r.volume,
                candles.reduce((s, v) => s + v[4], 0),
              );
              assert.equal(r.center, data.center[stock][right - 1][0]);
              assert.equal(r.fraction, data.center[stock][right - 1][1]);
              const flow = r.flow;
              const income = ctx.flowValue('earning', flow);
              const publicNet = ctx.flowValue('public', flow);
              assert.equal(income, flow[8] + flow[9] + flow[10]);
              assert.equal(income + publicNet + flow[11] + flow[12], 0);
              for (let k = 0; k < 13; k++) total[k] += flow[k];
            }
            if (period === 5 && stock === 2 && full && /^(instant|absent)-/.test(mode)) {
              const base = mode.split('-')[1];
              assert.deepEqual(data.candles[stock].slice(0, 160), sample[base].candles[stock].slice(0, 160));
            }
            if (period === 50) {
              for (let k = 0; k < 13; k++)
                assert.equal(
                  total[k],
                  data.flow[stock].reduce((s, f) => s + f[k], 0),
                );
            }
            count++;
          }
        }
      }
      if (kind === 'base') {
        for (const group of ['public', 'trend', 'earning']) {
          const cards = ['mix40', 'control'].map((mode) => ({
            mode,
            sample: sample[mode],
            rows: ctx.aggregate(sample, mode, 2, 5),
          }));
          const limits = ctx.levelBounds(
            cards.map((c) => c.rows),
            110,
            249,
          );
          ctx.chartFlows(cards, 110, 249, limits, group);
          for (const [index, c] of cards.entries()) {
            const width = index ? 360 : 730;
            const opt = ctx.chartOption(c.rows, [800, 860, 1100], 110, 249, limits, 530, width);
            ctx.decorateFlow(c, opt, limits, group);
            assert.equal(opt.series[0].type, 'candlestick');
            assert.equal(opt.series[4].type, 'bar');
            assert.equal(opt.yAxis[2].min, limits.centers.min);
            assert.equal(opt.yAxis[2].max, limits.centers.max);
            assert.equal(opt.series[5].yAxisIndex, 4);
            if (index && group !== 'earning') assert.ok(opt.series[4].data.every((v) => v === null));
            const chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width, height: 530 });
            chart.setOption(opt);
            const svg = chart.renderToSVGString();
            assert.ok(!svg.includes('NaN') && svg.includes('成交价') && svg.includes('净买'));
            chart.dispose();
          }
        }
      }
    }
    console.log(seed, 'OK');
  }
  console.log(count, 'candlestick series verified');
}
verify().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
