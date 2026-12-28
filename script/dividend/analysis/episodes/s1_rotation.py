"""Isolate old net buyers from other rotation traders after S1 +205.

The historical branch identifies the original cohort before the first
intervention. The new replay must match the complete historical path.
"""

import argparse
import json
from copy import deepcopy
from pathlib import Path

import numpy as np

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.episodes.s1_breakout import flow
from script.dividend.analysis.episodes.s1_centers import CASE, FOLDER, ROT, SIZE, TRACE
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.analysis.episodes.s1_evolution import participants, paths, restarts, roster, same_prefix
from script.dividend.experiment.sell.cascade import audit_positions, trace_book
from script.dividend.experiment.sell.detail import aggregate
from script.dividend.experiment.sell.results import digest, read, save_csv, verify_positions
from script.dividend.experiment.sell.study import execute, make_plan

WORK = ROOT / "swing-reversal" / "rotation-quote"


def probes(source):
    roles, gens, _ = roster(SIZE)
    zone = flow(participants(source, roles, gens, SIZE), TRACE + 35, TRACE + 205)
    members = sorted([[a[1], a[2]] for a in zone.actors if a[0] == "rotation" and zone.net(a) > 0])
    require(
        len(members) == 62 and sum(zone.net(a) for a in zone.actors if a[0] == "rotation") == 1393,
        "cohort",
    )
    specs = {"restored": restarts()[ROT]}
    for name, ids, exc, first, last in [
        ("stop_net_buyers", members, False, 206, 375),
        ("stop_others", members, True, 206, 375),
        ("stop_all", [], True, 206, 375),
        ("two_ticks", [], True, 264, 265),
    ]:
        probe = deepcopy(specs["restored"])
        probe["mute"]["follow"] = {
            "members": ids,
            "except": exc,
            "start": TRACE + first,
            "end": TRACE + last,
        }
        specs[name] = probe
    for name, base, mode in [
        ("join_bid", "stop_all", "JoinBid"),
        ("passive", "stop_all", "PassiveBuy"),
        ("hold", "stop_net_buyers", "NoSell"),
    ]:
        probe = deepcopy(specs[base])
        probe["mute"]["follow"]["mode"] = mode
        specs[name] = probe
    return specs


def run(folder, binary, specs):
    folder.mkdir(parents=True, exist_ok=True)
    make_plan(
        folder,
        "rotation",
        [CASE],
        reference=(ROOT / "sell-study/reference").as_posix(),
        grid=[],
        delays=[],
        styles=[],
        window=80,
        horizon=SIZE,
        trace=True,
        pair_hold=False,
        probes=list(specs.values()),
    )
    execute(folder, ["rotation"], 1, binary)


def audit_restriction(row, events, gens):
    """Independently verify every trace action; old passive fills are legitimate."""
    rule = row["mute"]["follow"]
    gen = gens.copy()
    members = {tuple(x) for x in rule["members"]}
    for t, slot, _, new, _ in row["support"]["book"].get("entries", []):
        if t < rule["start"]:
            gen[slot] = new
    changes = {(t, i): g for t, i, _, g, _ in row["support"]["book"].get("entries", [])}
    for t, slot, style, bid, _, hits, adds, _ in events:
        if rule["start"] <= t <= rule["end"]:
            if (t, slot) in changes:
                gen[slot] = changes[t, slot]
            if style != "rotation" or (((slot, gen[slot]) in members) == rule["except"]):
                continue
            mode = rule.get("mode")
            if mode == "NoSell":
                require(not any(p > 0 for p in hits) and not any(p < 0 for p in adds), "new sale")
            else:
                require(not any(p < 0 for p in hits), "aggressive buy survived")
                if not mode:
                    require(not any(p > 0 for p in adds), "new bid survived")
                elif mode == "JoinBid":
                    require(all(p < 0 or p <= (bid or 0) for p in adds), "bid improved under cap")
                else:
                    require(mode == "PassiveBuy", "unknown restriction")


def results(folder, reference, specs):
    directory = folder / "rotation-run"
    info = read(folder / "rotation.manifest.json")
    spec = read(directory / "plan.json")
    meta = read(directory / "verified.json")
    require(
        digest(folder / "dividend-sell.exe") == info["binary_sha256"]
        and digest(directory / "plan.json") == info["plan_sha256"],
        "frozen executable and plan",
    )
    require(
        meta["seed"] == 569999045
        and meta["controls"] == 2
        and meta["accounts"] == 807
        and meta["through"] == 440159
        and spec["horizon"] == SIZE
        and spec["cases"] == [CASE]
        and spec["probes"] == list(specs.values()),
        "wrong replay",
    )
    with (directory / "results.jsonl").open("rb") as stream:
        trials = [json.loads(line) for line in stream]
    require(len(trials) == meta["trials"] == len(specs) + 2 and trials[0] == trials[-1], "failed rewind")
    require(trials[1] == reference, "old S1 branch changed")
    roles, gens, _ = roster(SIZE)
    for (name, plan), row in zip(specs.items(), trials[1:-1], strict=True):
        require(
            row["case"] == CASE
            and row["pause"] == plan["pause"]
            and row["mute"] == plan["mute"]
            and row["plan"]["style"] == "control"
            and not row["plan"]["cap"]
            and not any(row[k] for k in ("orders", "sold", "bought", "fills"))
            and not row["support"]["cleared"],
            "wrong intervention",
        )
        verify_positions(row, 1)
        audit_positions(row, SIZE)
        require(np.array_equal(aggregate(row["prints"], 1, SIZE // 5, 5), row["bars"]), "OHLCV")
        events, ends, _ = trace_book(row, roles, SIZE)
        if f := plan["mute"].get("follow"):
            same_prefix(reference, row, f["start"] - 1)
            audit_restriction(row, events, gens)
        trades = list(participants(row, roles, gens, SIZE))
        yield name, row, trades, ends, events


def summarize(name, row, trades, ends, events):
    bars = aggregate(row["prints"], 1, SIZE)[TRACE:]
    after = bars[205:375]
    v = after[after[:, 4] > 0]
    f = flow(trades, TRACE + 205, TRACE + 375)
    zone = flow(trades, TRACE + 35, TRACE + 205)

    def net(old):
        return sum(f.net(a) for a in f.actors if a[0] == "rotation" and (zone.net(a) > 0) == old)

    def sustained(level):
        # Four consecutive five-tick closes. Count only complete post-treatment bars.
        highs = np.array(row["bars"])[(TRACE + 205) // 5 :, 3] > level
        hits = np.flatnonzero(np.convolve(highs.astype(int), np.ones(4, int), "valid") == 4)
        return 205 + 5 * (int(hits[0]) + 4) if len(hits) else ""

    def bid(t):
        return ends[TRACE + t][0][0][0] if ends[TRACE + t][0] else ""

    rot = [a for a in f.actors if a[0] == "rotation"]
    lifted = {
        t
        for t, _, role, before, after, _, added, _ in events
        if TRACE + 205 < t <= TRACE + 375
        and role == "rotation"
        and before
        and after
        and after > before
        and after in added
    }
    return {
        "path": name,
        "low": int(v[:, 2].min()),
        "high": int(v[:, 1].max()),
        "close375": int(v[-1, 3]),
        "bid265": bid(265),
        "above2233": sustained(2233),
        "above2247": sustained(2247),
        "volume": int(v[:, 4].sum()),
        "active_buy": int(v[:, 9].sum()),
        "old_net": net(True),
        "others_net": net(False),
        "rotation_active": sum(f.active[a] for a in rot),
        "rotation_passive": sum(f.buy[a] - f.active[a] for a in rot),
        "rotation_sold": sum(f.sell[a] for a in rot),
        "old_sold": sum(f.sell[a] for a in rot if zone.net(a) > 0),
        "rotation_lift": len(lifted),
        "close960": int(bars[bars[:, 4] > 0, 3][-1]),
    }


def price_paths(name, row, trades):
    """Next session, in complete five-tick candles on the exchange clock."""
    bars = np.array(row["bars"])[TRACE // 5 :]
    require(len(bars) == 192, "complete next session")
    net = np.zeros(len(bars), dtype=int)
    active = np.zeros_like(net)
    rest = np.zeros_like(net)
    for t, q, a, b in trades:
        if t > TRACE:
            j = (t - TRACE - 1) // 5
            net[j] += q * ((a[0] == "rotation") - (b[0] == "rotation"))
            if a[0] == "rotation" and q > 0:
                active[j] += q
            if b[0] == "rotation" and q < 0:
                rest[j] -= q
    for j, bar in enumerate(bars):
        yield {
            "path": name,
            "end": (j + 1) * 5,
            "open": bar[0],
            "high": bar[1],
            "low": bar[2],
            "close": bar[3],
            "volume": bar[4],
            "active_buy": bar[9],
            "rotation_net": net[j],
            "rotation_active": active[j],
            "rotation_passive": rest[j],
        }


def joined_queue(row, trades, ends, events):
    """Who moves the price when rotation can only join an existing bid?"""
    out = {}
    for tick in range(206, 376):
        bids, asks = ends[TRACE + tick]
        bid, bq = bids[0] if bids else ("", 0)
        ask, aq = asks[0] if asks else ("", 0)
        out[tick] = {
            "session_tick": tick,
            "bid": bid,
            "bid_qty": bq,
            "ask": ask,
            "ask_qty": aq,
            "active_buy": 0,
            "active_sell": 0,
            "rotation_caught": 0,
            "rotation_net": 0,
            "flow_active": 0,
            "flow_net": 0,
            "raises": 0,
            "flow_raises": 0,
            "changes": "",
        }
    for t, q, a, b in trades:
        if (r := out.get(t - TRACE)) is None:
            continue
        r["active_buy" if q > 0 else "active_sell"] += abs(q)
        for style in ("flow", "rotation"):
            r[style + "_net"] += q * ((a[0] == style) - (b[0] == style))
        if q > 0 and a[0] == "flow":
            r["flow_active"] += q
        if q < 0 and b[0] == "rotation":
            r["rotation_caught"] -= q
    for t, slot, role, before, after, _, adds, _ in events:
        if t - TRACE in out and before and after and after > before and after in adds:
            r = out[t - TRACE]
            r["raises"] += 1
            r["flow_raises"] += int(role == "flow")
            r["changes"] += f"{role}#{slot} {before}>{after} "
    ticks = aggregate(row["prints"], 1, SIZE)[TRACE + 205 : TRACE + 375]
    for r, b in zip(out.values(), ticks, strict=True):
        require((r["active_buy"], r["active_sell"]) == tuple(b[9:11]), "tick totals")
        r["changes"] = r["changes"].strip()
    return list(out.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--folder", type=Path, default=WORK)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    ref = paths(FOLDER, restart=True)[ROT]
    specs = probes(ref)
    if args.replay:
        run(args.folder, args.binary, specs)
    rows = []
    bars = []
    for item in results(args.folder, ref, specs):
        bars.extend(price_paths(*item[:3]))
        if item[0] == "join_bid":
            save_csv(DEST / "join-bid.csv", joined_queue(*item[1:]))
        rows.append(summarize(*item))
        print(rows[-1])
    save_csv(DEST / "rotation-pause.csv", rows)
    save_csv(DEST / "rotation-paths.csv", bars)


if __name__ == "__main__":
    main()
