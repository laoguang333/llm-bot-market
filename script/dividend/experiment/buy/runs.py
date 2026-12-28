"""Independent five-stock replays. No orders outside the local audit simulator."""

import argparse
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.experiment.sell.results import digest, read

ORIGINAL = 569999045
SEEDS = (ORIGINAL, ORIGINAL + 1, ORIGINAL + 2)
WORK = ROOT / "buy-study"
DEST = Path("docs/dividend/research/buy-study")


def folder(seed):
    return WORK / str(seed)


def reference(seed):
    return (
        ROOT / "sell-study/reference"
        if seed == ORIGINAL
        else folder(seed) / "reference"
    )


def dispatch(seed, binary, name, *, scratch=None):
    base = folder(seed)
    base.mkdir(exist_ok=True, parents=True)
    require(
        scratch is None or name == "source", "scratch is only for fresh reference logs"
    )
    path = (base if scratch is None else Path(scratch)) / name
    source = name in {"source", "motive"}
    plan = base / (name + ".json")
    manifest = base / (name + ".manifest.json")
    # These references use the V4 open clock. Retain the original command
    # when reopening an existing manifest created before the preset changed.
    previous = read(manifest) if path.exists() and manifest.is_file() else None
    pinned = source and (not previous or "--sessions" in previous["command"])
    command = [
        str(binary),
        "--five-world",
        *(["--sessions", "1200:240:70"] if pinned else []),
        "--learners",
        "800",
        "--threads",
        "1",
        "--seed",
        str(seed),
        "--audit",
        "--fund-size",
        "30",
        "--fund-rotation",
        "0",
        "--ticks",
        "600000",
        "--output",
        "legacy",
        "--out",
        str(path),
    ]
    if source:
        require(seed != ORIGINAL, "use original sealed match")
        command.extend(
            [
                "--motive-audit" if name == "motive" else "--liquidity-audit",
                "--fund-intent",
            ]
        )
    else:
        command.extend(["--buy-study", str(plan)])
    metadata = {
        "binary": digest(binary),
        "plan": None if source else digest(plan),
        "command": command,
    }
    done = path / ("summary.json" if source else "verified.json")
    if path.exists():
        require(
            done.is_file() and previous == metadata,
            f"incomplete or different {path}",
        )
    else:
        manifest.write_text(json.dumps(metadata, indent=2), encoding="utf8")
        print("start", path, flush=True)
        with (base / (name + ".log")).open("w", encoding="utf8") as log:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
    require(
        read(done)["seed"] == seed and digest(binary) == metadata["binary"],
        "run identity",
    )
    if not source:
        require(digest(path / "plan.json") == metadata["plan"], "changed plan")
    return path


def launch(jobs, workers, binary, kind):
    limit = max(1, (os.cpu_count() or 1) // 2) if os.name == "nt" else 10
    require(0 < workers <= limit, "worker budget")
    WORK.mkdir(parents=True, exist_ok=True)
    frozen = WORK / (kind + ".exe")
    if not frozen.exists():
        shutil.copy2(binary, frozen)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for task in as_completed(
            [pool.submit(dispatch, seed, frozen, name) for seed, name in jobs]
        ):
            print("complete", task.result(), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--sources", action="store_true")
    modes.add_argument("--motives", action="store_true")
    p.add_argument("--seeds", nargs="+", type=int, choices=SEEDS, default=SEEDS)
    p.add_argument("--jobs", nargs="+", default=["part*", "long"])
    p.add_argument("--workers", type=int, default=2)
    args = p.parse_args()
    if args.motives:
        launch(
            [(seed, "motive") for seed in args.seeds if seed != ORIGINAL],
            args.workers,
            ROOT / "center-study/motive.exe",
            "motive",
        )
    elif args.sources:
        launch(
            [(seed, "source") for seed in args.seeds if seed != ORIGINAL],
            args.workers,
            Path("target/release/dividend-lab.exe"),
            "baseline",
        )
    else:
        jobs = [
            (seed, f.stem)
            for seed in args.seeds
            for pattern in args.jobs
            for f in sorted(folder(seed).glob(pattern + ".json"))
            if not f.name.endswith(".manifest.json")
        ]
        require(jobs and len(jobs) == len(set(jobs)), "specify unique plans")
        launch(
            jobs,
            args.workers,
            Path("target/dividend-branch-audit/release/dividend-lab.exe"),
            "pulse",
        )
