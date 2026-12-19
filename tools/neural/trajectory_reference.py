"""Change only the reference years. Reuse the exported, unaltered simulation hours."""

import argparse
import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import CODES, LOOK, continuous, load_tape, windows_build_budget
from historical_report import path_score, unpack, write
from historical_run import launches
from ladder_report import average
from shape_compare import features, score
from trajectory_report import HOME, OUT

YEARS = (2018, 2019, 2020, 2021)
LABELS = ("before", "eval-final", "after")


def comparison(reference, simulations):
    real = path_score(reference, reference)
    data = {
        k: real[k]
        for k in (
            "body",
            "strong_run",
            "range_ticks",
            "volume_cv",
            "volume_range",
            "double_rising",
        )
    }
    data["hours"] = len(reference)
    target = features(reference)
    for name, sample in simulations.items():
        for group, value in score(sample, target).items():
            data[name + "_" + group] = float(value)
    return data


def measure(view):
    if view["selected"] != "eval-response" or set(view["codes"]) != set(CODES):
        raise ValueError("expected the full response study")
    rows = []
    hashes = {}
    for code in CODES:
        simulations = {k: features(unpack(view["paths"][k][code])) for k in LABELS}
        tape = load_tape(code, min(YEARS) * 10000 + 101, max(YEARS) * 10000 + 1231)
        hashes[code] = tape.sha
        starts = launches(tape, min(YEARS) * 10000 + 101)
        assert (np.diff(starts) >= 60).all()
        for year in YEARS:
            cut = starts[tape.day[starts] // 10000 == year]
            assert len(cut) > 0
            assert np.array_equal(tape.segment[cut - LOOK], tape.segment[cut + 59])
            bars = tape.raw[cut[:, None] + np.arange(60)]
            reference = continuous(bars, tape.raw[cut - 1, 3])
            rows.append(
                {
                    "code": code,
                    "year": year,
                    "metrics": comparison(reference, simulations),
                }
            )

    def pooled(items):
        data = average(items)
        data["hours"] = sum(r["hours"] for r in items)
        return data

    return {
        "sha256": hashes,
        "simulation": {
            "seed": view["seed"],
            "count": view["count"],
            "selected": view["selected"],
        },
        "all": pooled([r["metrics"] for r in rows]),
        "years": {
            str(y): pooled([r["metrics"] for r in rows if r["year"] == y])
            for y in YEARS
        },
        "rows": rows,
    }


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", type=Path, default=HOME / "markets.js")
    parser.add_argument("--out", type=Path, default=OUT / "early.json")
    a = parser.parse_args()
    x = json.loads(a.view.read_text("utf8").split("=", 1)[1])
    result = measure(x)
    a.out.parent.mkdir(exist_ok=True, parents=True)
    write(a.out, result)
    print("hours, original, fixed, responsive")
    for label, t in {**result["years"], "all": result["all"]}.items():
        print(label, t["hours"], *[round(t[k + "_all"], 4) for k in LABELS])
