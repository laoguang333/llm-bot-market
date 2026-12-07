"""Run paired single-stock experiments. Python 3.11+, no third-party dependencies."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib

from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs/liquidity-lab-plan.toml"


def design(c):
    if "collars" in c:
        for seed in range(c["first_seed"], c["first_seed"]+c["seeds"]):
            for side in c["sides"]:
                for pct in c["target_percent"]:
                    for width in c["collars"]:
                        for shock in c["shocks"]:
                            for policy in c["policies"]:
                                for opts in c.get("queue", [{}]):
                                    yield dict(seed=seed, side=side, percent=pct, ticks=c["main_ticks"],
                                               half_width=0 if policy == "fixed" else 150, policy=policy,
                                               collar=width, shock=shock, **opts)
        return
    wide = max(c["half_width"])
    main, deadline = c["main_percent"], c["main_ticks"]
    for seed in range(c["first_seed"], c["first_seed"] + c["seeds"]):
        for side in c["sides"]:
            def job(policy, width=wide, pct=main, ticks=deadline, shock=0, size=100, extra=False):
                return dict(seed=seed, side=side, policy=policy, percent=pct, ticks=ticks,
                            half_width=width, shock=shock, size_pct=size, extra_cash=extra,
                            trace=(seed == c["first_seed"] and pct == main and ticks == deadline
                                   and not shock and size == 100 and (width == wide or policy == "fixed")))

            for pct in c["target_percent"]:
                for ticks in c["ticks"]:
                    for width in c["half_width"]:
                        yield job("sweep", width, pct, ticks, extra=(side == "Buy" and pct == 50))
                    yield job("fixed", 0, pct, ticks, extra=(side == "Buy" and pct == 50))
                    yield job("idle", wide, pct, ticks, extra=(side == "Buy" and pct == 50))
            for policy in c["policies"]:
                if policy not in ("idle", "sweep", "fixed"):
                    yield job(policy)
            for policy in ("pulse", "reverse", "pace"):
                yield job(policy, pct=5)
            for size in c["sizes"]:
                for shock in (0, c["shock_cents"]):
                    if size == 100 and shock == 0:
                        continue
                    for policy in ("idle", "pace", "fixed", "passive", "sweep"):
                        yield job(policy, 0 if policy == "fixed" else wide, shock=shock, size=size)
                    yield job("sweep", 25, shock=shock, size=size)


def batch(exe, jobs):
    p = subprocess.run([exe], input="".join(json.dumps(j) + "\n" for j in jobs),
                       capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr)
    rows = [json.loads(line) for line in p.stdout.splitlines()]
    for j, r in zip(jobs, rows, strict=True):
        if any(r[k] != v for k, v in j.items()):
            raise ValueError(f"result mismatch: {j}")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan", type=Path, default=PLAN)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    budget = windows_build_budget() if os.name == "nt" else (os.cpu_count() or 1)
    workers = min(budget, args.workers)
    plan = tomllib.loads(args.plan.read_text("utf8"))
    jobs = list(design(plan))
    exe = ROOT / "target/release" / ("liquidity-lab.exe" if os.name == "nt" else "liquidity-lab")
    subprocess.run(["cargo", "build", "--release", "-p", "market", "--bin", "liquidity-lab",
                    "-j", str(workers)], cwd=ROOT, check=True)
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    print(f"{len(jobs)} worlds, {workers} workers", flush=True)
    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool, gzip.open(out / "worlds.jsonl.gz", "wt", encoding="utf8") as f:
        chunks = [jobs[i:i+32] for i in range(0, len(jobs), 32)]
        total = 0
        for rows in pool.map(lambda xs: batch(exe, xs), chunks):
            for row in rows:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")
            total += len(rows)
            if total % 2048 == 0:
                print(total, round(time.perf_counter()-start, 1), flush=True)
    meta = dict(plan=plan, worlds=total, workers=workers, seconds=round(time.perf_counter()-start, 2))
    (out / "run.json").write_text(json.dumps(meta, indent=2)+"\n", "utf8")
    print(meta)


if __name__ == "__main__":
    main()
