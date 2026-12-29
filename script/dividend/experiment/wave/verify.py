"""Compare all reference fills against a separately built ordinary --output full run."""

import argparse
import json

import duckdb
import numpy as np

from .run import ROOT


def compare(base, folder):
    db = duckdb.connect(config={"threads": 1})
    through = json.loads((base / "source/verified.json").read_text())["through"]
    count = 0
    for s in range(5):
        ref = np.memmap(base / f"source/{s}.bin", dtype="<i8", mode="r").reshape(-1, 5)
        actual = db.execute(
            """select tick, price, if(resting_side='ask',qty,-qty) as qty,actor,maker
           from read_parquet(?) where stock=? and event='hit' and tick <= ? order by seq""",
            [str(folder / "book.parquet"), f"S{s + 1}", through],
        ).fetchnumpy()
        t = np.stack(list(actual.values()), axis=1)
        n = min(len(t), len(ref))
        bad = np.flatnonzero(np.any(t[:n] != ref[:n], axis=1))
        if len(bad):
            j = bad[0]
            raise ValueError((s, j, t[j], ref[j]))
        if len(t) != len(ref):
            raise ValueError((s, len(t), len(ref)))
        count += len(ref)
        print(f"S{s + 1}", len(ref), flush=True)
    print("verified", count)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("learners", type=int)
    p.add_argument("seed", type=int)
    p.add_argument("folder")
    a = p.parse_args()
    compare(ROOT / str(a.learners) / str(a.seed), ROOT / a.folder)
