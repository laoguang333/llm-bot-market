"""Event-weighted ratios and within-stratum comparisons, clustered by seed."""

from functools import lru_cache

import numpy as np

from .events import HORIZONS

REPS = 4000
KEYS = (
    "down60",
    "half60",
    "change60",
    "down180",
    "change180",
    "fall5",
    "fall10",
    "rise5",
    "rise10",
    "absolute60",
)


@lru_cache(maxsize=4)
def bootstrap(n):
    # Draw whole seed IDs, preserving all commodities, related windows and arms.
    return np.random.default_rng(420000).multinomial(n, np.full(n, 1 / n), size=REPS)


def bounds(draws):
    return np.nanquantile(draws, [0.025, 0.975], axis=0).T.tolist()


def totals(group, values):
    return np.stack([np.bincount(group, row) for row in values], axis=1)


def tails(y):
    """Check both directions on the same absolute scale as a retracement."""
    y["absolute60"] = np.abs(y["change60"])
    for ticks in (5, 10):
        y[f"fall{ticks}"] = y["change60"] <= -ticks
        y[f"rise{ticks}"] = y["change60"] >= ticks


def means(seed, columns):
    """Ratios of totals over resampled seeds, not the mean of seed averages."""
    if not len(seed):
        return {}
    _, g = np.unique(seed, return_inverse=True)
    y = np.column_stack(list(columns.values()))
    valid = np.isfinite(y)
    denom = totals(g, valid.T)
    num = totals(g, np.where(valid, y, 0).T)
    weights = bootstrap(len(num))
    with np.errstate(invalid="ignore", divide="ignore"):
        ci = bounds((weights @ num) / (weights @ denom))
        avg = num.sum(axis=0) / denom.sum(axis=0)
    return {k: [float(a), *b] for k, a, b in zip(columns, avg, ci)}


def overview(x, selected, extra=()):
    keys = [
        f"{metric}{bar * 10}"
        for bar in HORIZONS
        for metric in ("down", "flat", "half", "full", "change")
    ]
    y = {k: x[k][selected] for k in (*keys, *extra)}
    tails(y)
    if "mid60" in y:
        y["mid_down60"] = np.where(np.isfinite(y["mid60"]), y["mid60"] < 0, np.nan)
    n = int(selected.sum())
    result = {"n": n, "metrics": means(x["seed"][selected], y)}
    if n:
        result["counts"] = {
            k: int(y[k].sum()) for k in keys if not k.startswith("change")
        }
        result["p10_50_90"] = np.quantile(y["change60"], [0.1, 0.5, 0.9]).tolist()
    return result


def buckets(x, activity, exact):
    # Fixed cuts. Compare both arms in the same product, 10 s phase,
    # early/late rise, initial chase demand and initial market volume.
    cols = [
        x["code"],
        x["at"] % 6,
        np.digitize(x["early"], [5, 8, 12]),
        np.digitize(x["late"], [2, 4, 6, 10]),
        np.digitize(x["bids"], [24, 40]),
        x["vol"] >= 1000,
    ]
    if exact:
        cols = [x["code"], x["at"] % 6, x["early"], x["late"], x["bids"] >= 32]
    if activity:
        cols.extend((x["last_volume"] >= 900, x["last_ready"] >= 40))
    return np.unique(np.stack(cols, axis=1), axis=0, return_inverse=True)[1]


def overlap(x, activity=False, exact=False):
    """Within each stratum, each side gets total weight n0*n1/(n0+n1).

    Drop cells with no comparison arm. Re-estimate cell sizes and common
    support for each whole-seed bootstrap. No outcomes enter the weights.
    """
    keep = np.isin(x["kind"], (0, 3))
    source = {k: v[keep] for k, v in x.items()}
    group = buckets(source, activity, exact)
    dry = source["kind"] == 0
    supported = (np.bincount(group, dry) > 0) & (np.bincount(group, ~dry) > 0)
    if not supported.any():
        return {}
    matched = supported[group]
    g = group[matched]
    y = {k: v[matched] for k, v in source.items()}
    tails(y)
    treated = dry[matched]
    _, seeds = np.unique(y["seed"], return_inverse=True)

    def weights(mass):
        total = np.bincount(g, weights=mass)
        nd = np.bincount(g, weights=mass * treated)
        p = np.divide(nd, total, where=total > 0, out=np.zeros_like(nd))
        w = np.where(treated, 1 - p[g], -p[g]) * mass
        return w / w[treated].sum() if w[treated].sum() else np.full_like(w, np.nan)

    w = weights(np.ones(len(g)))
    features = (
        "early",
        "late",
        "bids",
        "vol",
        "last_volume",
        "last_ready",
        "last10",
        "prior_range",
    )
    result = {
        "n": [int(treated.sum()), int((~treated).sum())],
        "cells": int(supported.sum()),
        "averages": {},
    }
    for k in (*KEYS, *features):
        result["averages"][k] = [
            float(np.maximum(w, 0) @ y[k]),
            float(np.maximum(-w, 0) @ y[k]),
        ]
    metrics = np.ascontiguousarray(np.column_stack([y[k] for k in KEYS]), dtype=float)
    draws = np.array([weights(m[seeds]) @ metrics for m in bootstrap(seeds.max() + 1)])
    intervals = bounds(draws)
    result["difference"] = {
        k: [float(z), *ci] for k, z, ci in zip(KEYS, w @ metrics, intervals)
    }
    return result
