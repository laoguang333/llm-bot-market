"""S1 sell-off, concentration of exits, and endogenous bid replacement.
Run only on the isolated V4 audit. All times count open ticks after confirmation.
"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.experiment.sell.detail import DEST, aggregate
from script.dividend.experiment.sell.results import digest, read, save_csv, summarize, verify_positions
from script.dividend.experiment.sell.study import execute, make_plan
from script.dividend.experiment.sell.support import (
    CASE,
    FUNDS,
    SELLER,
    audit_pause,
    roles_at_confirmation,
)

HORIZON = 320
END = 160


def probe(ticks=80, funds=None, mute=None):
    p = {"sell_ticks": ticks}
    if funds:
        p["pause"] = {
            "accounts": {"start": FUNDS.start, "end": FUNDS.stop},
            "start": funds,
            "end": HORIZON,
            "clear": True,
        }
    if mute:
        side, styles, start, end = mute
        p["mute"] = {"side": side, "styles": styles, "start": start, "end": end}
    return p


# Each intervention changes only when the external desk stops, or which new
# actions may enter the book. The original strategies still choose prices and quantities.
TURTLE = ("Sell", ["turtle"], 74, 80)
VALUE = ("Buy", ["carry", "discount"], 81, 100)
PROBES = {
    **{f"stop_{t}": probe(t) for t in (25, 60, 70, 73, 75, 79, 100, 120)},
    **{f"funds_{t}": probe(funds=t) for t in (1, 76, 81)},
    "rotation_41": probe(mute=("Sell", ["rotation"], 41, 80)),
    "turtle_74": probe(mute=TURTLE),
    "rotation_81": probe(mute=("Sell", ["rotation"], 81, 100)),
    "value_81": probe(mute=VALUE),
    "funds_value_81": probe(funds=81, mute=VALUE),
    "funds_81_continue": probe(100, funds=81),
}


# Follow-up to the joint buyer removal. Split the two cohorts and move the
# intervention away from the exact low. Keep all other trading live.
BUYER_PROBES = {
    **{f"{style}_81": probe(mute=("Buy", [style], 81, 100)) for style in ["carry", "discount", "flow"]},
    **{
        f"funds_{style}_81": probe(funds=81, mute=("Buy", [style], 81, 100))
        for style in ["carry", "discount"]
    },
    **{f"value_{t}": probe(mute=("Buy", ["carry", "discount"], t, t + 19)) for t in [76, 86]},
    "rotation_61": probe(mute=("Sell", ["rotation"], 61, 80)),
    "funds_76_value": probe(funds=76, mute=("Buy", ["carry", "discount"], 76, 95)),
}


def reproduce(folder, binary, name, probes):
    directory = folder / "s1-cascade"
    directory.mkdir(exist_ok=True)
    require(read(folder / "cases.json")["historic"] == CASE, "S1 anchor")
    make_plan(
        directory,
        name,
        [CASE],
        reference=(folder / "reference").as_posix(),
        grid=[1600],
        delays=[0],
        styles=["even"],
        window=80,
        horizon=HORIZON,
        trace=True,
        pair_hold=False,
        probes=list(probes.values()),
    )
    execute(directory, [name], 1, binary)


def load_cases(folder, experiment="cascade", probes=PROBES):
    directory = folder / "s1-cascade"
    out = directory / f"{experiment}-run"
    manifest = read(directory / f"{experiment}.manifest.json")
    require(digest(directory / "dividend-sell.exe") == manifest["binary_sha256"], "changed binary")
    require(digest(out / "plan.json") == manifest["plan_sha256"], "changed plan")
    meta = read(out / "verified.json")
    require(
        meta["controls"] == 2 and meta["seed"] == 569999045 and meta["accounts"] == SELLER,
        "wrong roster",
    )
    arms = {"base": probe(0), "even": probe(), **probes, "rewind": probe(0)}
    rows = list(map(json.loads, (out / "results.jsonl").read_bytes().splitlines()))
    require(len(rows) == meta["trials"] == len(arms) and rows[0] == rows[-1], "bad rewind")
    paths = dict(zip(arms, rows, strict=True))
    for name, r in paths.items():
        p = arms[name]
        t = p["sell_ticks"]
        require(r["case"] == CASE and r["plan"]["cap"] == 20 * t and not r["bought"], "wrong case")
        require(r["pause"] == p.get("pause") and r["mute"] == p.get("mute"), "wrong intervention")
        require(r["plan"]["style"] == ("even" if t else "control") and not r["plan"]["cover"], "style")
        verify_positions(r, 1)
        summarize(r, t or 80)
        require(
            np.array_equal(aggregate(r["prints"], 1, HORIZON // 5, 5), r["bars"]), "bar reconciliation"
        )
        require(
            [f[:3] for f in r["prints"] if f[3] == SELLER] == [f[:3] for f in r["fills"]], "receipts"
        )
        audit_rate(r, t)
        audit_positions(r)
        if r["pause"]:
            audit_pause(r, paths["even" if t == 80 else f"stop_{t}"])
        if t:
            start = min(
                [min(80, t) + 1] + [v["start"] for key, v in p.items() if key in ("pause", "mute")]
            )
            for field in ["prints", "fills"]:
                require(
                    [f for f in r[field] if f[0] < start]
                    == [f for f in paths["even"][field] if f[0] < start],
                    f"{name} {field} before cutoff",
                )
            changes = r["support"]["book"]["changes"]
            prior = paths["even"]["support"]["book"]["changes"]
            require(
                [f for f in changes if f[0] < start] == [f for f in prior if f[0] < start],
                f"{name} changed book before intervention",
            )
    del paths["rewind"]
    previous = folder / "s1-support/support-run/results.jsonl"
    if previous.exists() and experiment == "cascade":
        for line in previous.read_bytes().splitlines():
            old = json.loads(line)
            p = old["pause"]
            if p and (
                p["start"] not in (1, 76, 81) or p["end"] != 1600 or not p["clear"] or not old["sold"]
            ):
                continue
            name = f"funds_{p['start']}" if p else "even" if old["sold"] else "base"
            require(
                [f for f in old["prints"] if f[0] <= HORIZON] == paths[name]["prints"], "changed V4 tape"
            )
    return paths


def audit_rate(row, length):
    ticks = aggregate(row["prints"], 1, HORIZON)
    require(len(row["bids"]) == length, "incomplete order log")
    sold = 0
    for k, (age, shares, b1, q1, b2, q2, limit, qty, closed) in enumerate(row["bids"], 1):
        require(k == age and shares == length * 20 - sold and not closed, "inventory")
        request = min(40, 20 * k - sold) if b1 else 0
        require(qty == request and limit == (b2 or b1), "changed order schedule")
        fill = -int(ticks[k - 1, 8])
        require(fill == min(qty, q1 + q2), "missed available depth")
        sold += fill
    require(row["sold"] == sold and not ticks[length:, 8].any(), "sale after stop")


def inventory(row, through):
    positions = np.asarray(row["support"]["book"]["opening"], dtype=np.int64).copy()
    for t, _, q, a, b in row["prints"]:
        if t > through:
            break
        positions[a] += q
        positions[b] -= q
    for t, a, _, _, issued in row["support"]["book"].get("entries", []):
        if t <= through:
            positions[a] += issued
    return positions


def audit_positions(row, through=END):
    book = row["support"]["book"]
    closing = inventory(row, through)
    require(
        len(closing) == SELLER + 1 and min(closing) >= 0 and np.array_equal(closing, book["closing"]),
        "share ledger including pending maker trades",
    )
    sales = [(s["age"], s["slot"], s["qty"]) for s in row["support"]["sells"]]
    tape = [(t, a, -q) for t, _, q, a, _ in row["prints"] if t <= through and q < 0 and a < SELLER]
    require(sales == tape, "unreconciled initiators")


def top(levels, bid=True):
    return sorted(((abs(p), q) for p, q in levels.items() if (p > 0) == bid), reverse=bid)


def trace_book(row, roles, through=END):
    """Replay signed level changes in actor order. Net posts exclude the API's trade tape.
    The same price cancelled and reposted in a turn is counted only for its net change.
    """
    steps = defaultdict(dict)
    for t, a, px, delta in row["support"]["book"]["changes"]:
        require(delta != 0 and px and px not in steps[t, a], "duplicate level change")
        steps[t, a][px] = delta
    hits = defaultdict(Counter)
    for t, p, q, a, _ in row["prints"]:
        if t <= through:
            hits[t, a][p if q < 0 else -p] += abs(q)
            steps[t, a]
    for t in range(1, through + 1):
        steps[t, SELLER]
    roles = roles.copy()
    entrants = {}
    for t, a, role, _, _ in row["support"]["book"].get("entries", []):
        require(1 <= t <= through and (t, a) not in entrants, "invalid admission")
        entrants[t, a] = role
        steps[t, a]
    book = {}
    events = []
    ends = []
    at_funds = {}
    for (t, a), changes in sorted(steps.items()):
        if (t, a) in entrants:
            roles[a] = entrants[t, a]
        before = top(book)
        if a >= FUNDS.start and t not in at_funds:
            at_funds[t] = bool(before)
        if a == SELLER and t <= len(row["bids"]):
            quote = (before + [(0, 0)] * 2)[:2]
            require([*quote[0], *quote[1]] == row["bids"][t - 1][2:6], "observed depth mismatch")
        filled = hits[t, a]
        for p, q in filled.items():
            require(book.get(p, 0) >= q, "trade beyond resting depth")
        actor = roles.get(a, "audit")
        adds = {}
        removed = {}
        for p, dq in changes.items():
            book[p] = book.get(p, 0) + dq
            require(book[p] >= 0, "negative depth")
            if not book[p]:
                del book[p]
        for p in changes.keys() | filled.keys():
            d = changes.get(p, 0) + filled[p]
            if d > 0:
                adds[p] = d
            elif d < 0:
                removed[p] = -d
        m = row["mute"]
        if m and m["start"] <= t <= m["end"] and actor in m["styles"]:
            side = m["side"] == "Buy"
            require(
                not any((p > 0) == side for p in adds) and not any((p < 0) == side for p in filled),
                "new order survived cohort restriction",
            )
        pause = row.get("pause")
        if pause and pause["start"] <= t <= pause["end"] and a in FUNDS:
            accounts = pause["accounts"]
            if accounts["start"] <= a < accounts["end"]:
                buy = pause.get("side", "Buy") == "Buy"
                require(
                    not any((p > 0) == buy for p in adds)
                    and not any((p < 0) == buy for p in filled),
                    "new fund order on the paused side",
                )
        bids = top(book)
        newasks = top(book, False)
        if bids and newasks:
            require(bids[0][0] < newasks[0][0], "crossed book")
        best = before[0][0] if before else None
        after = bids[0][0] if bids else None
        if t:
            events.append((t, a, actor, best, after, filled, adds, removed))
        if not t or a == SELLER:
            ends.append((bids, newasks))
    require(len(ends) == through + 1, "end of tick book")
    return events, ends, at_funds


def interval(row, trace, start, end):
    events, ends, at_funds = trace
    stats = Counter()
    for t, a, role, bid, after, filled, adds, removed in events:
        if not start <= t <= end:
            continue
        sold = sum(q for p, q in filled.items() if p > 0)
        stats["sell"] += sold
        stats["buy"] += sum(q for p, q in filled.items() if p < 0)
        stats["post"] += sum(q for p, q in adds.items() if p > 0)
        stats["cancel"] += sum(q for p, q in removed.items() if p > 0)
        if bid and after:
            loss = bid - after
            if loss > 0:
                stats["down"] += loss
                stats["down_external" if a == SELLER else "down_sell" if sold else "down_pull"] += loss
            elif loss < 0:
                stats["up"] -= loss
            if sold and after >= bid:
                stats["absorbed"] += sold
        if bid and not after:
            stats["empty"] += 1
    book0, book1 = ends[start - 1][0], ends[end][0]
    require(
        sum(q for _, q in book1) - sum(q for _, q in book0)
        == stats["post"] - stats["cancel"] - stats["sell"],
        "resting quantity imbalance",
    )
    stats["bid0"] = book0[0][0] if book0 else 0
    stats["bid1"] = book1[0][0] if book1 else 0
    for bids, asks in ends[start : end + 1]:
        if bids:
            stats["near"] += sum(q for p, q in bids if p >= bids[0][0] - 5)
        else:
            stats["no_bid_end"] += 1
        if bids and asks:
            stats["spread"] += asks[0][0] - bids[0][0]
            stats["quotes"] += 1
    stats["no_bid_funds"] = sum(not at_funds[t] for t in range(start, end + 1))
    return stats


def sides(row, start, end):
    """Return actual shares on each side; an aggressive sale also appears in gross sales."""
    buy, sell, active = Counter(), Counter(), Counter()
    for t, _, q, a, m in row["prints"]:
        if start <= t <= end:
            buy[a if q > 0 else m] += abs(q)
            sell[m if q > 0 else a] += abs(q)
            if q < 0:
                active[a] -= q
    return buy, sell, active


def cohort(row, roles, focus):
    _, sellers, _ = sides(row, 61, 80)
    group = {i for i in sellers if i < FUNDS.start and (focus == "all" or roles[i] == focus)}
    result = []
    for a, b in [(61, 80), (81, 100), (101, 120), (121, 140), (141, 160)]:
        buy, sell, initiated = sides(row, a, b)
        left = inventory(row, b)
        result.append(
            {
                "initial_group": focus,
                "slots": len(group),
                "from": a,
                "through": b,
                "selling": len(group & sell.keys()),
                "sold": sum(sell[i] for i in group),
                "active": sum(initiated[i] for i in group),
                "bought": sum(buy[i] for i in group),
                "end_inventory": int(sum(left[i] for i in group)),
            }
        )
    return result


def series(row, roles, trace, start, end):
    s = interval(row, trace, start, end)
    buy, sell, active = sides(row, start, end)
    require(
        sum(sell.values()) == s["sell"] + s["buy"] and sum(active.values()) == s["sell"],
        "trade accounting",
    )
    net = Counter()
    for actor in buy.keys() | sell.keys():
        net[roles[actor]] += buy[actor] - sell[actor]
    px = [p for t, p, *_ in row["prints"] if start <= t <= end]
    return {
        "from": start,
        "through": end,
        "low": min(px),
        "close": px[-1],
        "new_sell": sell[SELLER],
        "active_sell": s["sell"],
        "active_buy": s["buy"],
        "hit_without_lower_bid": s["absorbed"],
        "bid0": s["bid0"],
        "bid1": s["bid1"],
        "empty": s["empty"],
        "post": s["post"],
        "cancel": s["cancel"],
        "down_external": s["down_external"],
        "down_sell": s["down_sell"],
        "down_pull": s["down_pull"],
        "up": s["up"],
        "mean_spread": round(s["spread"] / s["quotes"], 2) if s["quotes"] else None,
        "mean_near_bid": round(s["near"] / (end - start + 1), 2),
        "no_bid_before_funds": s["no_bid_funds"],
        "no_bid_close": s["no_bid_end"],
        "net_turtle": net["turtle"],
        "net_rotation": net["rotation"],
        "net_discount": net["discount"],
        "net_carry": net["carry"],
        "net_funds": sum(net[roles[i]] for i in FUNDS),
    }


def outcome(name, row):
    b = np.array(row["bars"])
    low = min((t for t in row["prints"] if t[0] <= 160), key=lambda t: t[1])
    return {
        "case": name,
        "sold": row["sold"],
        "low_160": low[1],
        "when": low[0],
        **{
            f"close_{k}": int(b[k // 5 - 1, 3]) for k in [25, 40, 60, 70, 75, 80, 85, 100, 120, 160, 320]
        },
        "low_81_100": min(f[1] for f in row["prints"] if 81 <= f[0] <= 100),
        "extra_sold_81_100": -int(b[16:20, 8].sum()),
        "buyer_initiated_81_100": int(b[16:20, 9].sum()),
        "seller_initiated_81_100": int((b[16:20, 10] - b[16:20, 8]).sum()),
    }


def wall(row, trace, price=2741, start=81, end=100):
    """Queue conservation, not a snapshot multiplied by trading volume."""
    events, ends, _ = trace
    opening = dict(ends[start - 1][0]).get(price, 0)
    closing = dict(ends[end][0]).get(price, 0)
    adds = cuts = sales = 0
    for t, _, _, _, _, fills, posted, removed in events:
        if start <= t <= end:
            adds += posted.get(price, 0)
            cuts += removed.get(price, 0)
            sales += fills[price]
    actual = [(q, m) for t, p, q, a, m in row["prints"] if start <= t <= end and p == price and q < 0]
    require(sales == -sum(q for q, _ in actual), "missing level executions")
    require(opening + adds - cuts - sales == closing, "broken queue")
    return {
        "from": start,
        "through": end,
        "price": price,
        "opening": opening,
        "posted": adds,
        "withdrawn": cuts,
        "hit": sales,
        "end_qty": closing,
        "buyers": len({m for q, m in actual}),
        "funds": -sum(q for q, m in actual if m in FUNDS),
    }


def process(folder, out):
    paths = load_cases(folder)
    split = load_cases(folder, "cohorts", BUYER_PROBES)
    for name in ("base", "even"):
        require(paths[name] == split.pop(name), "independent prefix replay diverged")
    paths.update(split)
    roles = roles_at_confirmation(folder.parent / "official")
    results = []
    for name, r in paths.items():
        require(all(s["style"] == roles[s["slot"]] for s in r["support"]["sells"]), "changed cohort")
        tr = trace_book(r, roles)
        if name == "even":
            baseline = tr
        metrics = outcome(name, r)
        pause = r["pause"] or {}
        mute = r["mute"] or {}
        metrics.update(
            planned_ticks=r["plan"]["cap"] // 20,
            fund_pause_from=pause.get("start"),
            fund_pause_end=pause.get("end"),
            styles="|".join(mute.get("styles", [])),
            side=mute.get("side"),
            mute_from=mute.get("start"),
            mute_end=mute.get("end"),
        )
        metrics["volume_76_80"] = r["bars"][15][4]
        metrics["prior_8_mean_volume"] = sum(b[4] for b in r["bars"][7:15]) / 8
        for start, end in [(61, 80), (76, 80), (81, 100)]:
            part = series(r, roles, tr, start, end)
            for key in [
                "mean_near_bid",
                "no_bid_before_funds",
                "no_bid_close",
                "hit_without_lower_bid",
                "net_rotation",
                "net_turtle",
                "net_discount",
                "net_carry",
                "net_funds",
            ]:
                metrics[f"{key}_{start}_{end}"] = part[key]
        results.append(metrics)
    row = paths["even"]
    regular = [series(row, roles, baseline, i, i + 4) for i in range(1, END, 5)]
    prior_sellers = [x for focus in ("all", "rotation", "turtle") for x in cohort(row, roles, focus)]
    queue = [wall(row, baseline), wall(row, baseline, start=96)]
    out.mkdir(parents=True, exist_ok=True)
    for file, items in [
        ("cases", results),
        ("bars", regular),
        ("sellers", prior_sellers),
        ("queue", queue),
    ]:
        save_csv(out / f"s1-cascade-{file}.csv", items)
    return row, regular, results, queue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "sell-study")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--out", type=Path, default=DEST)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    if args.replay:
        reproduce(args.folder, args.binary, "cascade", PROBES)
        reproduce(args.folder, args.binary, "cohorts", BUYER_PROBES)
    row, regular, results, queue = process(args.folder, args.out)
    print(len(results), "distinct treatments and controls checked.", queue)
    from script.dividend.replay.sell_cascade_plot import draw

    draw(row, regular, args.out / "s1-cascade.png")


if __name__ == "__main__":
    main()
