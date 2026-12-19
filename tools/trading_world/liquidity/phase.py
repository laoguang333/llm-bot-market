"""Change the submission time within matched minutes; pair on the minute."""

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np

from tools.trading_world.scenario import CODES

from .impact import ci, mean, reduce


def analyze(rows):
    phases = np.unique(rows["start"] % 120)

    def key(z):
        return (z["seed"], z["start"] // 120, z["side"])

    split = {
        int(j): {key(z): z for z in rows[rows["start"] % 120 == j]} for j in phases
    }
    common = sorted(set.intersection(*(set(m) for m in split.values())))
    aligned = {j: np.array([m[k] for k in common]) for j, m in split.items()}
    result = {}
    for phase, z in aligned.items():
        delta = z["last120"] - aligned[0]["last120"]
        # Diagnostic only: full execution is an outcome of the treatment.
        complete = (z["q120"] == z["target"]) & (aligned[0]["q120"] == z["target"])
        result[phase] = {
            "n": len(z),
            "both_filled": {
                "n": int(complete.sum()),
                "open": [mean(aligned[0][k][complete]) for k in ("last20", "last120")]
                if complete.any()
                else None,
                "offset": [mean(z[k][complete]) for k in ("last20", "last120")]
                if complete.any()
                else None,
            },
            "mean": {
                k: mean(z[k])
                for k in (
                    "q20",
                    "q120",
                    "last20",
                    "last120",
                    "mid120",
                    "last140",
                    "last240",
                    "displayed",
                    "allowed",
                    "net120_0",
                    "net120_2",
                )
            },
            "diff": mean(delta),
            "ci": ci(delta, z["seed"]),
        }
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument(
        "--reuse",
        action="store_true",
        help="Reuse the phase reduction in the same experiment folder",
    )
    args = p.parse_args()
    result = {}
    with duckdb.connect(config={"threads": 1, "preserve_insertion_order": True}) as db:
        for code in args.codes:
            raw = (
                dict(np.load(args.folder / f"{code}-trials.npz"))
                if args.reuse
                else reduce(db, args.folder, code)
            )
            result[code] = {k: analyze(rows) for k, rows in raw.items()}
            for arm in result[code]:
                print(
                    code,
                    arm,
                    [
                        round(z["mean"]["last120"], 2)
                        for z in result[code][arm].values()
                    ],
                )
    (args.folder / "phase.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
