"""Additional worlds for rare two-centre retests only, without any parameter search."""

import argparse
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory

import numpy as np

from script.dividend.experiment.buy.chan import chan
from script.dividend.experiment.buy.measure import verify
from script.dividend.experiment.buy.plan import SHORT, WINDOW, allowed, freeze, schedule
from script.dividend.experiment.buy.runs import SEEDS, WORK, dispatch, folder, reference
from script.dividend.experiment.buy.source import check
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import NAMES, read_match, tick
from script.dividend.experiment.sell.results import digest, read, save_csv
from script.dividend.experiment.sell.study import reference as compact

EXTRA = tuple(range(SEEDS[-1] + 1, SEEDS[-1] + 9))


def signals(tape):
    events = {}
    for s, x in enumerate(tape):
        for width in (5, 20, 80):
            for p in chan(x, width):
                t = p["at_index"]
                if p["kind"] != "held" or not allowed(t) or not x[t, 4]:
                    continue
                entry = events.setdefault(
                    (t, s), {"stock": s, "t": t, "at": tick(t), "price": int(x[t, 3])}
                )
                tag = "held" + str(width)
                require(tag not in entry, "duplicate retest")
                entry[tag] = p
    return [events[k] for k in sorted(events)]


def check_original(seed):
    base = folder(seed)
    items = read(base / "events.json")
    expected = [
        {
            k: v
            for k, v in r.items()
            if k in ("t", "stock", "at", "price") or k.startswith("held")
        }
        for r in items
        if any(k.startswith("held") for k in r)
    ]
    tape = np.load(base / "tape.npy", mmap_mode="r")
    require(signals(tape) == expected, "different retest cohort")


def prepare(seed):
    base = folder(seed)
    base.mkdir(parents=True, exist_ok=True)
    ready = base / "ready.json"
    if ready.is_file():
        check(seed)
        return
    # Only our own new, bulky raw order logs live in this unique temporary
    # directory. Preserve the clock, all 5 trade tapes, source hashes and plan.
    with TemporaryDirectory(prefix="raw-", dir=base.resolve()) as scratch:
        src = dispatch(seed, WORK / "baseline.exe", "source", scratch=scratch)
        require(src.resolve().parent.parent == base.resolve(), "scratch parent")
        x = read_match(src, seed)
        summary = read(src / "summary.json")
        require(summary["accounts"] == 807, "population")
        np.save(base / "tape.npy", x)
        shutil.copy2(src / "summary.json", base / "source-summary.json")
        compact(reference(seed), src, summary["trades"])
        files = [
            base / n
            for n in ("tape.npy", "source-summary.json", "source.manifest.json")
        ]
        files.extend(reference(seed) / (s + ".bin") for s in NAMES)
        payload = {
            "seed": seed,
            "bars": digest(src / "bars.json"),
            "files": {str(f): digest(f) for f in files},
        }
        ready.write_text(json.dumps(payload, indent=2), encoding="utf8")


def run(seed):
    require(seed in EXTRA, "use the original runs for the first three markets")
    prepare(seed)
    base = folder(seed)
    x = np.load(base / "tape.npy", mmap_mode="r")
    events = signals(x)
    freeze(base / "events.json", events)
    cases = [schedule(seed, e)[2] for e in events]
    freeze(
        base / "held.json",
        {
            "seed": seed,
            "window": WINDOW,
            "horizon": SHORT,
            "reference": reference(seed).as_posix(),
            "cases": cases,
        },
    )
    print(seed, len(events), "confirmed retests", flush=True)
    dispatch(seed, WORK / "pulse.exe", "held")
    check(seed)
    measured = list(verify(seed, "held", x))
    require(len(measured) == len(events), "coverage")
    save_csv(base / "held-measures.csv", measured)
    print(seed, "verified", len(measured), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seeds", type=int, nargs="+", choices=EXTRA, default=EXTRA)
    p.add_argument("--workers", type=int, default=2)
    args = p.parse_args()
    limit = max(1, (os.cpu_count() or 1) // 2) if os.name == "nt" else len(EXTRA)
    require(
        0 < args.workers <= limit and len(set(args.seeds)) == len(args.seeds),
        "workers or repeated seed",
    )
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(run, args.seeds))
