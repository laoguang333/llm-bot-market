"""Summaries and synchronized five-day block intervals for the V4 center study."""

import numpy as np

from script.dividend.experiment.center.study import DEST, WORK
from script.dividend.experiment.sell.results import save_csv


def load(name):
    return np.genfromtxt(
        WORK / f"{name}.csv", delimiter=",", names=True, dtype=None, encoding="utf-8"
    ).view(np.recarray)


def difference(g, yes, no, hit):
    """Rate difference in points. Random weights shared across stocks."""
    days = (g.day - 331) // 5
    weights = np.random.default_rng(569999045).multinomial(
        33, np.full(33, 1 / 33), size=2000
    )

    def rate(mask):
        n = np.bincount(days[mask], minlength=33)
        y = np.bincount(days[mask & hit], minlength=33)
        return np.r_[y.sum(), weights @ y] / np.r_[n.sum(), weights @ n]

    delta = 100 * (rate(yes) - rate(no))
    return np.round([delta[0], *np.nanquantile(delta[1:], [0.025, 0.975])], 2)


def tally(g, key):
    return {
        key + suffix: int((g[key] == i).sum())
        for suffix, i in (("_up", 1), ("_in", 0), ("_down", -1))
    }


def bins(g):
    return np.where(
        4 * g.reverse < 3 * g.change, -1, np.where(4 * g.reverse > 5 * g.change, 1, 0)
    )


def summarize():
    w, z = load("setups"), load("triples")
    formation, paths, intervals = [], [], []
    for label, test in (("early", False), ("late", True)):
        p = w[(w.day > 330) == test]
        x = z[(z.day > 330) == test]
        s = x[x.selected == 1]
        for i in (1, 0, -1, None):
            g = p if i is None else p[p.state == i]
            h = s if i is None else s[s.state == i]
            group = {"period": label, "state": "all" if i is None else i}
            for j in (-1, 0, 1, None):
                q = g if j is None else g[bins(g) == j]
                row = dict(
                    **group,
                    amplitude="all" if j is None else j,
                    n=len(q),
                    made=q.success.sum(),
                )
                for key in ("contra", "flip"):
                    sub = q[q[key] == 1]
                    row.update({key: len(sub), key + "_made": sub.success.sum()})
                formation.append(row)
            row = dict(**group, n=len(h))
            for key in ("core200", "outer200", "core960", "outer960", "first"):
                row.update(tally(h, key))
            row.update(
                tally(h[h.next_at > 0], "shift"), missing=int((h.next_at == 0).sum())
            )
            paths.append(row)
        print(label, "whole", len(x), "dense", x.dense.sum(), "centers", len(s))
        for d in (1, 0):
            q = x[x.dense == d]
            for k in ("active", "rotation", "passive", "funds", "flow"):
                print(
                    d,
                    k,
                    [
                        round(
                            float(
                                (q.side * q[k + str(i)] / q["volume" + str(i)]).mean()
                                * 100
                            ),
                            2,
                        )
                        for i in (1, 2, 3)
                    ],
                )
        for direction in (1, -1):
            g = s[s.first == direction]
            print(
                "first",
                direction,
                len(g),
                "opposite initiators",
                sum(direction * g.exit_active < 0),
                "rotation with exit",
                sum(direction * g.exit_rotation > 0),
                "passive rotation with exit",
                sum(direction * g.exit_passive > 0),
            )
            for held in (1, 0, -1):
                q = s[(s.first == direction) & (s.back == held)]
                print("departure", direction, held, len(q), tally(q, "later"))
        for k in (1, 0, -1):
            q = s[s.outer200 == k]
            print(
                "from",
                k,
                len(q),
                tally(q, "outer960"),
                tally(q[q.next_at > 0], "shift"),
            )
        for k in (0, 4):
            q = s[s.divergence == k]
            print(
                "MACD",
                k,
                len(q),
                "reversed",
                sum(q.side * q.outer200 == -1),
                "continued",
                sum(q.side * q.outer200 == 1),
            )

    def compare(name, g, yes, no, hit):
        delta, lo, hi = difference(g, yes, no, hit)
        intervals.append(
            {
                "name": name,
                "left": yes.sum(),
                "right": no.sum(),
                "delta": delta,
                "lo": lo,
                "hi": hi,
            }
        )

    j = bins(p)
    compare("similar_vs_deep", p, j == 0, j == 1, p.success == 1)
    for key in ("contra", "flip"):
        compare(
            key, p, (j == 0) & (p[key] == 1), (j == 0) & (p[key] == 0), p.success == 1
        )
    for key in ("outer200", "outer960"):
        for side in (1, -1):
            compare(
                key + "_" + str(side), s, s.state == 1, s.state == -1, s[key] == side
            )
    for direction in (1, -1, None):
        q = s[s.first != 0] if direction is None else s[s.first == direction]
        compare("held_" + str(direction), q, q.back == 1, q.back == 0, q.later == 1)
        held = q[q.back == 1]
        aligned = held.first * held.follow_funds > 0
        compare("funds_" + str(direction), held, aligned, ~aligned, held.later == 1)
        for h in (held[aligned], held[~aligned]):
            print("funds", direction, len(h), tally(h, "later"))
    for name, rows in [
        ("formation", formation),
        ("paths", paths),
        ("intervals", intervals),
    ]:
        save_csv(DEST / f"{name}.csv", rows)


if __name__ == "__main__":
    summarize()
