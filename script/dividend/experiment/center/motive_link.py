import csv
from collections import Counter

import numpy as np

from script.dividend.experiment.center.study import DEST, WORK
from script.dividend.analysis.liquidity import ROOT, require, roles
from script.dividend.analysis.macd_tape import NAMES, tick
from script.dividend.experiment.center.motive_trace import AUDIT, GROUP, ROLES, ROW
from script.dividend.experiment.sell.results import save_csv


def motive(q, d):
    # Interpret a desired change using its target relative to the neutral position.
    gap = (int(q["target"]) - int(q["held"])) * d
    target = (int(q["target"]) - int(q["base"])) * d
    score = float(q["score"]) * d / q["entry"]
    stripped = float(q["no_trend"]) * d / q["entry"]
    if gap <= 0:
        return "other"
    if target <= 0:
        return "restore"
    if score < 1:
        return "latched_or_scaled"
    if q["role"] != 1:
        return "signal"
    return "income_alone" if stripped >= 1 else "needs_trend"


def history(q, at, t, slot, stock, lut, d):
    # Never carry an earlier tenant's opinion over to the new account.
    same = q[(q["slot"] == slot) & (q["stock"] == stock)]
    same = same[lut[same["tick"], slot] == lut[t, slot]]
    fields = {}
    for label, selected in [
        ("center", same[same["tick"] <= at][-1:]),
        (
            "switch",
            same[(same["tick"] > at) & (same["bias"] == d) & (same["old"] != d)][-1:],
        ),
    ]:
        for col in ("tick", "held", "target", "bias"):
            fields[label + "_" + col] = int(selected[col][0]) if len(selected) else ""
    return fields


def link():
    with (WORK / "cross.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    trace = np.memmap(AUDIT / "motives.bin", dtype=ROW, mode="r")
    _, lut = roles(ROOT / "official", by_person=True)
    with (WORK / "triples.csv").open(encoding="utf8") as f:
        starts = {
            (r["stock"], r["at"]): tick(int(r["a"]))
            for r in csv.DictReader(f)
            if r["selected"] == "1"
        }
    left = trace["tick"].searchsorted(
        np.array([starts[r["stock"], r["at"]] + 1 for r in rows], np.uint32)
    )
    ticks = np.array([int(r["move_tick"]) for r in rows], np.uint32)
    lo = trace["tick"].searchsorted(ticks)
    hi = trace["tick"].searchsorted(ticks, side="right")
    for r, a, i, j in zip(rows, left, lo, hi, strict=True):
        r["motive"] = "unobserved"
        for k in (
            "held_shares",
            "neutral",
            "target",
            "score",
            "threshold",
            "income_only",
            "defensive",
        ):
            r[k] = ""
        for label in ("center", "switch"):
            for col in ("tick", "held", "target", "bias"):
                r[label + "_" + col] = ""
        if r["actor"] not in ROLES or r["action"] not in ("post", "hit"):
            continue
        q = trace[i:j]
        found = q[
            (q["slot"] == int(r["slot"])) & (q["stock"] == NAMES.index(r["stock"]))
        ]
        require(len(found) <= 1, "multiple decisions")
        if len(found) == 0:
            continue
        p = found[0]
        require(ROLES[GROUP.index(int(p["role"]))] == r["actor"], "wrong bot")
        d = int(r["side"])
        reverse_post = r["action"] == "post" and r["along"] == "1"
        require(not reverse_post or r["before"] == "0", "post into occupied book")
        r.update(
            history(
                trace[a:j],
                int(r["at"]),
                int(r["move_tick"]),
                int(r["slot"]),
                NAMES.index(r["stock"]),
                lut,
                d,
            )
        )
        r.update(
            held_shares=p["held"],
            neutral=p["base"],
            target=p["target"],
            score=round(float(p["score"]), 3),
            threshold=round(float(p["entry"]), 3),
            defensive=p["defensive"],
            income_only=round(float(p["no_trend"]), 3)
            if r["actor"] == "rotation"
            else "",
            motive="opposite_quote" if reverse_post else motive(p, d),
        )
    save_csv(DEST / "motive-fork-cross.csv", rows[704:])
    rows = rows[:704]
    save_csv(DEST / "motive-cross.csv", rows)
    for group in ("rotation", "flow", "trend"):
        a = [r for r in rows if r["actor"] == group]
        for side in ("1", "-1", None):
            b = [r for r in a if side is None or r["side"] == side]
            print(group, side, len(b), Counter(r["motive"] for r in b))


if __name__ == "__main__":
    link()
