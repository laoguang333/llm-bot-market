"""Create the frozen paired trend trials, without reading any branch outcome."""

import argparse
import json
from collections import Counter

from ..wave.run import ROOT, digest
from ..wave.select import choose, pool, save

SEEDS = {800: range(78401, 78409), 4000: range(79301, 79307)}
DAYS = {800: 50, 4000: 30}
QUOTA = {800: 8, 4000: 6}
KINDS = ("longUp", "longDown", "shortUp", "shortDown")
WAIT = 600


def arms(n):
    return [
        [side * scale * (n // 800), slope]
        for scale in (1800, 3600)
        for slope in (0, 500)
        for side in (1, -1)
    ]


def manifest(base, name):
    info = json.loads((base / f"{name}.manifest.json").read_text())
    if digest(base / name / "plan.json") != info["plan"]:
        raise ValueError(f"Plan has changed in {base}/{name}")
    return info["binary"], info["scenario"]


def prepare(n, seed):
    base = ROOT / str(n) / str(seed)
    info = json.loads((base / "source/verified.json").read_text())
    if (info["accounts"], info["seed"], info["through"], info.get("cases")) != (
        n + 7,
        seed,
        1200 * DAYS[n] - 121,
        None,
    ):
        raise ValueError(f"Unexpected reference {base}")
    if manifest(base, "source") != manifest(ROOT / "800/78101", "main"):
        raise ValueError("Different binary or scenario")
    eligible = [r for r in pool(base, WAIT) if r["at"] >= 12000 and r["kind"] in KINDS]
    chosen = choose(eligible, seed, QUOTA[n], WAIT)
    save(base, "trend", chosen, arms(n), WAIT)
    print(seed, len(eligible), Counter(r["kind"] for r in chosen), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("n", choices=SEEDS, type=int)
    args = p.parse_args()
    for seed in SEEDS[args.n]:
        prepare(args.n, seed)
