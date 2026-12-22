"use strict";

// Prices and turnover remain in cents until a display value is requested.
function turnBars(raw, period) {
  const count = period / 5;
  if (![5, 20, 50, 100, 250, 500].includes(period) || raw.length % count) throw Error("K 线周期错误");
  const rows = [];
  for (let k = 0; k < raw.length; k += count) {
    const group = raw.slice(k, k + count);
    const fills = group.filter((b) => b[4]);
    const sum = (i) => group.reduce((x, r) => x + r[i], 0);
    const volume = sum(4),
      cents = sum(5);
    rows.push({
      start: k * 5,
      end: (k + count) * 5 - 1,
      candle: fills.length
        ? [
            fills[0][0],
            fills.at(-1)[1],
            Math.min(...fills.map((a) => a[2])),
            Math.max(...fills.map((a) => a[3])),
          ].map((p) => p / 100)
        : null,
      volume,
      cents,
      trades: sum(6),
      center: group.at(-1)[7],
      mean: volume ? cents / volume / 100 : null,
      income: sum(8),
      trend: sum(9),
      fade: sum(10),
      maker: sum(11),
      sales: sum(12),
      direct: sum(13),
      toIncome: sum(14),
      toTrend: sum(15),
    });
  }
  return rows;
}

function turnTotals(rows) {
  const out = {
    open: null,
    close: null,
    volume: 0,
    income: 0,
    trend: 0,
    fade: 0,
    maker: 0,
    sales: 0,
    direct: 0,
  };
  for (const r of rows) {
    if (r.candle) {
      out.open ??= r.candle[0];
      out.close = r.candle[1];
    }
    for (const key of ["volume", "income", "trend", "fade", "maker", "sales", "direct"]) out[key] += r[key];
  }
  return out;
}

if (typeof module !== "undefined") module.exports = { turnBars, turnTotals };
