"""Trace the first outside trade in the first four-close departure, down to book events."""

import csv
from collections import Counter

import numpy as np

from script.dividend.experiment.center.study import DEST, WORK
from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import ROOT, require, roles
from script.dividend.analysis.macd_tape import NAMES, tick
from script.dividend.experiment.sell.results import save_csv


def cross(events, hit, side, edge):
    # Last transition into the outside region on the resting side. A new
    # quote after an empty book is marked separately from a price improvement.
    bid = events[hit]["signed"] > 0
    n = 256
    while True:
        start = max(0, hit - n)
        q = events[start:hit]

        def outside(p):
            return (p != 0) & (side * (p.astype(np.int64) - edge) > 0)

        same = (q["signed"] > 0) == bid
        changed = same & (q["before"] != q["after"])
        if changed.any():
            require(
                q["after"][np.flatnonzero(changed)[-1]] == events[hit]["price"], "touch"
            )
        transitions = np.flatnonzero(
            changed & outside(q["after"]) & ~outside(q["before"])
        )
        if len(transitions):
            return q[transitions[-1]]
        require(start > 0, "no prior crossing")
        n *= 2


def participants(tape, rotation, start, end, d):
    trades, makers = tape.leg(start, end)
    t = trades["tick"]
    taker = tape.lut[t, trades["actor"]]
    maker = tape.lut[t, makers]
    volume = d * trades["signed"]
    n = len(rotation)
    net = np.bincount(maker, volume, minlength=n) - np.bincount(
        taker, volume, minlength=n
    )
    return net[rotation]


def trace():
    groups, lut = roles(ROOT / "official", by_person=True)
    rotation = np.array([r == "rotation" for r in groups])

    def who(t, a):
        g = groups[lut[t, a]]
        return "funds" if g.startswith("fund_") else g

    with (DEST / "motive-leave.csv").open(encoding="utf8") as f:
        forks = {(r["stock"], int(r["at"])) for r in csv.DictReader(f)}
    with (WORK / "triples.csv").open(encoding="utf8") as f:
        rows = [
            r
            for r in csv.DictReader(f)
            if r["selected"] == "1"
            and r["first"] != "0"
            and (
                int(r["day"]) > 330
                or (r["stock"], tick(int(r["t"]) + int(r["delay"]) // 5 - 4)) in forks
            )
        ]
    ledger = []
    people = []
    for stock in NAMES:
        tape = Prints(ROOT / "formation/replay", stock, lut, groups)
        for r in rows:
            if r["stock"] != stock:
                continue
            d = int(r["first"])
            edge = int(r["high" if d > 0 else "low"])
            j = int(r["t"]) + int(r["delay"]) // 5 - 4
            if int(r["day"]) > 330:
                prior = participants(
                    tape, rotation, tick(int(r["a"])) + 1, int(r["at"]), d
                )
                departure = participants(
                    tape, rotation, tick(j + 1) - 4, tick(j + 4), d
                )
                require(
                    departure.sum() == d * int(r["exit_rotation"]), "rotation exits"
                )
                pos = departure > 0
                data = {"stock": stock, "at": r["at"], "side": d, "state": r["state"]}
                for key, mask in (
                    ("opposite", prior < 0),
                    ("flat", prior == 0),
                    ("same", prior > 0),
                ):
                    data[key + "_people"] = int((pos & mask).sum())
                    data[key + "_shares"] = int(departure[pos & mask].sum())
                people.append(data)
            lo, hi = tape.times.searchsorted([tick(j + 1) - 4, tick(j + 1) + 1])
            ids = tape.hits[lo:hi]
            q = tape.events[ids]
            k = int(np.flatnonzero(d * (q["price"].astype(np.int64) - edge) > 0)[0])
            h = q[k]
            event = cross(tape.events, int(ids[k]), d, edge)
            action = ("post", "cancel", "pull", "hit")[event["kind"]]
            along = int(h["signed"] * d < 0)
            ledger.append(
                {
                    "stock": stock,
                    "at": r["at"],
                    "state": r["state"],
                    "side": d,
                    "edge": edge,
                    "from_tick": tick(j + 1) - 4,
                    "hit_tick": h["tick"],
                    "price": h["price"],
                    "hit_shares": abs(h["signed"]),
                    "along": along,
                    "taker": who(h["tick"], h["actor"]),
                    "maker": who(h["tick"], tape.makers[lo + k]),
                    "taker_slot": h["actor"],
                    "maker_slot": tape.makers[lo + k],
                    "slot": event["actor"],
                    "move_tick": event["tick"],
                    "before": event["before"],
                    "after": event["after"],
                    "move_shares": abs(event["signed"]),
                    "action": action,
                    "actor": who(event["tick"], event["actor"]),
                    "held": r["back"],
                    "later": r["later"],
                }
            )
    early = [r for r in ledger if int(r["at"]) < 330 * 1200]
    ledger = [r for r in ledger if int(r["at"]) >= 330 * 1200]
    require(len(early) == 36 and len(ledger) == 704, "crossing ledger")
    require(len(people) == 704, "membership coverage")
    save_csv(DEST / "motive-people.csv", people)
    save_csv(WORK / "cross.csv", ledger + early)
    for s in (1, -1, None):
        q = [r for r in ledger if s is None or r["side"] == s]
        print(
            s,
            len(q),
            Counter(r["along"] for r in q),
            sum(r["before"] == 0 for r in q),
            sum(r["move_tick"] < r["from_tick"] for r in q),
        )
        print(Counter((r["along"], r["action"]) for r in q))
        for k in ("taker", "maker", "actor"):
            print(k, Counter(r[k] for r in q).most_common(6))


if __name__ == "__main__":
    trace()
