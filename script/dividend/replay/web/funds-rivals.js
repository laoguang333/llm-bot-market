// The panels use settled five-tick bars and pre-submitted signs. A strategy
// never receives this tape or any of the other desks' forecasts.
function createRivalPanel(game, jump) {
  const el = id => document.getElementById(id);
  const book = game.intent;
  const names = game.desks.map(d => d.name);
  const ids = ['fund_tide','fund_north','fund_south'];
  const pct = n => n == null ? '—' : (n * 100).toFixed(1) + '%';
  const number = n => n.toLocaleString('zh-CN');
  const signed = n => (n > 0 ? '+' : '') + number(n);
  const heads = (first, tail) => '<tr><th>' + first + '</th>' +
    names.map(n => '<th>预测' + n + '</th>').join('') + tail + '</tr>';
  const row = (i, content) => '<tr><td style="color:' + colors[i] + '">' + names[i] +
    '</td>' + content + '</tr>';
  const price = n => (n / 100).toFixed(2);
  const range = el('forecastTime');
  const nav = el('rivalStocks');
  let stock = 0, pos = 0;

  el('auditCount').textContent = number(book.windows * book.stocks) + ' 个股票时段　·　每段 40 tick';
  if (book.comparisons) {
    const rate = key => pct(book.comparisons[key].balanced);
    el('pathComparison').textContent =
      '三家合计　盘中判断 ' + rate('live') + '　看此前涨跌 ' + rate('price') +
      '　照搬上届同一时段的交易　同场 ' + rate('previous') + ' ／ 单独交易 ' + rate('solo');
  }
  el('rivalHead').innerHTML = heads('判断方','<th>合计 / 看涨跌</th><th>反向时分清买方</th><th>反向时两边全对</th>');
  el('rivalScores').innerHTML = ids.map((id, i) => {
    const s = book.desks[id];
    const cells = ids.map((target, j) => {
      if (i === j) return '<td>—</td>';
      const v = s.by_target[target];
      return '<td><b>' + pct(v.balanced) + '</b><small>' + number(v.nonzero) + ' 段</small></td>';
    }).join('');
    const count = s.opposite.nonzero;
    const baseline = '<td><b>' + pct(s.net_direction.balanced) + '</b><small>' + pct(s.price_only.balanced) + '</small></td>';
    return row(i, cells + baseline + '<td><b>' + pct(s.opposite.balanced) + '</b><small>' +
      number(count) + ' 段</small></td><td><b>' + pct(count ? s.both_signs_correct / count : null) +
      '</b><small>' + number(s.both_signs_correct) + ' 段</small></td>');
  }).join('');

  el('callsHead').innerHTML = heads('判断方','<th>实际净买（股）</th>');
  range.max = book.times.length - 1;
  function show(i) {
    pos = Math.max(0, Math.min(book.times.length - 1, i));
    range.value = pos;
    el('earlier').disabled = pos === 0;
    el('later').disabled = pos === book.times.length - 1;
    const t = book.times[pos], from = t % game.period;
    const values = book.rows[pos][stock];
    const [p, q, ...rest] = values;
    const day = Math.floor(t / game.period) + 1;
    const dx = (q / p - 1) * 100;
    el('rivalTime').textContent = game.names[stock] + ' · 第 ' + day +
      ' 日 · 开市后 ' + from + ' tick 判断 · ' + (from + 5) + '–' + (from + 44) + ' tick 成交';
    el('rivalPrice').textContent = price(p) + ' → ' + price(q) + ' 元　' +
      (dx > 0 ? '+' : '') + dx.toFixed(2) + '%';
    el('rivalPrice').className = dx > 0 ? 'positive' : dx < 0 ? 'negative' : '';
    let field = 3;
    el('calls').innerHTML = names.map((_, a) => {
      const cells = names.map((_, b) => {
        if (a === b) return '<td>—</td>';
        const view = rest[field++], real = Math.sign(rest[b]);
        const text = view === 1 ? '买' : view === -1 ? '卖' : '未判';
        if (!real || !view) return '<td>' + text + '<small>' + (!real ? '净额为零' : '计半分') + '</small></td>';
        return '<td>' + text + (view === real ? '<small class="hit">猜对</small>' :
            '<small class="miss">猜错</small>') + '</td>';
      }).join('');
      const sign = Math.sign(rest[a]);
      const against = Math.abs(rest[a]) >= 40 && rest[3 + 2*a] === -sign && rest[4 + 2*a] === -sign &&
        rest[(a+1)%3] * sign <= -40 && rest[(a+2)%3] * sign <= -40;
      const note = against ? '<small>' + (sign < 0 ? '逆向卖出' : '逆向买入') + '</small>' : '';
      return row(a, cells + '<td>' + signed(rest[a]) + note + '</td>');
    }).join('');
    el('jumpChart').onclick = () => jump(stock, day);
    el('intervalLink').href = '#rivals-S' + (stock + 1) + '-' + t;
  }

  function choose(s, example = false) {
    stock = s;
    Array.from(nav.children).forEach((b, i) => b.setAttribute('aria-pressed', String(i === s)));
    const best = Array(7).fill(-1), at = Array(7).fill(0);
    let buys = 0, sells = 0, higher = 0, lower = 0, allBuy = 0, allSell = 0;
    book.rows.forEach((window, i) => {
      const [p, q, a, b, c, ...calls] = window[s];
      const lo = Math.min(a,b,c), hi = Math.max(a,b,c);
      if (lo >= 40) { buys++; if (q > p) higher++; }
      if (hi <= -40) { sells++; if (q < p) lower++; }
      const predictedBuy = lo >= 40 && calls.every(n=>n===1);
      const predictedSell = hi <= -40 && calls.every(n=>n===-1);
      if (predictedBuy) allBuy++;
      if (predictedSell) allSell++;
      const net = [a,b,c];
      const against = sign => Math.max(...net.map((qty,j) => {
        if (calls[2*j] !== sign || calls[2*j+1] !== sign) return 0;
        return Math.min(-sign * qty, sign * net[(j+1)%3], sign * net[(j+2)%3]);
      }));
      [lo, -hi, Math.min(hi, -lo), predictedBuy ? lo : 0, predictedSell ? -hi : 0,
       against(1), against(-1)].forEach((v, k) => {
        if (v >= 40 && v > best[k]) { best[k] = v; at[k] = i; }
      });
    });
    const stats = (action, n, side, moved, agreed) => '<span>三家各净' + action +
      ' ≥ 40 股　<b>' + number(n) + ' 段</b>　其中' + side + ' ' + number(moved) + ' 段，三家互相猜对 ' + number(agreed) + ' 段</span>';
    el('rivalStats').innerHTML = stats('买', buys, '上涨', higher, allBuy) + stats('卖', sells, '下跌', lower, allSell);
    ['netBuy','netSell','clash','allBuy','allSell','supply','absorb'].forEach((id, k) => {
      el(id).disabled = best[k] < 0;
      el(id).onclick = () => show(at[k]);
    });
    if (example) pos = best[3] >= 0 ? at[3] : best[0] >= 0 ? at[0] : at[2];
    show(pos);
  }
  nav.replaceChildren();
  game.names.forEach((symbol, i) => {
    const b = document.createElement('button');
    b.textContent = symbol;
    b.onclick = () => choose(i);
    nav.appendChild(b);
  });
  range.oninput = () => show(+range.value);
  el('earlier').onclick = () => show(pos - 1);
  el('later').onclick = () => show(pos + 1);
  return (selected, day, requested) => {
    if (requested) {
      const i = book.times.indexOf(requested.tick);
      if (i >= 0) {
        pos = i;
        choose(requested.stock);
        return;
      }
    }
    const first = Math.max(0, day - 1) * game.period;
    const next = book.times.findIndex(t => t >= first);
    if (next >= 0 && (pos < next || book.times[pos] >= first + game.period)) pos = next;
    // By default the daily chart ends in the common exit period, where no
    // strategy is in control. Start with an actual trade from this stock.
    choose(selected < 0 ? 0 : selected, next === -1);
  };
}
