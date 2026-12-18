"""Earlier years excluded from the 2022–26 search pool. Freeze all search settings."""

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import (
    AFTER,
    CODES,
    MODES,
    OUT,
    K,
    Library,
    TooFewDates,
    continuous,
    load_tape,
    observed_grid,
    rollout,
    windows_build_budget,
)
from historical_report import (
    DOC,
    SCALARS,
    combine,
    loss,
    outcomes,
    path_score,
    verify_copies,
    write,
)
from historical_run import heldout, launches

YEARS = (2018, 2019, 2020, 2021)
POLICIES = {
    "random": ("random", False),
    "shape": ("shape", False),
    "activity": ("activity", False),
    "shape_anchor": ("shape", True),
    "activity_anchor": ("activity", True),
}


def validate_year(job):
    code, year, out = job
    jan = year * 10000 + 101
    oct1 = year * 10000 + 1001
    tape = load_tape(code, jan, oct1 + 30)
    ix = heldout(tape, AFTER, oct1)
    starts = launches(tape, oct1)
    past = tape.past(ix)
    prefix = tape.past(starts)
    units = observed_grid(past)
    initial = observed_grid(prefix)
    teacher = {mode: [] for mode in MODES}
    paths = {name: [] for name in POLICIES}
    reference = []
    included = {}
    seed = 105300 + 5 * YEARS.index(year) + CODES.index(code)
    # Compute spacing from closed candles only. Omit indeterminate or unsupported
    # grids equally for every method and report how many observations were lost.
    for grid in np.unique(units):
        if not grid:
            continue
        try:
            lib = Library(tape, oct1, int(grid), jan)
        except TooFewDates:
            continue
        assert (tape.day[lib.ix + AFTER - 1] < oct1).all()
        mask = units == grid
        y = outcomes(tape, ix[mask], AFTER)
        for mode in MODES:
            ids, _, _ = lib.find(past[mask], mode, rng=np.random.default_rng(seed))
            teacher[mode].append(loss(y, outcomes(tape, ids, AFTER)))
        included[int(grid)] = {"dates": len(lib.days), "cases": len(lib.ix)}
        if len(lib.days) < K + 83 or not (initial == grid).any():
            continue
        cut = starts[initial == grid]
        pre = prefix[initial == grid]
        actual = tape.raw[cut[:, None] + np.arange(60)]
        reference.append(continuous(actual, pre[:, -1, 3]))
        record = {"cut": cut, "support": lib.ix}
        for name, (mode, anchor) in POLICIES.items():
            raw, draws = rollout(lib, pre, AFTER, 420, mode, seed, anchor=anchor)
            key = mode + "5"
            check = {
                key: raw,
                "support": lib.ix,
                key + "_matches": np.stack([d[2] for d in draws], axis=1),
                key + "_ranks": np.stack([d[4] for d in draws], axis=1),
            }
            record[name] = verify_copies(tape, check, key, pre[:, -1, 3])
            paths[name].append(continuous(raw, pre[:, -1, 3]).reshape(-1, 7, 60, 5))
        for mode in ("activity", "shape"):
            assert np.array_equal(record[mode][:, 0], record[mode + "_anchor"][:, 0])
        np.savez_compressed(out / f"{code}-{year}-{grid}.npz", **record)
    ref = np.concatenate(reference)
    summary = {
        "code": code,
        "year": year,
        "grids": included,
        "queries": sum(map(len, teacher["shape"])),
        "total_queries": len(ix),
        "launches": len(ref),
        "total_launches": len(starts),
        "teacher": {
            key: dict(zip(SCALARS, np.concatenate(v).mean(0).tolist(), strict=True))
            for key, v in teacher.items()
        },
        "real": path_score(ref, ref),
        "paths": {},
    }
    for name, values in paths.items():
        hours = np.concatenate(values)
        summary["paths"][name] = {
            key: path_score(z, ref)
            for key, z in (
                ("first", hours[:, 0]),
                ("seventh", hours[:, -1]),
                ("pooled", hours.reshape(-1, 60, 5)),
            )
        }
    print(
        year,
        code,
        len(ref),
        [round(m["pooled"]["distance"]["all"], 3) for m in summary["paths"].values()],
        flush=True,
    )
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--out", type=Path, default=OUT / "early")
    p.add_argument("--dest", type=Path, default=DOC / "validation.json")
    a = p.parse_args()
    limit = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    a.out.mkdir(parents=True, exist_ok=True)
    a.dest.parent.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(min(a.workers, limit)) as pool:
        rows = list(
            pool.map(validate_year, [(c, y, a.out) for y in YEARS for c in CODES])
        )
    report = {"rows": rows}
    for k in ("queries", "total_queries", "launches", "total_launches"):
        report[k] = sum(row[k] for row in rows)
    for k in ("teacher", "real", "paths"):
        report[k] = combine([row[k] for row in rows])
    write(a.dest, report)
    print(report["teacher"], flush=True)
    for name, periods in report["paths"].items():
        print(
            name,
            {k: round(v["distance"]["all"], 4) for k, v in periods.items()},
            flush=True,
        )


if __name__ == "__main__":
    main()
