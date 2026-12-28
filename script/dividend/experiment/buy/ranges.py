"""Pre-order, trailing three-session boxes and split peer signals in V4."""

import argparse
from pathlib import Path

import numpy as np

from script.dividend.experiment.buy.inputs import prices_for_windows
from script.dividend.experiment.buy.plan import (
    BAR,
    LONG,
    MAIN,
    OPEN,
    SESSION,
    SHORT,
    START,
    STOP,
    WINDOW,
    draw,
    freeze,
)
from script.dividend.experiment.buy.runs import DEST, WORK, folder, launch, reference
from script.dividend.experiment.buy.source import check
from script.dividend.experiment.buy.strict import EXTRA
from script.dividend.experiment.center.study import regime, scales
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import tick
from script.dividend.experiment.sell.results import read

STUDY = DEST / "ranges"
BINARY = WORK / "range-peer.exe"
WIDTHS = (1, 3, 5)
GAP = WINDOW // BAR
JOBS = ("rim", "band")


def bounded(x, n, last, maximum):
    """Extrema of n completed observations, ending inclusively at each last."""
    view = np.lib.stride_tricks.sliding_window_view(x, n)
    extrema = (view.max if maximum else view.min)(axis=1)
    return extrema[last - n + 1]


def boxes(x, ts, days):
    """Freeze [L,H] 80 open ticks ago. The approach cannot draw its own edge."""
    n = SESSION * days
    half = n // 2
    v = x[:, 3]
    require(ts.min() >= n + GAP - 1 and ts.max() < len(x), "prehistory")
    last = ts - GAP
    hi = bounded(x[:, 1], n, last, True)
    lo = bounded(x[:, 2], n, last, False)
    w = hi - lo
    sums = np.r_[0, v.cumsum()]
    end = last + 1
    drift = sums[end] - 2 * sums[end - half] + sums[end - n]
    valid = (w > 0) & (5 * abs(drift) <= half * w)
    both = np.r_[last - half, last]
    bottom = bounded(v, half, both, False).reshape(2, -1)
    top = bounded(v, half, both, True).reshape(2, -1)
    valid &= (4 * (bottom - lo) <= w).all(axis=0)
    valid &= (4 * (hi - top) <= w).all(axis=0)
    valid &= (bounded(v, GAP, ts, False) >= lo) & (bounded(v, GAP, ts, True) <= hi)
    wide = valid & (200 * w >= 8 * (hi + lo))
    near = wide & (100 * (hi - v[ts]) <= v[ts])
    return lo, hi, valid, wide, near


def clock_indices(seed, stock):
    size = (OPEN - WINDOW) // BAR - 1
    return np.array(
        [d * SESSION + draw(seed, stock, d, "clock") % size for d in range(START, STOP)]
    )


def cohort(seed, tape, enrich=True):
    prices = prices_for_windows(tape)
    for s, x in enumerate(prices):
        levels = scales(tape[s])
        clock = clock_indices(seed, s)
        ts = clock
        if enrich:
            ts = np.arange(START * SESSION, STOP * SESSION)
            ts = ts[(ts % SESSION + 1) * BAR + WINDOW < OPEN]
        ranges = {d: boxes(x, ts, d) for d in WIDTHS}
        require(tape[s, clock, 4].all(), "missing scheduled bar")
        tracked = {int(t): False for t in clock}
        if enrich:
            near = ts[ranges[3][4] & (tape[s, ts, 4] > 0)]
            first = np.unique(near // SESSION, return_index=True)[1]
            tracked.update({int(t): True for t in near[first]})
        for t, first in sorted(tracked.items()):
            j = ts.searchsorted(t)
            p = int(x[t, 3])
            item = {
                "stock": s,
                "t": t,
                "price": p,
                "at": tick(t),
                "state": regime(levels, t + 1),
                "clock": bool(clock[t // SESSION - START] == t),
                "rim": first,
            }
            for d, (lo, hi, valid, wide, _) in ranges.items():
                item[f"box{d}"] = (
                    [int(lo[j]), int(hi[j]), bool(wide[j])] if valid[j] else None
                )
            yield item


def selected(item):
    return (
        item["state"] == 1
        or item["box3"] is not None
        or any(item[f"box{d}"] and item[f"box{d}"][2] for d in (1, 5))
    )


def plan(seed):
    check(seed)
    base = folder(seed)
    src = read(base / "source-summary.json")
    require(
        src["seed"] == seed
        and src["accounts"] == 807
        and src["threads"] == 1
        and src["ticks"] == 600000
        and src["settings"]["five"]["earnings_cycles"]
        == {"period": 1200, "closed": 240}
        and src["population"]["pair_aware"],
        "wrong V4 setup",
    )
    tape = np.load(base / "tape.npy", mmap_mode="r")
    items = sorted(cohort(seed, tape), key=lambda r: (r["t"], r["stock"]))
    require(len({(r["t"], r["stock"]) for r in items}) == len(items), "duplicate")
    require(sum(r["clock"] for r in items) == 5 * (STOP - START), "clock")
    freeze(base / "range-inputs.json", items)
    for name, horizon in zip(JOBS, (LONG, SHORT), strict=True):
        cases = []
        for r in items:
            if (name == "rim") != r["rim"] or not selected(r):
                continue
            cases.append(
                {
                    "stock": r["stock"],
                    "at": r["at"],
                    "price": r["price"],
                    "budgets": [MAIN],
                    "repeat_control": draw(seed, r["stock"], r["t"], "repeat_box") % 50
                    == 0,
                }
            )
        require(cases, "empty stratum")
        freeze(
            base / f"{name}.json",
            {
                "seed": seed,
                "window": WINDOW,
                "horizon": horizon,
                "reference": reference(seed).as_posix(),
                "cases": cases,
                "peer_audit": True,
            },
        )
        print(seed, name, len(cases), "anchors", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seeds", type=int, nargs="+", default=EXTRA, choices=EXTRA)
    p.add_argument("--jobs", nargs="+", default=JOBS, choices=JOBS)
    p.add_argument("--run", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()
    require(
        len(set(args.seeds)) == len(args.seeds)
        and len(set(args.jobs)) == len(args.jobs),
        "duplicate job",
    )
    for seed in args.seeds:
        plan(seed)
    if args.run:
        launch(
            [(s, j) for j in args.jobs for s in args.seeds],
            args.workers,
            Path("target/dividend-branch-audit/release/dividend-lab.exe"),
            BINARY.stem,
        )


if __name__ == "__main__":
    main()
