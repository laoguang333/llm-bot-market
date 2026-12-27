"""Run matched long markets. No global data or results are passed to a bot."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dividend_lab import DEFAULT, ROOT, digest, legacy_env

SCENARIO = ROOT / "scenarios/dividend-five.toml"

# Keep single-factor controls alongside the combined runs. All experiments
# keep the full market, clock settings and both sides of every transaction.
POLICY = {
    "baseline": [],
    "early": ["--cycle"],
    "earlyclosed": ["--harvest-pct", "100", "--rebate-pct", "100"],
    "cycle": ["--cycle"],
    "lottery": ["--succession", "lottery"],
    "merit": ["--succession", "merit"],
    "funded": ["--entry-cash", "3000"],
    "harvest": ["--harvest-pct", "50"],
    "rebate": ["--rebate-pct", "50"],
    "payout": ["--harvest-pct", "100"],
    "closed": ["--harvest-pct", "100", "--rebate-pct", "100"],
    "recycle": ["--entry-cash", "3000", "--harvest-pct", "50"],
    "combined": [
        "--succession",
        "merit",
        "--entry-cash",
        "3000",
        "--harvest-pct",
        "50",
    ],
    "adaptive": ["--cycle", "--learn-quotes", "both"],
    "maker": ["--cycle", "--learn-quotes", "maker"],
    "horizon": ["--cycle", "--learn-quotes", "horizon"],
    "reserve": ["--cycle", "--maker-reserve"],
    "paced": ["--cycle", "--pace-sales"],
    "pacelearn": ["--cycle", "--learn-quotes", "both", "--pace-sales"],
}


def growth_calendar(ticks, policy):
    if policy in ("early", "earlyclosed"):
        if ticks < 400:
            raise ValueError("Early plateau needs at least 400 ticks")
        return ticks // 4
    return ticks


def jobs(ticks, seed, stock, learners, policies, multiples):
    if not (100 <= ticks <= 600_000 and 4 <= learners <= 99_996 and learners % 4 == 0):
        raise ValueError("Invalid duration or ordinary population")
    if not 0 <= seed < 2**64:
        raise ValueError("Seed must be a u64")
    for policy in policies:
        horizon = growth_calendar(ticks, policy)
        extra = ["--growth-ticks", str(horizon)] if horizon != ticks else []
        for m in multiples:
            yield (
                f"{policy}-{m}x-{seed}",
                [
                    "--five",
                    "--threads",
                    "1",
                    "--ticks",
                    str(ticks),
                    "--learners",
                    str(learners),
                    "--seed",
                    str(seed),
                    "--balances",
                    "--growth",
                    f"{stock}={m}",
                    *extra,
                    *POLICY[policy],
                ],
            )


def execute(args):
    cpus = os.cpu_count() or 1
    if not 1 <= args.workers <= (max(1, cpus // 2) if os.name == "nt" else cpus):
        raise ValueError("Check the shared worker budget")
    if not args.exe.is_file():
        raise FileNotFoundError(args.exe)
    plan = [
        job
        for seed in args.seeds
        for job in jobs(
            args.ticks, seed, args.stock, args.learners, args.policies, args.multiples
        )
    ]
    if len(dict(plan)) != len(plan):
        raise ValueError("Duplicate runs")
    out = args.out.resolve()
    exe = args.exe.resolve()
    out.mkdir(parents=True)
    manifest = {
        "exe_sha256": digest(exe),
        "scenario_sha256": digest(SCENARIO),
        "workers": args.workers,
        "commands": dict(plan),
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf8", newline="\n"
    )

    def run(job):
        name, command = job
        started = time.monotonic()
        print("running", name, flush=True)
        subprocess.run([exe, *command, "--out", out / name], env=legacy_env(), cwd=ROOT, check=True)
        elapsed = time.monotonic() - started
        print("finished", name, round(elapsed, 1), flush=True)
        return name, elapsed

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        wall = dict(pool.map(run, plan))
    (out / "wall.json").write_text(json.dumps(wall, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--stock", default="S5")
    parser.add_argument("--seeds", nargs="+", type=int, required=True)
    parser.add_argument(
        "--multiples", nargs="+", type=int, choices=range(1, 11), default=[1, 10]
    )
    parser.add_argument("--policies", nargs="+", choices=POLICY, default=["baseline"])
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--ticks", type=int, default=240000)
    parser.add_argument("--learners", type=int, default=4000)
    execute(parser.parse_args())
