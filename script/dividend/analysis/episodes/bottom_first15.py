"""Compare the first three completed bars of V4 bottoms before a range exit."""

from collections import Counter
from itertools import pairwise

import numpy as np

from script.dividend.analysis.episodes.bottom_accounts import exposure
from script.dividend.analysis.episodes.bottoms import load_events, sample
from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd_tape import NAMES, read_tape, tick
from script.dividend.analysis.reentry import amounts, clock, participants, people
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.experiment.sell.results import save_csv


def cross_stock(legs, labels, slots, gens):
    """Same traders across all five original books. Amounts exclude fees and dividends."""
    n = len(labels)
    j = NAMES.index("S2")
    before = exposure(legs[j][0], n)[0]
    ids = np.flatnonzero((labels == "rotation") & (before > 0))
    require(len(ids) == 59 and before[ids].sum() == 2217, "original S2 buyers")
    future = np.concatenate([leg[0] for leg in legs[j][1:]])
    require(int(future["tick"][future["price"] < 2974][0]) == 578611, "first S2 breach")
    rows = []
    for k, end in enumerate((0, 15, 20, 40, 200)):
        net = []
        for book in legs:
            ev, buy, sell, qty = book[k]
            value = ev["price"] * qty
            net.append(amounts(buy, value, n) - amounts(sell, value, n))
        shares = exposure(legs[j][k], n)[0]
        s3 = exposure(legs[NAMES.index("S3")][k], n)[0]
        for i in ids:
            rows.append(dict(slot=slots[i], generation=gens[i], end=end, shares_s2=shares[i],
                             shares_s3=s3[i],
                             **{s: net[m][i] for m, s in enumerate(NAMES)}))
    require(sum(r["shares_s2"] for r in rows if r["end"]) == -1171, "S2 gross ledger")
    save_csv(DEST / "bottom-switch.csv", rows)


def measure():
    tape = read_tape(ROOT / "official")
    events = sample(tape)
    test = {(r["stock"], r["at"]): r for r in load_events()}
    labels, lut, slots, gens, _ = people(ROOT / "official")
    legs = []
    at_s2 = 578594
    rotation = labels == "rotation"
    j = clock(at_s2) // 5
    save_csv(DEST / "bottom-peers.csv", [
        dict(stock=stock, offset=(i-j)*5, **dict(zip(("open", "high", "low", "close", "volume"), x[i, :5])))
        for stock, x in zip(NAMES, tape, strict=True) for i in range(j-37, j+41)
    ])
    for k, (stock, x) in enumerate(zip(NAMES, tape, strict=True)):
        pr = Prints(ROOT / "formation/replay", stock, lut, labels)
        edges = [578409, at_s2, at_s2 + 15, at_s2 + 20, at_s2 + 40, at_s2 + 200]
        legs.append([participants(pr, a, b) for a, b in pairwise(edges)])
        for r in events:
            if r["stock"] != stock:
                continue
            at, i = r["at"], r["t"]
            if r["split"] == "test":
                old = test.pop((stock, at))
                require(old["result"] == r["result"], "changed outcome")
            bars = x[i+1:i+4]
            if bars[:, 2].min() < r["floor"] or bars[:, 1].max() > r["r"] or not bars[:, 4].all():
                continue

            def flow(start, end):
                return exposure(participants(pr, tick(start), tick(end)), len(labels))

            prior, v, _ = flow(r["a"], i)
            first, size, buy = flow(i, i+3)
            rest, later, _ = flow(i+3, i+40)
            require(v == r["volume"] and size == bars[:, 4].sum(), "volume")
            buyers = rotation & (prior > 0)
            add, tail = first[buyers].sum(), rest[buyers].sum()
            if r["split"] == "test":
                require(round(old["future_add"] * (size + later)) == add + tail, "buyer attribution")
            require(tape[:, [i, i+3], 3].min() > 0, "missing peer close")
            change = tape[:, i+3, 3] / tape[:, i, 3] - 1
            yield dict(stock=stock, at=at, split=r["split"], close_change=bars[-1, 3]-r["close"],
                       rank=1+int((change > change[k]).sum()),
                       volume=size, active=2*buy-size, buyers=add, rotation=first[rotation].sum(),
                       later_buyers=tail, result=r["result"])
    require(not test, "missing test events")
    cross_stock(legs, labels, slots, gens)


def main():
    rows = list(measure())
    save_csv(DEST / "bottom-first15.csv", rows)
    print(Counter(r["split"] for r in rows))


if __name__ == "__main__":
    main()
