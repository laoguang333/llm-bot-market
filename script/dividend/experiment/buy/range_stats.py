"""Shared reporting for same-start V4 interventions, without merging sample frames."""

from functools import lru_cache

import numpy as np

from script.dividend.experiment.buy.results import diff, values
from script.dividend.experiment.buy.runs import DEST
from script.dividend.experiment.sell.results import read

SAMPLE = (
    "end",
    "base_end",
    "extra_end",
    "late",
    "base_late",
    "extra_late",
    "continued",
    "base_continued",
    "delta_continue",
    "step_up",
    "base_step_up",
    "step_diff",
    "stable",
    "stable_level",
    "unassisted_at_stable",
    "extra_at_stable",
    "prior_funds",
    "fund_during",
    "base_fund_during",
    "fund_after",
    "base_fund_after",
    "active_after",
    "base_active_after",
    "post_net_share",
    "base_post_net_share",
)
PRIMARY = (
    "extra_end",
    "late",
    "base_late",
    "extra_late",
    "continued",
    "base_continued",
    "delta_continue",
    "step_diff",
    "post_net_share",
    "fund_after",
)


def pretty(x):
    return round(float(x), 6) if x is not None and np.isfinite(x) else None


def mean(q, field):
    ar = values(q, field)
    return pretty(np.nanmean(ar)) if np.isfinite(ar).any() else None


def summary(q, fields=SAMPLE):
    out = {
        "n": len(q),
        "n_stable": sum(int(r["stable"]) for r in q),
        "n_continued": sum(int(r["continued"]) for r in q),
        "n_base_continued": sum(int(r["base_continued"]) for r in q),
    }
    complete = [r for r in q if r["stable"]]
    for k in fields:
        rows = (
            complete
            if k in ("stable_level", "unassisted_at_stable", "extra_at_stable")
            else q
        )
        out[k] = mean(rows, k) if rows else None
    return out


def subsets(q):
    yield "pool", q
    for seed in sorted({r["seed"] for r in q}):
        yield str(seed), [r for r in q if r["seed"] == seed]


@lru_cache(maxsize=8)
def resample(n):
    return np.random.default_rng(569999048).integers(0, n, size=(10000, n))


def world_stats(v):
    """Sensitivity to which seeds are included. Mean of world-wise effects."""
    ar = np.asarray(v, dtype=float)
    ar = ar[np.isfinite(ar)]
    lo = hi = None
    if len(ar) >= 5:
        lo, hi = np.quantile(ar[resample(len(ar))].mean(axis=1), [0.025, 0.975])
    return {
        "seeds": len(ar),
        "positive": int((ar > 0).sum()),
        "negative": int((ar < 0).sum()),
        "world_mean": pretty(ar.mean()) if len(ar) else None,
        "world_low": pretty(lo),
        "world_high": pretty(hi),
    }


def contrast(a, b, metrics=PRIMARY):
    """All stocks and both paths of any one event keep the same calendar weight."""
    if not a:
        return
    per = {}
    for seed in sorted({r["seed"] for r in a}):
        left = [r for r in a if r["seed"] == seed]
        right = [r for r in b if r["seed"] == seed]
        if b and not right:
            continue
        per[seed] = [
            values(left, k).mean() - (values(right, k).mean() if right else 0)
            for k in metrics
        ]
    for j, (k, (y, l, h)) in enumerate(diff(a, b, metrics, block_days=10).items()):
        yield dict(
            metric=k,
            n_a=len(a),
            n_b=len(b),
            gap=y,
            block_low=l,
            block_high=h,
            **world_stats([v[j] for v in per.values()]),
        )


def audit(seed, job):
    from script.dividend.experiment.buy.runs import folder

    directory = folder(seed)
    run = read(directory / job / "verified.json")
    sealed = read(directory / (job + ".manifest.json"))
    spec = read(directory / (job + ".json"))
    hashes = read(directory / (job + "-checked.json"))
    return {
        "seed": seed,
        "job": job,
        "anchors": len(spec["cases"]),
        "horizon": spec["horizon"],
        "trials": run["trials"],
        "controls": run["controls"],
        "audits": run["audits"],
        "repeat_controls": run["controls"] - len(spec["cases"]),
        "peer_paths": 4 * len(spec["cases"]),
        "seconds": pretty(run["seconds"]),
        "results_bytes": (directory / job / "results.jsonl").stat().st_size,
        "binary": sealed["binary"],
        "plan": sealed["plan"],
        "inputs": hashes["range-inputs.json"],
        "outcomes": hashes[job + "/results.jsonl"],
    }


def location_cutoffs():
    import csv

    with (DEST / "cutoffs.csv").open(encoding="utf8") as f:
        cut = next(
            row for row in csv.DictReader(f) if row["field"] == "price_location240"
        )
    return tuple(float(cut[k]) for k in ("q25", "q50", "q75"))
