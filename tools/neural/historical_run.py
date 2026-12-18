"""Run out-of-time analogue searches and autonomous one-hour paths."""

import argparse
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import (
    AFTER,
    CODES,
    LOOK,
    MODES,
    OUT,
    SPLIT,
    K,
    Library,
    describe,
    eligible,
    events,
    load_tape,
    rollout,
    windows_build_budget,
)

VARIANTS = {
    f"{method}{width}": (mode, width, method == "nearest")
    for method, mode in (
        ("random", "random"),
        ("activity", "activity"),
        ("shape", "shape"),
        ("nearest", "shape"),
    )
    for width in (1, AFTER)
}


def heldout(tape, after, split=SPLIT):
    ix = eligible(tape.segment, after)
    return ix[tape.day[ix] >= split]


def launches(tape, split=SPLIT):
    ix = heldout(tape, 60, split)
    # One non-overlapping hour per eligible segment. Include no seed candles in scores.
    return ix[np.r_[True, np.diff(tape.segment[ix]) != 0]]


def compute(job):
    code, dest, repeats, seed = job
    t0 = time.monotonic()
    tape = load_tape(code)
    lib = Library(tape)
    ix = heldout(tape, AFTER)
    past = tape.past(ix)
    positions = launches(tape)
    starts = np.tile(positions, repeats)
    prefixes = tape.past(starts)
    result = {"queries": ix, "launches": starts, "support": lib.ix}
    examples = {
        "code": code,
        "sha256": tape.sha,
        "rows": len(tape.day),
        "training_rows": int((tape.day < SPLIT).sum()),
        "candidates": len(lib.ix),
        "days": len(lib.days),
        "queries": len(ix),
        "origins": len(positions),
        "origin": tape.describe(starts[0] - 1),
        "actual": tape.raw[starts[0] : starts[0] + 60].tolist(),
        "events": {},
        "paths": {},
    }
    for mode in MODES:
        ids, d2, days = lib.find(past, mode, rng=np.random.default_rng(seed))
        assert (tape.day[ids + AFTER - 1] < SPLIT).all()
        assert (np.diff(np.sort(days, axis=1), axis=1) > 0).all()
        result["query_" + mode] = ids
        if mode == "shape":
            for label, mask in events(past).items():
                if label == "all" or not mask.any():
                    continue
                j = int(np.argmax(mask))
                q, s = ix[j], ids[j, 0]
                shift = tape.raw[q - 1, 3] - tape.raw[s - 1, 3]
                copy = tape.raw[s : s + AFTER].copy()
                copy[:, :4] += shift
                detail = describe(
                    lib,
                    past[j : j + 1],
                    copy[None],
                    [(0, AFTER, ids[j : j + 1], d2[j : j + 1], [0], [shift])],
                )
                detail.update(
                    origin=tape.describe(q - 1), actual=tape.raw[q : q + AFTER].tolist()
                )
                examples["events"][label] = detail
    print(
        code,
        "teacher",
        len(ix),
        "launches",
        len(positions),
        round(time.monotonic() - t0, 2),
        flush=True,
    )
    for key, (mode, width, first) in VARIANTS.items():
        n = len(positions) if first else len(starts)
        z, draws = rollout(lib, prefixes[:n], width, 60, mode, seed, first)
        result[key] = z
        result[key + "_matches"] = np.stack([d[2] for d in draws], axis=1)
        result[key + "_ranks"] = np.stack([d[4] for d in draws], axis=1)
        case = describe(
            lib, prefixes, z, draws, top=K if key.startswith("shape") else 0
        )
        case.update(mode=mode, width=width, nearest=first)
        examples["paths"][key] = case
        print(code, key, round(time.monotonic() - t0, 2), flush=True)
    (dest / f"{code}.json").write_text(
        json.dumps(examples, allow_nan=False, separators=(",", ":")), "utf8"
    )
    np.savez_compressed(dest / f"{code}.npz", **result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dest", type=Path, default=OUT)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--repeats", type=int, default=4)
    p.add_argument("--seed", type=int, default=105001)
    a = p.parse_args()
    if len(set(a.codes)) != len(a.codes) or a.repeats < 1 or a.workers < 1:
        p.error("unique products, positive workers and repeats required")
    limit = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    workers = min(limit, a.workers, len(a.codes))
    a.dest.mkdir(exist_ok=True, parents=True)
    start = time.monotonic()
    jobs = [(code, a.dest, a.repeats, a.seed + CODES.index(code)) for code in a.codes]
    with ProcessPoolExecutor(workers) as pool:
        list(pool.map(compute, jobs))
    (a.dest / "direct.json").write_text(
        json.dumps(
            {
                "codes": a.codes,
                "repeats": a.repeats,
                "seed": a.seed,
                "workers": workers,
                "lookup": LOOK,
                "continuation": AFTER,
                "elapsed_seconds": time.monotonic() - start,
            },
            indent=2,
        ),
        "utf8",
    )


if __name__ == "__main__":
    main()
