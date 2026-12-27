"""Run the private-dividend study serially. No builds, servers or changes to other worlds."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path


def legacy_env():
    """Keep historical JSON readers and exact argv checks working, including on old binaries."""
    return {**os.environ, "DIVIDEND_LAB_OUTPUT": "legacy"}


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = (
    ROOT
    / "target"
    / "release"
    / ("dividend-lab.exe" if os.name == "nt" else "dividend-lab")
)
SCENARIO = ROOT / "scenarios" / "dividend-lab.toml"
ARMS = (
    "base",
    "instant",
    "quiet",
    "quiet-clear",
    "static",
    "fixed",
    "clear",
    "equal-view",
    "chart-only",
    "swap",
    "memory",
)
SEEDS = (73101, 73102, 73103)
HOLDOUT = (74601, 74602, 74603, 74604, 74605)


def jobs(plan, *, audit=False):
    if plan in ("study", "all"):
        for seed in SEEDS:
            for arm in ARMS:
                yield f"{arm}-{seed}", seed, arm, 1, 4000, False
        if audit:
            for arm in ("base", "equal-view"):
                yield f"audit-{arm}", SEEDS[0], arm, 1, 4000, True
    if plan in ("check", "all"):
        for seed in HOLDOUT:
            for arm in ("base", "swap", "quiet", "fixed"):
                yield f"{arm}-{seed}", seed, arm, 1, 4000, False
    if plan in ("bench", "all"):
        for i in range(3):
            for n in (4000, 10000):
                yield f"bench-{n}-{i}", SEEDS[0], "base", 4, n, False
    if plan == "tape":
        for i in range(3):
            for n in (4000, 10000):
                # Alternate order to reduce time-of-run effects.
                modes = (
                    ("full", "bench") if (i + (n == 4000)) % 2 else ("bench", "full")
                )
                for mode in modes:
                    yield f"{mode}-{n}-{i}", SEEDS[0], "base", 4, n, False
    if plan == "exposure":
        for seed in SEEDS:
            for arm in ("capital", "yield", "combined"):
                yield f"long-{arm}-{seed}", seed, arm, 1, 4000, False
    if plan == "rotation":
        for seed in SEEDS:
            for arm in ("rotate", "rotate-base"):
                yield f"long-{arm}-{seed}", seed, arm, 1, 4000, False
    if plan == "signals":
        yield "clear-samples-73101", SEEDS[0], "clear-samples", 1, 4000, False
        for seed in HOLDOUT:
            for arm in ("samples", "quiet-samples"):
                yield f"{arm}-{seed}", seed, arm, 1, 4000, False
    if plan == "seats":
        # Verify an explicit seat permutation against the original swap variant.
        yield "seats-base-74601", HOLDOUT[0], "base", 1, 4000, False
        for seed in HOLDOUT:
            for arm in ("samples", "quiet", "quiet-samples"):
                yield f"seats-{arm}-{seed}", seed, arm, 1, 4000, False
    if plan == "long":
        for seed in SEEDS:
            yield f"long-{seed}", seed, "base", 1, 4000, False
    if plan == "smoke":
        yield "smoke", SEEDS[0], "base", 4, 200, audit


def batch_options(parser, audit_plans):
    """Only explicitly requested audit controls can record private traces."""
    parser.add_argument(
        "--audit",
        action="store_true",
        help="enable detailed audit controls for " + ", ".join(audit_plans),
    )
    args = parser.parse_args()
    if args.audit and args.plan not in audit_plans:
        parser.error("--audit only applies to " + ", ".join(audit_plans))
    return args


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_measured(cmd, measure):
    """Time the process through exit. Only the Windows tape comparison polls memory."""
    if not measure or os.name != "nt":
        start = time.perf_counter()
        subprocess.run(
            cmd, env=legacy_env(), cwd=ROOT, timeout=120, check=True, stdout=subprocess.DEVNULL
        )
        return time.perf_counter() - start, None

    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        # PROCESS_MEMORY_COUNTERS includes seven further SIZE_T fields.
        _fields_ = [
            ("size", wintypes.DWORD),
            ("faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t),
            ("remaining", ctypes.c_size_t * 7),
        ]

    query = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    query.restype = wintypes.BOOL
    counters = Counters(ctypes.sizeof(Counters))
    peak = 0
    start = time.perf_counter()
    with subprocess.Popen(cmd, env=legacy_env(), cwd=ROOT, stdout=subprocess.DEVNULL) as child:
        try:
            # CPython owns this handle until the Popen object is released. Reused
            # Windows process IDs cannot combine samples from two separate runs.
            handle = wintypes.HANDLE(int(child._handle))
            while True:
                left = 120 - (time.perf_counter() - start)
                if left <= 0:
                    raise subprocess.TimeoutExpired(cmd, 120)
                try:
                    status = child.wait(timeout=min(left, 0.2))
                    break
                except subprocess.TimeoutExpired:
                    if query(handle, ctypes.byref(counters), counters.size):
                        peak = max(peak, counters.peak_working_set)
                    elif child.poll() is None:
                        raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if child.poll() is None:
                child.kill()
        if status:
            raise subprocess.CalledProcessError(status, cmd)
    return time.perf_counter() - start, peak or None


def validate(folder, n, audit):
    run = json.loads((folder / "summary.json").read_text())
    groups = run["groups"].values()
    if run["earners"] != n or run["audits"] < 1 or len(run["stocks"]) != 10:
        raise ValueError(f"{folder}: unexpected population or missing audit")
    if (
        sum(g["decisions"] + g["skipped"] + g.get("rested", 0) for g in groups)
        != run["accounts"] * run["ticks"]
    ):
        raise ValueError(f"{folder}: missing ticks")
    if any(s["dividends"] or s["passive_dividends"] for s in run["seats"]):
        raise ValueError(f"{folder}: nonzero trader payout")
    if any(s["min_positive"] < n // 10 for s in run["stocks"]):
        raise ValueError(f"{folder}: lost protected cohort")
    if sum(g["fees"] - g["paid"] - g["bad_debt"] for g in groups) != run["treasury"]:
        raise ValueError(f"{folder}: treasury counterpart")
    if sum(g["marked"] - g["hold_marked"] for g in groups) != sum(
        g["paid"] - g["passive_paid"] - g["fees"] + g["bad_debt"] for g in groups
    ):
        raise ValueError(f"{folder}: passive comparison does not reconcile")
    if audit and run["audited_account_ticks"] != run["accounts"] * run["ticks"]:
        raise ValueError(f"{folder}: incomplete audit")
    if not audit and (
        run["audited_account_ticks"]
        or "--audit" in run.get("args", ())
        or any((folder / f).exists() for f in ("session.json", "learning.csv"))
    ):
        raise ValueError(f"{folder}: unexpected detailed audit")
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan",
        choices=[
            "study",
            "bench",
            "tape",
            "check",
            "long",
            "exposure",
            "rotation",
            "signals",
            "seats",
            "smoke",
            "all",
        ],
        default="smoke",
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--exe", default=DEFAULT, type=Path)
    args = batch_options(parser, ("smoke", "study", "all"))
    exe = args.exe.resolve(strict=True)
    dest = args.out.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    scenario = SCENARIO
    if args.plan == "seats":
        scenario = dest / "seats.toml"
        original = SCENARIO.read_text(encoding="utf-8")
        oracle, chart = 'bot = "oracle"', 'bot = "chart"'
        if original.count(oracle) != 2 or original.count(chart) != 2:
            raise ValueError("expected two oracle and two chart seats")
        swap = {oracle: chart, chart: oracle}
        scenario.write_text(
            "\n".join(swap.get(line, line) for line in original.split("\n")),
            encoding="utf-8",
        )
    if args.plan in ("long", "exposure", "rotation"):
        scenario = dest / "long.toml"
        original = SCENARIO.read_text(encoding="utf-8")
        if original.count("ticks = 2000\n") != 1:
            raise ValueError("long check expects the original 2000-tick scenario")
        scenario.write_text(
            original.replace("ticks = 2000\n", "ticks = 10000\n"), encoding="utf-8"
        )
    manifest = {
        "executable_sha256": digest(exe),
        "scenario_sha256": digest(scenario),
        "plan": args.plan,
        "audit_controls": args.audit,
        "jobs": [],
    }
    for name, seed, arm, threads, n, audit in jobs(args.plan, audit=args.audit):
        if (
            digest(exe) != manifest["executable_sha256"]
            or digest(scenario) != manifest["scenario_sha256"]
        ):
            raise RuntimeError("inputs changed during experiment")
        folder = dest / name
        cmd = [
            str(exe),
            "--scenario",
            str(scenario),
            "--out",
            str(folder),
            "--variant",
            arm,
            "--activity",
            "fixed",
            "--population",
            "classic",
            "--threads",
            str(threads),
            "--seed",
            str(seed),
            "--learners",
            str(n),
        ]
        if audit:
            cmd.append("--audit")
        if name.startswith("full-"):
            cmd.append("--full-tape")
        wall, peak = run_measured(cmd, args.plan == "tape")
        run = validate(folder, n, audit)
        if args.plan == "tape" and (run["archived_trades"] > 0) != name.startswith(
            "bench-"
        ):
            raise RuntimeError("incorrect tape mode")
        hashes = {f: digest(folder / f) for f in ("accounts.jsonl", "bars.json")}
        if name.startswith("audit-"):
            base = dest / f"{arm}-{seed}"
            if any(digest(base / f) != h for f, h in hashes.items()):
                raise RuntimeError("audit changed the single-worker economic result")
        hashes["summary.json"] = digest(folder / "summary.json")
        if audit:
            hashes["learning.csv"] = digest(folder / "learning.csv")
        manifest["jobs"].append(
            {
                "name": name,
                "wall": wall,
                "observed_peak_working_set_bytes": peak,
                "engine": run["engine_seconds"],
                "hashes": hashes,
                "trades": run["trades"],
            }
        )
        (dest / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        print(f"{name}  {run['trades']:,} trades  {wall:.3f}s", flush=True)


if __name__ == "__main__":
    main()
