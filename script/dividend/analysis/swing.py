"""Find a falling three-stroke overlap and a sustained local reversal in sealed V4.

Retrospective case study using the existing book ledger. Only --replay can
start a simulation. Prices in cents, intervals (start, end] in open-market time.
"""

import argparse
import json
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import numpy as np

from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import POST, ROOT, require
from script.dividend.analysis.macd import evidence, reverse_wave, signed_indicators, snapshots
from script.dividend.analysis.macd_tape import BAR, DAY, NAMES, OPEN, candles, read_tape, tick
from script.dividend.analysis.reentry import amounts, clock, holdings, net, participants, people
from script.dividend.experiment.sell.detail import aggregate
from script.dividend.experiment.sell.results import digest, read, save_csv, verify_positions
from script.dividend.experiment.sell.study import execute, make_plan
from script.dividend.experiment.sell.support import audit_pause

OUT = Path("docs/dividend/research/swing")
HORIZON = 600
PAUSES = (40, 80, HORIZON)


@dataclass(frozen=True)
class Swing:
    stock: str
    points: tuple
    reclaim: int

    @property
    def rows(self):
        return tuple(p.row for p in self.points)

    @property
    def prices(self):
        return tuple(p.high if p.side > 0 else p.low for p in self.points)

    @property
    def core(self):
        _, b, c, d, e, *_ = self.prices
        return max(b, d), min(c, e)


def final_pens(x):
    pens = []
    for count, four in snapshots(x):
        if not pens:
            pens.extend(four)
        elif count > len(pens):
            pens.append(four[-1])
        else:
            pens[-1] = four[-1]
        require(count == len(pens) and tuple(pens[-4:]) == four, "pen lineage")
    return pens


def screen(x, stock, pens):
    """Consecutive extrema. Require a broken floor, higher retest and durable reclaim."""
    for i in range(len(pens) - 7):
        if pens[i].side != 1:
            continue
        s = Swing(stock, tuple(pens[i : i + 8]), -1)
        a, b, _, _, e, f, g, h = s.rows
        top, low1, high1, low2, high2, bottom, bounce, retest = s.prices
        lo, hi = s.core
        if a < 156 or f + 180 >= len(x) or bottom * 100 > 95 * top:
            continue
        if lo >= hi or top <= max(high1, high2) or bottom >= min(low1, low2):
            continue
        if not bottom < retest < bounce < top or bounce < lo:
            continue
        # Verify traded extremes even if containment moved a fractal.
        if x[a : f + 1, 1].max() != top or x[a : f + 1, 2].min() != bottom:
            continue
        if x[b : e + 1, 2].min() != min(low1, low2) or x[b : e + 1, 1].max() != max(high1, high2):
            continue
        if x[f + 1 : h + 1, 1].max() != bounce or x[g + 1 : h + 1, 2].min() != retest:
            continue
        seen = s.points[4].at
        if seen >= f or x[e : seen + 1, 2].min() < lo:
            continue
        middle = x[b + 1 : e + 1, 3]
        if 2 * np.count_nonzero((middle >= lo) & (middle <= hi)) < len(middle):
            continue
        if x[f + 1 : f + 181, 2].min() <= bottom or np.median(x[f + 161 : f + 181, 3]) <= top:
            continue
        for k in range(h + 4, f + 141):
            if np.all(x[k - 3 : k + 1, 3] > top):
                yield Swing(stock, s.points, k)
                break


def pick(tape):
    found = []
    for stock, raw in zip(NAMES, tape, strict=True):
        x, t = candles(raw[: 495 * (OPEN // BAR)], BAR)
        for s in screen(x, stock, final_pens(x)):
            found.append((s, x, t))
    require(bool(found), "no cases")
    return sorted(found, key=lambda v: v[0].prices[5] / v[0].prices[0])


def bid_depth(events, start, end):
    """Shares at the best bid through 5 cents below it, sampled at each open tick end."""
    i, j = events["tick"].searchsorted(np.array([start, end], dtype="<u4"), side="right")
    levels = {}
    for k in range(0, i, 800_000):
        b = events[k : min(k + 800_000, i)]
        bid = b[b["signed"] > 0]
        change = np.bincount(bid["price"], np.where(bid["kind"] == POST, bid["signed"], -bid["signed"]))
        for price in np.flatnonzero(change):
            levels[price] = levels.get(price, 0) + int(change[price])
    require(all(q >= 0 for q in levels.values()), "negative opening bid")
    levels = {int(p): q for p, q in levels.items() if q}
    rows = events[i:j]
    queue = iter(rows[rows["signed"] > 0].tolist())
    update = next(queue, None)
    depth = []
    best = max(levels, default=0)
    for t in range(start + 1, end + 1):
        while update and update[0] == t:
            _, _, qty, price, before, after, _, _, kind = update
            require(best == before, "prior best bid")
            size = levels.get(price, 0) + (qty if kind == POST else -qty)
            require(size >= 0, "negative bid")
            if size:
                levels[price] = size
            else:
                del levels[price]
            best = max(levels, default=0)
            require(best == after, "next best bid")
            update = next(queue, None)
        if t % DAY < OPEN:
            depth.append(sum(levels.get(p, 0) for p in range(best - 5, best + 1)))
    require(update is None and len(depth) == clock(end) - clock(start), "bid coverage")
    return np.array(depth)


def stage(fills, labels, near):
    trades, bu, se, q = fills
    flow = net(fills, len(labels))
    funds = np.char.startswith(labels, "fund_")
    rot = labels == "rotation"
    return {
        "volume": q.sum(),
        "active_sell": q[trades["signed"] > 0].sum(),
        "near_bid": round(float(near.mean()), 2),
        "funds_net": flow[funds].sum(),
        "rotation_net": flow[rot].sum(),
        "discount_net": flow[labels == "discount"].sum(),
        "carry_net": flow[labels == "carry"].sum(),
        "rotation_to_funds": q[rot[se] & funds[bu]].sum(),
        "funds_to_rotation": q[funds[se] & rot[bu]].sum(),
    }


def other_stocks(tape, lut, labels, cohort, windows):
    """Trace the same incumbents in all five books, without earmarking cash."""
    n = len(labels)
    rows = []
    for symbol, raw in zip(NAMES, tape, strict=True):
        trades = np.memmap(ROOT / f"sell-study/reference/{symbol}.bin", dtype="<i4", mode="r").reshape(
            -1, 5
        )
        for phase, start, end in windows:
            i, j = trades[:, 0].searchsorted(np.array([start, end], dtype="<i4"), side="right")
            tick_, actor, maker, _price, qty = trades[i:j].T
            maker_id, actor_id = lut[tick_, maker], lut[tick_, actor]
            flow = amounts(maker_id, qty, n) - amounts(actor_id, qty, n)
            first, last = clock(start) // BAR, clock(end) // BAR
            require(abs(qty).sum() == raw[first + 1 : last + 1, 4].sum(), "cross-stock volume")
            desks = flow[np.char.startswith(labels, "fund_")].sum()
            require(desks == raw[first + 1 : last + 1, 5:].sum(), "cross-stock funds")
            rows.append(
                {
                    "phase": phase,
                    "stock": symbol,
                    "start": start,
                    "end": end,
                    "open_mark": raw[first, 3],
                    "end_mark": raw[last, 3],
                    "funds_net": desks,
                    "cohort_net": flow[cohort].sum(),
                    "net_sellers": (flow[cohort] < 0).sum(),
                    "net_buyers": (flow[cohort] > 0).sum(),
                }
            )
    return rows


def examine(s, x, t, tape):
    a, b, _c, _d, e, f, g, h = s.rows
    k = s.reclaim
    times = [tick(m) for m in t]
    labels, lut, ids, _, accounts = people(ROOT / "official")
    prints = Prints(ROOT / "formation/replay", s.stock, lut, labels)
    held = holdings(prints, accounts, NAMES.index(s.stock), [times[f]])[times[f]]
    depths = bid_depth(prints.events, times[a], times[k])

    def sample(l, r):
        return participants(prints, times[l], times[r])

    def block(label, l, r):
        q = sample(l, r)
        first = clock(times[l]) - clock(times[a])
        last = clock(times[r]) - clock(times[a])
        row = stage(q, labels, depths[first:last])
        require(
            row["volume"] == x[l + 1 : r + 1, 4].sum()
            and row["funds_net"] == x[l + 1 : r + 1, 5:].sum(),
            "flows",
        )
        return dict(phase=label, start=times[l], end=times[r], bars=r - l, close=x[r, 3], **row)

    ranges = [
        ("entry", a, b),
        ("center", b, e),
        ("exit", e, f),
        ("bounce", f, g),
        ("retest", g, h),
        ("absorb", h, h + 16),
        ("advance", h + 16, k),
        ("first_80_after_low", f, f + 16),
    ]
    rows = [block(*v) for v in ranges]
    require(
        clock(times[f]) - clock(times[e]) == clock(times[f + 16]) - clock(times[f]) == 80,
        "equal windows",
    )
    sold = net(sample(e, f), len(labels)) < 0
    after = net(sample(f, f + 16), len(labels))
    require(np.array_equal(np.flatnonzero(sold), lut[times[f], ids[sold]]), "seller replaced by low")
    first = net(sample(h, h + 16), len(labels))
    rebound = net(sample(h + 16, k), len(labels))
    sellers = (first < 0) & (labels == "rotation")
    buys = sellers & (rebound > 0)
    print(
        "Net sellers / empty / sell more / buy back / net after",
        sold.sum(),
        np.count_nonzero(held[ids[sold]] == 0),
        np.count_nonzero(sold & (after < 0)),
        np.count_nonzero(sold & (after > 0)),
        after[sold].sum(),
    )
    print(
        "Rotation sellers / sell qty / later net buyers / later net / capped replacement",
        sellers.sum(),
        -first[sellers].sum(),
        buys.sum(),
        rebound[sellers].sum(),
        np.minimum(-first[buys], rebound[buys]).sum(),
    )
    cross = other_stocks(
        tape,
        lut,
        labels,
        buys,
        [("absorb", times[h], times[h + 16]), ("advance", times[h + 16], times[k])],
    )
    require(
        [r["cohort_net"] for r in cross if r["stock"] == s.stock]
        == [first[buys].sum(), rebound[buys].sum()],
        "incumbent identity",
    )
    signals = signed_indicators(x)
    wave, _ = reverse_wave(x, f, -1)
    require(wave is not None, "no reverse wave")
    # Compare entry and departure across this center, not a consecutive attack in pairs().
    flags = evidence(x, signals, (a, b, e, f, wave, -1))
    print("Green waves through", times[wave], flags)
    require(np.all(np.diff(t[a : k + 1]) == 1), "gap in open bars")
    trades, bu, se, q = sample(a, k)
    rotation = labels == "rotation"
    at = trades["tick"].astype(np.int64)
    bin_index = (at // DAY * OPEN + at % DAY) // BAR - t[a] - 1
    rot = np.zeros(k - a, dtype=np.int64)
    np.add.at(rot, bin_index, q * (rotation[bu].astype(int) - rotation[se]))
    for row, (_, l, r) in zip(rows, ranges, strict=True):
        require(rot[l - a : r - a].sum() == row["rotation_net"], "rotation flow")
    print(
        "Center shares in overlap",
        sum(
            q[
                (at > times[b])
                & (at <= times[e])
                & (trades["price"] >= s.core[0])
                & (trades["price"] <= s.core[1])
            ]
        ),
    )
    return rows, signals[1], rot, cross, flags


def anchors(s, x, t):
    return [
        {"stock": NAMES.index(s.stock), "at": tick(t[u]), "price": int(x[u, 3]), "high": int(x[u, 1])}
        for u in (s.rows[4], s.rows[6])
    ]


def pauses():
    return [
        {"accounts": {"start": 804, "end": 807}, "start": 1, "end": duration, "clear": True}
        for duration in PAUSES
    ]


def replay(folder, binary, cases):
    folder.mkdir(exist_ok=True, parents=True)
    # Existing paired driver also runs one-share diagnostic arms. Keep only zero-supply controls.
    make_plan(
        folder,
        "bid",
        cases,
        reference=(ROOT / "sell-study/reference").as_posix(),
        grid=[1],
        delays=[0],
        styles=["even"],
        window=80,
        horizon=HORIZON,
        trace=True,
        pair_hold=False,
        pauses=pauses(),
    )
    execute(folder, ["bid"], 1, binary)


def counterfactual(folder, s, x, t):
    out = folder / "bid-run"
    spec = read(out / "plan.json")
    meta = read(folder / "bid.manifest.json")
    verified = read(out / "verified.json")
    require(
        digest(folder / "dividend-sell.exe") == meta["binary_sha256"]
        and digest(out / "plan.json") == meta["plan_sha256"],
        "replay manifest",
    )
    require(
        spec["cases"] == anchors(s, x, t) and spec["pauses"] == pauses() and spec["horizon"] == HORIZON,
        "unexpected experiment",
    )
    require(
        verified["controls"] == 4 and verified["seed"] == 569999045 and verified["accounts"] == 807,
        "control coverage",
    )
    results = [json.loads(line) for line in (out / "results.jsonl").read_bytes().splitlines()]
    require(len(results) == verified["trials"], "trial ledger")
    natural = [r for r in results if r["plan"]["style"] == "control"]
    require(len(natural) == 2 * (2 + len(PAUSES)), "zero supply trials")
    rows = []
    for case, u in zip(spec["cases"], (s.rows[4], s.rows[6]), strict=True):
        paths = [r for r in natural if r["case"] == case]
        require(
            paths[0] == paths[-1] and [row["pause"] for row in paths] == [None, *pauses(), None],
            "rewind or pause",
        )
        # Two pauses ending at different times must agree trade for trade until the shorter one ends.
        for short, long in pairwise(paths[1:-1]):
            end = short["pause"]["end"]
            require(
                [r for r in short["prints"] if r[0] <= end]
                == [r for r in long["prints"] if r[0] <= end],
                "early divergence",
            )
        for path in paths[:-1]:
            require(
                not path["plan"]["cap"]
                and not path["orders"]
                and not path["fills"]
                and not path["sold"]
                and not path["bought"],
                "external activity",
            )
            verify_positions(path, 1)
            bars = aggregate(path["prints"], 1, HORIZON // BAR, BAR)
            require(np.array_equal(bars, path["bars"]), "branch ledger")
            if path["pause"]:
                audit_pause(path, paths[0])
            else:
                require(
                    np.array_equal(bars[:, :8], x[u + 1 : u + len(bars) + 1]), "original path mismatch"
                )
            stop = path["pause"]["end"] if path["pause"] else 0
            cross = next(
                (i * BAR for i in range(4, len(bars) + 1) if np.all(bars[i - 4 : i, 3] > s.prices[0])),
                None,
            )
            row = {"at": case["at"], "pause": stop, "first_four_above": cross}
            for age in (40, 80, 160, (s.reclaim - u) * BAR, HORIZON):
                y = bars[: age // BAR]
                key = "same_time" if age == (s.reclaim - u) * BAR else str(age)
                require(y[:, 4].min() > 0, "missing bar")
                row.update(
                    {
                        f"low_{key}": y[:, 2].min(),
                        f"close_{key}": y[-1, 3],
                        f"qty_{key}": y[:, 4].sum(),
                        f"active_sell_{key}": y[:, 10].sum(),
                    }
                )
            row["high_600"] = bars[:, 1].max()
            rows.append(row)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, default=ROOT / "swing-reversal")
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--binary", type=Path)
    args = p.parse_args()
    tape = read_tape(ROOT / "official")
    cases = pick(tape)
    for s, x, t in cases:
        print(
            s.stock,
            s.prices,
            "core",
            s.core,
            "ticks",
            [tick(t[j]) for j in s.rows],
            "reclaim",
            tick(t[s.reclaim]),
            "close +180",
            x[s.rows[5] + 180, 3],
        )
    s, x, t = cases[0]
    require(s.stock == "S1" and tick(t[s.rows[5]]) == 438209, "wrong main case")
    if args.replay:
        replay(args.folder, args.binary, anchors(s, x, t))
    rows, signals, rot, cross, flags = examine(s, x, t, tape)
    branches = counterfactual(args.folder, s, x, t)
    args.out.mkdir(parents=True, exist_ok=True)
    save_csv(args.out / "s1-flows.csv", rows)
    save_csv(args.out / "s1-bids.csv", branches)
    save_csv(args.out / "s1-rotation.csv", cross)
    from script.dividend.replay.swing_plot import plot

    plot(args.out, s, x, t, signals, rot, flags)


if __name__ == "__main__":
    main()
