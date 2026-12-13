"""Compare held-out forecasts and matched five-pulse interventions."""

import argparse
import gzip
import json
from pathlib import Path
from statistics import mean

from horizon_report import grouped_diff
from horizon_run import CODES, ROOT

POLICIES = ("macd", "pressure", "indicator", "joint", "cascade")


def forecasts(models):
    fits = [
        json.loads((models / f"{code}.fit.json").read_text("utf8")) for code in CODES
    ]
    result = {}
    for group in zip(*fits, strict=True):
        seconds = group[0]["seconds"]
        assert all(r["seconds"] == seconds for r in group)
        entry = result[str(seconds)] = {"n": sum(r["aligned"] for r in group)}
        for policy in POLICIES:
            metrics = [r["metrics"][policy] for r in group]
            summary = entry[policy] = {
                k: mean(m[k] for m in metrics) for k in metrics[0] if k != "forecast"
            }
            summary["better"] = sum(
                r["metrics"][policy]["loss"] < r["metrics"]["macd"]["loss"]
                for r in group
            )
            if "forecast" not in metrics[0]:
                continue
            for rows in zip(*(m["forecast"] for m in metrics), strict=True):
                bars = rows[0]["bars"]
                assert all(r["bars"] == bars for r in rows)
                f = summary[str(bars)] = {"n": sum(r["n"] for r in rows)}
                if "signal" in rows[0]:
                    for i, key in enumerate(("dif", "dea", "excess_dif", "excess_dea")):
                        scores = [r["signal"][i] for r in rows if r["signal"][i]]
                        if not scores:
                            continue
                        f[key] = {
                            k: mean(m[k] for m in scores) for k in scores[0] if k != "n"
                        }
                        f[key]["n"] = sum(m["n"] for m in scores)
                if "loss" in rows[0]:
                    for i, key in enumerate(("active", "passive", "up", "down")):
                        f[key] = {
                            k: mean(r[k][i] for r in rows) for k in ("loss", "prior")
                        }
    return result


def key(r):
    return r["seed"], r["code"], r["arm"], r["side"]


def read_market(root, policy):
    with gzip.open(root / policy / "episodes.json.gz", "rt", encoding="utf8") as f:
        rows = json.load(f)
    assert rows and len({key(r) for r in rows}) == len(rows)
    assert all(r["arm"] == "private" and r["side"] == 1 for r in rows)
    samples = []
    for r in rows:
        waves = r["plans"]["waves"]
        prev = [w["previous_effect"] for w in waves]
        assert len(prev) == 5 and not prev[0]
        dip_diff = [w["dip"] - w["solo_dip"] for w in waves]
        assert dip_diff[0] == 0
        # OLS slope over waves 2..5. The first wave is identically zero by design.
        slope = sum((i - 2.5) * prev[i] for i in range(1, 5)) / 5
        samples.append(
            {
                "key": key(r),
                "seed": r["seed"],
                "dose": r["dose"],
                "four": all(w["rise"] > 0 for w in waves[:4]),
                "five": r["five"],
                "five_deep": r["five_deep"],
                "late": r["late"],
                "prior": prev[-1],
                "slope": slope,
                "effect": waves[-1]["effect"],
                "solo": waves[-1]["solo"],
                "dip": waves[-1]["dip"],
                "solo_dip": waves[-1]["solo_dip"],
                "extra_dip": dip_diff[-1],
                "extra_dips": dip_diff,
                "dips": [w["dip"] for w in waves],
                "dip_change": waves[-1]["dip"] - waves[0]["dip"],
                "last_deep": int(waves[-1]["deep"]),
                "by_wave": prev,
                "matched": waves[-1]["executed"] == waves[-1]["solo_qty"] == r["dose"],
            }
        )
    return sorted(samples, key=lambda r: r["key"])


def summarize(rows):
    four = [r for r in rows if r["four"]]
    complete = [r for r in rows if r["matched"]]
    return {
        "n": len(rows),
        "seeds": len({r["seed"] for r in rows}),
        **{
            k: sum(r[k] for r in rows)
            for k in ("four", "five", "five_deep", "late", "last_deep")
        },
        **{
            k: grouped_diff(rows, lambda r, k=k: r[k])
            for k in (
                "effect",
                "solo",
                "prior",
                "slope",
                "dip",
                "dip_change",
                "solo_dip",
                "extra_dip",
            )
        },
        "by_wave": [
            grouped_diff(rows, lambda r, i=i: r["by_wave"][i]) for i in range(5)
        ],
        "dips": [grouped_diff(rows, lambda r, i=i: r["dips"][i]) for i in range(5)],
        "after_four": grouped_diff(four, lambda r: r["prior"]) if four else None,
        "extra_dips": [
            grouped_diff(rows, lambda r, i=i: r["extra_dips"][i]) for i in range(5)
        ],
        "after_four_extra_dip": grouped_diff(four, lambda r: r["extra_dip"])
        if four
        else None,
        "complete": len(complete),
        "full_size": grouped_diff(complete, lambda r: r["prior"]) if complete else None,
    }


def contrast(rows, control):
    assert [(r["key"], r["dose"]) for r in rows] == [
        (r["key"], r["dose"]) for r in control
    ]
    pairs = [
        {"seed": r["seed"], "a": r, "b": c} for r, c in zip(rows, control, strict=True)
    ]
    return {
        k: grouped_diff(pairs, lambda p, k=k: p["a"][k] - p["b"][k])
        for k in (
            "prior",
            "slope",
            "five",
            "five_deep",
            "dip",
            "dip_change",
            "extra_dip",
            "last_deep",
        )
    }


def markets(roots):
    paths = {
        p: [row for root in roots for row in read_market(root, p)] for p in POLICIES
    }
    for rows in paths.values():
        assert len({r["key"] for r in rows}) == len(rows)
    return {
        "market": {p: summarize(rows) for p, rows in paths.items()},
        "difference": {
            f"{p}-{q}": contrast(paths[p], paths[q])
            for p, q in [*((p, "macd") for p in POLICIES[1:]), ("cascade", "joint")]
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, default=ROOT / "models/retail-outlook")
    parser.add_argument("--out", type=Path, default=ROOT / "docs/retail-outlook")
    parser.add_argument(
        "--pool",
        type=Path,
        nargs="+",
        help="Also pool disjoint seed sets for a descriptive summary",
    )
    args = parser.parse_args()
    data = {"forecast": forecasts(args.models), **markets([args.out])}
    if args.pool:
        data["pooled"] = markets([args.out, *args.pool])
    (args.out / "comparison.json").write_text(
        json.dumps(data, indent=2, allow_nan=False) + "\n", "utf8"
    )
