"""Recover V4 S1 volume and trading roles on the original and two forked tapes.

No simulator is launched. --refresh requires the existing audit archive.
A zone is a retrospective three-stroke intersection, not a recursive count.
"""

import argparse
import csv
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.reentry import clock, later
from script.dividend.analysis.episodes.s1_episode import DEST, load
from script.dividend.analysis.episodes.s1_evolution import (
    CASE,
    FOLDER,
    NEXT,
    PREFIX,
    TRACE,
    participants,
    paths,
    roster,
)
from script.dividend.experiment.sell.cascade import trace_book
from script.dividend.experiment.sell.detail import aggregate
from script.dividend.experiment.sell.results import save_csv
from script.dividend.analysis.swing import final_pens

ROT, BOTH = "rotation_back_482", "both_482"
OPEN0 = 439199  # Next opening print at T439200 counts as +1.
SIZE = NEXT + PREFIX
KEYS = (
    "tick",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "active_sell",
    "funds",
    "rotation",
    "discount",
    "carry",
)
EXTRA = (
    "rotation_buy",
    "rotation_sell",
    "rotation_passive_buy",
    "rotation_lift",
    "funds_lift",
    "discount_carry_active_sell",
    "discount_carry_hit_rotation",
    "rotation_to_funds",
)
TICK_TYPE = [(k, "<i8") for k in KEYS + EXTRA]


@dataclass(frozen=True)
class Zone:
    name: str
    path: str
    width: int
    ends: tuple
    prices: tuple

    @property
    def band(self):
        legs = [sorted(pair) for pair in pairwise(self.prices)]
        return max(v[0] for v in legs), min(v[1] for v in legs)


def original():
    data = load(DEST)
    out = np.zeros(len(data), dtype=TICK_TYPE)
    for name in KEYS:
        out[name] = (
            sum(data[k] for k in ("fund_tide", "fund_north", "fund_south"))
            if name == "funds"
            else data[name]
        )
    return out


def candles(ticks, width):
    """Preserve exchange-aligned bars. Ignore empty prices but count elapsed ticks."""
    require(len(ticks) % width == 0 and width in (1, 5), "expected a complete clock")
    a = ticks.reshape(-1, width)
    traded = a["volume"] > 0
    use = traded.any(axis=1)
    out = np.zeros(len(a), dtype=TICK_TYPE)
    out["tick"] = a["tick"][:, -1]
    i = np.arange(len(a))
    out["open"] = a["open"][i, traded.argmax(axis=1)]
    out["close"] = a["close"][i, width - 1 - traded[:, ::-1].argmax(axis=1)]
    out["low"] = np.where(use, np.where(traded, a["low"], 2**31).min(axis=1), 0)
    out["high"] = a["high"].max(axis=1)
    for field in (KEYS + EXTRA)[5:]:
        out[field] = a[field].sum(axis=1)
    return out


def pivots(ticks, width):
    bars = candles(ticks, width)
    bars = bars[bars["volume"] > 0]
    points = final_pens(np.column_stack([bars[k] for k in ("open", "high", "low", "close")]))
    return [
        (
            int(bars[p.row]["tick"]),
            int(p.high if p.side == 1 else p.low),
            int(bars[p.at]["tick"]),
            p.side,
        )
        for p in points
    ]


def segment(ticks, start, end):
    return ticks[(ticks["tick"] > start) & (ticks["tick"] <= end)]


def candidates(name, tape, width, after, until):
    """A volume-blind screen used only to pick a readable local example."""
    pts = [p for p in pivots(tape, width) if after < p[0] <= until]
    bars = candles(tape, width)
    for i in range(len(pts) - 3):
        group = pts[i : i + 4]
        ts, ps = zip(*[(p[0], p[1]) for p in group], strict=True)
        zone = Zone("", name, width, ts, ps)
        low, high = zone.band
        if low >= high:
            continue
        inside = segment(bars, ts[0], ts[-1])
        closed = inside["close"][inside["volume"] > 0]
        if np.count_nonzero((closed >= low) & (closed <= high)) * 2 < len(closed):
            continue
        for (l, p), (r, q) in pairwise(zip(ts, ps, strict=True)):
            portion = segment(inside, l, r)
            portion = portion[portion["volume"] > 0]
            actual = portion["low"].min() if q < p else portion["high"].max()
            if actual != q:
                break
        else:
            yield zone


def select(tapes):
    a = tapes["base"]
    result = []
    for name, width, ts in [
        ("fall", 5, (437739, 438029, 438084, 438129)),
        ("rebound", 1, (438390, 438402, 438431, 438442)),
    ]:
        pts = pivots(a, width)
        i = next(i for i, p in enumerate(pts) if p[0] == ts[0])
        seq = pts[i : i + 4]
        require(tuple(p[0] for p in seq) == ts, "original strokes")
        result.append(Zone(name, "base", width, ts, tuple(p[1] for p in seq)))
    # Use the two paths previously plotted from exactly the same closing book.
    # First look for a 5-tick consolidation; zoom only if that fails.
    for label, name in (("rotation", ROT), ("joint", BOTH)):
        for width in (5, 1):
            z = next(candidates(name, tapes[name], width, OPEN0, OPEN0 + 960), None)
            if z is not None:
                result.append(Zone(label, name, width, z.ends, z.prices))
                break
        else:
            raise ValueError(f"No full example for {name}")
    return result


def history():
    with (DEST / "restart-bars.csv").open(encoding="utf-8") as f:
        data = list(csv.DictReader(f))
    return {name: [r for r in data if r["path"] == name] for name in (ROT, BOTH)}


def check(tape, archive):
    expected = ("tick", "open", "high", "low", "close", "volume", "funds", "rotation", "active_sell")
    require(
        np.array_equal(tape["tick"], [later(CASE["at"], i) for i in range(1, SIZE + 1)]), "session clock"
    )
    require(
        np.array_equal(tape["rotation_buy"] - tape["rotation_sell"], tape["rotation"]), "cohort ledger"
    )
    require((tape["rotation_passive_buy"] <= tape["active_sell"]).all(), "passive fills")
    require((tape["active_sell"] <= tape["volume"]).all(), "active volume")
    require(
        (tape["discount_carry_active_sell"] <= tape["active_sell"]).all()
        and (tape["discount_carry_hit_rotation"] <= tape["discount_carry_active_sell"]).all()
        and (tape["discount_carry_hit_rotation"] <= tape["rotation_passive_buy"]).all()
        and (tape["rotation_to_funds"] <= tape["rotation_sell"]).all(),
        "bilateral totals",
    )
    current = candles(tape, 5)
    require(
        np.array_equal(
            np.column_stack([current[k] for k in expected]),
            [[int(r[k]) for k in expected] for r in archive],
        ),
        "changed restart bars",
    )


def branch(row, roles, gens):
    ticks = aggregate(row["prints"], 1, SIZE)
    tape = np.zeros(SIZE, dtype=TICK_TYPE)
    tape["tick"] = [later(CASE["at"], i) for i in range(1, SIZE + 1)]
    for i, k in enumerate(KEYS[1:6]):
        tape[k] = ticks[:, i]
    tape["active_sell"] = ticks[:, 10]
    tape["funds"] = ticks[:, 5:8].sum(axis=1)
    for t, q, a, b in participants(row, roles, gens, SIZE):
        x = tape[t - 1]
        for actor, qty in ((a, q), (b, -q)):
            if actor[0] in ("rotation", "discount", "carry"):
                x[actor[0]] += qty
            if actor[0] == "rotation":
                x["rotation_buy" if qty > 0 else "rotation_sell"] += abs(qty)
        if q < 0 and b[0] == "rotation":
            x["rotation_passive_buy"] += -q
        if q < 0 and a[0] in ("discount", "carry"):
            x["discount_carry_active_sell"] += -q
            if b[0] == "rotation":
                x["discount_carry_hit_rotation"] += -q
        buy, sell = (a, b) if q > 0 else (b, a)
        if buy[0].startswith("fund_") and sell[0] == "rotation":
            x["rotation_to_funds"] += abs(q)
    events = trace_book(row, roles, SIZE)[0]
    for t, _, role, before, after, _, added, _ in events:
        if before and after and after > before and after in added:
            if role == "rotation":
                tape["rotation_lift"][t - 1] = 1
            if role.startswith("fund_"):
                tape["funds_lift"][t - 1] = 1
    return tape, events


def quote_cases(row, events):
    """Ordering within the tick comes from the replayed participant turns."""
    cases = []
    for after, side, quote, actor, other in ((82, -1, 2202, 358, 364), (106, 1, 2247, 299, 365)):
        age = TRACE + after
        trade = next(x for x in row["prints"] if x[0] == age and x[1] == quote)
        changes = [e for e in events if e[0] == age and e[1] in (actor, other)]
        require(
            [v[1] for v in changes] == [actor, other] and trade[3:] == [other, actor],
            "maker, then taker",
        )
        post, hit = changes
        old = [abs(px) for px, q in post[7].items() if q == abs(trade[2]) and side * px > 0]
        require(
            len(old) == 1 and post[6][side * quote] == hit[5][side * quote] == -side * trade[2],
            "quote move and fill sizes",
        )
        cases.append(
            {
                "tick": OPEN0 + after,
                "session_tick": after,
                "side": "bid" if side == 1 else "ask",
                "maker": actor,
                "style": post[2],
                "removed": old[0],
                "posted": quote,
                "qty": abs(trade[2]),
                "taker": other,
                "taker_style": hit[2],
                "aggressor": "buy" if trade[2] > 0 else "sell",
            }
        )
    return cases


def full_tapes(original_ticks, branches):
    prefix = original_ticks[original_ticks["tick"] <= CASE["at"]]
    bars = history()
    for path, tape in branches.items():
        check(tape, bars[path])
    require(np.array_equal(branches[ROT][:TRACE], branches[BOTH][:TRACE]), "different before reopen")
    return {"base": original_ticks, **{k: np.r_[prefix, v] for k, v in branches.items()}}


def reload_tapes():
    by_path = {k: [] for k in (ROT, BOTH)}
    with (DEST / "center-ticks.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            by_path[row["path"]].append(tuple(int(row[k]) for k in KEYS + EXTRA))
    return full_tapes(original(), {k: np.array(v, dtype=TICK_TYPE) for k, v in by_path.items()})


def windows(z, tape):
    a, _b, _c, d = z.ends
    length = clock(d) - clock(a)
    if z.name == "fall":
        yield "enter", 437624, a
    elif z.name == "rebound":
        yield "enter", 438364, a
    elif z.name == "rotation":
        yield "open", OPEN0, a
    else:
        yield "prior", later(a, -length), a
    for i, (x, y) in enumerate(pairwise(z.ends), 1):
        yield f"leg{i}", x, y
    yield "overlap", a, d
    if z.name == "fall":
        yield "breakdown", d, 438209
    else:
        yield "next", d, later(d, length)
    if z.name == "rotation":
        revisits = tape[(tape["tick"] > d) & (tape["volume"] > 0) & (tape["low"] <= z.band[1])]
        require(len(revisits) > 0, "lost retest")
        last = int(revisits[-1]["tick"])
        yield "retests", d, last
        yield "clear", last, later(last, length)
        yield "same_time_joint", a, d
    if z.path != "base":
        seen = next(p[2] for p in pivots(tape, z.width) if p[0] == d)
        yield "to_confirmation", later(seen, -length), seen
        yield "after_confirmation", seen, later(seen, length)


def measures(z, phase, start, end, tape, prints=None):
    data = segment(tape, start, end)
    low, high = z.band
    require(
        len(data) == (clock(end) - clock(start) if start != OPEN0 else end - start), "open tick count"
    )
    live = data[data["volume"] > 0]
    n = int(data["volume"].sum())
    bars = segment(candles(tape, z.width), start, end)
    closes = bars["close"][bars["volume"] > 0]
    rec = {
        "zone": z.name,
        "path": BOTH if phase == "same_time_joint" else z.path,
        "phase": phase,
        "width": z.width,
        "start_exclusive": start,
        "end": end,
        "elapsed": len(data),
        "band_low": low,
        "band_high": high,
        "low": int(live["low"].min()),
        "high": int(live["high"].max()),
        "close": int(live["close"][-1]),
        "volume": n,
        "per_tick": round(n / len(data), 3),
        "bars": len(closes),
        "closes_inside": int(((closes >= low) & (closes <= high)).sum()),
        "active_buy": n - int(data["active_sell"].sum()),
    }
    for k in KEYS[6:] + (EXTRA if z.path != "base" else ()):
        rec[k] = int(data[k].sum())
    for k in EXTRA:
        rec.setdefault(k, "")
    if prints is not None:
        t, px, qty = prints.T
        use = (t > start) & (t <= end)
        require(int(qty[use].sum()) == n, "unmatched volume")
        rec["volume_inside"] = int(qty[use & (px >= low) & (px <= high)].sum())
    return rec


def rows_for(tapes, prints=None):
    for z in select(tapes):
        for phase, start, end in windows(z, tapes[z.path]):
            name = BOTH if phase == "same_time_joint" else z.path
            yield measures(z, phase, start, end, tapes[name], None if prints is None else prints[name])


def refresh():
    source = paths(FOLDER, restart=True)
    roles, gens, _ = roster(SIZE)
    archive = np.memmap(ROOT / "sell-study/reference/S1.bin", dtype="<i4", mode="r").reshape(-1, 5)
    data = original()
    lo, hi = archive[:, 0].searchsorted([data["tick"][0] - 1, data["tick"][-1]], side="right")
    prints = {"base": np.abs(archive[lo:hi][:, [0, 3, 4]]).astype(np.int64)}
    branches = {}
    for name in (ROT, BOTH):
        r = source[name]
        branches[name], events = branch(r, roles, gens)
        if name == ROT:
            cases = quote_cases(r, events)
        prints[name] = np.array(
            [(later(CASE["at"], t), price, abs(qty)) for t, price, qty, _, _ in r["prints"]]
        )
    tapes = full_tapes(data, branches)
    records = list(rows_for(tapes, prints))
    save_csv(
        DEST / "center-ticks.csv",
        [{"path": path, **{k: x[k] for k in KEYS + EXTRA}} for path, t in branches.items() for x in t],
    )
    save_csv(DEST / "center-phases.csv", records)
    save_csv(DEST / "center-orders.csv", cases)


def verify(tapes):
    with (DEST / "center-phases.csv").open(encoding="utf-8") as f:
        summary = list(csv.DictReader(f))
    for saved, m in zip(summary, rows_for(tapes), strict=True):
        require(all(str(v) == saved[k] for k, v in m.items()), "volume, price or role mismatch")
        t = segment(tapes[saved["path"]], m["start_exclusive"], m["end"])
        always = (t["low"] >= m["band_low"]) & (t["high"] <= m["band_high"])
        maybe = (t["high"] >= m["band_low"]) & (t["low"] <= m["band_high"])
        require(
            t["volume"][always].sum() <= int(saved["volume_inside"]) <= t["volume"][maybe].sum(),
            "in-band shares outside OHLC bounds",
        )
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--refresh", action="store_true", help="rebuild from completed V4 audit logs")
    if p.parse_args().refresh:
        refresh()
    tapes = reload_tapes()
    summary = verify(tapes)
    for z in select(tapes):
        print(z.name, z.ends, z.prices, z.band)
    from script.dividend.replay.s1_centers_plot import render

    render(tapes, summary)


if __name__ == "__main__":
    main()
