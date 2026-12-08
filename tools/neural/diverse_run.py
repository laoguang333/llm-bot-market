"""Matched no-book simulations with identical personal heads and activity budgets."""

import gzip
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median

from macd_run import CODES, ROOT, build, job, run

PANEL = ROOT / "models/retail-v6"
OUT = ROOT / "docs/retail-v6"
MODES = ["legacy", "consensus", "diverse"]


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf8"
    )


def experiment(code, folder, amplified):
    shift = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[
        code
    ]["shift"]
    jobs = []
    for n, seeds in [(4000, range(91201, 91209)), (20000, range(91301, 91305))]:
        for seed in seeds:
            for mode in ["amplified"] if amplified else MODES:
                for amount in [0, 300, -300]:
                    jobs.append(
                        job(
                            seed,
                            shift=shift,
                            mixed=True,
                            allocation=mode,
                            whale=amount,
                            population=n,
                        )
                    )
    rows = run(code, jobs, panel=PANEL)
    with gzip.open(folder / f"{code}.json.gz", "wt", encoding="utf8") as f:
        json.dump(rows, f, separators=(",", ":"))
    print(code, len(rows), flush=True)


def bench():
    data = {}
    for n in [4000, 20000, 100000]:
        jobs = [
            job(
                seed,
                mixed=True,
                allocation=mode,
                population=n,
                minutes=1035,
                fixed=True,
                benchmark=True,
            )
            for seed in range(91401, 91404)
            for mode in ["legacy", "diverse"]
        ]
        rows = run("v", jobs, panel=PANEL)
        data[n] = rows
        print(
            n,
            [
                median(d["seconds"] for d in rows if d["job"]["allocation"] == mode)
                for mode in ["legacy", "diverse"]
            ],
            flush=True,
        )
    save("bench.json", data)


if __name__ == "__main__":
    budget = build()
    if sys.argv[1] == "bench":
        bench()
    else:
        dest = Path(sys.argv[1])
        dest.mkdir(parents=True)
        amplified = sys.argv[2:] == ["amplified"]
        assert len(sys.argv) == 2 or amplified
        with ThreadPoolExecutor(min(budget, len(CODES))) as pool:
            list(pool.map(lambda c: experiment(c, dest, amplified), CODES))
