"""Recover the named participants at S1's 22.33 exit, including the prior net sellers."""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from script.dividend.analysis.episodes.bottom_accounts import transfer
from script.dividend.analysis.liquidity import ENTRIES, ROOT, require
from script.dividend.analysis.macd_tape import OPEN
from script.dividend.analysis.reentry import later
from script.dividend.analysis.episodes.s1_centers import CASE, FOLDER, OPEN0, ROT, SIZE, TRACE
from script.dividend.analysis.episodes.s1_evolution import participants, paths, roster
from script.dividend.experiment.sell.cascade import inventory, trace_book


@dataclass
class Flow:
    buy: Counter = field(default_factory=Counter)
    sell: Counter = field(default_factory=Counter)
    active: Counter = field(default_factory=Counter)

    def net(self, a):
        return self.buy[a] - self.sell[a]

    @property
    def actors(self):
        return self.buy.keys() | self.sell.keys()


def flow(trades, left, right):
    f = Flow()
    for t, q, a, b in trades:
        if left < t <= right:
            buy, sell = (a, b) if q > 0 else (b, a)
            f.buy[buy] += abs(q)
            f.sell[sell] += abs(q)
            if q > 0:
                f.active[a] += q
    return f


def prior_rates(row, trades, actors):
    """Bridge the common official prefix and the intervention at T438474."""
    first = TRACE + 35
    start = later(OPEN0 + 35, -OPEN)
    issued = row["support"]["book"]["entries"]
    changed = {i for t, i, *_ in issued if t <= first}
    for match in ENTRIES.finditer((ROOT / "official/roster.json").read_bytes()):
        if start < int(match[1]) <= CASE["at"]:
            changed.add(int(match[2]))
    raw = np.memmap(ROOT / "sell-study/reference/S1.bin", dtype="<i4", mode="r").reshape(-1, 5)
    left, right = raw[:, 0].searchsorted(np.array([start + 1, CASE["at"] + 1], "<i4"))
    # Reference signs the maker. Branch prints sign the taker.
    sold = Counter()
    for _, a, b, _, q in raw[left:right].tolist():
        sold[a if q > 0 else b] += abs(q)
    for a, q in flow(trades, 0, first).sell.items():
        sold[a[1]] += q
    held = inventory(row, first)
    scores = []
    for _, slot, gen in actors:
        fresh = any(i == slot and g == gen and t > first for t, i, _, g, _ in issued)
        available = held[slot] + sold[slot]
        scores.append(
            sold[slot] / available if available and slot not in changed and not fresh else np.nan
        )
    return np.array(scores)


def cohort(a, zone):
    if a[0] != "rotation":
        return "other"
    if zone.net(a) > 0:
        return "net_buy"
    if zone.net(a) < 0:
        return "net_sell"
    return "even" if zone.buy[a] else "silent"


def summary(zone, follow, actors):
    def total(values):
        return int(sum(values[a] for a in actors))

    moved = zone.buy - zone.sell
    left = moved - follow.sell
    return {
        "holders": sum(moved[a] > 0 for a in actors),
        "moved": total(moved),
        "kept": total(left),
        "untouched": sum(moved[a] for a in actors if not follow.sell[a]),
        "center_bought": total(zone.buy),
        "center_sold": total(zone.sell),
        "center_active": total(zone.active),
        "bought": total(follow.buy),
        "sold": total(follow.sell),
        "active": total(follow.active),
        "net": total(follow.buy) - total(follow.sell),
        "buyers": sum(follow.buy[a] > 0 for a in actors),
    }


def ledger(events, ends, zone, initial, entries):
    before = ends[TRACE + 263]
    require(before[0][0] == (2232, 18) and before[1][:2] == [(2233, 3), (2234, 4)], "pre-break book")
    gens = initial.copy()
    changes = {(t, i): g for t, i, _, g, _ in entries}
    out = []
    for t, s, style, bid, now, hits, adds, removed in events:
        if (t, s) in changes:
            gens[s] = changes[t, s]
        if not TRACE + 264 <= t <= TRACE + 265:
            continue
        if not hits and now == bid and not any(p < 0 for p in removed):
            continue
        person = (style, s, gens[s])

        def pairs(entries):
            return " ".join(f"{px}:{n}" for px, n in sorted(entries.items()))

        out.append(
            {
                "tick": OPEN0 + t - TRACE,
                "session_tick": t - TRACE,
                "slot": s,
                "style": style,
                "generation": gens[s],
                "center_buy": zone.buy[person],
                "center_sell": zone.sell[person],
                "center_active": zone.active[person],
                "bid_before": bid,
                "bid_after": now,
                "hits": pairs(hits),
                "added": pairs(adds),
                "removed": pairs(removed),
            }
        )
    require(
        ends[TRACE + 264][0][0] == (2236, 10) and ends[TRACE + 265][0][0] == (2240, 15),
        "post-break book",
    )
    return out


def extract():
    row = paths(FOLDER, restart=True)[ROT]
    roles, gens, _ = roster(SIZE)
    trades = list(participants(row, roles, gens, SIZE))
    events, ends, _ = trace_book(row, roles, SIZE)
    zone = flow(trades, TRACE + 35, TRACE + 205)
    actors = sorted(zone.actors)
    pre = transfer(np.array([zone.net(a) for a in actors]), prior_rates(row, trades, actors))
    groups = []
    for cut, stop in ((170, 370), (205, 263), (205, 265), (205, 375), (205, 960)):
        base = flow(trades, TRACE + 35, TRACE + cut)
        follow = flow(trades, TRACE + cut, TRACE + stop)
        everyone = base.actors | follow.actors
        buyers = base.buy - base.sell
        require(
            not any(
                TRACE + cut < t <= TRACE + stop and any(a[1] == i for a in buyers)
                for t, i, *_ in row["support"]["book"]["entries"]
            ),
            "buyer exited",
        )
        for name in ("all", "rotation", "net_buy", "net_sell", "silent", "even", "other"):
            members = [
                a
                for a in everyone
                if name == "all" or a[0] == name == "rotation" or cohort(a, base) == name
            ]
            r = summary(base, follow, members)
            groups.append(dict(cut=cut, through=stop, group=name, **r))
    return groups, ledger(events, ends, zone, gens, row["support"]["book"]["entries"]), pre
