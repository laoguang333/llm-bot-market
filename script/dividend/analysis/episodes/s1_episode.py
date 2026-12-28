"""Portable V4 S1 episode. Export only from completed ledgers, never start a match."""

import argparse
import csv
from itertools import pairwise
from pathlib import Path

import numpy as np

from script.dividend.analysis.formation import Prints
from script.dividend.analysis.liquidity import HIT, ROOT, require
from script.dividend.analysis.macd_tape import BAR, DAY, OPEN, read_tape
from script.dividend.analysis.reentry import clock, core, participants, people
from script.dividend.experiment.sell.results import save_csv
from script.dividend.analysis.swing import bid_depth, final_pens

DEST = Path("docs/dividend/research/episodes/v4-s1-438209")
START, END = 437575, 439349
TOUCHES = (438347, 438402)
GROUPS = ("fund_tide", "fund_north", "fund_south", "rotation", "discount", "carry")
HEADER = (
    "tick",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "active_sell",
    *GROUPS,
    "rotation_to_funds",
    "funds_to_rotation",
    "near_bid",
)
TICKS = np.arange(START, END + 1)
TICKS = TICKS[TICKS % DAY < OPEN]


def order_events(pr, ids, gen):
    """Keep the matching engine's within-tick order and the two sides of each fill."""
    rows = []
    for t in TOUCHES:
        i, j = pr.events["tick"].searchsorted(np.array([t, t + 1], dtype="<u4"))
        for seq, ev in enumerate(pr.events[i:j], start=1):
            q, kind = int(ev["signed"]), ev["kind"]
            actor = pr.lut[t, ev["actor"]]
            maker = None
            if kind == HIT:
                idx = pr.hits.searchsorted(i + seq - 1)
                require(pr.hits[idx] == i + seq - 1, "maker index")
                maker = pr.lut[t, pr.makers[idx]]
            rows.append(
                {
                    "tick": t,
                    "seq": seq,
                    "event": ("post", "cancel", "pull", "hit")[kind],
                    "rest_side": "bid" if q > 0 else "ask",
                    "price": ev["price"],
                    "qty": abs(q),
                    "best_before": ev["before"],
                    "best_after": ev["after"],
                    "actor": ids[actor],
                    "generation": gen[actor],
                    "role": pr.groups[actor],
                    "maker": ids[maker] if maker is not None else "",
                    "maker_generation": gen[maker] if maker is not None else "",
                    "maker_role": pr.groups[maker] if maker is not None else "",
                }
            )
    return rows


def five(data):
    """Rebuild OHLCV and desk net buying, retaining the session clock across empty ticks."""
    require(np.array_equal(data["tick"], TICKS), "missing or misplaced tick")
    x = np.column_stack([data[n] for n in ("open", "high", "low", "close", "volume", *GROUPS[:3])])
    x = x.reshape(-1, BAR, 8)
    ok = x[:, :, 4] > 0
    require(ok.any(axis=1).all(), "missing five-tick bar")
    y = x.sum(axis=1)
    ix = np.arange(len(y))
    y[:, 0] = x[ix, ok.argmax(1), 0]
    y[:, 1] = x[:, :, 1].max(1)
    y[:, 2] = np.where(ok, x[:, :, 2], 2**30).min(1)
    y[:, 3] = x[ix, BAR - 1 - ok[:, ::-1].argmax(1), 3]
    return y


def export(folder):
    official = read_tape(ROOT / "official")[0]
    labels, lut, ids, gen, _ = people(ROOT / "official")
    pr = Prints(ROOT / "formation/replay", "S1", lut, labels)
    events, bu, se, q = participants(pr, START - 1, END)
    t = events["tick"]
    data = np.zeros(len(TICKS), dtype=[(k, "<i8") for k in HEADER])
    data["tick"] = TICKS
    data["near_bid"] = bid_depth(pr.events, START - 1, END)
    ix = TICKS.searchsorted(t)
    require(np.array_equal(TICKS[ix], t), "trade outside session")
    first = np.r_[True, t[1:] != t[:-1]]
    px = events["price"].astype(np.int64)
    data["open"][ix[first]] = px[first]
    last = np.r_[first[1:], True]
    data["close"][ix[last]] = px[last]
    data["high"][ix[first]] = np.maximum.reduceat(px, np.flatnonzero(first))
    data["low"][ix[first]] = np.minimum.reduceat(px, np.flatnonzero(first))

    def total(weight):
        return np.bincount(ix, weight, minlength=len(TICKS)).astype(np.int64)

    data["volume"] = total(q)
    data["active_sell"] = total(q * (events["signed"] > 0))
    for role in GROUPS:
        who = labels == role
        data[role] = total(q * (who[bu].astype(int) - who[se]))
    fund = np.char.startswith(labels, "fund_")
    rot = labels == "rotation"
    data["rotation_to_funds"] = total(q * rot[se] * fund[bu])
    data["funds_to_rotation"] = total(q * rot[bu] * fund[se])
    require(np.array_equal(five(data), official[clock(START) // BAR : clock(END) // BAR + 1]), "V4 tape")
    folder.mkdir(parents=True, exist_ok=True)
    np.savetxt(folder / "ticks.csv", data, fmt="%d", delimiter=",", header=",".join(HEADER), comments="")
    save_csv(folder / "touches.csv", order_events(pr, ids, gen))


def interval(data, start, end):
    return data[(data["tick"] > start) & (data["tick"] <= end)]


def study(data):
    """Anchor the old center and locate the last three overlapping strokes before recovery."""
    raw = five(data)
    t = TICKS[BAR - 1 :: BAR]
    pens = final_pens(raw)
    down = pens[1:5]
    require([t[p.row] for p in down] == [437739, 438029, 438084, 438129], "original center")
    old = (max(down[0].low, down[2].low), min(down[1].high, down[3].high))
    one = data[data["volume"] > 0]
    points = final_pens(np.column_stack([one[n] for n in HEADER[1:5]]))
    # Compare every consecutive down-up-down triple between the low and the
    # sustained exit. These sliding windows can overlap and are not independent.
    after = one[one["tick"] > 438209]
    last_inside = np.flatnonzero(after["low"] <= old[1])[-1]
    exit_at = int(after["tick"][last_inside + 1])
    p = [pt for pt in points if 438209 < one["tick"][pt.row] < exit_at]
    windows = []
    for i in range(len(p) - 3):
        if p[i].side < 0:
            continue
        group = p[i : i + 4]
        lo, hi = core(group)
        if lo < hi:
            windows.append((group, lo, hi))
    require(bool(windows), "no overlapping strokes")
    group, lo, hi = windows[-1]
    j = points.index(group[-1])
    focus = group + points[j + 1 : j + 5]
    anchors = [(int(one["tick"][v.row]), v.high if v.side == 1 else v.low) for v in focus]
    require(len(focus) == 8, "incomplete pullbacks")
    for (at, p0), (stop, p1) in pairwise(anchors):
        block = interval(data, at, stop)
        extreme = block["high"].max() if p1 > p0 else block["low"][block["volume"] > 0].min()
        require(extreme == p1, "traded extreme and pen differ")
    return raw, old, (lo, hi), anchors, exit_at


def verify(data, book):
    """Existing phase totals and both order streams are independent of the chart."""
    with (DEST.parent.parent / "swing/s1-flows.csv").open(encoding="utf-8") as src:
        for row in csv.DictReader(src):
            s = interval(data, int(row["start"]), int(row["end"]))
            for name in (
                "volume",
                "active_sell",
                "rotation",
                "discount",
                "carry",
                "rotation_to_funds",
                "funds_to_rotation",
            ):
                key = name + "_net" if name in GROUPS else name
                require(s[name].sum() == int(row[key]), key)
            require(sum(s[role].sum() for role in GROUPS[:3]) == int(row["funds_net"]), "fund net")
            require(round(float(s["near_bid"].mean()), 2) == float(row["near_bid"]), "near bid")
    for t in TOUCHES:
        rows = [v for v in book if int(v["tick"]) == t]
        require([int(v["seq"]) for v in rows] == list(range(1, len(rows) + 1)), "event sequence")
        best = {}
        for r in rows:
            side = r["rest_side"]
            if side in best:
                require(r["best_before"] == best[side], "broken quote sequence")
            best[side] = r["best_after"]
        hits = [v for v in rows if v["event"] == "hit"]
        px = [int(v["price"]) for v in hits]
        q = [int(v["qty"]) for v in hits]
        actual = (
            px[0],
            max(px),
            min(px),
            px[-1],
            sum(q),
            sum(v for v, r in zip(q, hits, strict=True) if r["rest_side"] == "bid"),
        )
        observed = data[data["tick"] == t][0]
        require(actual == tuple(observed[key] for key in HEADER[1:7]), "touch price/volume")
        for v in hits:
            if int(v["price"]) == min(px):
                print(
                    t, v["role"], "sells" if v["rest_side"] == "bid" else "buys", v["qty"], "at", min(px)
                )


def load(folder):
    data = np.genfromtxt(
        folder / "ticks.csv", names=True, dtype=np.int64, delimiter=",", encoding="utf-8"
    )
    with (folder / "touches.csv").open(encoding="utf-8") as src:
        book = list(csv.DictReader(src))
    verify(data, book)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="rebuild from the V4 book archive")
    parser.add_argument("--folder", type=Path, default=DEST)
    args = parser.parse_args()
    if args.refresh:
        export(args.folder)
    data = load(args.folder)
    raw, old, small, anchors, leave = study(data)
    print("5t", old, "1t", small, "pivots", anchors, "sustained exit", leave)
    for (left, _), (right, _) in pairwise(anchors):
        part = interval(data, left, right)
        print(
            left,
            right,
            "desks",
            sum(part[r].sum() for r in GROUPS[:3]),
            "rotation",
            part["rotation"].sum(),
        )
    from script.dividend.replay.s1_episode_plot import plot

    plot(args.folder, data, raw, old, small, anchors)


if __name__ == "__main__":
    main()
