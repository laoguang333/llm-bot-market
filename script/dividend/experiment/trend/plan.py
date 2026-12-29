"""Create the frozen paired trend trials, without reading any branch outcome."""

import argparse
import json
from collections import Counter
from pathlib import Path

from ..wave.run import ROOT, digest
from ..wave.select import choose, pool, save

SEEDS = {800: range(78401, 78409), 4000: range(79301, 79307)}
DAYS = {800: 50, 4000: 30}
QUOTA = {800: 8, 4000: 6}
KINDS = ("longUp", "longDown", "shortUp", "shortDown")
WAIT = 600
RUN = {800: "trend", 4000: "trend4k"}
# The previous 4,000-account study recorded its reference before the desk
# quantity guard was scaled. The scaled build checks every reference print.
RECORDED_4K = (
    "a73238830ad0f566afe225357b3356b2f70eb308ee8fd62b9bf7095baf7d9fbc",
    "a34011a755b5206a4ae66cb17953b38201791abc9df0e13df0380986f238fba2",
)


def arms(n):
    return [
        [side * scale * (n // 800), slope]
        for scale in (1800, 3600)
        for slope in (0, 500)
        for side in (1, -1)
    ]


def manifest(base, name):
    info = json.loads((base / f"{name}.manifest.json").read_text())
    if (
        digest(base / name / "plan.json") != info["plan"]
        or digest(Path("scenarios/dividend-five.toml")) != info["scenario"]
    ):
        raise ValueError(f"Plan or scenario has changed in {base}/{name}")
    return info["binary"], info["scenario"]


def identity(base, n):
    original, scenario = manifest(base, "source")
    trial, branch_scenario = manifest(base, RUN[n])
    pair = (original, trial)
    if scenario != branch_scenario or (
        original != trial and not (n == 4000 and pair == RECORDED_4K)
    ):
        raise ValueError("Mismatched reference and experiment")
    return pair, scenario


def opportunities(n, seed):
    base = ROOT / str(n) / str(seed)
    info = json.loads((base / "source/verified.json").read_text())
    if (info["accounts"], info["seed"], info["through"], info.get("cases")) != (
        n + 7,
        seed,
        1200 * DAYS[n] - 121,
        None,
    ):
        raise ValueError(f"Unexpected reference {base}")
    manifest(base, "source")
    eligible = [r for r in pool(base, WAIT) if r["at"] >= 12000 and r["kind"] in KINDS]
    chosen = choose(eligible, seed, QUOTA[n], WAIT)
    return len(eligible), chosen


def prepare(n, seed):
    base = ROOT / str(n) / str(seed)
    count, chosen = opportunities(n, seed)
    save(base, RUN[n], chosen, arms(n), WAIT)
    print(seed, count, Counter(r["kind"] for r in chosen), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("n", choices=SEEDS, type=int)
    args = p.parse_args()
    for seed in SEEDS[args.n]:
        prepare(args.n, seed)
