"""Locate tail attenuation from eligible examples to freshly retrieved candidates.

Compare volume in source lots, before participation, limits, routing or execution.
No simulation is run here. All searches below only see the closed prefixes.
"""

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from cohort_book import BOOK, KEY, OUT
from cohort_match import Archive, ranking
from cohort_score import holdout
from historical_report import write
from horizon_run import loads, windows_build_budget
from retrieval_book import DATA, K, keys, search
from trajectory_audit import closed, group, projection
from trajectory_book import CACHE, WIDTH
from trajectory_report import reference
from trajectory_view import load_run, read


def minutes(bank, i, ids):
    if i == 3:
        ids = bank.children[2][bank.children[3][ids]]
    else:
        assert i == 1
    return bank.tables[1][ids, 7].ravel()


def profile(volumes, threshold):
    x = np.asarray(volumes).ravel()
    assert len(x) and (x >= 0).all()
    return {
        "n": len(x),
        "p99": float(np.quantile(x, 0.99)),
        "mean": float(x.mean()),
        "tail": float((x >= threshold).mean()),
    }


def shortlist(bank, i, q, curve):
    head = bank.heads[i]
    table = bank.tables[i]
    roots = np.asarray(head["root_ids"], "i4")
    # Replicate the two-stage selection with and without the 120-bar rerank.
    short, _ = search(
        q,
        table[roots, KEY],
        table[roots, 0],
        np.array(head["centers"]),
        np.array(head["labels"]),
        WIDTH,
    )
    long = ranking(q, curve, table, bank.curves[i], head)[0][:, :K]
    assert (short[:, :K] >= 0).all() and (long >= 0).all()
    return roots[short[:, :K]], long


def one(job):
    folder, library, code, real = job
    meta = load_run(folder)
    bank = Archive(library, code)
    raw = loads((library / f"{code}.sessions.json").read_bytes())["segments"]
    public = np.concatenate([s["volume"] for s in raw])
    level = float(np.quantile(real, 0.99))
    result = {"october": profile(real, level), "sessions": profile(public, level)}
    simulated = {3: [], 1: []}
    for seed in range(meta["seed"], meta["seed"] + meta["count"]):
        w = read(folder, code, "private", seed, 1)
        assert (
            w["job"]["seed"] == seed
            and not w["job"].get("coupling")
            and w["job"]["audit"]
        )
        streams = group(w["idle"])
        for i, chunks in simulated.items():
            records = streams[i]
            z, curve = projection(*closed(records))
            h = bank.heads[i]
            q = keys(z, h["center"], h["multiplier"])
            ids = np.array([r[2]["row"] for r in records])
            chunks.append((q, curve, ids))
        del w, streams
    upper = None
    for i in (3, 2, 1):
        head = bank.heads[i]
        upper, obs, _ = holdout(code, i, head, upper, DATA, CACHE)
        if i == 2:
            continue
        sim_q, sim_curve, selected = [
            np.concatenate(items) for items in zip(*simulated[i], strict=True)
        ]

        def summarize(ids, i=i):
            return profile(minutes(bank, i, ids), level)

        row = {
            "training": summarize(np.arange(head["count"])),
            "roots": summarize(np.array(head["root_ids"])),
            "selected": summarize(selected),
        }
        for label, q, c in (("held", obs.q, obs.curve), ("sim", sim_q, sim_curve)):
            short, long = shortlist(bank, i, q, c)
            row[label + "_short"] = summarize(short)
            row[label + "_long"] = summarize(long)
        result["30m" if i == 3 else "1m"] = row
    result["aligned_inputs"] = profile(upper[:, 7], level)
    return result


def analyze(folder, book, workers):
    ref = reference()
    codes = load_run(folder)["codes"]
    items = [(folder, book, c, ref[c][:, :, 4]) for c in codes]
    with ProcessPoolExecutor(max_workers=min(len(codes), workers)) as pool:
        rows = dict(zip(codes, pool.map(one, items), strict=True))
    for clock in ("1m", "30m"):
        print(clock)
        for key in (*("october", "sessions", "aligned_inputs"), *rows[codes[0]][clock]):
            values = [r[key] if key in r else r[clock][key] for r in rows.values()]
            print(
                key,
                sum(x["n"] for x in values),
                round(np.mean([x["p99"] for x in values]), 2),
                round(100 * np.mean([x["tail"] for x in values]), 3),
            )
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--out", type=Path, default=OUT / "coverage.json")
    p.add_argument("--workers", type=int, default=5)
    args = p.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    write(args.out, analyze(args.folder, args.book, args.workers))
