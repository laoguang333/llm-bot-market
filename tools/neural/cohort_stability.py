"""Case study of concentrated volume and seed uncertainty in the rank experiment."""

import argparse
import os
from pathlib import Path

import numpy as np
from cohort_book import BOOK, OUT
from cohort_match import Archive, audit_search
from cohort_source import history
from cohort_tails import market
from historical_report import write
from horizon_run import loads, verify, windows_build_budget
from trajectory_audit import check_tape, group
from trajectory_report import reference
from trajectory_view import load_run, read


def sample_tail(v, threshold, draws):
    """Resample entire runs. Never mix minutes from different resamples."""
    counts = (v >= threshold).sum(1)
    top = int(counts.argmax())
    row = {
        "counts": counts.tolist(),
        "total": int(counts.sum()),
        "p99": float(np.quantile(v, 0.99)),
        "p99_excluding_busiest": float(np.quantile(np.delete(v, top, axis=0), 0.99))
        if len(v) > 1
        else None,
        "highest_count_index": top,
    }
    # Limit the transient indexed copy on large runs.
    estimates = np.empty(len(draws))
    for i in range(0, len(draws), 64):
        estimates[i : i + 64] = np.quantile(v[draws[i : i + 64]], 0.99, axis=(1, 2))
    return row, estimates


def confidence(root, name, ref, repeats):
    summary = loads((root / f"{name}.json").read_bytes())
    runs = summary["arms"]["private"]
    first = next(iter(runs))
    cfg = load_run(root / first)
    n = cfg["count"]
    draws = np.random.default_rng(106111).integers(0, n, (repeats, n))
    result = {}
    base = None
    for key, values in runs.items():
        info = load_run(root / key)
        assert all(cfg[x] == info[x] for x in ("seed", "count", "codes"))
        table = {}
        samples = []
        for code in cfg["codes"]:
            v = market(root / key, code)[:, :, 4].reshape(n, 480)
            row, est = sample_tail(v, np.quantile(ref[code][:, :, 4], 0.99), draws)
            actual = values["by_code"][code]
            assert row["p99"] == actual["volume_p99"]
            assert row["total"] == round(actual["above_real_p99"] * v.size)
            row["highest_count_seed"] = int(
                row.pop("highest_count_index") + cfg["seed"]
            )
            samples.append(est)
            table[code] = row
        estimate = np.mean(samples, axis=0)
        if base is None:
            base = estimate
        result[key] = {"by_code": table}
        if repeats:
            result[key]["p99_95"] = np.quantile(estimate, [0.025, 0.975]).tolist()
            result[key]["p99_minus_first_95"] = np.quantile(
                estimate - base, [0.025, 0.975]
            ).tolist()
    return {"first": first, "seed": cfg["seed"], "count": n, "arms": result}


def inspect(root, library, ref):
    # Chosen after the comparison. Never use this example for calibration.
    info = load_run(root / "rank-replay")
    (code,) = info["codes"]
    seed = info["seed"]
    replay = read(root / "rank-replay", code, "private", seed, 1)
    verify(replay)
    job = replay["job"]
    assert job["audit"] and job["plan_detail"] and job["idle_only"]
    archive = Archive(library, code)
    rows = replay["idle"]
    records = group(rows)
    check_tape(rows, records, job)
    audit_search(rows, job, archive)
    volumes = {}
    for treatment in ("parent", "strong_parent", "quantile", "quantile200", "matched"):
        normal = read(root / f"scalechk-{treatment}", code, "private", seed, 1)
        if treatment == "quantile200":
            assert all(
                (a["flow"], a["bar"]) == (b["flow"], b["bar"])
                for a, b in zip(rows, normal["idle"], strict=True)
            )
        volumes[treatment] = [r["bar"][4] for r in normal["idle"]]
    _, original = history(archive, 3, records[3])
    mapped = np.array([c["session"]["volume"] for _, _, c in records[1]])
    threshold = float(np.quantile(ref[code][:, :, 4], 0.99))
    blocks = []
    for i, (_, _, case) in enumerate(records[3]):
        span = slice(30 * i, 30 * (i + 1))
        assert int(original[span].sum()) == case["ohlcv"][4]
        assert int(mapped[span].sum()) == case["session"]["volume"]
        blocks.append(
            {
                "row": case["row"],
                "day": case["day"],
                "contract": case["contract"],
                "ms": case["ms"],
                "reason": case["search"]["reason"],
                "original": original[span].tolist(),
                "mapped": mapped[span].tolist(),
                "bars": [r["bar"] for r in rows[span]],
                "controls": {
                    k: v[span] for k, v in volumes.items() if k != "quantile200"
                },
                "over": int(
                    np.sum(np.asarray(volumes["quantile200"][span]) >= threshold)
                ),
            }
        )
    assert len(blocks) == 16
    return {"code": code, "seed": seed, "threshold": threshold, "blocks": blocks}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=OUT)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--repeats", type=int, default=1000)
    args = p.parse_args()
    if os.name == "nt":
        windows_build_budget()
    ref = reference()
    out = {"repeats": args.repeats, "sample": inspect(args.root, args.book, ref)}
    for name in ("quantile", "rank_check"):
        out[name] = confidence(args.root, name, ref, args.repeats)
        for key, r in out[name]["arms"].items():
            print(key, r.get("p99_minus_first_95"), flush=True)
    write(args.root / "stability.json", out)
