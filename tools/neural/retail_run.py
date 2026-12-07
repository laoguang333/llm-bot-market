"""Run the frozen CPU simulation. A job forks one prefix into all nine cases."""

import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[2]
PLAN = tomllib.loads((ROOT / "docs/retail-v2-plan.toml").read_text("utf8"))
MODELS = ROOT / "models/retail-v2"
BIN = ROOT / "target/release" / ("retail-lab.exe" if os.name == "nt" else "retail-lab")


def build():
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    subprocess.run(
        [
            "cargo",
            "build",
            "--release",
            "-p",
            "market",
            "--bin",
            "retail-lab",
            "-j",
            str(budget),
        ],
        cwd=ROOT,
        check=True,
    )
    return budget


def simulate(code, jobs):
    p = subprocess.run(
        [BIN, MODELS, code],
        input="".join(json.dumps(j) + "\n" for j in jobs),
        capture_output=True,
        text=True,
        check=False,
    )
    if p.returncode:
        raise RuntimeError(p.stderr)
    lines = p.stdout.splitlines()
    for j, line in zip(jobs, lines, strict=True):
        d = json.loads(line)
        assert all(d["job"][k] == v for k, v in j.items())
        runs = dict(d["runs"])
        assert list(runs) == PLAN["cases"] and len(d["pre"]) == 30
        for case, b in runs.items():
            assert len(b) == 70 and all(r["whale"] == 0 for r in b[10:])
            assert all(
                r["v"] == abs(r["whale"]) + sum(r["open"]) + sum(r["close"]) for r in b
            )
            if case.endswith("idle"):
                assert all(r["whale"] == 0 for r in b)
            if case in ("up", "down"):
                assert b[:9] == runs["idle"][:9]
            if case == "breakout":
                assert b[:8] == runs["idle"][:8]
    return lines


def study(dest, stage):
    workers = min(build(), 5)
    dest.mkdir(parents=True, exist_ok=False)
    first, last = PLAN[stage]
    jobs = [
        {"seed": s, "variant": v, "guards": g, "loss_only": l}
        for s in range(first, last + 1)
        for v, g, l in [(v, False, False) for v in PLAN["features"]]
        + [("full", True, False), ("full", False, True)]
    ]
    if stage == "stop_check":
        jobs = [
            {"seed": s, "variant": "full", "protection": p}
            for s in range(first, last + 1)
            for p in (0, 5, 10, 25, 100)
        ]

    def run(code):
        with gzip.open(
            dest / (code + ".jsonl.gz"), "wt", encoding="utf8", compresslevel=3
        ) as f:
            for k in range(0, len(jobs), 8):
                f.writelines(line + "\n" for line in simulate(code, jobs[k : k + 8]))
        print(code, len(jobs), flush=True)

    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(run, PLAN["products"]))
    meta = {
        "plan": PLAN,
        "stage": stage,
        "workers": workers,
        "seconds": round(time.perf_counter() - start, 2),
        "jobs": len(jobs) * len(PLAN["products"]),
        "models": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in MODELS.iterdir()
        },
    }
    (dest / "run.json").write_text(json.dumps(meta, indent=2) + "\n", "utf8")
    print(meta["seconds"], flush=True)


if __name__ == "__main__":
    study(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "evaluation")
