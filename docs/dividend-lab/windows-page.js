/* Page controls and synchronized ECharts. All data comes from the local run bundle. */
'use strict';

function boot(data, profile = null) {
  if (!window.echarts || !data) throw Error('缺少本地图表文件。请从项目目录打开完整页面。');
  const seeds = Object.keys(data).filter((k) => /^\d+$/.test(k));
  const choices = profile?.modes ?? modes;
  const [baseline, reference] = profile?.defaults ?? ['group-follow', 'fixed'];
  const state = { stock: 2, period: 5, first: 550, last: 1249, focus: 1099, range: 'event' };
  const put = (select, label, value) => select.add(new Option(label, value));
  for (const key of seeds) put($('seed'), key, key);
  function nameOf(key) {
    if (key.startsWith('time-')) return '群体跟进 · 时间表 ' + key.slice(5);
    if (key.startsWith('mark-')) return '群体跟进 · 标记 ' + key.slice(5) + ' tick';
    return choices[key];
  }
  function chooseModes(primary, other) {
    const sample = data[$('seed').value][$('news').value];
    for (const id of ['mode', 'compare']) {
      const box = $(id);
      box.replaceChildren();
      if (id === 'compare') put(box, '不对照', '');
      for (const key of Object.keys(choices)) if (sample[key]) put(box, nameOf(key), key);
      for (const [prefix, category] of [
        ['time-', '群体跟进 · 只换上线时间'],
        ['mark-', '群体跟进 · 只换标记价窗口'],
      ]) {
        const keys = Object.keys(sample).filter((key) => key.startsWith(prefix));
        if (!keys.length) continue;
        const opt = document.createElement('optgroup');
        opt.label = category;
        for (const key of keys) opt.appendChild(new Option(nameOf(key), key));
        box.appendChild(opt);
      }
    }
    $('mode').value = sample[primary] ? primary : baseline;
    $('compare').value = !other || sample[other] ? other : reference;
    if (profile) return;
    $('clockPair').hidden = !data['73101']?.[$('news').value]?.['time-92101'];
    $('markPair').hidden = !data['73101']?.quiet?.['mark-10'];
  }
  chooseModes(baseline, reference);
  const cards = ['primary', 'other'].map((id, i) => {
    const card = $(id);
    card.innerHTML =
      '<div class="top"><h2><span class="tag">' +
      (i ? '对照' : '主图') +
      '</span><span class="title"></span></h2>' +
      '<span class="stamp"></span></div><div class="quote"></div><div class="metrics"></div>' +
      '<div class="chart" tabindex="0" role="img" aria-label="实际成交 K 线、成交量、分红与活跃人数"></div>';
    const target = card.querySelector('.chart');
    if (profile) target.setAttribute('aria-label', '实际成交 K 线、成交量、分红和群体净买入');
    const chart = echarts.init(target, null, { renderer: 'canvas' });
    return { card, target, chart, rows: [], mode: '' };
  });
  let busy = false,
    queued = false;
  function activeCards() {
    return cards.filter((c) => !c.card.hidden);
  }
  function readout(tick) {
    state.focus = clamp(tick, state.first, state.last);
    const i = Math.floor(state.focus / state.period);
    for (const { card, rows } of activeCards()) {
      const r = rows[i];
      if (!r) continue;
      card.querySelector('.stamp').textContent = 'tick ' + span(r.first, r.last);
      const q = card.querySelector('.quote');
      const change = r.close == null ? null : r.close - r.previous;
      const delta =
        change == null
          ? '无成交'
          : (change > 0 ? '+' : '') +
            price(change) +
            ' / ' +
            (change > 0 ? '+' : '') +
            ((change / r.previous) * 100).toFixed(2) +
            '%';
      const color = change == null || change === 0 ? 'neutral' : change > 0 ? 'up' : 'down';
      q.innerHTML =
        ['开', '高', '低', '收']
          .map(
            (k, j) =>
              '<span>' + k + ' <strong>' + price([r.open, r.high, r.low, r.close][j]) + '</strong></span>',
          )
          .join('') +
        '<strong class="' +
        color +
        '">' +
        delta +
        '</strong>';
      const fields = profile
        ? profile.fields(r)
        : [
            ['量', number(r.volume)],
            ['笔', number(r.trades)],
            ['中心', r.center.toFixed(2)],
            ['正值', r.fraction.toFixed(1) + '%'],
            ['活跃', number(r.active)],
            ['新入', number(r.entered)],
          ];
      card.querySelector('.metrics').innerHTML = fields
        .map(([k, v]) => '<span>' + k + '<b>' + v + '</b></span>')
        .join('');
    }
    if (profile) profile.readout(state, activeCards(), i);
  }
  function selectButtons(id, key) {
    for (const b of $(id).children) b.setAttribute('aria-pressed', String(String(key) === b.dataset.value));
  }
  function setView() {
    busy = true;
    const dataSet = data[$('seed').value][$('news').value];
    const other = $('compare').value;
    cards[1].card.hidden = !other;
    $('comparison').classList.toggle('single', !other);
    $('swap').disabled = !other;
    const [title, ...events] = descriptions[state.stock];
    const ordinary = $('news').value === 'base';
    $('event').textContent =
      'S' +
      (state.stock + 1) +
      '　' +
      (ordinary ? title : '已取消十只股票的外部冲击，保留个人重抽和随机支付。');
    selectButtons('symbols', state.stock);
    selectButtons('period', state.period);
    selectButtons('range', state.range);
    const panels = activeCards();
    const first = Math.floor(state.first / state.period),
      last = Math.floor(state.last / state.period);
    for (const [i, c] of panels.entries()) {
      c.mode = i ? other : $('mode').value;
      c.sample = dataSet[c.mode];
      c.rows = aggregate(dataSet, c.mode, state.stock, state.period);
      c.card.querySelector('.title').textContent = 'S' + (state.stock + 1) + '　' + nameOf(c.mode);
    }
    const limits = levelBounds(
      panels.map((p) => p.rows),
      first,
      last,
    );
    if (profile) profile.bounds(panels, first, last, limits);
    readout(state.focus);
    for (const c of panels) {
      c.chart.resize({ silent: true });
      const opt = chartOption(
        c.rows,
        profile ? profile.markers(c.mode, state.stock, ordinary ? events : []) : ordinary ? events : [],
        first,
        last,
        limits,
        c.chart.getHeight(),
        c.chart.getWidth(),
      );
      if (profile) profile.decorate(c, opt, limits);
      c.chart.setOption(opt, { notMerge: true, silent: true });
    }
    busy = false;
  }
  function movePointer(index, source) {
    if (busy) return;
    busy = true;
    readout((index + 1) * state.period - 1);
    for (const c of activeCards()) {
      if (c === source) continue;
      const x = c.chart.convertToPixel({ xAxisIndex: 0 }, index);
      if (Number.isFinite(x))
        c.chart.dispatchAction({ type: 'updateAxisPointer', x, y: 45 }, { silent: true });
    }
    busy = false;
  }
  function chooseRange(which) {
    const firstEvent = descriptions[state.stock][1] ?? 1000;
    state.range = which;
    state.first = which === 'full' ? 0 : which === 'end' ? 1500 : clamp(firstEvent - 250, 0, 1300);
    state.last = which === 'full' || which === 'end' ? 1999 : state.first + 699;
    state.focus = which === 'event' ? Math.min(state.last, firstEvent + 299) : state.last;
    setView();
  }
  function manualZoom(card) {
    if (busy) return;
    const zoom = card.chart.getOption().dataZoom[0];
    const n = card.rows.length;
    const a = clamp(Math.round(zoom.startValue ?? (zoom.start * (n - 1)) / 100), 0, n - 1);
    const b = clamp(Math.round(zoom.endValue ?? (zoom.end * (n - 1)) / 100), a, n - 1);
    busy = true;
    state.first = a * state.period;
    state.last = (b + 1) * state.period - 1;
    state.range = '';
    selectButtons('range', '');
    const list = activeCards();
    const scale = levelBounds(
      list.map((p) => p.rows),
      a,
      b,
    );
    if (profile) profile.bounds(list, a, b, scale);
    for (const c of list) {
      if (c !== card)
        c.chart.dispatchAction({ type: 'dataZoom', startValue: a, endValue: b }, { silent: true });
      c.chart.setOption(
        {
          yAxis: [
            { min: scale.low, max: scale.high },
            { max: scale.volume },
            profile ? scale.centers : {},
            {},
            profile ? { min: -scale.flow, max: scale.flow, interval: scale.flow } : { max: scale.active },
            {},
          ],
        },
        { silent: true },
      );
    }
    readout(state.focus);
    busy = false;
  }
  for (const c of cards) {
    c.chart.on('updateAxisPointer', (e) => {
      const i = e.axesInfo?.[0]?.value;
      if (Number.isFinite(i)) movePointer(i, c);
    });
    c.chart.on('datazoom', () => manualZoom(c));
    c.target.addEventListener('dblclick', () => chooseRange('full'));
    c.target.addEventListener('keydown', (e) => {
      const direction = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0;
      if (!direction) return;
      e.preventDefault();
      const i = clamp(
        Math.floor(state.focus / state.period) + direction,
        Math.floor(state.first / state.period),
        Math.floor(state.last / state.period),
      );
      movePointer(i);
    });
  }
  for (let i = 0; i < 10; i++) {
    const b = document.createElement('button');
    b.textContent = 'S' + (i + 1);
    b.dataset.value = String(i);
    b.onclick = () => {
      state.stock = i;
      if (state.range === 'event') chooseRange('event');
      else setView();
    };
    $('symbols').appendChild(b);
  }
  for (const b of $('period').children)
    b.onclick = () => {
      state.period = Number(b.dataset.value);
      const min = minimumBars(state.period) * state.period;
      if (state.last - state.first + 1 < min) {
        state.first = clamp(Math.round((state.focus - min / 2) / state.period) * state.period, 0, 2000 - min);
        state.last = state.first + min - 1;
        state.range = '';
      }
      setView();
    };
  for (const b of $('range').children) b.onclick = () => chooseRange(b.dataset.value);
  for (const id of ['seed', 'news', 'mode', 'compare'])
    $(id).onchange = () => {
      if (id === 'seed' || id === 'news') chooseModes($('mode').value, $('compare').value);
      if ($('mode').value === $('compare').value) {
        if (id === 'compare') $('mode').value = $('compare').value === reference ? baseline : reference;
        else $('compare').value = $('mode').value === reference ? baseline : reference;
      }
      setView();
    };
  if (profile) profile.controls({ state, chooseModes, setView, chooseRange });
  else {
    $('clockPair').onclick = () => {
      $('seed').value = '73101';
      chooseModes('group-follow', 'time-92101');
      setView();
    };
    $('markPair').onclick = () => {
      $('seed').value = '73101';
      $('news').value = 'quiet';
      chooseModes('group-follow', 'mark-10');
      Object.assign(state, { period: 5, first: 400, last: 699, focus: 549, range: '' });
      setView();
    };
  }
  $('swap').onclick = () => {
    if (!$('compare').value) return;
    const prev = $('mode').value;
    $('mode').value = $('compare').value;
    $('compare').value = prev;
    setView();
  };
  window.addEventListener('resize', () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      setView();
    });
  });
  setView();
  if (data.example)
    sessions(data.example, () => {
      $('seed').value = '73101';
      $('news').value = 'base';
      chooseModes('group-follow', 'fixed');
      Object.assign(state, { stock: 2, period: 5, first: 0, last: 189, focus: 74, range: '' });
      setView();
      movePointer(14);
    });
}

function sessions(example, jumpChart) {
  const blocks = new Map();
  for (const v of example.decisions) {
    if (!blocks.has(v.window_start)) blocks.set(v.window_start, []);
    blocks.get(v.window_start).push(v);
  }
  const windows = Array.from(blocks.values());
  const select = $('window'),
    ribbon = $('ribbon');
  const side = (s) => (s === 'Buy' ? '买' : '卖');
  const live = (o) => (o ? side(o.side) + ' ' + o.remaining + ' 股 · ' + price(o.price) : '—');
  const describe = (actions) =>
    actions
      .map((a) =>
        a.Cancel
          ? '撤单'
          : a.Limit
            ? side(a.Limit.side) + ' ' + a.Limit.qty + ' 股 · ' + price(a.Limit.price)
            : '—',
      )
      .join('，');
  function pick(index, seek) {
    const rows = windows[index],
      first = rows[0].tick,
      last = rows.at(-1).tick;
    const gap = windows[index + 1]?.[0].tick ?? 2000;
    select.value = String(index);
    for (const [i, b] of Array.from(ribbon.children).entries())
      b.setAttribute('aria-pressed', String(i === index));
    $('episode').textContent =
      '第 ' +
      (index + 1) +
      ' 段，共 ' +
      rows.length +
      ' 个决策 tick。之后等待 ' +
      (gap - last - 1) +
      ' tick。' +
      (first <= 70 && last >= 72
        ? ' 在 tick 70，S3 没有卖盘。账户挂买 6 股，下一期保留原单，在 tick 72 收到了 6 股成交回报。'
        : '');
    $('log').innerHTML = rows
      .map((r) => {
        const text = describe(r.actions) || (r.live ? '保留挂单' : '观察');
        const reports =
          r.received
            .map(
              (f) =>
                'S' +
                (f.stock + 1) +
                ' ' +
                side(f.side) +
                ' ' +
                f.qty +
                ' 股 · ' +
                price(f.price) +
                '（' +
                f.tick +
                '）',
            )
            .join('，') || '—';
        const cells = [
          r.tick,
          r.ticks_left,
          'S' + (r.stock + 1),
          r.position + ' → ' + (r.target ?? '—'),
          price(r.bid) + ' / ' + price(r.ask),
          live(r.live),
          text,
          reports,
        ];
        return (
          '<tr data-tick="' +
          r.tick +
          '" class="' +
          (r.received.length ? 'fill' : '') +
          '">' +
          cells.map((txt) => '<td>' + txt + '</td>').join('') +
          '</tr>'
        );
      })
      .join('');
    const log = $('log'),
      scroller = log.closest('.scroll');
    const selected = log.querySelector('[data-tick="70"]');
    scroller.scrollTop = seek && selected ? selected.offsetTop - log.rows[0].offsetTop - 32 : 0;
  }
  for (const [index, rows] of windows.entries()) {
    const start = rows[0].tick,
      end = rows.at(-1).tick,
      label = span(start, end) + '  ·  ' + rows.length + ' tick';
    select.add(new Option(label, String(index)));
    const b = document.createElement('button');
    b.title = label;
    b.setAttribute('aria-label', label);
    b.style.left = start / 20 + '%';
    b.style.width = rows.length / 20 + '%';
    b.onclick = () => pick(index, false);
    ribbon.appendChild(b);
  }
  $('session').hidden = false;
  select.onchange = () => pick(Number(select.value), false);
  $('jump').onclick = () => {
    pick(0, true);
    jumpChart();
    $('comparison').scrollIntoView({ block: 'start' });
  };
  pick(0, true);
}

if (!window.PROFILE_PACKS)
  try {
    boot(window.WINDOW_RESULTS);
  } catch (e) {
    $('problem').hidden = false;
    $('problem').textContent = '图表未加载。' + e.message;
    throw e;
  }
