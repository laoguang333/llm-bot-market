"""Hold the whale order size constant while increasing the retail population."""

import json
from concurrent.futures import ThreadPoolExecutor

from macd_report import impact
from macd_run import CODES, OUT, build, job, run, save

SIZES = [4000, 10000, 20000]


def paired(code):
    cfg = json.loads((OUT / "calibration.json").read_text("utf8"))[code]
    jobs = [
        job(seed, mixed=True, minutes=150, shift=cfg["shift"], population=n, whale=w)
        for n in SIZES
        for seed in range(90701, 90709)
        for w in [0, 300, -300]
    ]
    trials = run(code, jobs)
    return [
        (a, b, c)
        for a, b, c in zip(trials[::3], trials[1::3], trials[2::3], strict=True)
    ]


if __name__ == "__main__":
    budget = build()
    with ThreadPoolExecutor(min(5, budget)) as pool:
        groups = list(pool.map(paired, CODES))
    result = {}
    for n in SIZES:
        rows = [
            (a, d)
            for group in groups
            for a, b, c in group
            if a["job"]["population"] == n
            for d in (b, c)
        ]
        assert len(rows) == 80
        result[n] = impact(rows)
        result[n]["control_volume"] = sum(a["volume"] for a, d in rows) / (
            len(rows) * 150
        )
        print(n, result[n]["after_entry"], result[n]["net"], flush=True)
    save("capacity.json", result)
