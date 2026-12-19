"""Measure selected-case volume transfer independently of the common calendar.

Use the no-player path once per seed/product. Neither a product's own clock
nor the common activity profile is inferred from subsequent simulated prices.
"""

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from cohort_book import BOOK, OUT
from cohort_match import Archive
from historical_report import write
from horizon_run import verify, windows_build_budget
from plan_stats import BARS
from trajectory_audit import closed, due_flow, group
from trajectory_book import HISTORY
from trajectory_report import TIMES
from trajectory_view import load_run, read


def regroup(a, n):
    return np.asarray(a).reshape(-1, n).sum(1)


def history(bank, i, records):
    """Retain exact sub-bars when comparing multiple clocks on the same minute."""
    ids = np.asarray([r[2]["row"] for r in records])
    reference = np.asarray([r[2]["ohlcv"][4] for r in records])
    assert np.array_equal(reference, bank.tables[i][ids, 7])
    if i == 0:
        return reference, regroup(reference, 6)
    for level in range(i, 1, -1):
        ids = bank.children[level][ids].ravel()
    parts = bank.tables[1][ids, 7].astype("i8")
    assert np.array_equal(regroup(parts, BARS[i] // 6), reference)
    return reference, parts


def volumes(rows, records):
    """A new ten-second query is issued only after the preceding bar closed."""
    volume = np.array([r["bar"][4] for r in rows])
    tape = closed(records)[0][HISTORY:, 4]
    assert len(tape) == 6 * len(rows) - 1
    last = volume[-1] - tape[-5:].sum()
    tape = np.append(tape, last)
    assert last >= 0 and np.array_equal(regroup(tape, 6), volume)
    return tape


def taking(rows):
    # The ledger stores passive timed orders beside the other compulsory
    # fills. Remove these before comparing the result with total tape volume.
    slots = np.array([r["plans"]["ladder"]["by_slot"] for r in rows], dtype="i8")
    active = slots[:, :, :, :2].sum(3)
    for m, row in enumerate(rows):
        for t, i, task, _, signed, _ in row["plans"]["ladder"].get("task_fills", []):
            if task == 1 and signed < 0:
                active[m, t // 20, i] += signed
    assert (active >= 0).all()
    assert np.array_equal(active.sum(1), [r["flow"][:4] for r in rows])
    return active.reshape(-1, 4)


def decompose(bank, rows):
    groups = group(rows)
    tape = volumes(rows, groups[0])
    activity = taking(rows)
    due = due_flow(rows)
    native, parts = {}, []
    for i, (name, n, records) in enumerate(zip(TIMES, BARS, groups, strict=True)):
        reference, split = history(bank, i, records)
        target = np.array([sum(x["total"][:2]) for _, x, _ in records])
        if not i:
            assert np.array_equal(regroup(target, 6), due[:, i])
        else:
            assert np.array_equal(target, regroup(due[:, i], n // 6))
        initiator = regroup(activity[:, i], n)
        market = regroup(tape, n)
        assert (initiator <= target).all() and (initiator <= market).all()
        native[name] = np.column_stack((reference, target, initiator, market))
        parts.append(
            np.column_stack(
                (split, due[:, i], regroup(activity[:, i], 6), regroup(tape, 6))
            )
        )
    return native, np.stack(parts)


def correlation(a, b):
    if a.std() == 0 or b.std() == 0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def describe(values):
    reference, target, initiator, market = values.T
    k = (len(values) + 99) // 100
    chosen = np.argsort(-reference, kind="stable")[:k]
    return {
        "samples": len(values),
        "top_count": k,
        "means": values.mean(0).tolist(),
        "top_means": values[chosen].mean(0).tolist(),
        "p99": np.quantile(values, 0.99, axis=0).tolist(),
        "reference_target": correlation(reference, target),
        "reference_taker": correlation(reference, initiator),
        "reference_market": correlation(reference, market),
        "target_taker": correlation(target, initiator),
    }


def summarize(native, parts):
    # Count coincident top-1% minutes at original offsets, before applying
    # any participation coefficient or filtering on resulting fills.
    clocks = parts[:, :, 0]
    k = (clocks.shape[1] + 99) // 100
    order = np.argsort(-clocks, axis=1, kind="stable")
    top = np.zeros_like(clocks, dtype=bool)
    np.put_along_axis(top, order[:, :k], True, axis=1)
    return {
        "native": {t: describe(native[t]) for t in TIMES},
        "minute": {t: describe(p) for t, p in zip(TIMES, parts, strict=True)},
        "simultaneous": np.bincount(top.sum(0), minlength=5).tolist(),
        "cross_correlation": float(
            np.mean(
                [correlation(a, b) for i, a in enumerate(clocks) for b in clocks[:i]]
            )
        ),
    }


def product(args):
    book, folders, code = args
    bank = Archive(book, code)
    out = {}
    for folder in folders:
        spec = load_run(folder)
        chunks = []
        for seed in range(spec["seed"], spec["seed"] + spec["count"]):
            game = read(folder, code, "private", seed, 1)
            verify(game)
            assert game["job"]["audit"] and game["job"]["seed"] == seed
            chunks.append(decompose(bank, game["idle"]))
            del game
        native = {t: np.concatenate([c[0][t] for c in chunks]) for t in TIMES}
        out[folder.name] = summarize(
            native, np.concatenate([c[1] for c in chunks], axis=1)
        )
    return out


def report(book, folders, workers):
    first = load_run(folders[0])
    for folder in folders:
        cfg = load_run(folder)
        assert all(
            first[k] == cfg[k] for k in ("seed", "count", "codes", "side", "arms")
        )
        assert cfg["arms"] == ["private"] and 1 in cfg["side"] and cfg["audit"]
    codes = first["codes"]
    with ProcessPoolExecutor(max_workers=min(workers, len(codes))) as pool:
        results = list(pool.map(product, [(book, folders, c) for c in codes]))
    out = {}
    for folder in folders:
        items = {code: v[folder.name] for code, v in zip(codes, results, strict=True)}
        out[folder.name] = items
        print(
            folder.name, "minute correlations with own source, averaged across products"
        )
        for field in ("reference_target", "reference_taker", "reference_market"):
            print(
                field,
                *(
                    round(np.mean([v["minute"][t][field] for v in items.values()]), 3)
                    for t in TIMES
                ),
            )
        print(
            "simultaneous",
            np.sum([v["simultaneous"] for v in items.values()], axis=0),
            flush=True,
        )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--book", type=Path, default=BOOK)
    parser.add_argument("--out", type=Path, default=OUT / "sources.json")
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    write(args.out, report(args.book, args.folders, args.workers))
