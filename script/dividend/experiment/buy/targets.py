"""Audit-only intentions in the last 20 open ticks, before the buy branch."""

import argparse

import numpy as np

from script.dividend.experiment.buy.runs import ORIGINAL, SEEDS, WORK, folder
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.center.motive_trace import METRICS, ROLES, collect
from script.dividend.experiment.center.motive_trace import WORK as ORIGINAL_WORK
from script.dividend.experiment.sell.results import digest, read, save_csv


def before(decisions, t, s):
    """Per active person and bar, using the last recorded intention in each."""
    a = decisions[t - 3 : t + 1, s].sum(axis=0)
    out = {}
    for i, role in enumerate(ROLES):
        count = max(1, a[i, 0])
        for k in ("gap", "want", "bias", "score", "cash", "risk"):
            out[f"motive_{role}_{k}"] = a[i, METRICS.index(k)] / count
        out[f"motive_{role}_reset"] = (
            a[i, METRICS.index("reset_buy")] - a[i, METRICS.index("reset_sell")]
        ) / count
    return out


def extract(seed):
    base = folder(seed)
    inputs = ORIGINAL_WORK if seed == ORIGINAL else base
    if seed != ORIGINAL:
        require(
            read(base / "motive.manifest.json")["binary"]
            == digest(WORK / "motive.exe"),
            "wrong target binary",
        )
    if not (inputs / "intent.json").exists():
        if seed == ORIGINAL:
            collect()
        else:
            collect(inputs, base / "source")
    info = read(inputs / "intent.json")
    require(
        tuple(info["metrics"]) == METRICS
        and tuple(info["roles"]) == ROLES
        and digest(inputs / "motive/motives.bin") == info["trace"],
        "motive data changed",
    )
    x = np.load(inputs / "intent.npy", mmap_mode="r")
    require(int(x[..., 0].sum()) == info["observations"], "target observations")
    rows = []
    for r in read(base / "events.json"):
        if r.get("clock"):
            rows.append(
                {"stock": r["stock"], "at": r["at"], **before(x, r["t"], r["stock"])}
            )
    save_csv(base / "targets.csv", rows)
    print(seed, info["observations"], len(rows), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("seeds", nargs="+", type=int, choices=SEEDS)
    for seed in p.parse_args().seeds:
        extract(seed)
