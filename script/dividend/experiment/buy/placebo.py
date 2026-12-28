"""Negative control: replace the peers with other worlds at the identical open tick."""

import argparse
import itertools
from functools import lru_cache

import numpy as np

from script.dividend.experiment.buy.inputs import prices_for_windows
from script.dividend.experiment.buy.range_data import (
    csv_rows,
    data,
    observe_natural,
    public_info,
    stocks,
)
from script.dividend.experiment.buy.range_stats import pretty
from script.dividend.experiment.buy.ranges import EXTRA, STUDY
from script.dividend.experiment.buy.results import values
from script.dividend.experiment.buy.runs import folder
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.sell.results import read, save_csv

NATURAL = ("base_continued", "base_late", "prior_funds", "base_fund_during")
TRIAL = ("continued", "delta_continue", "extra_end", "extra_late", "late")


@lru_cache(maxsize=4)
def disconnected(n):
    """Every donor is used exactly once. None can trade with the target accounts."""
    require(2 <= n <= 8, "number of worlds")
    return np.asarray(
        [
            p
            for p in itertools.permutations(range(n))
            if all(i != j for i, j in enumerate(p))
        ]
    )


def gaps(totals, perms):
    """totals[target,donor] contains strong count, total count, then component sums."""
    a = totals[np.arange(totals.shape[0])[None, :], perms].sum(axis=1)
    strong = a[:, 0:1]
    rest = a[:, 1:2] - strong
    require(np.all(strong > 0) and np.all(rest > 0), "empty side")
    part, other = np.split(a[:, 2:], 2, axis=1)
    return part / strong - other / rest


def prices_at_times():
    series = []
    for s in EXTRA:
        x = np.load(folder(s) / "tape.npy", mmap_mode="r")
        series.append(prices_for_windows(x)[:, :, 3].copy())
    return np.stack(series)


def records(natural):
    out = []
    for seed in EXTRA:
        if natural:
            base = folder(seed)
            tape = prices_for_windows(np.load(base / "tape.npy", mmap_mode="r"))
            for r in read(base / "range-inputs.json"):
                if r["clock"] and r["state"] == 1:
                    z = public_info(seed, r, tape)
                    z.update(observe_natural(tape, r["stock"], r["t"]))
                    out.append(z)
        else:
            out.extend(r for r in data(seed) if r["clock"] and r["state"] == 1)
    require(len(out) == 4694, "missing up clocks")
    return out


def compare(q, prices, fields):
    n = len(EXTRA)
    mismatches = disconnected(n)
    home = np.arange(n)[None, :]
    for focus, ids, tests in (
        ("all", range(5), ("peers",)),
        ("paired", range(4), ("mate", "other", "outside", "s5", "peers")),
        ("S5", (4,), ("peers",)),
    ):
        for signal in tests:
            totals = np.zeros((n, n, 2 + 2 * len(fields)))
            for i, s in enumerate(EXTRA):
                rows = [r for r in q if r["seed"] == s and r["stock"] in ids]
                t = np.asarray([r["t"] for r in rows])
                focal = np.asarray([r["stock"] for r in rows])
                idx = [stocks(s0)[signal] for s0 in focal]
                outcomes = np.column_stack([values(rows, m) for m in fields])
                for j in range(n):
                    p = prices[j]
                    ret = p[:, t].T / p[:, t - 16].T - 1
                    if signal == "peers":
                        hot = ret.sum(1) - ret[np.arange(len(t)), focal] > 0
                    else:
                        hot = (
                            np.take_along_axis(ret, np.asarray(idx), axis=1).sum(1) > 0
                        )
                    if i == j:
                        require(
                            np.array_equal(hot, values(rows, signal) > 0),
                            "same-world signal changed",
                        )
                    totals[i, j] = np.r_[
                        hot.sum(),
                        len(rows),
                        outcomes[hot].sum(0),
                        outcomes[~hot].sum(0),
                    ]
            actual = gaps(totals, home)[0]
            placebo = gaps(totals, mismatches)
            bands = np.quantile(placebo, [0.025, 0.5, 0.975], axis=0)
            for k, m in enumerate(fields):
                yield {
                    "focus": focus,
                    "signal": signal,
                    "metric": m,
                    "n": int(totals[:, 0, 1].sum()),
                    "mappings": len(mismatches),
                    "actual": pretty(actual[k]),
                    "other_mean": pretty(placebo[:, k].mean()),
                    "other_lo": pretty(bands[0, k]),
                    "other_median": pretty(bands[1, k]),
                    "other_hi": pretty(bands[2, k]),
                    "other_min": pretty(placebo[:, k].min()),
                    "other_max": pretty(placebo[:, k].max()),
                }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--natural", action="store_true")
    natural = p.parse_args().natural
    fields = NATURAL if natural else (*NATURAL, *TRIAL)
    rows = list(compare(records(natural), prices_at_times(), fields))
    path = STUDY / "placebo.csv"
    if path.exists():
        prior = list(csv_rows(path))
        baseline = [
            {k: str(v) for k, v in r.items()} for r in rows if r["metric"] in NATURAL
        ]
        require(
            baseline == [r for r in prior if r["metric"] in NATURAL], "baseline changed"
        )
    if not natural or not path.exists():
        save_csv(path, rows)
