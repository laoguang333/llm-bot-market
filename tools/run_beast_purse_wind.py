"""Run the four matched purse and wind treatments using the v13 equipment economy."""
import argparse
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from study_beast_progression import EXE, ROOT

DEFAULT = ROOT / "runs/beast-purse-wind"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=[81101, 81102, 81103])
    parser.add_argument("--out", type=Path, default=DEFAULT)
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    budget = os.cpu_count() or 1
    if os.name == "nt":
        from build_release import windows_build_budget
        budget = windows_build_budget()
    subprocess.run(["cargo", "build", "--release", "-p", "beast-market", "-j", str(budget)],
                   cwd=ROOT, check=True)
    source = (ROOT / "crates/beast-market/scenarios/v13.toml").read_text()
    tasks = [(seed, prize, wind) for seed in dict.fromkeys(args.seeds)
             for prize in ("fixed", "rising") for wind in (24, 48)]

    def run(task):
        seed, prize, wind = task
        dest = args.out / f"{seed}-{prize}-{wind}"
        dest.mkdir(exist_ok=True, parents=True)
        schedule = "purse_range_cents = [600000, 1000000]\n" if prize == "rising" else ""
        config = source.replace("seed = 101001", f"seed = {seed}")
        config = config.replace("purse_cents = 800000", schedule + "purse_cents = 800000\nobserve_procurement = true")
        config = config.replace("wind_ticks = 24", f"wind_ticks = {wind}")
        path = dest / "scenario.toml"
        path.write_text(config, encoding="utf-8")
        subprocess.run([EXE, "--audit", path, "--out", dest], check=True)

    with ThreadPoolExecutor(min(budget, args.jobs)) as pool:
        list(pool.map(run, tasks))


if __name__ == "__main__":
    main()
