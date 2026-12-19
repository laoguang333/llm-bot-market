// The chart is entirely offline. A price query is an alternative offer to
// each seat. Adding quantities from two prices would count the same lots twice.
"use strict";
const CurveModel = (() => {
  const legs = [0, 1, 2, 3, 4, 5, 8, 9];
  const add = (a, b) => a + b;
  const bounded = (x, max) => Math.max(0, Math.min(max, x));
  function frame(clock, branch, time) {
    const {length, spec: p} = clock;
    const {terms: {anchor}, curve: shape} = p;
    const pct = shape.start_pct + Math.floor((shape.end_pct - shape.start_pct) * time / (length - 1));
    const byLeg = Array(10).fill(0);
    for (const [t, leg, lots] of clock[branch]) {
      if (t > time) break;
      byLeg[leg] += lots;
    }
    const queues = legs.map(leg => {
      const j = leg % 8, s = j % 2, sign = 1 - 2 * s;
      const total = p.slow.map((q, k) => p.release[k][j] <= time ? q[j] : 0).reduce(add, 0);
      const reserve = Math.floor(total * shape.reserve_pct / 100);
      const due = leg >= 8 ? reserve : leg < 2 ? total - reserve : total;
      const limit = leg >= 8 ? sign * Math.min(sign * p.prices[j], sign * anchor - shape.distance) : p.prices[j];
      const base = Math.ceil(due * pct / 100);
      return {s, sign, limit, due, base, used: byLeg[leg]};
    });
    const totals = key => [0, 1].map(side => queues.filter(q => q.s === side).map(q => q[key]).reduce(add, 0));
    function at(price) {
      const remaining = [0, 0], capacity = [0, 0];
      for (const q of queues) {
        if (q.sign * (price - q.limit) > 0) continue;
        const edge = bounded(q.sign * (anchor - price), shape.width);
        const gain = bounded(q.sign * (q.limit - price), shape.width);
        const allowed = q.base + Math.floor((q.due - q.base) * Math.min(edge, gain) / shape.width);
        capacity[q.s] += allowed;
        remaining[q.s] += Math.max(0, allowed - q.used);
      }
      return {capacity, remaining};
    }
    const radius = Math.max(6, shape.width + 2 + Math.max(...queues.map(q => Math.abs(q.limit - anchor))));
    return {anchor, at, radius, pct, due: totals("due"), used: totals("used"), total: p.total.slice(2)};
  }
  return {frame};
})();
if (typeof module !== "undefined") module.exports = CurveModel;
