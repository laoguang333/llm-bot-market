/* Offline, five-tick candles directly from the matching engine. */
'use strict';
const modes = {
  'group-follow': '群体窗口 · 跟进',
  'solo-follow': '独立窗口 · 跟进',
  group: '群体窗口 · 轮换',
  solo: '独立窗口 · 轮换',
  fixed: '固定频率',
};
const descriptions = [
  ['先下调后恢复。首批在 500 下调，第二批从 600 逐步跟随。', 500, 600, 1000, 1400, 1460, 1700],
  ['九成账户同步下调，1400 起恢复。', 500, 1400],
  ['分批改善。800 时三成账户上调，六成账户从 860 逐步上调。', 800, 860, 1100],
  ['共同下调后恢复，保留组有正中心下限。', 750, 1150],
  ['初始平均分红为负，1050 起逐步改善。', 1050, 1100, 1280],
  ['持续恶化，九成账户的分红中心分批下调。', 1150, 1210, 1450],
  ['持续改善，与 S6 同时反向变化。', 1150, 1210, 1450],
  ['没有直接公共事件，保留私人收益变化和跨股资金影响。'],
  ['没有直接公共事件，保留私人收益变化和跨股资金影响。'],
  ['没有直接公共事件，保留私人收益变化和跨股资金影响。'],
];
const palette = {
  up: '#cb433a',
  down: '#00856d',
  flat: '#73838e',
  axis: '#526876',
  grid: '#e6ecee',
  center: '#6b50ae',
  fraction: '#2660a4',
  live: '#087b70',
  entered: '#b86b19',
};
const price = (cents) => (cents == null ? '—' : (cents / 100).toFixed(2));
const money = (n) => (n == null ? null : n / 100);
const number = (n) => n.toLocaleString('zh-CN', { maximumFractionDigits: 1 });
const $ = (id) => document.getElementById(id);
const span = (a, b) => a + '–' + b;
const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
const minimumBars = (period) => Math.min(13, 500 / period);

function aggregate(sample, mode, stock, period) {
  const data = sample[mode],
    quotes = data.candles[stock];
  const size = period / 5,
    out = [];
  let previous = 1200;
  for (let i = 0; i < quotes.length; i += size) {
    const end = Math.min(i + size, quotes.length);
    let open = null,
      high = null,
      low = null,
      close = null,
      volume = 0,
      trades = 0;
    let active = 0,
      entered = 0,
      actions = 0,
      delayed = 0;
    for (let j = i; j < end; j++) {
      const [o, h, l, c, v, n] = quotes[j];
      const counts = data.activity[j];
      active += counts[0];
      entered += counts[1];
      actions += counts[2];
      delayed += counts[3];
      if (c == null) continue;
      open ??= o;
      high = high == null ? h : Math.max(high, h);
      low = low == null ? l : Math.min(low, l);
      close = c;
      volume += v;
      trades += n;
    }
    const [center, fraction] = (data.center ?? sample.center)[stock][end - 1];
    let flow;
    if (data.flow) {
      flow = Array(13).fill(0);
      for (let j = i; j < end; j++) for (let k = 0; k < flow.length; k++) flow[k] += data.flow[stock][j][k];
    }
    const length = (end - i) * 5;
    out.push({
      first: i * 5,
      last: end * 5 - 1,
      open,
      high,
      low,
      close,
      volume,
      trades,
      previous,
      center,
      fraction,
      active: active / length,
      entered: entered / length,
      actions,
      delayed,
      flow,
    });
    if (close != null) previous = close;
  }
  return out;
}

function direction(row) {
  return row.close === row.open ? 'flat' : row.close > row.open ? 'up' : 'down';
}

function levelBounds(panels, from, to) {
  let lo = Infinity,
    hi = -Infinity,
    maxVolume = 1,
    maxActive = 1;
  for (const rows of panels)
    for (const v of rows.slice(from, to + 1)) {
      if (v.close != null) {
        lo = Math.min(lo, v.low);
        hi = Math.max(hi, v.high);
      }
      maxVolume = Math.max(maxVolume, v.volume);
      maxActive = Math.max(maxActive, v.active);
    }
  if (lo === Infinity) {
    lo = 1199;
    hi = 1201;
  }
  const pad = Math.max(2, Math.ceil(0.06 * (hi - lo)));
  return {
    low: money(Math.max(0, lo - pad)),
    high: money(hi + pad),
    volume: Math.ceil(maxVolume * 1.1),
    active: Math.ceil(maxActive / 200) * 200,
  };
}

function chartOption(rows, markers, start, end, bounds, height, width) {
  const short = width < 480,
    left = short ? 44 : 57,
    right = short ? 40 : 53;
  const volumeTop = Math.round(height * 0.463),
    centerTop = Math.round(height * 0.621),
    liveTop = Math.round(height * 0.787);
  const grids = [
    [17, volumeTop - 42],
    [volumeTop, centerTop - volumeTop - 25],
    [centerTop, liveTop - centerTop - 25],
    [liveTop, height - liveTop - 68],
  ];
  const grid = grids.map(([top, h]) => ({ top, height: h, left, right }));
  const axis = {
    axisLine: { show: false },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: palette.grid, width: 1 } },
    axisLabel: { fontSize: 10.5, color: palette.axis },
    axisPointer: { show: false },
    silent: true,
  };
  const stamp = rows.map((r) => String(r.last));
  const xAxis = grid.map((_, i) => ({
    ...axis,
    type: 'category',
    boundaryGap: true,
    gridIndex: i,
    data: stamp,
    splitLine: { show: false },
    axisLabel: {
      show: i === 3,
      color: palette.axis,
      fontSize: 10.5,
      hideOverlap: true,
      showMaxLabel: true,
      interval: 'auto',
      margin: 8,
    },
    axisPointer: {
      show: true,
      snap: true,
      label: { show: false },
      lineStyle: { color: '#6f8492', type: 'dashed', width: 1 },
    },
  }));
  const num = (v) => (v >= 10000 ? +(v / 10000).toFixed(2) + '万' : String(Math.round(v)));
  function scale(index, options, color, format) {
    return {
      ...axis,
      type: 'value',
      gridIndex: index,
      splitNumber: 2,
      axisLabel: { color: color || palette.axis, fontSize: 10.5, formatter: format, hideOverlap: true },
      ...options,
    };
  }
  const yAxis = [
    scale(0, { min: bounds.low, max: bounds.high, scale: true, splitNumber: 5 }, null, (x) => x.toFixed(2)),
    scale(1, { min: 0, max: bounds.volume }, null, num),
    scale(
      2,
      { scale: true, min: (v) => Math.floor(v.min - 1), max: (v) => Math.ceil(v.max + 1) },
      palette.center,
      (x) => String(+x.toFixed(2)),
    ),
    scale(
      2,
      { position: 'right', min: 0, max: 100, interval: 50, splitLine: { show: false } },
      palette.fraction,
      (x) => x + '%',
    ),
    scale(3, { min: 0, max: bounds.active }, palette.live, num),
    scale(3, { position: 'right', min: 0, splitLine: { show: false } }, palette.entered, num),
  ];
  const label = (message, top, color, align = 'left') => ({
    type: 'text',
    top,
    silent: true,
    [align]: align === 'left' ? left : right,
    style: { text: message, fill: color, font: '11px "Microsoft YaHei", sans-serif' },
  });
  const graphic = [
    label('成交价 / 元', 0, palette.axis),
    label('成交量 / 股', volumeTop - 18, palette.axis),
    label('人均分红中心', centerTop - 18, palette.center),
    label('正中心占比', centerTop - 18, palette.fraction, 'right'),
    label('活跃人数', liveTop - 18, palette.live),
    label('新进入人数', liveTop - 18, palette.entered, 'right'),
  ];
  function line(name, field, x, y, color) {
    return {
      name,
      type: 'line',
      xAxisIndex: x,
      yAxisIndex: y,
      showSymbol: false,
      smooth: false,
      data: rows.map((r) => r[field]),
      lineStyle: { color, width: 1.5 },
      itemStyle: { color },
      silent: true,
    };
  }
  const dataZoom = [
    { type: 'inside', moveOnMouseMove: true, zoomOnMouseWheel: true, preventDefaultMouseMove: true },
    {
      type: 'slider',
      bottom: 8,
      left,
      right,
      height: 22,
      brushSelect: false,
      showDetail: false,
      borderColor: '#d5e0df',
      fillerColor: 'rgba(0,117,104,0.12)',
      handleSize: '95%',
      selectedDataBackground: {
        lineStyle: { color: '#087b70' },
        areaStyle: { color: '#92c4b6' },
      },
    },
  ].map((z) => ({
    ...z,
    xAxisIndex: [0, 1, 2, 3],
    filterMode: 'filter',
    startValue: start,
    endValue: end,
    minValueSpan: Math.min(minimumBars(rows[0].last + 1) - 1, rows.length - 1),
    throttle: 30,
  }));
  return {
    animation: false,
    backgroundColor: 'transparent',
    grid,
    graphic,
    xAxis,
    yAxis,
    dataZoom,
    tooltip: {
      show: true,
      showContent: false,
      trigger: 'axis',
      triggerOn: 'mousemove|click',
      axisPointer: { type: 'line' },
    },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    series: [
      {
        type: 'candlestick',
        name: '实际成交',
        data: rows.map((r) =>
          r.close == null ? ['-', '-', '-', '-'] : [r.open, r.close, r.low, r.high].map(money),
        ),
        barMaxWidth: 17,
        itemStyle: {
          color: palette.up,
          color0: palette.down,
          borderColor: palette.up,
          borderColor0: palette.down,
          borderColorDoji: palette.flat,
        },
        markLine: {
          symbol: 'none',
          silent: true,
          animation: false,
          lineStyle: { color: '#86989e', type: 'dashed', width: 1 },
          label: {
            show: !short,
            position: 'insideEndTop',
            fontSize: 10,
            color: '#516777',
            formatter: (p) => p.name,
          },
          data: markers
            .map((t) => ({ name: String(t), xAxis: rows.findIndex((r) => r.first <= t && t <= r.last) }))
            .filter((p) => p.xAxis >= 0),
        },
      },
      {
        type: 'bar',
        name: '单边成交量',
        xAxisIndex: 1,
        yAxisIndex: 1,
        barMaxWidth: 17,
        barWidth: '65%',
        silent: true,
        data: rows.map((r) => ({
          value: r.volume,
          itemStyle: { color: palette[direction(r)], opacity: 0.76 },
        })),
      },
      line('分红中心', 'center', 2, 2, palette.center),
      line('正中心占比', 'fraction', 2, 3, palette.fraction),
      { ...line('活跃人数', 'active', 3, 4, palette.live), areaStyle: { opacity: 0.075 } },
      line('新进入人数', 'entered', 3, 5, palette.entered),
    ],
  };
}
