"""Run a matched futures pair on CPU with the checked-in trained models."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/neural-futures"
MODEL = ROOT / "models/neural-futures-v1"


def pair(code, target, seed, cadence=1):
    budget = windows_build_budget() if os.name == "nt" else (os.cpu_count() or 1)
    stats = json.loads((DOC / "summary.json").read_text("utf8"))["products"][code]
    for filename, sha in stats["models"].items():
        if hashlib.sha256((MODEL / filename).read_bytes()).hexdigest() != sha:
            raise ValueError(f"model mismatch in {filename}")
    subprocess.run(
        [
            "cargo",
            "build",
            "--release",
            "-j",
            str(budget),
            "-p",
            "market",
            "--bin",
            "neural-market",
        ],
        cwd=ROOT,
        check=True,
    )
    exe = (
        ROOT
        / "target/release"
        / ("neural-market.exe" if os.name == "nt" else "neural-market")
    )
    jobs = [
        {
            "seed": seed,
            "target": target,
            "active": on,
            "cadence": cadence,
            "temperature": stats["temp"],
            "trace": True,
        }
        for on in (False, True)
    ]
    data = "".join(json.dumps(j) + "\n" for j in jobs)
    p = subprocess.run(
        [exe, MODEL, code], input=data, capture_output=True, text=True, check=False
    )
    if p.returncode:
        raise RuntimeError(p.stderr)
    return [json.loads(line) for line in p.stdout.splitlines()]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("product", choices=("v", "l", "pp", "p", "bu"))
    ap.add_argument(
        "target", type=int, help="positive to buy, negative to sell a long position"
    )
    ap.add_argument("--seed", type=int, default=62001)
    ap.add_argument(
        "--cadence", type=int, choices=range(1, 601), metavar="1..600", default=1
    )
    ap.add_argument(
        "--output", type=Path, help="optional new JSON file including both trajectories"
    )
    args = ap.parse_args()
    idle, active = pair(args.product, args.target, args.seed, args.cadence)
    if args.output:
        with args.output.open("x", encoding="utf8") as f:
            json.dump({"idle": idle, "active": active}, f, separators=(",", ":"))
    print(
        json.dumps(
            {
                "product": args.product,
                "target": args.target,
                "net": active["net"],
                "idle_range": idle["range"],
                "active_range": active["range"],
                "extra_range": active["range"] - idle["range"],
                "close_delta": active["close"] - idle["close"],
                "slip": active["slip"],
            },
            indent=2,
        )
    )
