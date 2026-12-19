"""Repeatable behavioral market studies using the local production desk."""

import argparse
import json
import os
import subprocess
from itertools import chain
from pathlib import Path
from time import perf_counter

from tools.build_release import windows_build_budget

from ..batches import dispatch
from ..bench import worker
from ..scenario import BIN, CODES, EXECUTIONS, MODES, OPERATORS, ROOT, Scenario


def probe_slots(count, seconds, minutes=480):
    """Sample the same minutes with room to enter, hold and flatten."""
    start = min(23, max(1, minutes // 20))
    width = max(1, minutes - start - min(8, max(2, minutes // 60)))
    if not 0 <= count <= width:
        raise ValueError("choose fewer probe minutes for this time horizon")
    return [
        (start + i * width // count) * 120 + s * 2
        for i in range(count)
        for s in sorted(set(seconds))
    ]


def run_block(binary, args, code, seeds):
    probes = probe_slots(args.probe_count, args.seconds, args.minutes)
    crowds = {"on": [True], "off": [False], "both": [False, True]}[args.crowd]
    with worker(binary, "behavior", Scenario(code)) as (_, request):
        for seed in seeds:
            s = Scenario(code, seed, args.mode, args.execution)
            config = {
                "job": s.job(args.audit),
                "minutes": args.minutes,
                "operators": [] if args.probes_only else args.operators,
                "crowds": crowds,
                "probes": probes,
                "trace": args.trace,
                "pairs": args.pairs,
                "anchor": args.anchor,
                "handover": args.handover,
            }
            if probes:
                config["probe_lots"] = args.probe_lots
            if args.alignment:
                config["alignment"] = True
            (raw,) = request(config)
            record = json.loads(raw)
            if (
                record["job"]["seed"] != seed
                or record["code"] != code
                or len(record["rows"]) != len(crowds) * len(config["operators"])
                or (probes and record.get("probe_lots") != args.probe_lots)
                or len(record["effects"]) != len(crowds) * len(probes) * 6
            ):
                raise RuntimeError(f"incomplete trial {code}-{seed}")
            dest = args.out / f"{code}-{seed}.json"
            dest.write_bytes(raw)
            print(
                f"{code}-{seed}  {len(record['rows'])} runs  {len(record['effects'])} probes",
                flush=True,
            )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--seed", type=int, default=310001)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--mode", choices=MODES, default="parent")
    p.add_argument("--execution", choices=EXECUTIONS, default="curve")
    p.add_argument("--minutes", type=int, default=480)
    p.add_argument(
        "--operators",
        choices=OPERATORS,
        nargs="+",
        default=OPERATORS,
        help="manual is the no-operator control",
    )
    p.add_argument("--crowd", choices=["both", "on", "off"], default="both")
    p.add_argument(
        "--probe-count",
        type=int,
        default=0,
        help="Number of minutes sampled for clocked pressure tests",
    )
    p.add_argument(
        "--probe-lots",
        type=int,
        default=500,
        help="Attempt between 1 and 500 contracts during each timed intervention",
    )
    p.add_argument("--seconds", type=int, nargs="+", default=[0, 50])
    p.add_argument("--probes-only", action="store_true")
    p.add_argument(
        "--alignment",
        action="store_true",
        help="Isolate simultaneous, shifted and staggered ordinary price references; includes no-operator midprice paths",
    )
    p.add_argument(
        "--pairs",
        type=int,
        default=0,
        help="Up to this many matched entry forks for wait and ambush",
    )
    p.add_argument(
        "--anchor",
        choices=("normal", "live", "close", "aligned", "shifted", "staggered"),
        default="normal",
        help="Stress only ordinary limit pricing after warm-up",
    )
    p.add_argument(
        "--trace", action="store_true", help="Include ten-second bars, orders and fills"
    )
    p.add_argument(
        "--handover",
        action="store_true",
        help="Diagnostic only. Change account policy only at the opening",
    )
    p.add_argument("--audit", action="store_true")
    p.add_argument("--no-build", action="store_true")
    args = p.parse_args(argv)
    if not (
        args.count >= 1
        and args.workers >= 1
        and 1 <= args.seed <= 2**31 - args.count
        and 5 <= args.minutes <= 480
    ):
        p.error("invalid seed, count, workers or minutes")
    if len(set(args.codes)) != len(args.codes) or len(set(args.operators)) != len(
        args.operators
    ):
        p.error("duplicate operator or code")
    if args.probes_only and (args.pairs or args.trace):
        p.error("pairs and trade traces need at least one session outside the probes")
    if not args.probe_count and args.probe_lots != 500:
        p.error("use --probe-count to request pressure trials with --probe-lots")
    if args.alignment and (
        not args.probes_only or args.minutes != 480 or args.handover
    ):
        p.error("use --alignment with --probes-only in a complete, preheated session")
    if args.pairs and args.anchor in ("aligned", "shifted", "staggered"):
        p.error("matched entry forks require the default quote clock")
    if not 1 <= args.probe_lots <= 500:
        p.error("choose from 1 to 500 probe lots")
    if not 0 <= args.pairs <= 60 or (args.probe_count and args.anchor != "normal"):
        p.error("use up to 60 pairs and the normal anchor for clock probes")
    if (
        not 0 <= args.probe_count * len(set(args.seconds)) <= 192
        or not all(0 <= s < 60 for s in args.seconds)
        or (args.probes_only and not args.probe_count)
    ):
        p.error("use seconds 0..59 and at most 192 probe slots")
    try:
        probe_slots(args.probe_count, args.seconds, args.minutes)
    except ValueError as exc:
        p.error(str(exc))
    if args.out.exists() and any(args.out.glob("*.json")):
        p.error("choose a new output directory to keep runs separate")
    args.out.mkdir(parents=True, exist_ok=True)
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    if not args.no_build:
        subprocess.run(
            [
                "cargo",
                "build",
                "--locked",
                "--release",
                "-j",
                str(budget),
                "-p",
                "market",
                "--bin",
                "retail-lab",
            ],
            check=True,
            cwd=ROOT,
            env={**os.environ, "RUSTC_WRAPPER": ""},
        )
    n = min(budget, args.workers)

    # Each process loads one product once. Never share mutable model state.
    def block(jobs):
        code, seed = next(jobs)
        run_block(BIN, args, code, chain((seed,), (i for _, i in jobs)))

    jobs = [
        (code, seed)
        for code in args.codes
        for seed in range(args.seed, args.seed + args.count)
    ]
    start = perf_counter()
    dispatch(jobs, n, block)
    print(f"{args.out}  {min(n, len(jobs))} workers  {perf_counter() - start:.2f}s")
