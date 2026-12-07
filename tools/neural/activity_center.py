"""Calibrate average participation only. No directional results enter calibration."""

import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from activity_run import BIN, MODELS, PLAN, build


def search(measure):
    lo, hi = -0.35, 0.35
    observations = []
    for _ in range(9):
        center = (lo + hi) / 2
        rate = measure(center)
        observations.append((center, rate))
        if rate > 180:
            hi = center
        else:
            lo = center
    return min(observations, key=lambda pair: abs(pair[1] - 180)), observations


def calibrate(code, folder):
    a, b = PLAN["development"]
    path = folder / (code + ".json")
    model = json.loads(path.read_text())

    def measure(center):
        requests = [
            {"mode": "flow", "seed": s, "calibrate": center} for s in range(a, b + 1)
        ]
        result = subprocess.run(
            [BIN, MODELS, code, folder],
            input="".join(json.dumps(r) + "\n" for r in requests),
            text=True,
            capture_output=True,
            check=True,
        )
        rates = [int(r) / 600 for r in result.stdout.splitlines()]
        assert len(rates) == len(requests)
        return mean(rates)

    best, records = search(measure)
    iid, _ = search(
        lambda c: mean(
            min(720, max(30, round(180 * math.exp(x + c)))) for x in model["iid"]
        )
    )
    model.update(center=best[0], iid_center=iid[0], development_rates=records)
    path.write_text(json.dumps(model, indent=2) + "\n", "utf8")
    print(code, best, iid, flush=True)


if __name__ == "__main__":
    with ThreadPoolExecutor(min(5, build())) as pool:
        list(pool.map(lambda c: calibrate(c, Path(sys.argv[1])), PLAN["products"]))
