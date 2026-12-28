"""Trace S4's formation, two failed probes and eventual upside departure."""

import json

import numpy as np

from script.dividend.experiment.center.study import DEST, WORK
from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import ROOT, require, roles
from script.dividend.experiment.center.motive_trace import AUDIT, ROW
from script.dividend.experiment.sell.results import save_csv


def episode():
    groups, lut = roles(ROOT / "official", by_person=True)
    for slot, name in [(101, "rotation"), (54, "flow"), (64, "flow")]:
        tenant = lut[18154:18440, slot]
        require(len(np.unique(tenant)) == 1 and groups[tenant[0]] == name, "tenant")
    tape = Prints(ROOT / "formation/replay", "S4", lut, groups)
    choices = np.memmap(AUDIT / "motives.bin", mode="r", dtype=ROW)
    lo, hi = choices["tick"].searchsorted(np.array([18154, 18440], np.uint32))
    q = choices[lo:hi]
    q = q[
        (q["stock"] == 3)
        & ((q["slot"] == 101) | ((q["tick"] == 18421) & np.isin(q["slot"], [54, 64])))
    ]
    fills, makers = tape.leg(18154, 18439)
    with (WORK / "causes/turn-run/results.jsonl").open("rb") as f:
        baseline = next(
            r
            for r in map(json.loads, f)
            if r["case"]["at"] == 18194 and not r["pause"] and not r["mute"]
        )
    require(baseline["case"]["stock"] == 3, "wrong stock")
    rows = []

    def add(t, event, **values):
        row = dict.fromkeys(
            [
                "tick",
                "event",
                "slot",
                "held",
                "base",
                "target",
                "score",
                "entry",
                "bias",
                "net",
                "price",
                "before",
                "after",
            ],
            "",
        )
        row.update(tick=t, event=event, **values)
        rows.append(row)

    for x in q:
        if x["bias"] != x["old"] or x["tick"] == 18421:
            add(
                x["tick"],
                "decision",
                slot=x["slot"],
                held=x["held"],
                base=x["base"],
                target=x["target"],
                score=round(float(x["score"]), 3),
                entry=round(float(x["entry"]), 3),
                bias=x["bias"],
            )
    for h, maker in zip(fills, makers, strict=True):
        actor = h["actor"]
        if 101 not in (actor, maker) and not (h["tick"] == 18421 and actor in (54, 64)):
            continue
        passive = maker == 101
        add(
            h["tick"],
            "maker" if passive else "taker",
            slot=maker if passive else actor,
            net=h["signed"] if passive else -h["signed"],
            price=h["price"],
            before=h["before"],
            after=h["after"],
        )
    for i, bar in enumerate(baseline["bars"][:49]):
        add(18199 + 5 * i, "close", price=bar[3])
    for start, stop, total in ((18154, 18319, -68), (18320, 18439, 65)):
        require(
            sum(
                int(r["net"])
                for r in rows
                if r["slot"] == 101
                and r["event"] != "decision"
                and start <= r["tick"] <= stop
            )
            == total,
            "net position",
        )
    save_csv(DEST / "motive-case.csv", sorted(rows, key=lambda r: r["tick"]))


if __name__ == "__main__":
    episode()
