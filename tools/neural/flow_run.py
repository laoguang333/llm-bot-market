"""Run isolated research arms without changing the original two-line market."""

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from resilience_run import BIN, CODES, run, spec, windows_build_budget

MAKERS = {"makers_per_4000": 2}
BUDGET = {"budget_pct": 100}
FITTED = {"exit": "fitted"}
PRIOR = {"exit": "behavioral"}
ARMS = {
    "base": {},
    "fixed": {**MAKERS, "constant_risk": True},
    "maker": MAKERS,
    "finite": BUDGET,
    "fitted": FITTED,
    "prior": PRIOR,
    "learn": {**MAKERS, **BUDGET, **FITTED},
    "mix": {**MAKERS, **BUDGET, **PRIOR},
    "private": {**BUDGET, **PRIOR},
    "split": {**BUDGET, **PRIOR, "split_check": True},
    "heavy": {"makers_per_4000": 6, **BUDGET, **PRIOR},
}
STAGES = {
    "probe": (["p", "v", "pp"], range(95501, 95503)),
    "trial": (CODES, range(95601, 95609)),
}


def settings(code, arm, seed, prefix, stage):
    params = spec(code, "lines", seed, prefix)
    if arm != "base":
        plan = ARMS[arm].copy()
        if plan.get("makers_per_4000") and stage != "probe":
            plan["stagger"] = True
        params["acceptance"]["resilience"]["flow"] = plan
    return params


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("stage", choices=STAGES)
    p.add_argument("arms", choices=ARMS, nargs="+")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--binary", type=Path, default=BIN)
    args = p.parse_args()
    if len(set(args.arms)) != len(args.arms):
        p.error("duplicate arm")
    return args


def main():
    args = arguments()
    args.folder.mkdir(parents=True, exist_ok=True)
    codes, seeds = STAGES[args.stage]
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    workers = min(budget, args.workers)
    start = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        pending = []
        for k, seed in enumerate(seeds):
            for arm in args.arms:
                for code in codes:
                    job = settings(code, arm, seed, 1 + k % 4, args.stage)
                    pending.append(
                        pool.submit(
                            run, args.folder, code, False, [(arm, job)], args.binary
                        )
                    )
        for task in pending:
            task.result()
    print(
        "Release",
        args.stage,
        len(pending),
        workers,
        round(time.monotonic() - start, 2),
        "s",
    )


if __name__ == "__main__":
    main()
