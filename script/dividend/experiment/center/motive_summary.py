"""Held-out diagnostics for paired prices, role flows, and private motives."""

import csv
from collections import defaultdict

import numpy as np

from script.dividend.analysis.episodes.bottoms import auc
from script.dividend.experiment.center.study import DEST, WORK
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.center.motive_models import MODELS
from script.dividend.experiment.sell.results import save_csv


def compare(rows):
    return {k: round(float(auc(rows, k)), 4) for k in MODELS}


def summary():
    groups = defaultdict(list)
    with (WORK / "forecast.csv").open(encoding="utf8") as f:
        for r in csv.DictReader(f):
            for key in MODELS:
                r[key] = float(r[key])
            groups[r["task"]].append(r)
    out = []
    for task, rows in groups.items():
        for stock in ("S1", "S2", "S3", "S4", "S5", "all"):
            q = [r for r in rows if stock == "all" or r["stock"] == stock]
            out.append(dict(task=task, stock=stock, n=len(q), **compare(q)))
        if task in ("first", "leave"):
            pairs = list(zip(rows[::2], rows[1::2], strict=True))
            require(
                all(
                    a["stock"] == b["stock"]
                    and a["at"] == b["at"]
                    and a["price_side"] == "1"
                    and b["price_side"] == "-1"
                    for a, b in pairs
                ),
                "pairing",
            )
            hits = [(a, b) for a, b in pairs if a["result"] != b["result"]]
            print(
                task,
                len(hits),
                "correct side among resolved",
                {
                    k: sum((a[k] > b[k]) == (a["result"] == "up") for a, b in hits)
                    for k in MODELS
                },
            )
            for key in MODELS:
                high = sorted(
                    (max(a, b, key=lambda r: r[key]) for a, b in pairs),
                    key=lambda r: -r[key],
                )[:434]
                print(
                    task, key, "top 434 unique", sum(r["result"] == "up" for r in high)
                )
    save_csv(DEST / "motive-stock.csv", out)
    # Equal retracement band from the earlier study. The signs of the
    # first two phases are already aligned to the direction of each leg.
    with (WORK / "formation-features.csv").open(encoding="utf8") as f:
        q = [
            r
            for r in csv.DictReader(f)
            if 0.75 <= np.exp(float(r["price_retrace"])) <= 1.25
        ]
    require(len(q) == 2726, "comparable retracements")
    records = []
    for name in ("rotation", "flow"):
        for field in ("gap", "bias"):
            for contra in (0, 1):
                for against in (0, 1):
                    sub = [
                        r
                        for r in q
                        if all(
                            float(r["roles_" + k + name + "net"]) < 0
                            for k in ("one", "two")
                        )
                        == contra
                        and all(
                            float(r["private_" + k + name + field]) < 0
                            for k in ("one", "two")
                        )
                        == against
                    ]
                    records.append(
                        {
                            "role": name,
                            "field": field,
                            "contrary_fills": contra,
                            "contrary_signal": against,
                            "n": len(sub),
                            "made": sum(r["result"] == "up" for r in sub),
                        }
                    )
    save_csv(DEST / "motive-formation.csv", records)


if __name__ == "__main__":
    summary()
