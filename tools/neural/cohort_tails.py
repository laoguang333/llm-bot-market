"""Audit absolute turnover, opening effects and continuous segments separately."""

import argparse
import gzip
import os
from pathlib import Path

import numpy as np
from cohort_book import OUT
from historical import SPLIT, load_tape
from historical_report import write
from horizon_run import CODES, loads, windows_build_budget
from trajectory_report import reference, unique_summary


def segments(tape):
    _, starts, lengths = np.unique(tape.segment, return_index=True, return_counts=True)
    for start, n in zip(starts, lengths, strict=True):
        if n < 61:
            continue
        block = tape.raw[start + 1 : start + n].copy()
        block[:, 0] = tape.raw[start : start + n - 1, 3]
        block[:, 1] = np.maximum(block[:, 0], block[:, 1])
        block[:, 2] = np.minimum(block[:, 0], block[:, 2])
        yield block


def full_hours(seq):
    return np.stack([s[j : j + 60] for s in seq for j in range(0, len(s) - 59, 60)])


def observations(code, ref):
    """Check the existing 379-hour reference before constructing a second one."""
    tape = load_tape(code, SPLIT, 20261030)
    seq = list(segments(tape))
    aligned = full_hours(seq)
    assert np.array_equal(aligned, ref)
    # Sample every contiguous 60m start, with no cross-session candle. The
    # shape reference weights long sessions more. Quantiles below count each
    # eligible minute once instead, so a session open is not duplicated.
    rolling = np.stack([s[j : j + 60] for s in seq for j in range(len(s) - 59)])
    return rolling, np.concatenate([s[:, 4] for s in seq])


def stats(z, threshold):
    v = z[:, :, 4].astype("f8")
    mid = v[:, 5:]
    tail = v >= threshold
    return {
        "first_mean": float(v[:, :5].mean()),
        "later_mean": float(mid.mean()),
        "first_p99": float(np.quantile(v[:, :5], 0.99)),
        "later_p99": float(np.quantile(mid, 0.99)),
        "mean": float(v.mean()),
        "median": float(np.median(v)),
        "p99": float(np.quantile(v, 0.99)),
        "top_count": int(tail.sum()),
        "early_count": int(tail[:, :5].sum()),
        "top_fraction": float(tail.mean()),
        "top_later": float((mid >= threshold).mean()),
        "by_minute": v.mean(0).round(2).tolist(),
    }


def summarize(rows):
    real_rows = list(rows.values())
    agg = {
        k: float(np.mean([r[k] for r in real_rows]))
        for k, v in real_rows[0].items()
        if k not in ("by_minute", "top_count", "early_count")
        and isinstance(v, (float, int))
    }
    agg["by_minute"] = np.mean([s["by_minute"] for s in real_rows], 0).round(2).tolist()
    for k in ("top_count", "early_count", "rolling_hours", "prior_hours"):
        if k in real_rows[0]:
            agg[k] = sum(r[k] for r in real_rows)
    return {"all": agg, "codes": rows}


def market(folder, code):
    cfg = loads((folder / "run.json").read_bytes())
    paths = []
    for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
        f = folder / f"{code}-private-{seed}-+1.json.gz"
        sim = loads(gzip.decompress(f.read_bytes()))
        assert sim["job"]["seed"] == seed
        paths.append([r["bar"] for r in sim["idle"]])
    return np.asarray(paths).reshape(-1, 60, 5)


def analyze(folders):
    ref = reference()
    rows = {name: {} for name in ("real", *(x.name for x in folders))}
    for code in CODES:
        rolling, minutes = observations(code, ref[code])
        # Different market regime. This window predates the case library.
        # It is a sensitivity check only, never a model-selection criterion.
        prior = full_hours(segments(load_tape(code, 20251001, 20251231)))
        threshold = np.quantile(ref[code][:, :, 4], 0.99)
        for name, table in rows.items():
            z = (
                ref[code]
                if name == "real"
                else market(next(f for f in folders if f.name == name), code)
            )
            row = stats(z, threshold)
            old = unique_summary(prior if name == "real" else z, prior)
            row["prior_distance"] = old["distance_all"]
            row["prior_above_p99"] = old["above_real_p99"]
            if name == "real":
                row.update(
                    {
                        "prior_hours": len(prior),
                        "prior_volume_p99": old["volume_p99"],
                        "prior_volume_cv": old["volume_cv"],
                        "prior_volume_range": old["volume_range"],
                        "prior_range_ticks": old["range_ticks"],
                        "prior_strong_run": old["strong_run"],
                        "prior_return_ac": old["return_ac"],
                        "rolling_distance": 0.0,
                        "rolling_hours": len(rolling),
                        "rolling_cv": unique_summary(rolling, rolling)["volume_cv"],
                        "rolling_mean": float(minutes.mean()),
                        "rolling_p99": float(np.quantile(minutes, 0.99)),
                    }
                )
            else:
                row.update(
                    {
                        "rolling_distance": unique_summary(z, rolling)["distance_all"],
                        "rolling_cv": unique_summary(z, rolling)["volume_cv"],
                        "rolling_mean": row["mean"],
                        "rolling_p99": row["p99"],
                    }
                )
            table[code] = row
    return {k: summarize(v) for k, v in rows.items()}


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders", nargs="+", type=Path)
    p.add_argument("--out", type=Path, default=OUT / "tails.json")
    args = p.parse_args()
    results = analyze(args.folders)
    for name, data in results.items():
        a = data["all"]
        print(
            name,
            *(
                round(a[k], 4)
                for k in (
                    "first_mean",
                    "later_mean",
                    "p99",
                    "top_fraction",
                    "rolling_distance",
                )
            ),
        )
    write(args.out, results)
