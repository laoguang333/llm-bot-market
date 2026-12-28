"""S1 recovery after T438477. Only the sealed V4 audit may run the forks.

All pause endpoints are inclusive. The snapshot is a complete five-tick
bar. The main forks start after the first 24.48 high. Timing checks can start up to two ticks earlier.
"""

import argparse
import json
import mmap
from bisect import bisect_left
from collections import Counter
from pathlib import Path

import numpy as np

from script.dividend.analysis.liquidity import ENTRIES, ROOT, require
from script.dividend.analysis.macd_tape import OPEN
from script.dividend.analysis.reentry import clock, later
from script.dividend.analysis.episodes.s1_episode import DEST, load
from script.dividend.experiment.sell.cascade import audit_positions, interval, trace_book
from script.dividend.experiment.sell.detail import aggregate
from script.dividend.experiment.sell.results import digest, read, save_csv, verify_positions
from script.dividend.experiment.sell.study import execute, make_plan
from script.dividend.experiment.sell.support import FUNDS, SELLER, audit_pause

FOLDER = ROOT / "swing-reversal" / "evolution"
CASE = {"stock": 0, "at": 438474, "price": 2432, "high": 2432}
PREFIX = 3
ANCHOR = CASE["at"] + PREFIX
CLOSE = 438959 - ANCHOR
HORIZON = 635
TRACE = CLOSE + PREFIX
NEXT = CLOSE + OPEN


def pause(funds=0, rotation=0, delay=0):
    """Stop only NEW buys, leaving all resting orders in the book."""
    start = PREFIX + delay + 1
    p = {"sell_ticks": 0}
    if funds:
        p["pause"] = {
            "accounts": {"start": FUNDS.start, "end": FUNDS.stop},
            "start": start,
            "end": start + funds - 1,
            "clear": False,
        }
    if rotation:
        p["mute"] = {"side": "Buy", "styles": ["rotation"], "start": start, "end": start + rotation - 1}
    return p


def interventions():
    result = {}

    def triple(label, duration, delay=0):
        result[f"funds_{label}"] = pause(funds=duration, delay=delay)
        result[f"rotation_{label}"] = pause(rotation=duration, delay=delay)
        result[f"both_{label}"] = pause(duration, duration, delay)

    # Through the original 24.26 retest, sustained exit, 24.84 high and the close.
    for n in (9, 20, 50, CLOSE):
        triple(str(n), n)
    # Identical treatment through the low, followed by selective resumption.
    result["funds_resume_9"] = pause(9, 50)
    result["rotation_resume_9"] = pause(50, 9)
    # Apply the same idea *only* on the second pullback from 24.84 to 24.68.
    triple("second", 14, 50)
    # Start one or two ticks earlier/later. These are adjacent histories, not independent seeds.
    for lag in (-2, -1, 1, 2):
        triple(f"shift_{lag:+}", 9, lag)
    return result


def restarts():
    """Restore demand from precisely the same book, at +50 and at the next open."""
    return {
        "both_50": pause(50, 50),
        "funds_back_50": pause(50, CLOSE),
        "rotation_back_50": pause(CLOSE, 50),
        "both_200": pause(200, 200),
        "funds_482": pause(CLOSE),
        "rotation_482": pause(0, CLOSE),
        "both_482": pause(CLOSE, CLOSE),
        "funds_back_482": pause(CLOSE, NEXT),
        "rotation_back_482": pause(NEXT, CLOSE),
        "both_1442": pause(NEXT, NEXT),
    }


def run(folder, binary, *, restart=False):
    folder.mkdir(parents=True, exist_ok=True)
    name = "restart" if restart else "evolution"
    make_plan(
        folder,
        name,
        [CASE],
        reference=(ROOT / "sell-study/reference").as_posix(),
        grid=[],
        delays=[],
        styles=[],
        window=80,
        horizon=NEXT + PREFIX if restart else HORIZON,
        trace=True,
        pair_hold=False,
        probes=list((restarts() if restart else interventions()).values()),
    )
    execute(folder, [name], 1, binary)


def roster(through=TRACE):
    src = ROOT / "official"
    with (src / "accounts.jsonl").open("rb") as f:
        people = {a["id"]: a["group"] for a in map(json.loads, f)}
    gen = {a: 0 for a in people}
    expected = []
    with (src / "roster.json").open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        for m in ENTRIES.finditer(mm):
            tick, a, role, g = int(m[1]), int(m[2]), m[3].decode(), int(m[4])
            if tick <= CASE["at"]:
                people[a], gen[a] = role, g
            elif tick <= later(CASE["at"], through):
                expected.append([clock(tick) - clock(CASE["at"]), a, role, g])
    require(len(people) == SELLER, "initial roster")
    return people, gen, expected


def same_prefix(parent, path, upto):
    for a, b in [
        (parent["prints"], path["prints"]),
        *[
            (parent["support"]["book"].get(k, []), path["support"]["book"].get(k, []))
            for k in ("changes", "entries")
        ],
    ]:
        require(
            [v for v in a if v[0] <= upto] == [v for v in b if v[0] <= upto], f"prefix through {upto}"
        )


def paths(folder, *, restart=False):
    name = "restart" if restart else "evolution"
    out = folder / f"{name}-run"
    info = read(folder / f"{name}.manifest.json")
    spec = read(out / "plan.json")
    meta = read(out / "verified.json")
    probes = restarts() if restart else interventions()
    horizon = NEXT + PREFIX if restart else HORIZON
    through = horizon if restart else TRACE
    require(
        digest(folder / "dividend-sell.exe") == info["binary_sha256"]
        and digest(out / "plan.json") == info["plan_sha256"],
        "changed engine or trial plan",
    )
    require(
        meta["seed"] == 569999045
        and meta["controls"] == 2
        and meta["accounts"] == SELLER
        and meta["through"] == later(CASE["at"], horizon)
        and spec["cases"] == [CASE]
        and spec["horizon"] == horizon
        and spec["probes"] == list(probes.values()),
        "case settings",
    )
    rows = [json.loads(line) for line in (out / "results.jsonl").read_bytes().splitlines()]
    require(len(rows) == meta["trials"] == len(probes) + 2 and rows[0] == rows[-1], "rewind")
    result = dict(zip(["base", *probes], rows[:-1], strict=True))
    original = result["base"]
    for label, row in result.items():
        p = probes.get(label, {})
        require(
            row["case"] == CASE and row["pause"] == p.get("pause") and row["mute"] == p.get("mute"),
            "restriction",
        )
        require(
            row["plan"]["style"] == "control"
            and not any(
                [
                    row["orders"],
                    row["plan"]["cap"],
                    row["sold"],
                    row["bought"],
                    row["fills"],
                    row["support"]["cleared"],
                ]
            ),
            "new capital traded",
        )
        verify_positions(row, 1)
        audit_positions(row, through)
        require(
            np.array_equal(aggregate(row["prints"], 1, horizon // 5, 5), row["bars"]), "price & volume"
        )
        if row["pause"]:
            audit_pause(row, original)
        if p:
            first = min(p[k]["start"] for k in ("pause", "mute") if k in p)
            same_prefix(original, row, first - 1)
    if restart:
        for label, p in probes.items():
            if p.get("pause") and p.get("mute"):
                until = min(p["pause"]["end"], p["mute"]["end"])
                same_prefix(result["both_1442"], result[label], until)
        return result
    for group in ("funds", "rotation", "both"):
        for n in (9, 20, 50):
            same_prefix(result[f"{group}_{CLOSE}"], result[f"{group}_{n}"], PREFIX + n)
    for who in ("funds", "rotation"):
        same_prefix(result["both_9"], result[f"{who}_resume_9"], PREFIX + 9)
    return result


def participants(row, initial, generation, through):
    """Attribute trades while the book is traced. Each fork has its own admissions."""
    labels = initial.copy()
    gen = generation.copy()
    changes = row["support"]["book"].get("entries", [])
    j = 0

    def advance(t):
        nonlocal j
        while j < len(changes) and changes[j][0] <= t:
            born, slot, style, new, qty = changes[j]
            require(new == gen[slot] + 1 and born > 0 and qty >= 0, "admission sequence")
            labels[slot], gen[slot] = style, new
            j += 1

    for t, _, q, taker, maker in row["prints"]:
        if t > through:
            break
        advance(t)
        yield t, q, (labels[taker], taker, gen[taker]), (labels[maker], maker, gen[maker])
    advance(through)
    require(j == len(changes), "unread entry")


def rotation_flow(row, initial, generation, through=TRACE):
    net = np.zeros(through, dtype=np.int64)
    for t, q, taker, maker in participants(row, initial, generation, through):
        net[t - 1] += q * ((taker[0] == "rotation") - (maker[0] == "rotation"))
    return net


def turns(label, row, initial, generation, through, ticks, rotation):
    """What happened to last interval's sellers? Never join across a seat turnover."""
    cutoffs = (45, 50, 100, 200, CLOSE, CLOSE + 150, NEXT)
    ledgers = [Counter() for _ in cutoffs]
    for t, q, a, m in participants(row, initial, generation, through):
        if t > PREFIX:
            ledger = ledgers[bisect_left(cutoffs, t - PREFIX)]
            ledger[a] += q
            ledger[m] -= q
    previous = Counter()
    left = 0
    for end, current in zip(cutoffs, ledgers, strict=True):
        part = ticks[PREFIX + left : PREFIX + end]
        rec = {
            "name": label,
            "from": left + 1,
            "to": end,
            "low": floor(part),
            "mark": part[part[:, 4] > 0][-1, 3],
        }
        require(sum(current.values()) == 0, "unmatched net buying")
        for style in ("rotation", "discount", "carry", "fund_tide", "fund_north", "fund_south"):
            rec[style] = sum(q for (s, _, _), q in current.items() if s == style)
        sellers = [k for k, v in previous.items() if k[0] == "rotation" and v < 0]
        returns = [k for k in sellers if current[k] > 0]
        rec["prior_net_sellers"] = len(sellers) if left else None
        rec["returned_buyers"] = len(returns) if left else None
        rec["returned_net_before"] = sum(previous[k] for k in returns) if left else None
        rec["returned_net_after"] = sum(current[k] for k in returns) if left else None
        require(rec["rotation"] == rotation[PREFIX + left : PREFIX + end].sum(), "rotation ledger")
        require(
            [rec[k] for k in ("fund_tide", "fund_north", "fund_south")]
            == list(part[:, 5:8].sum(axis=0)),
            "fund ledger",
        )
        yield rec
        left, previous = end, current


def bid_support(label, events, row, initial, generation):
    """Count a better bid only when a new post lifts an existing best price."""
    stop = PREFIX + NEXT
    fills = list(participants(row, initial, generation, stop))
    for start in (TRACE, stop - 240):
        rec = {"name": label, "from": start - PREFIX + 1, "to": NEXT}
        raised = {"funds": set(), "rotation": set()}
        for t, _, role, before, after, _, posted, _ in events:
            group = "funds" if role.startswith("fund_") else role
            if (
                group in raised
                and start < t <= stop
                and before
                and after
                and after > before
                and after in posted
            ):
                raised[group].add(t)
        rec["lift_ticks_any"] = len(raised["funds"] | raised["rotation"])
        for group, times in raised.items():
            rec[f"{group}_lift_ticks"] = len(times)
            for field in ("active_buy", "passive_buy", "sell"):
                rec[f"{group}_{field}"] = 0
        for t, q, taker, maker in fills:
            if not start < t <= stop:
                continue
            buyer, seller = (taker, maker) if q > 0 else (maker, taker)
            for who, field in ((buyer, "active_buy" if q > 0 else "passive_buy"), (seller, "sell")):
                group = "funds" if who[0].startswith("fund_") else who[0]
                if group in raised:
                    rec[f"{group}_{field}"] += abs(q)
        for group in raised:
            rec[f"{group}_net"] = (
                rec[f"{group}_active_buy"] + rec[f"{group}_passive_buy"] - rec[f"{group}_sell"]
            )
        yield rec


def detail(row, initial, generation, through=TRACE):
    ticks = aggregate(row["prints"], 1, len(row["bars"]) * 5)
    trace = trace_book(row, initial, through)
    near = np.asarray([sum(q for p, q in bids if p >= bids[0][0] - 5) for bids, _ in trace[1][1:]])
    rotation = rotation_flow(row, initial, generation, through)
    early = interval(row, trace, PREFIX + 1, PREFIX + 9)
    require(early["sell"] == ticks[PREFIX : PREFIX + 9, 10].sum(), "active sales")
    require(early["no_bid_end"] == (near[PREFIX : PREFIX + 9] == 0).sum(), "empty bids")
    return ticks, near, rotation, early, trace[0]


def check_base(official, row, ticks, near, rotation, expected):
    # Compare every fill with its two counterparties before aggregating it.
    data = np.memmap(ROOT / "sell-study/reference/S1.bin", dtype="<i4", mode="r").reshape(-1, 5)
    until = later(CASE["at"], len(ticks))
    lo, hi = data[:, 0].searchsorted([CASE["at"], until], side="right")
    history = [
        [clock(int(t)) - clock(CASE["at"]), int(p), -int(q), int(a), int(m)]
        for t, a, m, p, q in data[lo:hi]
    ]
    require(row["prints"] == history, "S1 full control prints")
    observed = official[(official["tick"] > CASE["at"]) & (official["tick"] <= until)]
    require(
        [p[:4] for p in row["support"]["book"].get("entries", [])] == expected, "different incumbents"
    )
    names = [
        "open",
        "high",
        "low",
        "close",
        "volume",
        "fund_tide",
        "fund_north",
        "fund_south",
        "active_sell",
    ]
    require(
        np.array_equal(
            ticks[: len(observed), [0, 1, 2, 3, 4, 5, 6, 7, 10]],
            np.column_stack([observed[k] for k in names]),
        ),
        "control path is not original",
    )
    common = min(len(near), len(observed))
    require(np.array_equal(near[:common], observed["near_bid"][:common]), "original bids")
    require(np.array_equal(rotation[:common], observed["rotation"][:common]), "original rotation buyers")
    require(ticks[PREFIX - 1, 1] == 2448 and ticks[PREFIX - 1, 3] == 2444, "expected 24.48 high")


def four(bars, level):
    """First run of four consecutive nonempty, calendar-aligned 5-tick closes above level."""
    active = (bars[:, 4] > 0) & (bars[:, 3] > level)
    # Discard the partial bar overlapping the 1-tick fork.
    for i in range(5, len(bars) + 1):
        if active[i - 4 : i].all():
            return i * 5 - PREFIX
    return None


def floor(ticks):
    active = ticks[ticks[:, 4] > 0, 2]
    return int(active.min()) if len(active) else None


def metrics(label, row, ticks, near, rotation, early):
    b = np.asarray(row["bars"])
    tape = ticks[PREFIX:]
    stops = [p for p in (row["pause"], row["mute"]) if p]
    before_close, next_session = tape[:CLOSE], tape[CLOSE:]
    begin = min((p["start"] for p in stops), default=PREFIX + 1)
    end = min((p["end"] for p in stops), default=PREFIX)
    inside = np.flatnonzero((tape[:, 4] > 0) & (tape[:, 2] <= 2423))
    result = {
        "name": label,
        "from": begin - PREFIX if stops else 0,
        "window_low": floor(ticks[begin - 1 : end]),
        "funds_until": row["pause"]["end"] - PREFIX if row["pause"] else 0,
        "rotation_until": row["mute"]["end"] - PREFIX if row["mute"] else 0,
        "four_2448": four(b, 2448),
        "four_2607": four(b, 2607),
        "first_2423_or_less": int(inside[0] + 1) if len(inside) else None,
        "second_low": floor(tape[50:64]),
        "low_day": floor(before_close),
        "high_day": int(before_close[:, 1].max()),
        "close_day": int(b[TRACE // 5 - 1, 3]),
        "next_open": int(next_session[next_session[:, 4] > 0, 0][0]),
        "next_low": floor(next_session),
        "finish": int(b[-1, 3]),
        "last20_median": float(np.median(b[-20:, 3][b[-20:, 4] > 0])),
        "bid_posts_1_9": early["post"],
        "bid_pulls_1_9": early["cancel"],
        "empty_bid_ticks_1_9": early["no_bid_end"],
    }
    require(b[TRACE // 5 - 1, 4] and b[-1, 4], "empty checkpoint")
    for n in (9, 20, 50, 64):
        y = tape[:n]
        result[f"low_{n}"] = floor(y)
        result[f"mark_{n}"] = int(y[y[:, 4] > 0, 3][-1])
    for t0, t1 in ((0, 9), (9, 20), (20, 50), (50, 64), (0, CLOSE)):
        y = tape[t0:t1]
        key = f"{t0 + 1}_{t1}"
        result.update(
            {
                f"qty_{key}": y[:, 4].sum(),
                f"sell_{key}": y[:, 10].sum(),
                f"funds_{key}": y[:, 5:8].sum(),
                f"rotation_{key}": rotation[t0 + PREFIX : t1 + PREFIX].sum(),
                f"bid_{key}": round(float(near[t0 + PREFIX : t1 + PREFIX].mean()), 2),
            }
        )
    return result


FIRST = ("base", "funds_9", "rotation_9", "both_9")
SECOND = ("base", "funds_second", "rotation_second", "both_second")


def pullbacks(series):
    rows = []
    for names, start, stop in [(FIRST, 0, 20), (SECOND, 50, 75)]:
        for label in names:
            ticks, near, rotation = series[label]
            for i in range(start, stop):
                b = ticks[i]
                rows.append(
                    {
                        "path": label,
                        "offset": i + 1,
                        "tick": later(ANCHOR, i + 1),
                        "open": b[0],
                        "high": b[1],
                        "low": b[2],
                        "close": b[3],
                        "volume": b[4],
                        "active_buy": b[9],
                        "active_sell": b[10],
                        "net_funds": b[5:8].sum(),
                        "net_rotation": rotation[i],
                        "near_bid": near[i],
                    }
                )
    return rows


def recovery(folder, result, initial, generation):
    # All eleven long paths include the entire next session. Compare every
    # common fill and book update across the two independent runs.
    long = paths(folder, restart=True)
    for label in long.keys() & result.keys():
        same_prefix(long[label], result[label], TRACE)
        require(
            [f for f in long[label]["prints"] if f[0] <= HORIZON] == result[label]["prints"],
            f"changed archive for {label}",
        )
    expected = roster(NEXT + PREFIX)[2]
    original = load(DEST)
    records, bars, flows, support = [], [], [], []
    for label, row in long.items():
        ticks, near, rotation, _, events = detail(row, initial, generation, NEXT + PREFIX)
        if label == "base":
            check_base(original, row, ticks, near, rotation, expected)
        tape = ticks[PREFIX:]
        raw = np.asarray(row["bars"])
        rec = {
            "name": label,
            "funds_until": row["pause"]["end"] - PREFIX if row["pause"] else 0,
            "rotation_until": row["mute"]["end"] - PREFIX if row["mute"] else 0,
            "four_2448": four(raw, 2448),
            "four_2607": four(raw, 2607),
            "close_day": int(raw[TRACE // 5 - 1, 3]),
            "close_next": int(raw[-1, 3]),
            "last20_median": float(np.median(raw[-20:, 3][raw[-20:, 4] > 0])),
        }
        require(rec["close_day"] and rec["close_next"], "empty market close")
        for left, right in ((0, 50), (50, 64), (50, CLOSE), (CLOSE, CLOSE + 150), (CLOSE, NEXT)):
            part = tape[left:right]
            stamp = f"{left + 1}_{right}"
            prices = part[part[:, 4] > 0]
            rec.update(
                {
                    f"open_{stamp}": prices[0, 0],
                    f"low_{stamp}": floor(part),
                    f"high_{stamp}": part[:, 1].max(),
                    f"mark_{stamp}": prices[-1, 3],
                    f"funds_{stamp}": part[:, 5:8].sum(),
                    f"rotation_{stamp}": rotation[PREFIX + left : PREFIX + right].sum(),
                    f"active_buy_{stamp}": part[:, 9].sum(),
                    f"active_sell_{stamp}": part[:, 10].sum(),
                    f"no_bid_{stamp}": int((near[PREFIX + left : PREFIX + right] == 0).sum()),
                }
            )
        records.append(rec)
        if label in ("both_482", "funds_back_482", "rotation_back_482", "both_1442"):
            for item in bid_support(label, events, row, initial, generation):
                left = item["from"] - 1
                require(item["funds_net"] == tape[left:, 5:8].sum(), "day 2 desk purchases")
                require(
                    item["rotation_net"] == rotation[PREFIX + left :].sum(), "day 2 rotation purchases"
                )
                support.append(item)
        flows.extend(turns(label, row, initial, generation, NEXT + PREFIX, ticks, rotation))
        for i, b in enumerate(raw, 1):
            end = i * 5
            bars.append(
                {
                    "path": label,
                    "offset": end - PREFIX,
                    "tick": later(CASE["at"], end),
                    "open": b[0],
                    "high": b[1],
                    "low": b[2],
                    "close": b[3],
                    "volume": b[4],
                    "funds": b[5:8].sum(),
                    "rotation": rotation[end - 5 : end].sum(),
                    "active_buy": b[9],
                    "active_sell": b[10],
                }
            )
        print(label, rec["close_day"], rec["close_next"], rec["four_2607"], flush=True)
    return records, bars, flows, support


def collect(folder):
    original = load(DEST)
    initial, generation, expected = roster()
    result = paths(folder)
    rows = []
    series = {}
    for label, row in result.items():
        ticks, near, rotation, early, _ = detail(row, initial, generation)
        if label == "base":
            check_base(original, row, ticks, near, rotation, expected)
        r = metrics(label, row, ticks, near, rotation, early)
        rows.append(r)
        series[label] = (ticks[PREFIX:], near[PREFIX:], rotation[PREFIX:])
    return rows, pullbacks(series), *recovery(folder, result, initial, generation)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, default=FOLDER)
    p.add_argument("--out", type=Path, default=DEST)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--binary", type=Path)
    args = p.parse_args()
    if args.replay:
        run(args.folder, args.binary)
        run(args.folder, args.binary, restart=True)
    rows, retests, follow, bars, flows, bids = collect(args.folder)
    args.out.mkdir(exist_ok=True, parents=True)
    save_csv(args.out / "evolution.csv", rows)
    save_csv(args.out / "pullbacks.csv", retests)
    save_csv(args.out / "restart.csv", follow)
    save_csv(args.out / "restart-bars.csv", bars)
    save_csv(args.out / "turns.csv", flows)
    save_csv(args.out / "bids.csv", bids)
    from script.dividend.replay.s1_evolution_plot import render

    render(args.out)


if __name__ == "__main__":
    main()
