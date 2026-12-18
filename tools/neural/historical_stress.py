"""Exploratory grid match and seven-hour continuation from prior simulated bars."""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import (
    AFTER,
    CODES,
    FIRST,
    MODES,
    OUT,
    ROOT,
    K,
    Library,
    continuous,
    describe,
    load_tape,
    observed_grid,
    rollout,
    windows_build_budget,
)
from historical_report import (
    DOC,
    combine,
    path_score,
    summarise_teacher,
    teacher,
    unpack,
    verify_copies,
    write,
)
from historical_run import heldout, launches

HOURS = 7


def run(job):
    code, out, seed, sim, reference, since, anchor = job
    tape = load_tape(code)
    ix = heldout(tape, AFTER)
    past = tape.past(ix)
    old = unpack(sim).reshape(-1, 480, 5)
    assert np.array_equal(old[:, 1:, 0], old[:, :-1, 3])
    flat = old[:, 36:60]
    # The experiment fixes the observed grid ONCE from each starting prefix.
    units = np.unique(np.r_[observed_grid(past), observed_grid(flat)])
    if len(units) != 1 or not units[0]:
        raise ValueError(
            "this experiment expects one observable price unit per product"
        )
    lib = Library(tape, grid=int(units[0]), since=since)
    data = {"queries": ix, "support": lib.ix}
    for method in MODES:
        ids, _, _ = lib.find(past, method, rng=np.random.default_rng(seed))
        data["query_" + method] = ids
    scores = teacher(tape, data)
    print(code, "grid", lib.grid, len(lib.ix), len(lib.days), flush=True)
    starts = launches(tape)
    real = tape.raw[starts[:, None] + np.arange(60)]
    real = continuous(real, tape.raw[starts - 1, 3])
    ref = unpack(reference)
    results = {
        "grid": lib.grid,
        "candidates": len(lib.ix),
        "dates": len(lib.days),
        "from_real": {"real": path_score(real, real)},
        "from_sim": {"real": path_score(ref, ref)},
    }
    cases = {}

    def long_scores(hourly):
        return {
            **path_score(hourly.reshape(-1, 60, 5), ref),
            "first": path_score(hourly[:, 0], ref),
            "last": path_score(hourly[:, -1], ref),
        }

    results["from_sim"]["ladder"] = long_scores(old[:, 60:].reshape(-1, HOURS, 60, 5))
    for origin, prefix, steps in (
        ("from_real", np.tile(tape.past(starts), (4, 1, 1)), 60),
        ("from_sim", flat, HOURS * 60),
    ):
        examples = {}
        archive = {"prefix": prefix, "support": lib.ix}
        for method in MODES:
            key = method + "5"
            path, draws = rollout(
                lib, prefix, AFTER, steps, method, seed, anchor=anchor
            )
            record = {
                key: path,
                "support": lib.ix,
                key + "_matches": np.stack([d[2] for d in draws], axis=1),
                key + "_ranks": np.stack([d[4] for d in draws], axis=1),
            }
            indices = verify_copies(tape, record, key, prefix[:, -1, 3])
            archive[key + "_sources"] = indices
            archive[key] = path
            z = continuous(path, prefix[:, -1, 3])
            if origin == "from_real":
                results[origin][key] = path_score(z, real)
            else:
                results[origin][key] = long_scores(z.reshape(-1, HOURS, 60, 5))
            record = describe(
                lib, prefix, path[:, :60], draws[:12], top=K if method == "shape" else 0
            )
            record.update(mode=method, width=5, nearest=False, anchor=anchor)
            examples[key] = record
        if origin == "from_real":
            actual = tape.raw[starts[0] : starts[0] + 60].tolist()
            cut = tape.describe(starts[0] - 1)
        else:
            actual = old[0, 60:120].tolist()
            cut = {"file": "旧版模拟 · 种子 104001", "time": "第 60 分钟"}
        cases[origin] = {"paths": examples, "origin": cut, "actual": actual}
        np.savez_compressed(out / f"{code}-{origin}.npz", **archive)
        print(
            code,
            origin,
            {k: round(v["distance"]["all"], 4) for k, v in results[origin].items()},
            flush=True,
        )
    return results, scores, cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument(
        "--anchor",
        action="store_true",
        help="Add an opening activity term to later retrievals on the recent history",
    )
    p.add_argument(
        "--recent", action="store_true", help="Use January through September 2026 only"
    )
    p.add_argument("--dest", type=Path, default=DOC)
    p.add_argument("--out", type=Path, default=OUT / "stress")
    a = p.parse_args()
    limit = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    since = 20260101 if a.recent or a.anchor else FIRST
    stem = "anchor" if a.anchor else "recent" if a.recent else "stress"
    if stem != "stress":
        a.out = a.out / stem
    a.out.mkdir(exist_ok=True, parents=True)
    a.dest.mkdir(exist_ok=True, parents=True)
    old = json.loads(
        (ROOT / "docs/retail-ladder/markets.js")
        .read_text("utf8")
        .split("=", 1)[1]
        .strip()
        .rstrip(";")
    )
    assert old["firstSeed"] == 104001 and old["count"] == 20
    jobs = [
        (
            code,
            a.out,
            105001 + i,
            old["simulation"]["ladder"]["private"][code],
            old["real"][code]["hours"],
            since,
            a.anchor,
        )
        for i, code in enumerate(CODES)
    ]
    with ProcessPoolExecutor(min(a.workers, limit)) as pool:
        output = list(pool.map(run, jobs))
    by_code = {c: r[0] for c, r in zip(CODES, output, strict=True)}
    results = {
        "since": since,
        "anchor": a.anchor,
        "by_code": by_code,
        "teacher": summarise_teacher([r[1] for r in output]),
        "from_real": combine([v["from_real"] for v in by_code.values()]),
        "from_sim": combine([v["from_sim"] for v in by_code.values()]),
    }
    write(a.dest / f"{stem}.json", results)
    cases = {c: r[2] for c, r in zip(CODES, output, strict=True)}
    (a.dest / f"{stem}.js").write_text(
        f"const {stem}Cases="
        + json.dumps(cases, allow_nan=False, separators=(",", ":"))
        + ";\n",
        "utf8",
    )


if __name__ == "__main__":
    main()
