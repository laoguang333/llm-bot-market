"""Rebuild task fills, release limits and utility from audit-only execution events."""

from itertools import groupby, pairwise

import numpy as np

if __package__:
    from .plan_stats import BARS
else:
    from plan_stats import BARS

NAMES = ("short", "timed", "near", "middle", "deep")


def timed(quantity, pct):
    return (quantity * pct + 50) // 100


def empty():
    return [[0] * 5 for _ in NAMES]


def curve_capacity(spec, length, time, leg, due, price):
    """Cumulative optional lots affordable at price, including earlier fills.

    A separate implementation for the audit and offline inspection. Legs
    8/9 draw a disjoint part of the near queue, even on tiny releases.
    """
    curve = spec["curve"]
    assert leg in (0, 1, 2, 3, 4, 5, 8, 9) and 0 <= time < length
    anchor = spec["terms"]["anchor"]
    sign = 1 - 2 * (leg % 2)
    cap = spec["prices"][leg % 8]
    if leg >= 8:
        cap = sign * min(sign * cap, sign * anchor - curve["distance"])
    if sign * (price - cap) > 0:
        return 0
    reserve = due * curve["reserve_pct"] // 100
    if leg < 2:
        due -= reserve
    elif leg >= 8:
        due = reserve
    start, end = curve["start_pct"], curve["end_pct"]
    pct = start + (end - start) * time // (length - 1)
    base = (due * pct + 99) // 100
    edge = min(sign * (anchor - price), sign * (cap - price))
    width = curve["width"]
    return base + (due - base) * max(0, min(width, edge)) // width


class Ledger:
    def __init__(self, clock, spec, anchor):
        self.length = BARS[clock] * 20
        self.spec = spec
        terms = spec["terms"]
        self.window = terms["window"]
        self.pct = terms["timed_pct"]
        assert self.window == (10, 40, 120, 300)[clock] and 0 <= self.pct <= 100
        assert terms["anchor"] == anchor
        self.anchor = anchor
        self.limit = [spec["limit"], spec["prices"][:2]]
        self.penalty = [terms["rush_penalty"], terms["timed_penalty"]]
        self.benchmark = [[anchor] * 2 for _ in range(2)]
        self.counts = [[0, 0] for _ in NAMES]
        self.position = [[0, 0] for _ in NAMES]
        self.physical = [0] * 10
        self.result = empty()
        self.time = -1
        self.next = 0
        self.expired = [0, 0]
        for k in range(3):
            prices = spec["prices"][2 * k : 2 * k + 2]
            self.limit.append(prices)
            self.benchmark.append(prices)
            self.penalty.append([0, 0])
        radius = spec["radius20"]
        middle = max(1, (radius + 50) // 100)
        deep = max(middle + 1, (3 * radius + 50) // 100)
        for side, sign in enumerate((1, -1)):
            for k in range(2):
                assert (
                    self.penalty[k][side] == sign * (self.limit[k][side] - anchor) >= 0
                )
            assert self.limit[3][side] == max(1, anchor - sign * middle)
            assert self.limit[4][side] == max(1, anchor - sign * deep)

    def tick(self, time):
        assert time == self.time + 1 and time < self.length
        self.time = time
        if time and time % self.window == 0:
            for s in range(2):
                self.expired[s] = self.counts[0][s] - self.position[0][s]
        slots = self.spec["ioc"]
        if self.next < len(slots) and slots[self.next][0] == time:
            _, s, due = slots[self.next]
            self.counts[1][s] = timed(due, self.pct)
            self.counts[0][s] = due - self.counts[1][s]
            self.next += 1
        q = 4 * time // self.length
        for leg, release in enumerate(self.spec["release"][q]):
            if time == release:
                self.counts[2 + leg // 2][leg % 2] += self.spec["slow"][q][leg]

    def record(self, task, side, signed, price, reserve=False):
        assert task in range(5) and side in (0, 1) and signed and price > 0
        assert task == 1 or (signed > 0) == (task == 0)
        sign = 1 - 2 * side
        qty = abs(signed)
        assert sign * (price - self.limit[task][side]) <= 0
        assert not reserve or (task == 2 and "curve" in self.spec)
        if task >= 2 and "curve" in self.spec:
            leg = (8 if reserve else 2 * (task - 2)) + side
            self.physical[leg] += qty
            due = self.counts[task][side]
            assert self.physical[leg] <= curve_capacity(
                self.spec, self.length, self.time, leg, due, price
            )
        self.position[task][side] += qty
        gone = self.expired[side] if task == 0 else 0
        assert self.position[task][side] + gone <= self.counts[task][side]
        self.result[task][1 if signed > 0 else 2] += qty
        self.result[task][3] += qty * sign * (self.benchmark[task][side] - price)

    def settle(self, output):
        assert self.time + 1 == self.length
        assert self.next == len(self.spec["ioc"])
        for s in range(2):
            assert sum(row[s] for row in self.counts[:2]) == self.spec["total"][s]
            assert sum(row[s] for row in self.counts[2:]) == self.spec["total"][s + 2]
        for k, (row, dest) in enumerate(zip(self.result, output, strict=True)):
            for s in range(2):
                row[0] += self.counts[k][s]
                row[4] += (self.counts[k][s] - self.position[k][s]) * self.penalty[k][s]
            for j, v in enumerate(row):
                dest[j] += v


def audit_tasks(rows):
    """Never run on the default path. Include half-steps even without any fills."""
    states = [None] * 4
    for minute, row in enumerate(rows):
        trace = row["plans"]
        detail = trace["ladder"]
        totals = [empty() for _ in range(4)]
        events = detail.get("task_fills", [])
        assert all(a[0] <= b[0] for a, b in pairwise(events))
        reserve = detail.get("reserve_fills", [])
        assert reserve == sorted(set(reserve))
        assert all(0 <= index < len(events) for index in reserve)
        reserve = set(reserve)
        groups = {
            at: list(items)
            for at, items in groupby(enumerate(events), lambda e: e[1][0])
        }
        assert set(groups) <= set(range(120))
        positions = [[[0] * 8 for _ in range(4)] for _ in range(6)]
        takers = [0] * 4
        makers = [[0, 0] for _ in range(4)]
        starts = iter(zip(trace["starts"], detail["schedules"], strict=True))
        for half in range(120):
            for i, width in enumerate(BARS):
                time = (minute * 120 + half) % (20 * width)
                if not time:
                    start, spec = next(starts)
                    assert start[:2] == [i, half // 20]
                    states[i] = Ledger(i, spec, start[2])
                states[i].tick(time)
            for index, (_, i, k, s, signed, px) in groups.get(half, ()):
                states[i].record(k, s, signed, px, index in reserve)
                positions[half // 20][i][s if k < 2 else 2 * (k - 1) + s] += abs(signed)
                if k == 1 and signed < 0:
                    makers[i][s] += abs(signed)
                takers[i] += max(signed, 0)
            for i, ledger in enumerate(states):
                if ledger.time + 1 == ledger.length:
                    ledger.settle(totals[i])
        assert next(starts, None) is None
        assert makers == trace.get("timed_maker", [[0, 0]] * 4)
        assert totals == trace["outcomes"]
        assert positions == detail["by_slot"] and takers == row["flow"][:4]


def attribution(rows, due):
    """Allocate deadline prints to release minutes, FIFO within one mandate.

    Accounting convention only. The engine tracks a fungible unfilled
    balance for each task/side. Its own expiry windows are binding here.
    The half-second audit has already checked each fill against eligibility.
    """
    # Original budget, current taker/maker, later taker/maker by release
    # minute. Separately track earlier releases taken in the current minute.
    by_time = np.zeros((len(rows), 6), dtype="i8")
    pending = {}
    for t, r in enumerate(rows):
        trace = r["plans"]
        detail = trace["ladder"]
        for start, spec in zip(trace["starts"], detail["schedules"], strict=True):
            clock, slot = start[:2]
            now = t * 120 + slot * 20
            terms = spec["terms"]
            prior = [0, 0]
            for half, side, cum in spec["ioc"]:
                prev = prior[side]
                if prev == cum:
                    continue
                prior[side] = cum
                longer = timed(cum, terms["timed_pct"]) - timed(
                    prev, terms["timed_pct"]
                )
                at = now + half
                minute = at // 120
                by_time[minute, 0] += cum - prev
                for k, qty, width in (
                    (0, cum - prev - longer, terms["window"]),
                    (1, longer, BARS[clock] * 20),
                ):
                    if not qty:
                        continue
                    queue = pending.setdefault((clock, k, side, at // width), [])
                    if queue and queue[-1][0] == minute:
                        queue[-1][1] += qty
                    else:
                        queue.append([minute, qty])
        for half, clock, k, side, signed, _ in detail.get("task_fills", []):
            if k > 1:
                continue
            width = (10, 40, 120, 300)[clock] if k == 0 else BARS[clock] * 20
            queue = pending[clock, k, side, (120 * t + half) // width]
            remaining = abs(signed)
            while remaining:
                assert queue, "fill without an eligible deadline lot"
                origin, qty = queue[0]
                assert origin <= t and qty > 0
                n = min(remaining, qty)
                by_time[origin, 1 + 2 * (origin < t) + (signed < 0)] += n
                if signed > 0 and origin < t:
                    by_time[t, 5] += n
                remaining -= n
                if n == qty:
                    queue.pop(0)
                else:
                    queue[0][1] -= n
    assert np.array_equal(due.sum(1), by_time[:, 0])
    assert np.array_equal(
        by_time[:, 1] + by_time[:, 5], [sum(r["flow"][:4]) for r in rows]
    )
    goals = np.asarray([r["plans"]["outcomes"] for r in rows])[:, :, :2, :3].sum(
        (0, 1, 2)
    )
    issued, taken, rested, later, passive, carry = by_time.sum(0)
    assert taken + later == goals[1] and later == carry and rested + passive == goals[2]
    assert issued == goals[0]
    by_time[:, 0] -= by_time[:, 1:5].sum(1)
    assert (by_time >= 0).all()
    assert by_time[:, 0].sum() == sum(lots for q in pending.values() for _, lots in q)
    return by_time
