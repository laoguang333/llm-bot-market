"""Run matched equipment-market seasons with one quote, two sides, or funded dealers."""
import argparse
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from build_release import windows_build_budget
from study_beast_progression import EXE, ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=[81101, 81102, 81103])
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-dealers")
    parser.add_argument("--arms", nargs="+", choices=["legacy", "dual", "dealers"],
                        default=["legacy", "dual", "dealers"])
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--exe", type=Path, help="reuse an already built release binary")
    parser.add_argument("--half-spread-bps", type=int, help="override the tightest dealer's half spread")
    args = parser.parse_args()
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.exe is None:
        subprocess.run(["cargo", "build", "--release", "-p", "beast-market", "-j", str(budget)],
                       cwd=ROOT, check=True)
    executable = args.exe.resolve() if args.exe else EXE
    source = (ROOT / "crates/beast-market/scenarios/v14.toml").read_text()

    def run(task):
        seed, arm = task
        config = source if arm == "dealers" else source.split("[market_makers]")[0]
        if arm == "dealers" and args.half_spread_bps is not None:
            config = "\n".join(f"min_half_spread_bps = {args.half_spread_bps}"
                               if line.startswith("min_half_spread_bps = ") else line
                               for line in config.splitlines()) + "\n"
        if arm == "legacy":
            config = config.replace("two_sided_quotes = true", "two_sided_quotes = false")
        dest = args.out / f"{seed}-{arm}"
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / "scenario.toml"
        path.write_text(config.replace("seed = 101001", f"seed = {seed}"), encoding="utf-8")
        subprocess.run([executable, "--audit", path, "--out", dest], check=True)

    with ThreadPoolExecutor(min(args.jobs, budget)) as pool:
        list(pool.map(run, [(s, a) for s in dict.fromkeys(args.seeds)
                            for a in dict.fromkeys(args.arms)]))


if __name__ == "__main__":
    main()
