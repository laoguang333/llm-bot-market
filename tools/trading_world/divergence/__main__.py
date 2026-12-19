"""Collect idle simulation paths, optionally with separate diagnostic forks."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.build_release import windows_build_budget
from tools.trading_world.liquidity.__main__ import build
from tools.trading_world.scenario import CODES, EXECUTIONS, ROOT, Scenario

TEST = "retail::world::player::divergence::study"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--seed", type=int, default=420001)
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--execution", choices=EXECUTIONS, default="curve")
    parser.add_argument("--audit", action="store_true")
    extra = parser.add_mutually_exclusive_group()
    extra.add_argument(
        "--recheck",
        type=Path,
        help="replay idle signals to inspect remaining positions",
    )
    extra.add_argument(
        "--forks", type=Path, help="directory of idle paths for same-state trials"
    )
    args = parser.parse_args()
    if min(args.seeds, args.workers) < 1 or len(set(args.codes)) != len(args.codes):
        parser.error("use positive counts and distinct products")
    if args.forks or args.recheck:
        from .events import load, trials

    cpus = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    workers = min(args.workers, cpus)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    seeds = range(args.seed, args.seed + args.seeds)
    groups = min(
        args.seeds,
        max(
            (workers + len(args.codes) - 1) // len(args.codes), (args.seeds + 31) // 32
        ),
    )
    batches = [(code, seeds[i::groups]) for i in range(groups) for code in args.codes]
    paths = [out / f"{code}-{seed}.json" for code in args.codes for seed in seeds]
    if any(path.exists() for path in paths) or (out / "run.json").exists():
        parser.error("use a new output directory for each experiment")
    binary = build()

    def run(batch):
        code, subset = batch
        games = []
        for seed in subset:
            job = Scenario(code, seed, "parent", args.execution, True).job(args.audit)
            arms = trials(args.forks, code, job) if args.forks else []
            if args.audit:
                arms = [{"at": 13, "block": "none", "duration": 0, "follow": 18}, *arms]
            reviews = []
            if args.recheck:
                tape, _ = load(args.recheck, code, job)
                t = tape.rallies()
                reviews = t[tape.classify(t) == 0].tolist()
            games.append({"job": job, "trials": arms, "reviews": reviews})
        path = Path(tmp) / f"{code}-{subset.start}.json"
        payload = {"root": str(ROOT), "out": str(out), "code": code, "games": games}
        path.write_text(json.dumps(payload), "utf8")
        subprocess.run(
            [binary, "--ignored", "--exact", TEST, "--nocapture"],
            cwd=ROOT,
            env={**os.environ, "DIVERGENCE_JOB": str(path)},
            check=True,
        )
        print(f"{code} · {len(games)} games from {subset.start} complete", flush=True)

    with tempfile.TemporaryDirectory(prefix="divergence-") as tmp:
        if os.name == "nt":
            binary = shutil.copy2(binary, tmp)
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(run, batches))
    if not all(path.is_file() for path in paths):
        raise RuntimeError("missing market in output")
    info = {k: v for k, v in vars(args).items() if k not in {"workers", "out"}}
    info["forks"] = args.forks is not None
    info["recheck"] = args.recheck is not None
    (out / "run.json").write_text(json.dumps(info, indent=2) + "\n", "utf8")


if __name__ == "__main__":
    main()
