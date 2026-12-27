"""Reproduce a named batch of single-threaded five-stock market runs."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dividend_lab import legacy_env
from dividend_market_tapes import VIEW, load, require, sha

BATCHES = (
    "attribution",
    "rights",
    "trailing",
    "waves",
    "replication",
    "confirmation",
    "waves-check",
    "joint",
    "recruit",
    "inflow",
    "withdraw90",
    "refund100",
    "both90",
)


def rolling(seeds):
    return {
        f"{policy}-{multiple}x-{seed}": [
            "--five",
            "--threads",
            "1",
            "--ticks",
            "600000",
            "--learners",
            "4000",
            "--seed",
            str(seed),
            "--balances",
            "--growth",
            f"S5={multiple}",
            "--cycle",
            "--profit-study",
            "--rights",
            f"60:{tenure}",
            "--rights-window",
            "12000",
        ]
        for seed in seeds
        for multiple in (10, 1)
        for policy, tenure in [("rolling", 12000), ("fixed", 0)]
    }


def original():
    base = load(VIEW / "cycle" / "batches.json")
    existing = {k: c for b in base.values() for k, c in b["commands"].items()}
    campaigns = [
        "baseline-10x-601501",
        "baseline-10x-601001",
        "closed-10x-601501",
        "baseline-10x-603001",
        "baseline-10x-603002",
    ]
    return {
        k: existing[k]
        + (["--cycle"] if k.startswith("baseline") else [])
        + ["--profit-study"]
        for k in campaigns
    }


def commands(batch):
    if batch == "attribution":
        return original()
    if batch == "rights":
        return rolling([601501])
    if batch == "trailing":
        return {
            k.replace("rolling-", "trailing-"): [*v, "--trail-pct", "40"]
            for k, v in rolling([601501]).items()
            if k.startswith("rolling-")
        }
    if batch in {"joint", "recruit", "inflow", "withdraw90", "refund100", "both90"}:
        # Each adjacent pair changes one rule. For swing 1x the wave term is
        # zero, so reuse the existing trailing 1x control.
        plans = {
            "joint": {"swing": []},
            "withdraw90": {"withdraw90": ["--harvest-pct", "90"]},
            "refund100": {"refund100": ["--rebate-pct", "100"]},
            "both90": {"both90": ["--harvest-pct", "90", "--rebate-pct", "100"]},
            "recruit": {
                "draw": ["--succession", "lottery"],
                "selection": ["--succession", "merit"],
            },
            "inflow": {"inflow": ["--succession", "merit", "--entry-cash", "3000"]},
        }
        return {
            k.replace("trailing-", policy + "-"): [*v, "--growth-waves", *extra]
            for k, v in commands("trailing").items()
            for policy, extra in plans[batch].items()
            if policy != "swing" or "-10x-" in k
        }
    if batch == "replication":
        return rolling([603001])
    if batch == "confirmation":
        return rolling([603002])
    if batch in ("waves", "waves-check"):
        seeds = [601501] if batch == "waves" else [603001, 603002]
        # The 1x control has zero lift for either shape. Reuse it.
        return {
            k.replace("rolling-", "waves-"): [*v, "--growth-waves"]
            for k, v in rolling(seeds).items()
            if k.startswith("rolling-10x-")
        }
    raise ValueError(batch)


def run(binary, out, batch, jobs):
    plan = commands(batch)
    require(
        1 <= jobs <= len(plan),
        "workers must be positive and no greater than the number of runs",
    )
    if os.name == "nt":
        require(
            jobs <= max(1, (os.cpu_count() or 1) // 2), "too many workers on Windows"
        )
    target = out / batch
    target.mkdir(exist_ok=False, parents=True)
    exe = target / binary.name
    shutil.copy2(binary, exe)
    manifest = {
        "exe_sha256": sha(exe),
        "scenario_sha256": sha(Path("scenarios/dividend-five.toml")),
        "commands": plan,
        "workers": jobs,
    }

    def save():
        tmp = target / "writing.json"
        tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
        tmp.replace(target / "manifest.json")

    save()

    def one(key, argv):
        start = time.perf_counter()
        with (target / (key + ".log")).open("wb") as f:
            result = subprocess.run(
                [exe.resolve(), *argv, "--out", target / key],
                env=legacy_env(),
                stdout=f,
                stderr=subprocess.STDOUT,
                check=False,
            )
        dt = time.perf_counter() - start
        (target / (key + ".wall.json")).write_text(
            json.dumps({"seconds": dt, "code": result.returncode}), encoding="utf8"
        )
        result.check_returncode()
        return key, dt

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = [pool.submit(one, k, args) for k, args in plan.items()]
        for r in as_completed(pending):
            key, seconds = r.result()
            manifest.setdefault("wall_seconds", {})[key] = seconds
            save()
            print(key, round(seconds, 2), "s", flush=True)
    print("Completed", batch, len(plan), "markets", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--batch",
        choices=BATCHES,
        required=True,
    )
    p.add_argument("--exe", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--jobs", type=int, default=1)
    args = p.parse_args()
    run(args.exe, args.out, args.batch, args.jobs)


if __name__ == "__main__":
    main()
