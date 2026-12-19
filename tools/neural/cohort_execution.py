"""Compare mandate scores with every historical case and quantity held fixed."""

import argparse
import gzip
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from cohort_book import OUT
from cohort_ledger import NAMES
from historical_report import write
from horizon_run import loads, verify, windows_build_budget
from plan_stats import inventory, taker_fills
from trajectory_report import PAIRED, TIMES

GROUPS = {
    **{name: [i] for i, name in enumerate(NAMES)},
    "deadline": [0, 1],
    "optional": [2, 3, 4],
}


def per_lot(counts):
    target, taker, maker, edge, loss = counts
    filled = taker + maker
    return {
        "filled": float(filled / max(1, target)),
        "taking": float(taker / max(1, target)),
        "resting": float(maker / max(1, target)),
        "price_per_fill": float(edge / max(1, filled)),
        "improvement": float(edge / max(1, target)),
        "loss": float(loss / max(1, target)),
        "score": float((edge - loss) / max(1, target)),
    }


def check_outcomes(rows):
    _, opened, filled, expired, left = inventory(rows)
    a = np.array([r["plans"]["outcomes"] for r in rows], dtype="i8")
    active = taker_fills(rows, filled)
    assert a.shape == (len(rows), 4, 5, 5)
    assert not left[-1].any()
    assert (a[:, :, :, 0] >= a[:, :, :, 1] + a[:, :, :, 2]).all()
    assert (a[:, :, :, 4] >= 0).all() and not a[:, :, 2:, 4].any()
    assert not a[:, :, 0, 2].any() and not a[:, :, 2:, 1].any()
    for i, n in enumerate((1, 1, 5, 30)):

        def blocks(tensor, n=n, i=i):
            return tensor[:, i].reshape(-1, n, *tensor.shape[2:]).sum(1)

        goals = blocks(a)
        assert np.array_equal(goals[:, :, 1].sum(1), blocks(active).sum(1))
        for tasks, roles in ((slice(2), slice(2)), (slice(2, None), slice(2, None))):
            assert np.array_equal(
                goals[:, tasks, 0].sum(1), blocks(opened)[:, roles].sum(1)
            )
            q = goals[:, tasks, 1:3].sum((1, 2))
            assert np.array_equal(q, blocks(filled)[:, roles].sum(1))
            assert np.array_equal(
                goals[:, tasks, 0].sum(1) - q, blocks(expired)[:, roles].sum(1)
            )
    return a.sum(0)


def one_file(path):
    w = loads(gzip.decompress(path.read_bytes()))
    assert w["job"]["paired"] and w["job"]["execution"] == "tasks"
    verify(w)
    a = np.stack([check_outcomes(w[b]) for b in PAIRED])
    assert np.array_equal(a[0, :, :, 0], a[1, :, :, 0])
    assert not a[0, :, 1, 2].any()
    return a


def compare(a, draws):
    # Product and seed have equal weight. Within a market each lot has
    # equal weight. Paired draws keep the same seed across all products.
    fields = list(per_lot(np.zeros(5)))
    values = np.array([list(per_lot(v).values()) for v in a.reshape(-1, 5)]).reshape(
        *a.shape[:-1], len(fields)
    )
    results = {}
    for k, branch in enumerate(PAIRED):
        results[branch] = {
            "target": int(a[:, :, k, 0].sum()),
            **dict(zip(fields, values[:, :, k].mean((0, 1)).tolist(), strict=True)),
        }
    change = values[:, :, 1] - values[:, :, 0]
    by_seed = change.mean(0)
    intervals = np.quantile(by_seed[draws].mean(1), [0.025, 0.975], axis=0).T
    results["matched_minus_reference_95"] = dict(
        zip(fields, intervals.tolist(), strict=True)
    )
    results["improved"] = int((change[:, :, -1] > 0).sum())
    return results


def report(folder, workers):
    run = loads((folder / "run.json").read_bytes())
    assert run["arms"] == ["private"] and run["side"] == [1] and run["paired"]
    n = run["count"]
    codes = run["codes"]
    files = [
        folder / f"{c}-private-{s}-+1.json.gz"
        for c in codes
        for s in range(run["seed"], run["seed"] + n)
    ]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        a = np.stack(list(pool.map(one_file, files))).reshape(len(codes), n, 3, 4, 5, 5)
    draws = np.random.default_rng(110033).integers(0, n, (4000, n))

    def aggregate(values):
        return {
            name: compare(values[:, :, :, roles].sum(3), draws)
            for name, roles in GROUPS.items()
        }

    results = aggregate(a.sum(3))
    for name, row in results.items():
        print(
            name,
            *[round(row[k]["score"], 4) for k in PAIRED],
            row["improved"],
            flush=True,
        )
    return {
        "markets": len(files),
        "total": results,
        "times": {time: aggregate(a[:, :, :, i]) for i, time in enumerate(TIMES)},
        "by_product": {
            code: aggregate(a[i : i + 1].sum(3)) for i, code in enumerate(codes)
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--out", type=Path, default=OUT / "execution.json")
    args = p.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    write(args.out, report(args.folder, args.workers))
