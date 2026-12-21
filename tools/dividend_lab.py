"""Run the private-dividend study serially. No builds, servers or changes to other worlds."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "target" / "release" / ("dividend-lab.exe" if os.name == "nt" else "dividend-lab")
SCENARIO = ROOT / "scenarios" / "dividend-lab.toml"
ARMS = ("base", "instant", "quiet", "quiet-clear", "static", "fixed", "clear",
        "equal-view", "chart-only", "swap", "memory")
SEEDS = (73101, 73102, 73103)
HOLDOUT = (74601, 74602, 74603, 74604, 74605)


def jobs(plan):
    if plan in ("study", "all"):
        for seed in SEEDS:
            for arm in ARMS:
                yield f"{arm}-{seed}", seed, arm, 1, 4000, False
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
    if plan == "long":
        for seed in SEEDS:
            yield f"long-{seed}", seed, "base", 1, 4000, False
    if plan == "smoke":
        yield "smoke", SEEDS[0], "base", 4, 200, True


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(folder, n, audit):
    run = json.loads((folder / "summary.json").read_text())
    groups = run["groups"].values()
    if run["earners"] != n or run["audits"] < 1 or len(run["stocks"]) != 10:
        raise ValueError(f"{folder}: unexpected population or missing audit")
    if sum(g["decisions"] + g["skipped"] for g in groups) != run["accounts"] * run["ticks"]:
        raise ValueError(f"{folder}: missing ticks")
    if any(s["dividends"] or s["passive_dividends"] for s in run["seats"]):
        raise ValueError(f"{folder}: nonzero trader payout")
    if any(s["min_positive"] < n // 10 for s in run["stocks"]):
        raise ValueError(f"{folder}: lost protected cohort")
    if sum(g["fees"] - g["paid"] - g["bad_debt"] for g in groups) != run["treasury"]:
        raise ValueError(f"{folder}: treasury counterpart")
    if sum(g["marked"] - g["hold_marked"] for g in groups) != sum(
            g["paid"] - g["passive_paid"] - g["fees"] + g["bad_debt"] for g in groups):
        raise ValueError(f"{folder}: passive comparison does not reconcile")
    if audit and run["audited_account_ticks"] != run["accounts"] * run["ticks"]:
        raise ValueError(f"{folder}: incomplete audit")
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", choices=["study", "bench", "check", "long", "smoke", "all"], default="smoke")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--exe", default=DEFAULT, type=Path)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    dest = args.out.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    scenario = SCENARIO
    if args.plan == "long":
        scenario = dest / "long.toml"
        original = SCENARIO.read_text(encoding="utf-8")
        if original.count("ticks = 2000\n") != 1:
            raise ValueError("long check expects the original 2000-tick scenario")
        scenario.write_text(original.replace("ticks = 2000\n", "ticks = 10000\n"), encoding="utf-8")
    manifest = {"executable_sha256": digest(exe), "scenario_sha256": digest(scenario),
                "plan": args.plan, "jobs": []}
    for name, seed, arm, threads, n, audit in jobs(args.plan):
        if digest(exe) != manifest["executable_sha256"] or digest(scenario) != manifest["scenario_sha256"]:
            raise RuntimeError("inputs changed during experiment")
        folder = dest / name
        cmd = [str(exe), "--scenario", str(scenario), "--out", str(folder), "--variant", arm,
               "--threads", str(threads), "--seed", str(seed), "--learners", str(n)]
        if audit:
            cmd.append("--audit")
        begin = time.perf_counter()
        subprocess.run(cmd, cwd=ROOT, timeout=120, check=True, text=True, stdout=subprocess.PIPE)
        wall = time.perf_counter() - begin
        run = validate(folder, n, audit)
        hashes = {f: digest(folder / f) for f in ("accounts.jsonl", "bars.json")}
        if name.startswith("audit-"):
            base = dest / f"{arm}-{seed}"
            if any(digest(base / f) != h for f, h in hashes.items()):
                raise RuntimeError("audit changed the single-worker economic result")
        manifest["jobs"].append({"name": name, "wall": wall, "engine": run["engine_seconds"],
                                 "hashes": hashes, "trades": run["trades"]})
        (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"{name}  {run['trades']:,} trades  {wall:.3f}s", flush=True)


if __name__ == "__main__":
    main()
