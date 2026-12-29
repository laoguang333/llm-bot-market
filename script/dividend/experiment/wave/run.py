"""Run independent current-calendar reference and matched wave paths."""

import argparse
import hashlib
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path("runs/dividend-lab/wave")
BIN = Path("target/wave/release/dividend-lab.exe")


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def launch(job):
    seed, a = job
    base = ROOT / str(a.learners) / str(seed)
    base.mkdir(parents=True, exist_ok=True)
    dest = base / a.name
    plan = base / (a.name + ".json")
    if a.name == "source":
        with plan.open("x") as f:
            json.dump({"seed": seed, "through": a.days * 1200 - 121}, f)
    binary = a.binary
    cmd = [
        str(binary),
        "--five-world",
        "--threads",
        "1",
        "--audit",
        "--learners",
        str(a.learners),
        "--seed",
        str(seed),
        "--ticks",
        "600000",
        "--output",
        "legacy",
        "--wave-study",
        str(plan),
        "--out",
        str(dest),
    ]
    meta = {
        "binary": digest(binary),
        "command": cmd,
        "plan": digest(plan),
        "scenario": digest(Path("scenarios/dividend-five.toml")),
    }
    with (base / (a.name + ".manifest.json")).open("x") as f:
        json.dump(meta, f, indent=2)
    with (base / (a.name + ".log")).open("x") as f:
        subprocess.run(cmd, check=True, stdout=f, stderr=subprocess.STDOUT)
    v = json.loads((dest / "verified.json").read_text())
    if (
        v["seed"] != seed
        or v["accounts"] != a.learners + 7
        or digest(dest / "plan.json") != meta["plan"]
        or digest(binary) != meta["binary"]
    ):
        raise ValueError("run identity")
    print(v, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, default=BIN)
    p.add_argument("name")
    p.add_argument("start", type=int)
    p.add_argument("count", type=int)
    p.add_argument("--days", type=int, default=80)
    p.add_argument("--learners", type=int, default=800)
    p.add_argument("--jobs", type=int, default=6)
    args = p.parse_args()
    if not 1 <= args.jobs <= max(1, (os.cpu_count() or 1) // 2):
        p.error("worker budget")
    with ThreadPoolExecutor(args.jobs) as pool:
        list(
            pool.map(
                launch, [(s, args) for s in range(args.start, args.start + args.count)]
            )
        )
