"""Freeze only raw minute closes and continuity keys from the five futures."""

import argparse
import json
from pathlib import Path

from retail_data import PLAN, ROOT, SOURCE, digest, duckdb, np


def export(folder, code):
    path = SOURCE / f"{code}.parquet"
    expected = json.loads((ROOT / f"models/retail-v2/{code}.fit.json").read_text())[
        "data"
    ]
    assert (
        digest(path) == expected["sha256"] and expected["snapshot"] == PLAN["snapshot"]
    )
    with duckdb.connect(config={"threads": 2}) as db:
        d = db.execute(
            """select day, minute, contract, segment, decision_day, raw_close
               from read_parquet(?) where day between ? and ? order by day,minute""",
            [str(path), PLAN["first"], PLAN["last"]],
        ).fetchnumpy()
    c, day = d["raw_close"], d["day"]
    assert (d["decision_day"] < day).all() and np.isfinite(c).all() and (c > 0).all()
    assert np.allclose(c, c.round(), atol=1e-7, rtol=0), "expected integer quote units"
    change = (d["contract"][1:] != d["contract"][:-1]) | (
        d["segment"][1:] != d["segment"][:-1]
    )
    session = change | (np.diff(day) != 0) | (np.diff(d["minute"]) != 1)
    np.savez(
        folder / f"{code}.npz",
        close=c.round().astype("int64"),
        day=day,
        segment=np.cumsum(np.r_[False, change]),
        session=np.cumsum(np.r_[False, session]),
        source=expected["sha256"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    for code in PLAN["products"]:
        export(args.folder, code)
