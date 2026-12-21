/* Private strategy overlays for the shared synchronized ECharts view. */
'use strict';

const profileModes = {
  mix40: '混合 · 40% 纯交易',
  control: '原策略 · 0%',
  memory: '个性估价 · 0%',
  mix0: '混合 · 0%',
  mix20: '混合 · 20%',
  mix60: '混合 · 60%',
  mix80: '混合 · 80%',
  common40: '统一估价 · 40%',
  norisk40: '关闭风控 · 40%',
  control40: '原策略 · 40%',
  memory40: '个性估价 · 40%',
};
for (const mode of ['mix40', 'mix0', 'mix60', 'control']) {
  for (const [prefix, label] of [
    ['absent', '取消 S3 上调'],
    ['instant', 'S3 同时上调'],
  ]) {
    profileModes[prefix + '-' + mode] = profileModes[mode].replace(' 纯交易', '') + ' · ' + label;
  }
}

const labels = {
  public: '纯交易者',
  earning: '领息者',
  carry: '持有收息',
  rotation: '跨股轮动',
  discount: '折价买入',
  shield: '回撤防守',
  trend: '趋势跟随',
  fade: '逆向回归',
  spread: '挂单价差',
  flow: '订单流',
  late: '晚期组',
  resilient: '保留组',
  oracle: '全知席位',
  chart: '看盘席位',
  control: '原策略',
  memory: '个性估价',
};
const slotNames = [
  'carry',
  'rotation',
  'discount',
  'shield',
  'trend',
  'fade',
  'spread',
  'flow',
  'early',
  'late',
  'resilient',
  'oracle',
  'chart',
];
const signed = (v) => (v == null ? '—' : (v > 0 ? '+' : '') + number(v));
function flowValue(group, slots) {
  if (group === 'public') return slots[4] + slots[5] + slots[6] + slots[7];
  if (['earning', 'memory', 'control'].includes(group)) return slots[0] + slots[1] + slots[2] + slots[3];
  return slots[slotNames.indexOf(group)];
}
function hasGroup(sample, group) {
  return (
    ['late', 'resilient', 'oracle', 'chart'].includes(group) || sample.styles.some((r) => r.style === group)
  );
}

function chartFlows(cards, from, to, limits, group) {
  let absolute = 0;
  let low = Infinity,
    high = -Infinity;
  for (const card of cards) {
    const available = hasGroup(card.sample, group);
    for (let j = 0; j < card.rows.length; j++) {
      const r = card.rows[j];
      r.selected = available ? flowValue(group, r.flow) : null;
      if (j >= from && j <= to) {
        absolute = Math.max(absolute, Math.abs(r.selected ?? 0), Math.abs(r.flow[8]));
        low = Math.min(low, r.center);
        high = Math.max(high, r.center);
      }
    }
  }
  limits.flow = Math.max(10, Math.ceil((absolute * 1.08) / 10) * 10);
  limits.centers = { min: Math.floor(low - 1), max: Math.ceil(high + 1) };
}

function decorateFlow(card, opt, limits, group) {
  Object.assign(opt.yAxis[2], limits.centers);
  const rows = card.rows;
  const exists = hasGroup(card.sample, group);
  const label = labels[group] + '净买 / 股' + (exists ? '' : '（无该组）');
  opt.graphic[4].style.text = label;
  opt.graphic[5].style.text = '早期组净买';
  Object.assign(opt.yAxis[4], { min: -limits.flow, max: limits.flow, interval: limits.flow, splitNumber: 2 });
  opt.yAxis[5].show = false;
  Object.assign(opt.series[4], {
    name: label,
    type: 'bar',
    data: rows.map((r) => r.selected),
    itemStyle: { color: palette.live, opacity: 0.74 },
    barMaxWidth: 14,
  });
  Object.assign(opt.series[5], {
    name: '早期组净买',
    data: rows.map((r) => r.flow[8]),
    yAxisIndex: 4,
    lineStyle: { color: palette.entered, width: 1.4 },
  });
}

function profileView() {
  let view = 0,
    change,
    activeGroup = 'public',
    cached = null;
  const flowSelect = $('flow');
  for (const [k, label] of Object.entries(labels))
    if (!['control', 'memory'].includes(k)) flowSelect.add(new Option(label, k));
  const selectGroup = (group) => {
    activeGroup = group === 'memory' || group === 'control' ? 'earning' : group;
    flowSelect.value = activeGroup;
    $('flowName').textContent = labels[activeGroup] + '净买入';
    change?.();
  };
  selectGroup('public');
  const renderTable = (state, cards, i) => {
    if (cards.length === 1) view = 0;
    for (const [j, b] of Array.from($('view').children).entries()) {
      b.disabled = j >= cards.length;
      b.setAttribute('aria-pressed', String(j === view));
    }
    const c = cards[view],
      market = c.sample.market;
    const start = Math.floor(state.first / state.period),
      end = Math.floor(state.last / state.period);
    const focus = c.rows[i];
    for (const panel of cards) {
      if (panel.interval?.rows === panel.rows && panel.interval.start === start && panel.interval.end === end)
        continue;
      let line = panel.card.querySelector('.interval');
      if (!line) {
        line = document.createElement('div');
        line.className = 'interval';
        panel.card.querySelector('.metrics').after(line);
      }
      const before = panel.rows[start].previous;
      const bars = panel.rows.slice(start, end + 1);
      const last = bars.findLast((r) => r.close != null)?.close;
      const net = hasGroup(panel.sample, activeGroup) ? bars.reduce((v, r) => v + r.selected, 0) : null;
      const change = last == null ? null : 100 * (last / before - 1);
      const rate = change == null ? '无成交' : (change > 0 ? '+' : '') + change.toFixed(2) + '%';
      const prev = panel.sample.center[state.stock][Math.max(0, bars[0].first / 5 - 1)][0];
      line.textContent =
        '区间 ' +
        span(bars[0].first, bars.at(-1).last) +
        '　股价 ' +
        rate +
        '　中心 ' +
        prev.toFixed(2) +
        ' → ' +
        bars.at(-1).center.toFixed(2) +
        '　' +
        labels[activeGroup] +
        '净买 ' +
        signed(net);
      panel.interval = { rows: panel.rows, start, end };
    }
    $('scope').textContent =
      'S' +
      (state.stock + 1) +
      ' · ' +
      profileModes[c.mode] +
      ' · tick ' +
      span(c.rows[start].first, c.rows[end].last);
    $('ledgerNote').textContent =
      '当根 ' +
      span(focus.first, focus.last) +
      '　｜　全局普通账户中 ' +
      number(market.trading_only) +
      ' 人无分红，' +
      number(4000 - market.trading_only) +
      ' 人有分红。末段有成交 K 线占 ' +
      market.late_active_pct.toFixed(1) +
      '%。';
    if (
      !cached ||
      cached.rows !== c.rows ||
      cached.start !== start ||
      cached.end !== end ||
      cached.group !== activeGroup
    ) {
      const sums = Array(13).fill(0);
      for (const r of c.rows.slice(start, end + 1)) r.flow.forEach((v, j) => (sums[j] += v));
      const body = $('groups');
      body.replaceChildren();
      const items = [];
      const order = [
        'control',
        'memory',
        ...slotNames.slice(0, 4),
        'earning',
        ...slotNames.slice(4, 8),
        'public',
      ];
      for (const key of order) {
        const s = c.sample.styles.find((row) => row.style === key);
        if (!s || (key === 'earning' && c.sample.styles.some((r) => ['control', 'memory'].includes(r.style))))
          continue;
        const tr = body.insertRow();
        const total = key === 'public' || key === 'earning';
        if (total) tr.className = 'total';
        const b = document.createElement('button');
        b.textContent = labels[key] + (total ? '合计' : '');
        b.setAttribute(
          'aria-pressed',
          String(key === activeGroup || (['memory', 'control'].includes(key) && activeGroup === 'earning')),
        );
        b.onclick = () => selectGroup(key);
        tr.insertCell().append(b);
        const add = (v, style = '') => {
          const td = tr.insertCell();
          td.textContent = v;
          td.className = style;
          return td;
        };
        const spanOf = (k) =>
          total ? '—' : s[k + '_min'] === s[k + '_max'] ? s[k + '_min'] : span(s[k + '_min'], s[k + '_max']);
        const color = (x) => (x > 0 ? 'up' : x < 0 ? 'down' : 'neutral');
        add(number(s.n));
        items.push({ key, cell: add('') });
        const flow = flowValue(key, sums);
        add(signed(flow), color(flow));
        add(signed(s.net), color(s.net));
        add(s.wins_pct.toFixed(1) + '%');
        add(signed(s.absolute), color(s.absolute));
        add(number(s.dividends));
        add(number(s.fees));
        add(s.dd_pct.toFixed(2) + '%');
        add(s.drawdown_limit_bps_max === 0 || c.mode === 'norisk40' ? '—' : s.triggered_pct.toFixed(1) + '%');
        for (const k of ['price_memory', 'valuation_interval', 'entry_bps', 'exit_bps']) add(spanOf(k));
      }
      cached = { rows: c.rows, start, end, items, group: activeGroup };
    }
    for (const { key, cell } of cached.items) {
      const q = flowValue(key, focus.flow);
      cell.textContent = signed(q);
      cell.className = q > 0 ? 'up' : q < 0 ? 'down' : 'neutral';
    }
    for (const b of document.querySelectorAll('[data-pair]')) {
      b.setAttribute('aria-pressed', String(b.dataset.pair === cards.map((a) => a.mode).join(' ')));
    }
    const ordinary = $('news').value === 'base';
    if (state.stock === 2 && ordinary) {
      $('event').textContent = 'S3　原场景中三成领息者先在 800 上调，六成从 860 逐步跟进，1100 前完成。';
    } else if (ordinary) {
      $('event').textContent =
        'S' + (state.stock + 1) + '　' + descriptions[state.stock][0].replace('九成账户', '九成领息者');
    }
  };
  return {
    modes: profileModes,
    defaults: ['mix40', 'control'],
    fields: (r) => [
      ['量', number(r.volume)],
      ['笔', number(r.trades)],
      ['中心', r.center.toFixed(2)],
      ['正值', r.fraction.toFixed(1) + '%'],
      [labels[activeGroup], signed(r.selected)],
      ['早期组', signed(r.flow[8])],
    ],
    markers: (mode, stock, events) =>
      stock !== 2 ? events : mode.startsWith('absent-') ? [] : mode.startsWith('instant-') ? [800] : events,
    bounds: (cards, a, b, limits) => chartFlows(cards, a, b, limits, activeGroup),
    decorate: (c, opt, limits) => decorateFlow(c, opt, limits, activeGroup),
    readout: renderTable,
    controls: ({ state, chooseModes, setView, chooseRange }) => {
      change = setView;
      flowSelect.onchange = () => selectGroup(flowSelect.value);
      $('divergence').onclick = () => {
        $('seed').value = '83101';
        $('news').value = 'base';
        chooseModes('mix40', 'norisk40');
        Object.assign(state, { stock: 7, period: 5, first: 1900, last: 1999, focus: 1999, range: '' });
        view = 0;
        selectGroup('trend');
      };
      for (const b of $('view').children)
        b.onclick = () => {
          view = Number(b.dataset.value);
          setView();
        };
      for (const b of document.querySelectorAll('[data-pair]'))
        b.onclick = () => {
          const pair = b.dataset.pair.split(' ');
          const s3 = pair[1].includes('-');
          if (s3) {
            $('news').value = 'base';
            state.stock = 2;
          }
          chooseModes(...pair);
          if (s3) chooseRange('event');
          else setView();
        };
    },
  };
}

async function unpackProfile(value) {
  const bytes = Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
  const source = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Response(source).json();
}
async function openProfiles() {
  if (!window.PROFILE_PACKS || !window.echarts) throw Error('本机数据包或图表库缺失。');
  if (typeof DecompressionStream === 'undefined') throw Error('需要支持 gzip 解压的新版浏览器。');
  const data = {};
  for (const [seed, value] of Object.entries(window.PROFILE_PACKS)) data[seed] = await unpackProfile(value);
  $('loading').hidden = true;
  $('study').hidden = false;
  boot(data, profileView());
}
if (typeof document !== 'undefined')
  openProfiles().catch((e) => {
    $('loading').hidden = true;
    $('problem').hidden = false;
    $('problem').textContent = '无法打开离线图表。' + e.message;
    throw e;
  });
