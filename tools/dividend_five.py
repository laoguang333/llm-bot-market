"""Run reproducible, isolated five-stock markets and reconcile the saved evidence."""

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
ARMS = {
    "base": (),
    "blind": ("--ignore-pairs",),
    "none": ("--no-pairs",),
    "fixed": ("--fixed-roster",),
    "entry": ("--entry-risk",),
    "flat": ("--flat-centers",),
    "quotes": ("--legacy-quotes",),
    "original": ("--confirm-pct", "0"),
    "all": ("--confirm-pct", "100"),
    "slow": ("--short-trend-pct", "0"),
    "fast": ("--short-trend-pct", "100"),
    "custody": ("--unwind-pct", "0"),
    "trim": ("--unwind-pct", "100"),
}
# Keep the published 13-arm study reproducible when trying new controls.
OPTIONS = {
    **ARMS,
    "learn": ("--learn-quotes", "both"),
    "learn-maker": ("--learn-quotes", "maker"),
    "learn-spread": ("--learn-quotes", "spread"),
}


def jobs(plan, seeds=None, arms=None):
    if seeds is None:
        seeds = {
            "single": [552001],
            "study": range(553101, 553107),
            "long": range(554101, 554107),
            "smoke": [552001],
        }[plan]
    if arms is None:
        arms = list(ARMS) if plan == "study" else ["base"]
    return [(seed, arm) for seed in seeds for arm in arms]


def execute(args):
    runs = jobs(args.plan, args.seeds, args.arms)
    if not args.exe.is_file():
        raise FileNotFoundError(
            "Build with cargo build --locked --release -p cli --bin dividend-lab"
        )
    if os.name == "nt" and args.workers * args.threads > max(
        (os.cpu_count() or 1) // 2, 1
    ):
        raise ValueError("Together the workers exceed the Windows half-core limit")
    if (
        args.workers < 1
        or args.threads < 1
        or len(set(runs)) != len(runs)
        or any(not 0 <= s < 2**64 for s, _ in runs)
    ):
        raise ValueError("Use positive worker counts, u64 seeds and unique experiments")
    ticks = (
        args.ticks
        if args.ticks is not None
        else {"long": 15000, "smoke": 1200}.get(args.plan, 6000)
    )
    count = (
        args.learners
        if args.learners is not None
        else (200 if args.plan == "smoke" else 4000)
    )
    if not (1 <= ticks <= 600000 and 4 <= count <= 99996 and count % 4 == 0):
        raise ValueError(
            "Invalid duration or population (ordinary count must be a multiple of 4)"
        )
    args.out.mkdir(parents=True)
    common = [
        "--five",
        "--ticks",
        str(ticks),
        "--learners",
        str(count),
        "--threads",
        str(args.threads),
    ]
    if args.audit:
        common.append("--audit")
    if args.balances:
        common.append("--balances")
    commands = {
        f"{arm}-{seed}": [*common, "--seed", str(seed), *OPTIONS[arm]]
        for seed, arm in runs
    }
    manifest = {
        "exe_sha256": digest(args.exe),
        "scenario_sha256": digest(SCENARIO),
        "workers": args.workers,
        "plan": args.plan,
        "commands": commands,
    }
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf8"
    )

    def run(job):
        name, flags = job
        cmd = [str(args.exe), *flags, "--out", str(args.out / name)]
        start = time.perf_counter()
        subprocess.run(cmd, env=legacy_env(), cwd=ROOT, check=True)
        return name, time.perf_counter() - start

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        times = dict(pool.map(run, commands.items()))
    (args.out / "wall.json").write_text(json.dumps(times, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new batch directory, or saved one with --report-only",
    )
    parser.add_argument(
        "--plan", choices=["single", "smoke", "study", "long"], default="single"
    )
    parser.add_argument("--seeds", nargs="+", type=int)
    parser.add_argument("--arms", choices=OPTIONS, nargs="+")
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--ticks", type=int)
    parser.add_argument("--learners", type=int)
    parser.add_argument("--exe", type=Path, default=DEFAULT)
    parser.add_argument(
        "--balances",
        action="store_true",
        help="sample each style's available cash and inventory every 50 ticks",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="detailed per-account settlement, role and timing audits",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="reconcile the saved account ledgers, fills and operator transitions offline",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="recheck and regenerate this directory's offline reports",
    )
    args = parser.parse_args()
    if args.report_only and args.audit:
        parser.error(
            "--audit runs inside the engine. Use --report-only --verify for saved runs."
        )
    args.out = args.out.resolve()
    args.exe = args.exe.resolve()
    if not args.report_only:
        execute(args)
    from dividend_five_report import summarize

    summarize(args.out, verify=args.verify or args.audit)


if __name__ == "__main__":
    main()
