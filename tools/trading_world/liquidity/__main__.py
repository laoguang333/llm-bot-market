"""Fork matched player orders in the release test binary and record the book."""

import argparse
import concurrent.futures
import json
import os
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

from tools.build_release import windows_build_budget
from tools.trading_world.scenario import CODES, EXECUTIONS, MODES, ROOT, Scenario

TEST = "retail::world::player::liquidity::liquidity_study"
ARM = [
    {"name": "ioc50", "qty": 50, "slip": 5},
    {"name": "ioc100", "qty": 100, "slip": 5},
    {"name": "ioc500", "qty": 500, "slip": 5, "exit": True},
    {"name": "ioc5000", "qty": 5000, "slip": 5},
    {"name": "wide500", "qty": 500, "slip": 50},
    {"name": "wide5000", "qty": 5000, "slip": 50, "exit": True},
    {"name": "rest500", "qty": 500, "slip": 5, "rest": True, "exit": True},
    {"name": "rest5000", "qty": 5000, "slip": 5, "rest": True},
    {"name": "pace500", "qty": 500, "slip": 5, "duration": 20, "exit": True},
    {"name": "pace2000", "qty": 2000, "slip": 5, "duration": 120, "exit": True},
    {"name": "pace5000", "qty": 5000, "slip": 5, "duration": 120, "exit": True},
    {"name": "rush5000", "qty": 5000, "slip": 5, "duration": 20, "exit": True},
]
FOLLOW = [
    1,
    2,
    3,
    4,
    6,
    10,
    20,
    21,
    24,
    30,
    40,
    60,
    120,
    121,
    130,
    140,
    180,
    240,
    360,
    600,
    720,
]

PROBE = [
    {"name": "ioc1", "qty": 1, "slip": 5},
    {"name": "touch", "qty": 5000, "slip": 0},
    {"name": "one", "qty": 5000, "slip": 1},
    {"name": "ten", "qty": 5000, "slip": 10},
    {"name": "twenty", "qty": 5000, "slip": 20},
    {
        "name": "fixed500",
        "qty": 500,
        "slip": 5,
        "duration": 20,
        "fixed": True,
        "exit": True,
    },
    {
        "name": "retry500",
        "qty": 500,
        "slip": 5,
        "duration": 20,
        "urgent": True,
        "exit": True,
    },
    {
        "name": "retry_fixed",
        "qty": 500,
        "slip": 5,
        "duration": 20,
        "fixed": True,
        "urgent": True,
        "exit": True,
    },
    *[
        a
        for a in ARM
        if a["name"]
        in {"ioc500", "ioc5000", "wide5000", "pace500", "rest500", "pace2000"}
    ],
    *[
        dict(a, name=f"{a['name']}_wait{ticks}", wait=ticks, exit=False)
        for a in ARM
        if a["name"] in {"ioc500", "wide5000", "pace500"}
        for ticks in (4, 10)
    ],
]


def starts(seed, count):
    """Opening reported separately. Never select a time using future prices."""
    rng = random.Random(seed + 480)
    stride = 480 * 120 // count
    return [0] + [
        i * stride + rng.randrange(120, stride - max(FOLLOW)) for i in range(count)
    ]


def build():
    command = [
        "cargo",
        "test",
        "--locked",
        "--offline",
        "--release",
        "-p",
        "market",
        "--bin",
        "retail-lab",
        "--no-run",
        "--message-format=json-render-diagnostics",
    ]
    build = subprocess.run(
        command,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        check=True,
        env={**os.environ, "RUSTC_WRAPPER": ""},
    )
    for line in build.stdout.splitlines():
        item = json.loads(line)
        if item.get("executable") and item["target"]["name"] == "retail-lab":
            return item["executable"]
    raise RuntimeError("missing release test harness")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--mode", choices=MODES, default="parent")
    p.add_argument("--execution", choices=EXECUTIONS, default=Scenario.execution)
    p.add_argument("--seed", type=int, default=111001)
    p.add_argument("--seeds", type=int, default=20)
    p.add_argument("--points", type=int, default=24)
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--audit", action="store_true")
    p.add_argument(
        "--elastic-refill",
        action="store_true",
        help="Research only: reduce the display delay at favorable trade prices",
    )
    suite = p.add_mutually_exclusive_group()
    suite.add_argument(
        "--probe",
        action="store_true",
        help="Include targeted background refill delays and fixed limit tests",
    )
    suite.add_argument(
        "--mechanisms",
        action="store_true",
        help="Pair ordinary policies and freeze the idle case tape at minute boundaries",
    )
    suite.add_argument(
        "--phase",
        action="store_true",
        help="Move an order within the same minute while holding the other conditions fixed",
    )
    suite.add_argument(
        "--components",
        action="store_true",
        help="Compare layers, marginal willingness and refill from the same 30m openings",
    )
    p.add_argument(
        "--arms", nargs="+", choices=sorted({a["name"] for a in ARM + PROBE})
    )
    args = p.parse_args()
    if not (1 <= args.points <= 60 and args.seeds > 0 and args.workers > 0):
        p.error("use 1..60 times per market and positive seed/worker counts")
    if len(set(args.codes)) != len(args.codes):
        p.error("each product can have only one writer")
    if args.elastic_refill and (
        args.execution != "curve" or args.components or args.mechanisms
    ):
        p.error("--elastic-refill needs --execution curve without mechanism switches")
    cpus = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    binary = build()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    seeds = range(args.seed, args.seed + args.seeds)
    arms = [
        a
        for a in (PROBE if args.probe else ARM)
        if not args.arms or a["name"] in args.arms
    ]
    if args.components and args.execution != "tasks":
        p.error("--components uses the original tasks world as the shared prefix")
    if args.mechanisms or args.components:
        arms = [a for a in arms if a["name"] in {"ioc500", "pace500", "pace2000"}]
    if args.phase:
        arms = [
            dict(a, exit=False) for a in arms if a["name"] in {"pace500", "pace2000"}
        ]
    if args.arms and len(arms) != len(set(args.arms)):
        p.error("selected arm is outside this suite")

    def run(code):
        cases = [
            {
                "job": Scenario(code, seed, args.mode, args.execution).job(args.audit),
                "at": starts(seed, args.points),
            }
            for seed in seeds
        ]
        if args.mechanisms:
            for case in cases:
                case["at"] = [t // 120 * 120 for t in case["at"] if t]
        if args.components:
            for case in cases:
                case["at"] = list(range(0, 480 * 120, 30 * 120))
        follow = FOLLOW
        if args.phase:
            for case in cases:
                case["at"] = [
                    t // 120 * 120 + j
                    for t in case["at"]
                    if t
                    for j in (0, 1, 10, 19, 20, 40, 60, 80, 99, 100, 110, 119)
                ]
            follow = [1, 2, 20, 40, 60, 120, 140, 240]
        job = out / f"{code}.json"
        job.write_text(
            json.dumps(
                {
                    "root": str(ROOT),
                    "out": str(out),
                    "code": code,
                    "cases": cases,
                    "arms": arms,
                    "follow": follow,
                    "mechanisms": args.mechanisms or args.components,
                    "components": args.components,
                    "elastic_refill": args.elastic_refill,
                },
                indent=2,
            )
            + "\n",
            "utf8",
        )
        subprocess.run(
            [binary, "--ignored", "--exact", TEST, "--nocapture"],
            cwd=ROOT,
            env={**os.environ, "LIQUIDITY_JOB": str(job)},
            check=True,
        )
        for seed in seeds:
            if not (out / f"{code}-{seed}.jsonl").is_file():
                raise RuntimeError("test harness did not emit the requested market")

    # Keep a running Windows experiment from locking Cargo's output when a
    # second version is compiled for comparison.
    with tempfile.TemporaryDirectory(prefix="retail-liquidity-") as tmp:
        if os.name == "nt":
            binary = shutil.copy2(binary, tmp)
        with concurrent.futures.ThreadPoolExecutor(min(cpus, args.workers)) as pool:
            list(pool.map(run, args.codes))


if __name__ == "__main__":
    main()
