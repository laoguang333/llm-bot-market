"""Reproduce cross-clock retrieval, timed execution and market comparisons.

All commands run from the repository root after `trajectory_book.py`. For example
    python -B tools/neural/cohort_run.py prepare
    python -B tools/neural/cohort_run.py demo --code p --seed 112001
    python -B tools/neural/cohort_run.py screen
    python -B tools/neural/cohort_run.py score fixed study paired check linked display quantile probe parent_probe slice_probe rank_probe sources coverage pressure slice_pressure validate rank_check stability page
"""

import argparse
import os
from pathlib import Path

import horizon_run
from cohort_book import BOOK, OUT
from cohort_score import MODES
from horizon_run import CODES, ROOT, windows_build_budget
from trajectory_run import run

HOME = ROOT / "docs/retail-cohorts"
BASE = [
    "--history",
    "follow",
    "--participation",
    "relative",
    "--live-quotes",
    100,
    "--quote-floor",
    50,
]
CONTROL = "free"
PRIMARY = "rolling"
DEFAULT = [20, 25, 20, 15]
EQUAL = [25, 25, 25, 25]
FAST = [40, 30, 20, 10]
SLOW = [10, 20, 30, 40]


def variant(coupling, execution="recover", pct=None, weights=None, response=4):
    return [
        *BASE,
        "--execution",
        execution,
        *(["--coupling", coupling] if coupling != CONTROL else []),
        *(["--activity-response", response] if response else []),
        *(["--timed-pct", pct] if pct is not None else []),
        *(["--clock-weights", *weights] if weights else []),
    ]


def screen():
    a = {f"pilot-{m}": variant(m) for m in MODES}
    a.update(
        {
            "ad-eager": variant("adaptive", "eager"),
            "ad-tasks": variant("adaptive", "tasks"),
            "v-static": variant("volume", response=0),
            "fr-tasks": variant("free", "tasks"),
            "vol-tasks": variant("volume", "tasks"),
        }
    )
    for label, mode in zip(("fr", "sh", "ns", "fx", "ad", "vo"), MODES, strict=True):
        a[f"{label}-8"] = variant(mode, "tasks", 8)
    for pct in (0, 15):
        a[f"ad-{pct}"] = variant("adaptive", "tasks", pct)
    for name, weights in (("even", EQUAL), ("long", SLOW), ("short", FAST)):
        a[f"ad-8-{name}"] = variant("adaptive", "tasks", 8, weights)
    return a


def simulate(args, variants, n, seed, *extra, codes=None, live=False):
    # Only machines with matching prehistory share a warm-up. Rust verifies
    # that not a single field affecting those first 4680 minutes differs.
    groups = {}
    for name, flags in variants.items():
        cmd = [
            args.root / name,
            "--plans",
            "--policy",
            "retrieval",
            "--cases",
            args.book,
            "--warm",
            4680,
            "--arms",
            "private",
            "--workers",
            args.workers,
            "--codes",
            *(codes or CODES),
            "--count",
            n,
            "--seed",
            seed,
            *([] if live else ["--idle-only"]),
            *flags,
            *extra,
        ]
        if args.binary:
            cmd.extend(["--binary", args.binary])
        job = horizon_run.parse(list(map(str, cmd)))
        groups.setdefault(name if args.separate else job.activity_response, []).append(
            job
        )
    for options in groups.values():
        print("Running", *(x.dest.name for x in options), flush=True)
        horizon_run.launch(options)


def compare(args, variants, label, repeats):
    run(
        "trajectory_report",
        *(args.root / name for name in variants),
        "--workers",
        min(5, args.workers),
        "--out",
        args.root / f"{label}.json",
        "--repeats",
        repeats,
    )


def probes(args, variants, n, seed, summary, codes=None):
    simulate(
        args,
        variants,
        n,
        seed,
        "--side",
        1,
        -1,
        "--shock",
        500,
        "--audit",
        "--plan-detail",
        codes=codes,
    )
    run(
        "cohort_audit",
        *(args.root / name for name in variants),
        "--book",
        args.book,
        "--workers",
        min(5, args.workers),
        "--out",
        args.root / f"{summary}.json",
    )


def sources(args):
    run(
        "cohort_source",
        *(
            args.root / ("probe-" + name)
            for name in (
                *audited_trials(False),
                *linked_probes(),
                "slice25",
                "quantile",
            )
        ),
        "--book",
        args.book,
        "--workers",
        min(5, args.workers),
        "--out",
        args.root / "sources.json",
    )


def base_trials():
    return {
        **{m: variant(m) for m in MODES},
        "tasks": variant("adaptive", "tasks", 15),
        "long": variant("adaptive", "tasks", 8, SLOW),
    }


def volume_profiles():
    methods = {}
    for mode, clock, pct in (
        ("adaptive", "rolling", 15),
        ("adaptive", "aligned", 15),
        ("free", "rolling", 15),
        ("free", "aligned", 15),
    ):
        for move in (False, True):
            name = f"vol-{mode}-{clock}" + ("-pace" if move else "")
            methods[name] = [
                *variant(mode, "tasks", pct),
                "--volume-clock",
                clock,
                *(["--rephase"] if move else []),
            ]
    for clock in ("aligned", "rolling"):
        methods["vol-long-" + clock] = [
            *variant("adaptive", "tasks", 8, SLOW),
            "--volume-clock",
            clock,
            "--rephase",
        ]
        methods["vol-recover-" + clock] = [
            *variant("adaptive"),
            "--volume-clock",
            clock,
            "--rephase",
        ]
    return methods


def sessions(
    clock="rolling",
    pct=None,
    pace=True,
    mode="adaptive",
    response=4,
    weights=None,
    timed=15,
    execution="tasks",
    supply=None,
    extra=False,
    ticks=None,
    display=None,
):
    return [
        *variant(
            mode, execution, timed if execution == "tasks" else None, weights, response
        ),
        "--volume-clock",
        clock,
        *(["--burst-pct", pct] if pct else []),
        *(["--excess-only"] if extra else []),
        *(["--supply-pct", supply] if supply is not None else []),
        *(["--deadline-ticks", ticks] if ticks else []),
        *(["--display-pct", display] if display is not None else []),
        *(["--rephase"] if pace else []),
    ]


def burst_trials():
    return {
        **{
            f"excess-{clock}-{pct}" + ("-pace" if pace else ""): sessions(
                clock, pct, pace
            )
            for clock in ("aligned", "rolling")
            for pct in (50, 100, 150)
            for pace in (False, True)
        },
        "excess-long": sessions(pct=100, timed=8, weights=SLOW),
        "excess-fast": sessions(pct=100, weights=FAST),
        "excess-even": sessions(pct=100, weights=EQUAL),
        "excess-free": sessions(pct=100, mode="free"),
        "excess-recover": sessions(pct=100, execution="recover"),
    }


def supply_trials():
    tests = {
        f"surplus-{pct}-{s}": sessions(pct=pct, extra=True, supply=s)
        for pct in (100, 150, 200)
        for s in (0, 50, 100)
    }
    for s in (0, 50):
        tests[f"mixed-{s}"] = sessions(pct=100, supply=s)
        tests[f"mixed-{s}-original"] = sessions(pct=100, supply=s, pace=False)
    for s in (0, 50, 100):
        tests[f"aligned-surplus-{s}"] = sessions("aligned", 150, extra=True, supply=s)
    tests["surplus-150-early"] = sessions(pct=150, extra=True, supply=50, pace=False)
    tests["surplus-150-long"] = sessions(
        pct=150, extra=True, supply=50, weights=SLOW, timed=8
    )
    tests["surplus-150-short"] = sessions(pct=150, extra=True, supply=50, weights=FAST)
    tests["surplus-150-free"] = sessions(pct=150, extra=True, supply=50, mode="free")
    return tests


def deadline_trials():
    treatments = {
        "without-clock": variant("adaptive", "tasks", 15),
        "rolling": sessions(pct=100),
        "partial": sessions(pct=100, supply=50),
        "surplus": sessions(pct=150, extra=True, supply=50),
        "outside": sessions(pct=150, extra=True, supply=0),
    }
    return {
        f"end-{name}-{ticks}": [*flags, "--deadline-ticks", ticks]
        for name, flags in treatments.items()
        for ticks in (2, 4, 8)
    }


def fixed_trials():
    # Separate control because ordinary activity is already different in the prefix.
    return {
        "fixed-free": variant("free", response=0),
        "fixed-tasks": variant("adaptive", "tasks", 15, response=0),
        "fixed-rolling": sessions(pct=150, extra=True, response=0),
        "fixed-weak": sessions(pct=150, extra=True, supply=50, response=0),
    }


def trials():
    # The fixed-response pair is deliberately separate. Reusing a prefix
    # built under a different activity rule would change the initial book.
    chosen = sessions(pct=150, extra=True)
    return {
        **base_trials(),
        "mixed": sessions(pct=100),
        "rolling": chosen,
        "aligned": sessions("aligned", 150, extra=True),
        "unpaced": sessions(pct=150, extra=True, pace=False),
        "thin": sessions(pct=150, extra=True, supply=0),
        "partial": sessions(pct=150, extra=True, supply=50),
        "neutral": sessions(pct=150, extra=True, mode="free"),
        "original": sessions(pct=150, extra=True, execution="recover"),
        "equal": sessions(pct=150, extra=True, weights=EQUAL),
        "fast": sessions(pct=150, extra=True, weights=FAST),
        "slow": sessions(pct=150, extra=True, weights=SLOW),
        "wider": sessions(pct=150, extra=True, ticks=4),
    }


def linked_trials():
    # Use the same initial market, primary and period as in the main study.
    # Sampled and matched draw from identical blocks, with identical offsets.
    return {
        "parent": sessions("parent", 150, extra=True),
        "sampled": sessions("sampled", 150, extra=True),
        "matched": sessions("matched", 150, extra=True),
        "strong_parent": sessions("parent", 200, extra=True),
        "parent50": sessions("parent", 150, extra=True, supply=50),
        "parent_mix": sessions("parent", 100),
        "matched50": sessions("matched", 150, extra=True, supply=50),
    }


def rank_trials():
    # Hold the retrieval and execution rules fixed. Only transform the
    # size used for excess participation. Future selections may respond.
    return {
        "quantile": sessions("quantile", 150, extra=True),
        "quantile200": sessions("quantile", 200, extra=True),
    }


def display_trials():
    return {
        **{
            f"slice{pct}": sessions(pct=150, extra=True, display=pct)
            for pct in (0, 25, 50, 75)
        },
        "half_full": sessions(pct=150, extra=True, supply=50, display=100),
        "matched25": sessions("matched", 150, extra=True, display=25),
        "parent25": sessions("parent", 150, extra=True, display=25),
    }


def linked_probes():
    return {k: linked_trials()[k] for k in ("parent", "sampled", "matched")}


def confirmations():
    # Keep this pool and its independent random seeds fixed. The two midpoints
    # are exploratory. They use the exact same historical month as the study.
    candidates = trials()
    return {
        **{
            name: candidates[name]
            for name in ("free", "tasks", PRIMARY, "partial", "wider")
        },
        "half2": sessions(pct=150, extra=True, supply=50, ticks=2),
        "full2": sessions(pct=150, extra=True, ticks=2),
    }


def seed_for(args, default):
    return default if args.seed is None else args.seed


def audited_trials(demo):
    # The brief demo compares the old and new system on a single product.
    keys = ("free", PRIMARY) if demo else (*MODES, "tasks", PRIMARY, "partial", "wider")
    return {k: trials()[k] for k in dict.fromkeys(keys)}


def study_results(args):
    methods = {"study-" + k: v for k, v in trials().items()}
    compare(args, methods, "study", args.repeats)
    run(
        "cohort_tails",
        *(args.root / name for name in methods),
        "--out",
        args.root / "tails.json",
    )


def paired_results(args):
    compare(args, ["routing"], "routing", args.repeats)
    run(
        "cohort_execution",
        args.root / "routing",
        "--out",
        args.root / "execution.json",
        "--workers",
        min(args.workers, 5),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "actions",
        nargs="+",
        choices=[
            "prepare",
            "quantile",
            "rank_probe",
            "rank_check",
            "stability",
            "score",
            "screen",
            "profiles",
            "burst",
            "supply",
            "deadlines",
            "fixed",
            "study",
            "check",
            "linked",
            "parent_probe",
            "display",
            "slice_probe",
            "slice_pressure",
            "validate",
            "paired",
            "demo",
            "probe",
            "sources",
            "coverage",
            "pressure",
            "page",
        ],
    )
    p.add_argument("--root", type=Path, default=OUT)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--binary", type=Path)
    p.add_argument("--seed", type=int)
    p.add_argument("--count", type=int)
    p.add_argument("--code", choices=CODES, default="p")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--repeats", type=int, default=1000)
    p.add_argument("--dest", type=Path, default=HOME)
    p.add_argument(
        "--separate",
        action="store_true",
        help="Rebuild identical prehistory for each variant",
    )
    args = p.parse_args()
    if os.name == "nt":
        args.workers = min(args.workers, windows_build_budget())
    if (
        args.workers < 1
        or (args.count is not None and args.count < 1)
        or args.repeats < 0
    ):
        p.error("invalid count, workers or bootstrap sample size")
    root = args.root
    root.mkdir(parents=True, exist_ok=True)
    combined = "study" in args.actions and "paired" in args.actions
    for action in args.actions:
        if action == "prepare":
            run("cohort_book", "--dest", args.book)
            run("cohort_sessions", "--book", args.book)
        elif action == "score":
            run(
                "cohort_score",
                "--book",
                args.book,
                "--out",
                root / "holdout.json",
                "--workers",
                min(args.workers, 5),
                "--samples",
                args.samples,
            )
        elif action in (
            "screen",
            "study",
            "profiles",
            "burst",
            "supply",
            "deadlines",
            "fixed",
        ):
            methods = {
                "screen": screen,
                "profiles": volume_profiles,
                "burst": burst_trials,
                "supply": supply_trials,
                "deadlines": deadline_trials,
                "fixed": fixed_trials,
                "study": lambda: {"study-" + k: v for k, v in trials().items()},
            }[action]()
            big = action == "study"
            if big and combined:
                methods["routing"] = [*trials()[PRIMARY], "--paired"]
            simulate(
                args,
                methods,
                args.count or (20 if big else 3),
                seed_for(args, 111001 if big else 110001),
            )
            if big:
                study_results(args)
                if combined:
                    paired_results(args)
            else:
                compare(args, methods, action, 0)
        elif action == "linked":
            methods = {"link-" + k: v for k, v in linked_trials().items()}
            simulate(args, methods, args.count or 20, seed_for(args, 111001))
            compare(
                args, ["study-tasks", "study-rolling", *methods], "linked", args.repeats
            )
        elif action == "parent_probe":
            variants = {f"probe-{k}": v for k, v in linked_probes().items()}
            probes(
                args, variants, args.count or 2, seed_for(args, 112001), "parent_probe"
            )
        elif action == "quantile":
            methods = {"rank-" + k: v for k, v in rank_trials().items()}
            simulate(args, methods, args.count or 20, seed_for(args, 111001))
            compare(
                args,
                ["link-parent", "link-strong_parent", *methods],
                "quantile",
                args.repeats,
            )
        elif action == "rank_probe":
            probes(
                args,
                {"probe-quantile": rank_trials()["quantile"]},
                args.count or 2,
                seed_for(args, 112001),
                "rank_probe",
            )
        elif action == "rank_check":
            methods = {
                "scalechk-" + k: v
                for k, v in {
                    "parent": linked_trials()["parent"],
                    "strong_parent": linked_trials()["strong_parent"],
                    **rank_trials(),
                    "matched": linked_trials()["matched"],
                }.items()
            }
            simulate(args, methods, args.count or 10, seed_for(args, 116001))
            compare(args, methods, "rank_check", args.repeats)
        elif action == "stability":
            # Reproduce the first PVC path of the rank cross-check. This was
            # a conspicuous outcome selected after seeing the per-seed data.
            manifest = horizon_run.loads(
                (root / "scalechk-quantile200" / "run.json").read_bytes()
            )
            simulate(
                args,
                {"rank-replay": rank_trials()["quantile200"]},
                1,
                manifest["seed"],
                "--audit",
                "--plan-detail",
                codes=["v"],
            )
            run(
                "cohort_stability",
                "--root",
                root,
                "--book",
                args.book,
                "--repeats",
                args.repeats,
            )
        elif action == "display":
            methods = {"view-" + k: v for k, v in display_trials().items()}
            simulate(args, methods, args.count or 20, seed_for(args, 111001))
            compare(
                args,
                [
                    "study-rolling",
                    "study-partial",
                    "link-parent",
                    "link-matched",
                    *methods,
                ],
                "display",
                args.repeats,
            )
        elif action == "slice_probe":
            probes(
                args,
                {"probe-slice25": display_trials()["slice25"]},
                args.count or 2,
                seed_for(args, 112001),
                "slice_probe",
            )
        elif action == "validate":
            # The four interactive variants and their two fixed controls.
            all_modes = {**trials(), **linked_trials(), **display_trials()}
            methods = {
                "valid-" + k: all_modes[k]
                for k in ("free", "tasks", "rolling", "parent", "matched", "slice25")
            }
            simulate(args, methods, args.count or 10, seed_for(args, 115001))
            compare(args, methods, "validate", args.repeats)
        elif action == "check":
            methods = {"check-" + k: v for k, v in confirmations().items()}
            simulate(args, methods, args.count or 10, seed_for(args, 114001))
            compare(args, methods, "check", args.repeats)
        elif action in ("demo", "probe"):
            demo = action == "demo"
            seed = seed_for(args, 112001)
            group = "demo" if demo else "probe"
            variants = {f"{group}-{k}": v for k, v in audited_trials(demo).items()}
            probes(
                args,
                variants,
                1 if demo else args.count or 2,
                seed,
                group,
                [args.code] if demo else None,
            )
        elif action == "paired" and not combined:
            simulate(
                args,
                {"routing": trials()[PRIMARY]},
                args.count or 20,
                seed_for(args, 111001),
                "--paired",
            )
            paired_results(args)
        elif action == "sources":
            sources(args)
        elif action == "coverage":
            run(
                "cohort_coverage",
                root / "probe-free",
                "--book",
                args.book,
                "--workers",
                min(5, args.workers),
                "--out",
                root / "coverage.json",
            )
        elif action in ("pressure", "slice_pressure"):
            if action == "pressure":
                methods = {
                    "stress-" + k: trials()[k]
                    for k in ("free", "adaptive", "tasks", PRIMARY, "wider")
                }
            else:
                methods = {
                    "stress-parent": linked_trials()["parent"],
                    "stress-slice25": display_trials()["slice25"],
                }
            simulate(
                args,
                methods,
                args.count or 4,
                seed_for(args, 113001),
                "--side",
                1,
                -1,
                live=True,
            )
            run(
                "trajectory_impact",
                *(root / k for k in methods),
                "--out",
                root / f"{action}.json",
            )
        elif action == "page":
            run(
                "cohort_view",
                "--root",
                root,
                "--book",
                args.book,
                "--dest",
                args.dest,
                "--choice",
                PRIMARY,
            )


if __name__ == "__main__":
    main()
