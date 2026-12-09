"""Increase the sample for rare shapes at the product-specific population sizes."""

import gzip
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import CODES, OUT, PANEL, ROOT, build, job
from macd_run import run


def product(code, folder):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    shift = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[
        code
    ]["shift"]
    jobs = [
        job(
            seed,
            population=scale["population"],
            shift=shift,
            mixed=True,
            allocation="diverse",
            minutes=7200,
        )
        for seed in range(92301, 92309)
    ]
    rows = run(code, jobs, panel=PANEL)
    with gzip.open(
        folder / f"events-{code}.json.gz", "wt", encoding="utf8", compresslevel=1
    ) as f:
        json.dump([r["bars"] for r in rows], f, separators=(",", ":"))
    print(code, len(jobs), flush=True)


if __name__ == "__main__":
    budget = build()
    folder = Path(sys.argv[1])
    with ThreadPoolExecutor(min(5, budget)) as pool:
        list(pool.map(lambda c: product(c, folder), CODES))
