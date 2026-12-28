"""Symmetric online three-stroke overlaps on the sealed five-stock V4 market."""

import csv
import itertools
from bisect import bisect_right
from pathlib import Path

import numpy as np

from script.dividend.analysis.episodes.bottom_context import context, scales
from script.dividend.analysis.episodes.bottoms import AHEAD, END, SESSION, SPLIT
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd import evidence, pairs, signed_indicators, snapshots
from script.dividend.analysis.macd_tape import BAR, DAY, NAMES, read_tape, tick
from script.dividend.experiment.sell.results import save_csv

WORK = ROOT / "center-study"
DEST = Path("docs/dividend/research/center-study")


def triples(x):
    """Take each alternating stroke once, at its first right neighbour."""
    ids = np.flatnonzero(x[:, 4])
    last = 0
    for n, pts in snapshots(x[ids, :5]):
        if n == last:
            continue
        last = n
        a, b, c, d = (int(ids[p.row]) for p in pts)
        u, t = (int(ids[p.at]) for p in pts[2:])
        if a < SESSION or t - a > SESSION or not x[a : t + 1, 4].all():
            continue
        prices = [int(x[j, 1 if p.side == 1 else 2]) for j, p in zip((a, b, c, d), pts)]
        lo = max(min(i, j) for i, j in itertools.pairwise(prices))
        hi = min(max(i, j) for i, j in itertools.pairwise(prices))
        closes = x[a + 1 : t + 1, 3]
        inside = int(((closes >= lo) & (closes <= hi)).sum()) if hi > lo else 0
        yield {
            "a": a,
            "b": b,
            "c": c,
            "d": d,
            "u": u,
            "t": t,
            "side": pts[-1].side,
            "lo": lo,
            "hi": hi,
            "hits": inside,
            "dense": int(2 * inside >= t - a),
            "low": int(x[a : t + 1, 2].min()),
            "high": int(x[a : t + 1, 1].max()),
        }


def regime(levels, a):
    # Compare net displacement with the six absolute close changes.
    bars, ends, _ = levels[120]
    j = ends.searchsorted(a) - 1
    p = bars[j - 6 : j + 1, 3]
    delta = int(p[-1] - p[0])
    path = int(np.abs(np.diff(p)).sum())
    return 0 if 4 * abs(delta) <= path else (1 if delta > 0 else -1)


def picks(tape):
    selected = {}
    for stock, x in zip(NAMES, tape, strict=True):
        levels = scales(x)
        for row in triples(x[:SPLIT]):
            a, u, t = (row[k] for k in "aut")
            if (
                a < 10 * SESSION
                or not row["dense"]
                or row["d"] - u < 8
                or a // SESSION != (u + 40) // SESSION
                or t > u + 40
            ):
                continue
            key = regime(levels, a), row["side"]
            if key not in selected or u < selected[key]["u"]:
                selected[key] = dict(stock=stock, state=key[0], **row)
            if a > 30 * SESSION:
                break
    require(len(selected) == 6, "missing intervention case")
    return [selected[k] for k in sorted(selected)]


def flows(stock, x):
    """Signed net buying, plus gross initiator volumes from the reconciled ledger."""
    with np.load(ROOT / "formation" / f"{stock}.npz") as z:
        groups = list(z["groups"])
        buy, sell, rb, rs = (
            z[k].reshape(500, DAY // BAR, -1)[:, :SESSION].reshape(len(x), -1)
            for k in ("buy", "sell", "rest_buy", "rest_sell")
        )
        net = buy + rb - sell - rs
        require(
            np.array_equal((buy + sell).sum(1), x[:, 4])
            and not net.sum(1).any()
            and np.array_equal(net[:, -3:], x[:, 5:]),
            "mismatched ledger",
        )
        columns = {
            "active": buy.sum(1) - sell.sum(1),
            "rotation": net[:, groups.index("rotation")],
            "passive": (rb - rs)[:, groups.index("rotation")],
            "funds": net[:, -3:].sum(1),
            "flow": net[:, groups.index("flow")],
            "volume": x[:, 4],
        }
        return {k: np.r_[0, v.cumsum()] for k, v in columns.items()}


def phase(ledger, i, j):
    return {k: int(v[j + 1] - v[i + 1]) for k, v in ledger.items()}


def position(value, lo, hi):
    return 1 if value > hi else -1 if value < lo else 0


def setups(stock, x, levels, ledger, events):
    """At first confirmation of leg two, freeze its provisional extreme.

    The next stroke can revise that extreme. Retain the original two
    anchors and count timeouts and missing valid third strokes as misses.
    """
    by_pair = {(r["a"], r["b"]): r for r in events}
    for prev in events:
        a, b, c, t = (prev[k] for k in "bcdt")
        stop = SPLIT if t < SPLIT else END
        if t + AHEAD >= stop or a < SPLIT <= t:
            continue
        side = -prev["side"]
        tip, base = (1, 2) if side == 1 else (2, 1)
        change = int(side * (x[b, tip] - x[a, base]))
        reverse = int(side * (x[b, tip] - x[c, base]))
        require(change > 0 and reverse > 0, "bad endpoints")
        nxt = by_pair.get((a, b))
        success = int(bool(nxt and t < nxt["t"] <= t + AHEAD and nxt["dense"]))
        one, two = phase(ledger, a, b), phase(ledger, b, c)
        yield {
            "stock": stock,
            "at": tick(t),
            "day": t // SESSION + 1,
            "state": regime(levels, a),
            "side": side,
            "change": change,
            "reverse": reverse,
            "flip": int(side * one["active"] > 0 > side * two["active"]),
            "contra": int(side * one["rotation"] < 0 < side * two["rotation"]),
            "success": success,
        }


def paths(x, r):
    t = r["t"]
    future = x[t + 1 : t + SESSION + 1]
    result = {}
    for n in (AHEAD, SESSION):
        f = future[:n]
        m = np.median(f[-8:, 3])
        result[f"core{n * BAR}"] = position(m, r["lo"], r["hi"])
        result[f"outer{n * BAR}"] = position(m, r["low"], r["high"])
    result.update(first=0, delay=0, revisit=0, back=0, follow_close=0, later=0)
    streak = 0
    for j, price in enumerate(future[:AHEAD, 3], 1):
        side = position(price, r["low"], r["high"])
        streak = streak + side if side * streak > 0 else side
        if abs(streak) == 4:
            after = future[j : j + 8, 3]
            result.update(
                first=side,
                delay=j * BAR,
                revisit=int(any(r["lo"] <= p <= r["hi"] for p in after)),
                back=position(after[-1], r["low"], r["high"]) * side,
                follow_close=int(after[-1]),
                later=position(
                    np.median(future[j + AHEAD : j + 8 + AHEAD, 3]), r["low"], r["high"]
                )
                * side,
            )
            break
    return result


def divergences(x):
    ids = np.flatnonzero(x[:, 4])
    bars = x[ids, :5]
    aligned = signed_indicators(bars)
    for anchors in pairs(bars):
        i, a, _, b, at, _ = anchors
        flags = evidence(bars, aligned, anchors)
        if flags["side_ok"] and flags["wave"] == "separate":
            yield tuple(int(ids[k]) for k in (i, a, b, at)), flags["kind"]


def collect(tape):
    rows = []
    candidates = []
    for stock, x in zip(NAMES, tape, strict=True):
        levels = scales(x)
        ledger = flows(stock, x)
        last = -SESSION
        events = list(triples(x[:END]))
        signals = dict(divergences(x[:END]))
        candidates.extend(setups(stock, x, levels, ledger, events))
        dense = [r for r in events if r["dense"]]
        starts = [r["a"] for r in dense]
        require(starts == sorted(starts), "unordered anchors")
        for r in events:
            a, b, c, d, t = (r[k] for k in "abcdt")
            stop = SPLIT if t < SPLIT else END
            if (
                t + SESSION >= stop
                or (a < SPLIT <= t)
                or not x[t + 1 : t + SESSION + 1, 4].all()
            ):
                continue
            selected = int(r["dense"] and t - last >= AHEAD)
            if selected:
                last = t
            row = dict(
                stock=stock,
                at=tick(t),
                day=t // SESSION + 1,
                state=regime(levels, a),
                macro=context(levels, a - 1)["state120"],
                mid=context(levels, t)["state30"],
                selected=selected,
                **r,
            )
            for k, (i, j) in enumerate(((a, b), (b, c), (c, d)), 1):
                row.update(
                    {f"{key}{k}": value for key, value in phase(ledger, i, j).items()}
                )
            if selected:
                row.update(paths(x, r))
                end = t + row["delay"] // BAR
                for tag, i, j in (("exit", end - 4, end), ("follow", end, end + 8)):
                    row.update(
                        {
                            f"{tag}_{key}": value if row["first"] else 0
                            for key, value in phase(ledger, i, j).items()
                        }
                    )
                row["divergence"] = signals.get((a, b, d, t), -1)
                k = bisect_right(starts, t)
                row.update(next_at=0, next_lo=0, next_hi=0, shift=0)
                if k < len(dense) and dense[k]["t"] <= t + SESSION:
                    other = dense[k]
                    row.update(
                        next_at=tick(other["t"]),
                        next_lo=other["lo"],
                        next_hi=other["hi"],
                        shift=int(other["lo"] > r["hi"]) - int(other["hi"] < r["lo"]),
                    )
            rows.append(row)
        print(stock, len(rows), flush=True)
    return rows, candidates


def export(rows, candidates):
    WORK.mkdir(exist_ok=True)
    DEST.mkdir(exist_ok=True)
    keys = list(next(r for r in rows if r["selected"]))
    with (WORK / "triples.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)
    save_csv(
        DEST / "centers.csv", [r for r in rows if r["selected"] and r["t"] >= SPLIT]
    )
    save_csv(WORK / "setups.csv", candidates)


if __name__ == "__main__":
    export(*collect(read_tape(ROOT / "official")))
