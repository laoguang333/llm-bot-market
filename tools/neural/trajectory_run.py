"""Reproduce a four-clock market comparison or export a small interactive replay.

Examples (from the repository root, after preparing the two case libraries):
    python -B tools/neural/trajectory_run.py demo --code p --seed 107001
    python -B tools/neural/trajectory_run.py replay --code p --seed 107001
    python -B tools/neural/trajectory_run.py study paired probe pure stress diagnostics view
    python -B tools/neural/trajectory_run.py check --seed 108001 --count 10
    python -B tools/neural/trajectory_run.py hold --seed 109001 --count 10
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from horizon_run import CODES, ROOT, windows_build_budget
from trajectory_book import OUT
from trajectory_report import HOME

HERE = Path(__file__).resolve().parent
EXECUTOR = ["--execution", "recover"]
QUOTES = ["--live-quotes", "100"]
SEARCH = ["--history", "follow"]
SCALE = ["--participation", "relative"]
MIXED = EXECUTOR + QUOTES
ALL_LIVE = MIXED + SEARCH + SCALE
DISPERSED = [*ALL_LIVE, "--quote-floor", "50"]
MARKET = [*DISPERSED, "--activity-response", "4"]
ARRIVALS = {
    "arrive-base": DISPERSED,
    "arrive-2": [*DISPERSED, "--activity-response", "2"],
    "arrive-4": MARKET,
    "arrive-net": [*DISPERSED, "--retail-activity"],
    "arrive-net2": [*DISPERSED, "--retail-activity", "--activity-response", "2"],
}
STUDY = {
    "eval-old": [],
    "eval-execution": MIXED,
    "eval-curve": [*MIXED, "--history", "curve"],
    "eval-chain": [*MIXED, "--history", "chain"],
    "eval-follow": MIXED + SEARCH,
    "eval-market": [*MIXED, *SEARCH, "--participation", "pulse"],
    "eval-relative": ALL_LIVE,
    "eval-final": DISPERSED,
    "eval-response": MARKET,
}
PAIRED = {
    "pair-order": EXECUTOR,
    "pair-quote": ["--execution", "original", *QUOTES],
    "pair-both": MIXED,
}
PURE = {"pure-old": [], "pure-new": EXECUTOR + SEARCH + SCALE}
STRESS = {
    "stress-old": [],
    "stress-new": ALL_LIVE,
    "stress-final": DISPERSED,
    "stress-response": MARKET,
}


def run(script, *argv):
    subprocess.run(
        [sys.executable, "-B", str(HERE / (script + ".py")), *map(str, argv)],
        check=True,
    )


def simulate(args, base, variants, n, *extra, arm="private", idle=True):
    for name, flags in variants.items():
        print("Running", name, flush=True)
        run(
            "horizon_run",
            base / name,
            "--plans",
            "--policy",
            "retrieval",
            "--warm",
            4680,
            "--seed",
            args.seed,
            "--workers",
            args.workers,
            "--arms",
            arm,
            "--count",
            n,
            *(["--idle-only"] if idle else []),
            *flags,
            *extra,
        )


def score(args, base, variants, name, repeats):
    run(
        "trajectory_report",
        *(base / k for k in variants),
        "--workers",
        min(6, args.workers),
        "--out",
        base / (name + ".json"),
        "--repeats",
        repeats,
    )


def export(base, before, after, summary, probe, code, dest):
    run(
        "trajectory_view",
        "--before",
        base / before,
        "--after",
        base / after,
        "--summary",
        base / summary,
        "--probe",
        base / probe,
        "--code",
        code,
        "--all-codes",
        *(
            [
                "--compare",
                base / "eval-follow",
                base / "eval-market",
                base / "eval-relative",
                base / "eval-final",
            ]
            if after == "eval-response"
            else []
        ),
        *(
            ["--stress", *(base / k for k in STRESS)]
            if before == "eval-old"
            and all((base / k / "run.json").is_file() for k in STRESS)
            else []
        ),
        "--dest",
        dest,
    )
    if dest.resolve() != HOME.resolve():
        for asset in ("viewer.css", "viewer.js"):
            shutil.copyfile(HOME / asset, dest / asset)
        vendor = ROOT / "tools/debugger/vendor"
        for asset in ("echarts-5.6.0.min.js", "ECHARTS-LICENSE", "ECHARTS-NOTICE"):
            shutil.copyfile(vendor / asset, dest / asset)
        page = (
            (HOME / "index.html")
            .read_text("utf8")
            .replace("../../tools/debugger/vendor/", "")
        )
        page = page.replace('href="results.md"', 'href="summary.json"').replace(
            "实验报告", "实验数据"
        )
        (dest / "index.html").write_text(page, "utf8", newline="\n")
        shutil.copyfile(base / summary, dest / "summary.json")
    print((dest / "index.html").resolve())


def stage(args, action):
    root = args.root
    if action == "replay":
        # Keep the large, detailed trial local. The overview exports only
        # compact prices and selected decisions, not the full order calendar.
        base = root / "replay" / f"{args.code}-{args.seed}"
        simulate(
            args,
            base,
            {"market": MARKET},
            1,
            "--codes",
            args.code,
            "--side",
            1,
            -1,
            "--plan-detail",
            "--audit",
            idle=False,
        )
        run(
            "trajectory_audit",
            base / "market",
            "--check-search",
            "--out",
            base / "verified.json",
        )
        run("horizon_view", base / "market", "--view", base / "view")
    elif action == "demo":
        base = root / "demo" / f"{args.code}-{args.seed}-{args.lots}"
        variants = {"original": [], "market": [*MARKET, "--shock", args.lots]}
        simulate(
            args,
            base,
            variants,
            1,
            "--codes",
            args.code,
            "--side",
            1,
            -1,
            "--plan-detail",
            "--audit",
        )
        score(args, base, variants, "comparison", 0)
        run(
            "trajectory_audit",
            base / "market",
            "--check-search",
            "--out",
            base / "verified.json",
        )
        export(
            base,
            "original",
            "market",
            "comparison.json",
            "market",
            args.code,
            base / "view",
        )
    elif action == "arrivals":
        simulate(args, root, ARRIVALS, args.count)
        score(args, root, ARRIVALS, "arrivals", 0)
    elif action == "study":
        simulate(args, root, STUDY, args.count)
        score(args, root, STUDY, "eval", 1000)
    elif action == "paired":
        simulate(args, root, PAIRED, args.count, "--paired")
        score(args, root, PAIRED, "paired", 500)
    elif action == "probe":
        for name, configuration in [
            ("probe-final", DISPERSED),
            ("probe-response", MARKET),
        ]:
            simulate(
                args,
                root,
                {name: configuration},
                2,
                "--audit",
                "--plan-detail",
                "--shock",
                args.lots,
                "--side",
                1,
                -1,
            )
            run(
                "trajectory_audit",
                root / name,
                "--check-search",
                "--out",
                root / (name + ".json"),
            )
    elif action == "pure":
        simulate(args, root, PURE, args.count, arm="multi")
        score(args, root, PURE, "pure", 500)
    elif action == "stress":
        simulate(args, root, STRESS, min(5, args.count), "--side", 1, -1, idle=False)
        score(args, root, STRESS, "stress", 0)
        run(
            "trajectory_impact",
            *(root / k for k in STRESS),
            "--out",
            root / "impact.json",
        )
    elif action in ("check", "hold"):
        name = "stress-" + action
        validation = {name: MARKET if action == "hold" else DISPERSED}
        simulate(args, root, validation, args.count, "--side", 1, -1, idle=False)
        score(args, root, validation, action + "-market", 0)
        run("trajectory_impact", root / name, "--out", root / (action + ".json"))
    elif action == "diagnostics":
        simulate(
            args, root, {"audit-both": MIXED}, 2, "--paired", "--audit", "--plan-detail"
        )
        run("trajectory_audit", root / "audit-both", "--out", root / "diagnostics.json")
    elif action == "view":
        export(
            root,
            "eval-old",
            "eval-response",
            "eval.json",
            "probe-response",
            args.code,
            root / "view",
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "stages",
        nargs="+",
        choices=[
            "demo",
            "replay",
            "study",
            "paired",
            "probe",
            "pure",
            "stress",
            "check",
            "hold",
            "arrivals",
            "diagnostics",
            "view",
        ],
    )
    p.add_argument("--seed", type=int, default=107001)
    p.add_argument(
        "--count",
        type=int,
        default=20,
        help="Seed count per product in the market panels",
    )
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--root", type=Path, default=OUT)
    p.add_argument(
        "--code", choices=CODES, default="p", help="Product for a demo or replay panel"
    )
    p.add_argument("--lots", type=int, default=500)
    a = p.parse_args()
    if os.name == "nt":
        a.workers = min(a.workers, windows_build_budget())
    if min(a.count, a.workers, a.lots) < 1 or a.lots > 100000:
        p.error("invalid count, workers, or shock size")
    for action in a.stages:
        stage(a, action)
