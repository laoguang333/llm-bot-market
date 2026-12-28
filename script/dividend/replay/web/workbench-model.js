"use strict";

// Pure replay primitives, shared by the chart, the comparison and the tape.
// A tick in this module always means the original exchange tick unless noted.
const Replay = (() => {
  const clamp = (x, lo, hi) => Math.max(lo, Math.min(x, hi));
  const elapsed = (g, t) => (g.period ? Math.floor(t / g.period) * g.opened + (t % g.period) : t);
  const wall = (g, n) => (g.period ? Math.floor(n / g.opened) * g.period + (n % g.opened) : n);
  const day = (g, t) => Math.floor(t / g.period) + 1;
  const open = (g, t) =>
    Number.isSafeInteger(t) && t >= g.first && t <= g.last && (!g.period || t % g.period < g.opened);

  function step(g, t, amount) {
    return wall(g, clamp(elapsed(g, t) + amount, elapsed(g, g.first), elapsed(g, g.last)));
  }

  function interval(g, t, width) {
    const phase = g.period ? t % g.period : t;
    const start = t - (phase % width);
    const end = g.period ? Math.min(start + width, t - phase + g.opened) - 1 : start + width - 1;
    return { start, end, size: end - start + 1 };
  }

  function advance(g, t, dir, width) {
    const { start, end } = interval(g, t, width);
    if (dir < 0) return step(g, start, -1);
    if (t < end) return Math.min(end, g.last);
    const next = step(g, t, 1);
    return Math.min(interval(g, next, width).end, g.last);
  }

  function lastIndex(rows, t) {
    let lo = 0,
      hi = rows.length;
    while (lo < hi) {
      const k = (lo + hi) >>> 1;
      if (rows[k][0] <= t) lo = k + 1;
      else hi = k;
    }
    return lo - 1;
  }

  function marker(g, rows, width, trade) {
    if (!trade) return null;
    const { end } = interval(g, trade.tick, width);
    const row = rows[lastIndex(rows, end)];
    return row && row[0] === end && row[3] === trade.price ? row : null;
  }

  const covers = (book, first, last = first) => !!book && book.first <= first && last <= book.last;
  const fund = (role) => role === "fund_north" || role === "fund_south" || role === "fund_tide";
  const funds = (r) => (r.slice(8, 11).some((v) => v == null) ? null : r[8] + r[9] + r[10]);

  // Summarise a verified coverage interval once per period, not once per hover.
  // A missing excerpt is distinct from zero volume in a recorded interval.
  function details(g, book, width) {
    const result = new Map();
    if (!book) return result;
    for (const [time, events] of Object.entries(book.events)) {
      const t = Number(time);
      const { start, end } = interval(g, t, width);
      if (!covers(book, start, end)) continue;
      for (const [seq, kind, price, qty, actor, maker] of events) {
        if (kind !== "hit") continue;
        let row = result.get(end);
        if (!row) {
          row = { buy: 0, sell: 0, toFunds: 0, toRotation: 0, low: null };
          result.set(end, row);
        }
        if (!row.low || price < row.low.price) row.low = { tick: t, price, seq, qty, actor, maker };
        if (qty > 0) row.buy += qty;
        else row.sell -= qty;
        const buyer = book.people[qty > 0 ? actor : maker][2];
        const seller = book.people[qty > 0 ? maker : actor][2];
        if (!buyer || !seller) row.toRotation = row.toFunds = null;
        else if (row.toFunds !== null) {
          if (seller === "rotation" && fund(buyer)) row.toFunds += Math.abs(qty);
          if (buyer === "rotation" && fund(seller)) row.toRotation += Math.abs(qty);
        }
      }
    }
    return result;
  }

  function flow(mode, r, detail) {
    switch (mode) {
      case "net":
        return [r[7], funds(r)];
      case "funds":
        return r.slice(8, 11);
      case "aggressive":
        return [detail ? detail.buy - detail.sell : null];
      case "direct":
        return [detail?.toFunds ?? null, detail?.toRotation ?? null];
      default:
        return [];
    }
  }

  async function unpack(text) {
    let bytes;
    if (Uint8Array.fromBase64) bytes = Uint8Array.fromBase64(text);
    else {
      const binary = atob(text);
      bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    }
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).json();
  }

  return {
    clamp,
    elapsed,
    wall,
    day,
    open,
    step,
    advance,
    interval,
    lastIndex,
    marker,
    covers,
    funds,
    details,
    flow,
    unpack,
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = Replay;
