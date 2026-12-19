"""Paired plan scores on complete holdout half-hours. No simulated prices."""

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from cohort_book import BOOK, KEY, OUT, RAW, children
from cohort_match import Archive, Observations, Picker, common_scale
from historical_report import write
from ladder_score import energy, paired_days, variables
from plan_stats import BARS
from retrieval_book import CODES, DATA, SPLIT, K, keys, project, windows_build_budget
from trajectory_book import CACHE, signatures
from trajectory_report import TIMES
from trajectory_score import private_share, relative_scale

MODES = ("free", "shared", "nested", "flex", "adaptive", "volume")
FIELDS = ("budget", "quarters", "tolerance", "allocated")


def holdout(code, i, head, upper, data, cache):
    h = BARS[i] * 20
    name = f"{code}-{h}.npz"
    with np.load(cache / name) as source, np.load(data / name) as tape:
        start = head["count"]
        rows = source["rows"][start:]
        assert (rows[:, 0] >= SPLIT).all()
        ix = (
            np.arange(len(rows))
            if i == 3
            else children(upper, rows, BARS[i + 1], BARS[i]).ravel()
        )
        ix = ix.astype("i8")
        assert (np.diff(ix) > 0).all()
        subset = rows[ix]
        q = keys(project(tape["x"][start + ix]), head["center"], head["multiplier"])
        curve = signatures(source["lines"], subset[:, 8], BARS[i])
        atr = np.rint(tape["atr"][start + ix] * 20).astype("i8")
        target = tape["p"][start + ix].astype("i8")
    reset = np.r_[
        True, (np.diff(subset[:, 8]) != BARS[i]) | (np.diff(subset[:, 9]) != 0)
    ]
    prev = np.zeros_like(subset[:, 3:8])
    prev[1:] = subset[:-1, 3:8]
    prev[reset] = 0
    return subset, Observations(q, curve, prev, atr, reset), target


def draws(rng, n, samples):
    # All eight ranks in independently permuted blocks. The two halves of
    # each energy-score pair are independent even for a surviving episode.
    return rng.random((n, samples // K, K)).argsort(axis=2).reshape(n, samples)


def score_targets(bank, actual, sample, share, scale):
    point = variables(actual)
    example = variables(bank[:, RAW].astype("i8"))
    widths = [np.log1p(v.astype("f8")).std(0).clip(1e-5) for v in example]
    allocated = (example[0] * share + 5000) // 10000
    widths.append(np.log1p(allocated).std(0).clip(1e-5))
    point.append((point[0] * share + 5000) // 10000)
    chunks = []
    for start in range(0, len(sample), 512):
        sl = slice(start, start + 512)
        candidates = variables(bank[sample[sl], RAW].astype("i8"))
        candidates.append((candidates[0] * scale[sl, :, None] + 5000) // 10000)
        chunks.append(
            np.column_stack(
                [
                    energy(x[sl], y, w)
                    for x, y, w in zip(point, candidates, widths, strict=True)
                ]
            )
        )
    return np.concatenate(chunks)


def evaluate(job):
    code, args = job
    lib = Archive(args.book, code)
    rng = np.random.default_rng(110713 + CODES.index(code))
    upper = activity = None
    parents = {mode: None for mode in args.modes}
    details = []
    for i in reversed(range(4)):
        head = lib.heads[i]
        table = lib.tables[i]
        upper, obs, target = holdout(code, i, head, upper, args.data, args.cache)
        picker = Picker(lib, i, obs)
        rank = draws(rng, len(upper), args.samples)
        share = private_share(code, head["seconds"])
        days = upper[:, 0]
        row = {
            "code": code,
            "time": TIMES[i],
            "n": len(upper),
            "scores": {},
            "daily": {},
            "reopen": {},
            "continued": {},
        }
        for mode in args.modes:
            sample, parents[mode], ages, reopen, _ = picker.select(
                "free" if mode == "volume" else mode, rank, parents[mode]
            )
            factor = relative_scale(
                obs.q[:, None], table[sample, KEY], head["turnover"]
            )
            if mode == "volume":
                factor, activity = common_scale(lib, i, sample, factor, activity)
            effective = (share * factor + 5000) // 10000
            scores = score_targets(table, target, sample, share, effective)
            row["scores"][mode] = dict(
                zip(FIELDS, scores.mean(0).tolist(), strict=True)
            )
            row["daily"][mode] = {
                str(day): [
                    int((days == day).sum()),
                    *scores[days == day].sum(0).tolist(),
                ]
                for day in np.unique(days)
            }
            row["reopen"][mode] = float(reopen.mean())
            row["continued"][mode] = float((ages > 1).mean())
            print(
                code,
                TIMES[i],
                mode,
                len(upper),
                round(scores[:, -1].mean(), 5),
                flush=True,
            )
        details.append(row)
    return details


def report(args):
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = [
            r
            for product in pool.map(evaluate, [(c, args) for c in args.codes])
            for r in product
        ]
    out = {
        "samples": args.samples,
        "n": sum(r["n"] for r in results),
        "split": SPLIT,
        "rows": results,
        "scores": {},
    }
    for label in (*TIMES, "all"):
        rows = results if label == "all" else [r for r in results if r["time"] == label]
        out["scores"][label] = {
            mode: {
                **{
                    f: float(np.mean([r["scores"][mode][f] for r in rows]))
                    for f in FIELDS
                },
                "minus_free_95": paired_days(rows, "free", mode, FIELDS),
            }
            for mode in args.modes
        }
    write(args.out, out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--cache", type=Path, default=CACHE)
    p.add_argument("--out", type=Path, default=OUT / "holdout.json")
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = p.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    if args.samples <= 0 or args.samples % (2 * K) or "free" not in args.modes:
        p.error("need the independent control and a multiple of 16 draws")
    report(args)
