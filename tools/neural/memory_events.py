"""Separate divergence on historical closes from the simulated whale intervention."""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from memory_features import WARM, context
from retail_data import PLAN, SOURCE, digest, duckdb, np


def events(close, ranges):
    x, confirmed = context(close, 1)
    dif, dea = x[:, 8], x[:, 10]
    # A test needs two lines on the same side now and 52 observed future closes.
    turns = np.flatnonzero(confirmed & (dif * dea > 0))
    turns = turns[(turns >= WARM - 1) & (turns + 52 < len(close))]
    out = []
    for t in turns:
        f = slice(t + 1, t + 53)
        side = np.sign(dif[t])
        unit = max(1.0, ranges[t - 19 : t + 1].mean())
        dif_cross = dif[f] * side <= 0
        dea_cross = dea[f] * side <= 0
        near = np.maximum(dif[f] * side, dea[f] * side) <= 0.25 * unit
        pull = ((close[t] - close[t + 1 : t + 21]) * side).max()
        age = int(np.rint(np.expm1(x[t, 9])))
        # Strata based entirely on what was visible at confirmation.
        bucket = (
            int(side),
            age // 24,
            int(abs(dif[t]) / unit),
            int(abs(dea[t]) / unit),
        )
        out.append(
            (
                min(2, int(abs(x[t, 14]))),
                bucket,
                [
                    dif_cross.any(),
                    (dif_cross & dea_cross).any(),
                    pull >= 2 * unit,
                    near.any(),
                ],
            )
        )
    return out


def describe(events):
    def summary(values):
        return {
            "n": len(values),
            "rate": np.mean(values, axis=0).tolist() if values else None,
        }

    groups = [[y for i, _, y in events if i == r] for r in range(3)]
    control = {}
    for i, key, y in events:
        if i == 0:
            control.setdefault(key, []).append(y)
    # Each matched divergence gets unit weight. A control may be used repeatedly.
    test, base = [], []
    means = {key: np.mean(y, axis=0) for key, y in control.items()}
    for i, key, y in events:
        if i == 2 and key in means:
            test.append(y)
            base.append(means[key])
    return {
        "raw": [summary(q) for q in groups],
        "matched": summary(test),
        "baseline": summary(base),
    }


def run(out):
    report = {
        "snapshot": PLAN["snapshot"],
        "dates": [PLAN["first"], PLAN["last"]],
        "metrics": [
            "dif_cross_52",
            "both_cross_52",
            "pull_2_ranges_20",
            "both_near_or_cross_52",
        ],
    }
    with duckdb.connect(config={"threads": 2}) as db:
        for interval in ("1m", "5m", "30m"):
            section = report[interval] = {}
            total = []
            for code in PLAN["products"]:
                path = SOURCE.parent / interval / f"{code}.parquet"
                data = db.execute(
                    """select day,decision_day,segment,contract,raw_close as c,
                     raw_high - raw_low as r from read_parquet(?)
                     where day between ? and ? order by day,minute""",
                    [str(path), PLAN["first"], PLAN["last"]],
                ).fetchnumpy()
                assert (data["decision_day"] < data["day"]).all()
                cut = (data["contract"][1:] != data["contract"][:-1]) | (
                    data["segment"][1:] != data["segment"][:-1]
                )
                breaks = np.r_[0, 1 + np.flatnonzero(cut), len(data["day"])]
                found = []
                for lo, hi in pairwise(breaks):
                    if hi - lo >= WARM + 52:
                        found.extend(events(data["c"][lo:hi], data["r"][lo:hi]))
                section[code] = {"sha256": digest(path), **describe(found)}
                total.extend((i, (code, *key), y) for i, key, y in found)
            section["total"] = describe(total)
            print(interval, section["total"], flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", "utf8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("docs/retail-memory/events.json"))
    run(p.parse_args().out)
