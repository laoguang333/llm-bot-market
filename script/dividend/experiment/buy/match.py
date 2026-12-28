"""Compare similar *starting conditions*, without reusing a control within a contrast."""

from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.results import (
    avg,
    contrasts,
    cutoffs,
    diff,
    groups,
    load_rows,
    ordinary,
    splits,
    values,
)
from script.dividend.experiment.buy.runs import DEST, ORIGINAL, SEEDS
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.sell.results import save_csv

LIMITS = {"start": 1.25, "turnover": 1.50, "range80": 1.75}
MEASURES = (
    "extra_end",
    "continued",
    "late",
    "base_late",
    "extra_late",
    "helped_flat",
    "all_three",
    "delta_continue",
    "extra_follow",
    "delta_flat",
)
CHECKS = {
    "turnover",
    "price_relative",
    "price_market80",
    "start",
    "center",
    "region",
    "state",
    "macd_-1",
    "macd_1",
    "held_-1",
    "held_1",
    "one5_-1",
    "one5_1",
    "ask_value",
}


def buckets(q, tag, calendar=False):
    out = defaultdict(list)
    for r in q:
        strata = (r["seed"],) if tag == "state" else (r["seed"], r["state"])
        if calendar:
            strata += (r["stock"], (r["day"] - 11) // 30)
        out[strata].append(r)
    return out


def assign(first, second, keys):
    """Shortest distances first. No outcome, identity flag or realized fill enters."""

    def transforms(q):
        return np.stack(
            [np.log(np.maximum(values(q, k), 1e-9)) / np.log(LIMITS[k]) for k in keys],
            axis=1,
        )

    x, y = transforms(first), transforms(second)
    # Sort only eligible edges, not the full matrix of pairwise distances.
    distances = []
    for i, u in enumerate(x):
        d = np.abs(y - u)
        ok = np.flatnonzero(d.max(axis=1) <= 1 + 1e-12)
        if len(ok):
            distances.append((np.full(len(ok), i), ok, np.square(d[ok]).sum(axis=1)))
    if not distances:
        return
    left, right, cost = (np.concatenate(a) for a in zip(*distances, strict=True))
    chosen_left = set()
    chosen_right = set()
    for i in np.argsort(cost, kind="stable"):
        l, r = left[i], right[i]
        if l in chosen_left or r in chosen_right:
            continue
        yield first[l], second[r]
        chosen_left.add(l)
        chosen_right.add(r)


def match(a, b, tag, calendar=False):
    keys = tuple(k for k in LIMITS if k != tag)
    left = buckets(a, tag, calendar)
    right = buckets(b, tag, calendar)
    result = []
    for key, rows in left.items():
        if key in right:
            result.extend(assign(rows, right[key], keys))
    return result


def comparison(split, tag, a, b, x, y, calendar=False):
    pairs = match(x, y, tag, calendar)
    if not pairs:
        return
    first, second = (list(s) for s in zip(*pairs, strict=True))
    meta = {
        "split": split,
        "group": tag + ("_calendar" if calendar else ""),
        "a": a,
        "b": b,
        "pool_a": len(x),
        "pool_b": len(y),
        "pairs": len(pairs),
    }
    for k, limit in LIMITS.items():
        u, v = values(first, k), values(second, k)
        ratio = np.maximum(u, v) / np.maximum(1e-9, np.minimum(u, v))
        if k != tag:
            require(ratio.max() < limit + 1e-9, "caliper error")
        meta["median_ratio_" + k] = round(float(np.median(ratio)), 5)
        meta["a_" + k] = round(avg(first, k), 4)
        meta["b_" + k] = round(avg(second, k), 4)
    for k, (gap, low, high) in diff(first, second, MEASURES).items():
        yield {
            **meta,
            "metric": k,
            "avg_a": round(avg(first, k), 6),
            "avg_b": round(avg(second, k), 6),
            "gap": gap,
            "low": low,
            "high": high,
        }


def publish(rows, destination):
    out = []
    cuts = cutoffs(ordinary([r for r in rows if r["seed"] == ORIGINAL]))
    for split, q in splits(rows):
        if split == str(ORIGINAL) or not q:
            continue
        parts = groups(q, cuts)
        for k, a, b, x, y in contrasts(parts):
            if k in CHECKS and x and y:
                out.extend(comparison(split, k, a, b, x, y))
                if k in ("state", "turnover", "price_market80", "price_relative"):
                    out.extend(comparison(split, k, a, b, x, y, True))
        x, y = (
            parts.get(("turnover_half", "low"), []),
            parts.get(("turnover_half", "high"), []),
        )
        if x and y:
            out.extend(comparison(split, "turnover", "low", "high", x, y))
            out.extend(comparison(split, "turnover", "low", "high", x, y, True))
    save_csv(destination / "matched.csv", out)


if __name__ == "__main__":
    publish([r for seed in SEEDS for r in load_rows(seed)], DEST)
