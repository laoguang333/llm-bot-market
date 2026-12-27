"""Audit the 556204 S5 collapse, with local single-stock order filters."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from dividend_five_check import load_run, read, require
from dividend_five_report import csv_file, proof
from dividend_lab import DEFAULT, ROOT, digest, legacy_env
from dividend_selloff_inventory import holdings

PHASES = {
    "before": (5200, 5289),
    "erosion": (5290, 5344),
    "fall": (5345, 5374),
    "recovery": (5375, 5424),
    "after": (5425, 5574),
}
SLOTS = ("carry", "rotation", "discount", "shield", "trend", "fade", "spread", "flow")
ROLES = (*SLOTS, "maker", "chart", "oracle")
SWITCHES = {
    "replay": None,
    "keep": "keep-bid:all:5345:5374",
    "join": "join-ask:all:5345:5374",
    "exit": "post-sell:exit:5290:5374",
    "post": "post-sell:all:5345:5374",
    "keepjoin": "keep-bid,join-ask:all:5345:5374",
    "postkeep": "post-sell,keep-bid:all:5345:5374",
    "postjoin": "post-sell,join-ask:all:5345:5374",
    "combined": "keep-bid,post-sell,join-ask:all:5345:5374",
    "private-sells": "no-sell:rotation,shield:5345:5374",
    "public-sells": "no-sell:trend,flow:5345:5374",
    "risk-sells": "no-sell:defensive:5345:5374",
    "fade-rebound": "no-buy:fade:5375:5424",
    "private-rebound": "no-buy:carry,discount:5375:5424",
    "quotes-rebound": "no-buy:maker,spread:5375:5424",
    "risk-join": "join-ask:defensive:5345:5374",
    "risk-post": "post-sell:defensive:5345:5374",
    "risk-both": "post-sell,join-ask:defensive:5345:5374",
    "early-keep": "keep-bid:all:5290:5344",
    "early-makers": "keep-bid:maker:5290:5344",
    "only-shield": "no-sell:shield:5345:5374",
    "only-rotation": "no-sell:rotation:5345:5374",
    "only-trend": "no-sell:trend:5345:5374",
    "only-flow": "no-sell:flow:5345:5374",
    "only-carry": "no-buy:carry:5375:5424",
    "only-discount": "no-buy:discount:5375:5424",
    "early-risk": "no-sell:defensive:5290:5344",
}


def commands(arms):
    common = [
        "--five",
        "--threads",
        "1",
        "--learners",
        "4000",
        "--ticks",
        "6000",
        "--seed",
        "556204",
        "--balances",
        "--learn-quotes",
        "both",
        "--audit",
        "--book-study",
        "S5:5200:5574",
    ]
    return {
        k: common + (["--intervene", SWITCHES[k]] if SWITCHES[k] else []) for k in arms
    }


def run(exe, out, workers, arms):
    require(
        1
        <= workers
        <= (
            max(1, (os.cpu_count() or 1) // 2)
            if os.name == "nt"
            else os.cpu_count() or 1
        ),
        "worker budget",
    )
    jobs = commands(arms)
    out = out.resolve()
    out.mkdir(parents=True)
    meta = {
        "exe_sha256": digest(exe),
        "scenario_sha256": digest(ROOT / "scenarios/dividend-five.toml"),
        "commands": jobs,
        "workers": workers,
    }
    (out / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf8")

    def one(k):
        subprocess.run(
            [exe.resolve(), *jobs[k], "--out", out / k], check=True, env=legacy_env(), cwd=ROOT
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, jobs))


def check_window(book, bars, labels, expected=(4, 5200, 5574)):
    """Reconstruct every top price and both sides of every inspected fill."""
    p = book["plan"]
    require(
        (p["stock"], p["start"], p["end"]) == expected
        and p["start"] % 5 == 0
        and p["end"] % 5 == 4,
        "wrong window",
    )
    require(
        [r["tick"] for r in book["points"]] == list(range(p["start"], p["end"] + 1)),
        "time gap",
    )
    prior = book["opening"]
    touches = {"Buy": prior["bid"], "Sell": prior["ask"]}
    last = prior["last"]
    events = iter(book["events"])
    e = next(events, None)
    fills = Counter()
    net = Counter()
    for snapshot in book["points"]:
        t = snapshot["tick"]
        while e and e["tick"] == t:
            side = e["side"]
            price = e["price"]
            q = e["qty"]
            require(
                q > 0 and price > 0 and e["before"] == touches[side],
                "broken quote chain",
            )
            if e["kind"] == "hit":
                require(
                    e["maker"] is not None and e["before"] == price, "non-touch fill"
                )
                fills.update(volume=q, notional=q * price, count=1)
                sign = 1 if side == "Sell" else -1
                net[labels[e["account"]]] += sign * q
                net[labels[e["maker"]]] -= sign * q
                last = price
            else:
                require(
                    e["kind"] in ("cancel", "pull", "post") and e["maker"] is None,
                    "event type",
                )
            touches[side] = e["after"]
            e = next(events, None)
        require(
            (last, touches["Buy"], touches["Sell"])
            == (snapshot["last"], snapshot["bid"], snapshot["ask"]),
            "close differs from order chain",
        )
        if t % 5 == 4:
            b = bars[t // 5]
            require(
                (fills["volume"], fills["notional"], fills["count"])
                == (b["volume"], b["turnover_cents"], b["trades"]),
                "window fills",
            )
            net["spread"] += net["maker"]
            require(
                [net[g] for g in SLOTS] == b["net_slots"]
                and net["chart"] == b["net_chart"]
                and net["oracle"] == b["net_oracle"],
                "strategy flow",
            )
            if fills["count"]:
                require(last == b["close"], "wrong closing price")
            fills.clear()
            net.clear()
    require(e is None, "out-of-order receipt")


def count_flows(changes, labels):
    desks = defaultdict(Counter)
    for e in changes:
        k = e["kind"]
        is_bid = e["side"] == "Buy"
        q = e["qty"]
        d = desks[labels[e["account"]]]
        if k == "hit":
            sign = -1 if is_bid else 1
            d["net"] += sign * q
            desks[labels[e["maker"]]]["net"] -= sign * q
            d["active_sell" if is_bid else "active_buy"] += q
            if is_bid and e["phase"] == "unwind":
                d["exit_sale"] += q
            if is_bid and e["defensive"]:
                d["risk_sale"] += q
        else:
            col = ("post" if k == "post" else "cancel") + ("_bid" if is_bid else "_ask")
            d[col] += q
            if k == "pull" and is_bid:
                d["blanket_bid"] += q
            if k == "post" and not is_bid and e["defensive"]:
                d["risk_offer"] += q
        before, after = e["before"], e["after"]
        side = "bid" if is_bid else "ask"
        if not after:
            d[f"{side}_empty_{k if k == 'hit' else 'cancel'}"] += 1
        if not before and after:
            d[f"{side}_restored"] += 1
        if before and after and before != after:
            if is_bid and k in ("pull", "cancel"):
                # Store both the number of downward revisions and the total
                # distance in cents. Empty sides have no observed next price.
                d["bid_lower_cancel_events"] += 1
                d["bid_lower_cancel"] += before - after
            if is_bid and k == "hit":
                d["bid_lower_fill_events"] += 1
                d["bid_lower_fill"] += before - after
            if is_bid and k == "post":
                d["bid_raise"] += after - before
            if not is_bid and k == "hit":
                d["ask_raise"] += after - before
            if not is_bid and k == "post":
                d["undercuts"] += 1
                d["ask_lower"] += before - after
    return desks


COLUMNS = [
    "net",
    "active_sell",
    "active_buy",
    "risk_sale",
    "exit_sale",
    "post_bid",
    "post_ask",
    "cancel_bid",
    "cancel_ask",
    "blanket_bid",
    "risk_offer",
    "bid_lower_cancel_events",
    "bid_lower_fill_events",
    "bid_lower_cancel",
    "bid_lower_fill",
    "bid_raise",
    "ask_raise",
    "ask_lower",
    "undercuts",
    "bid_empty_hit",
    "bid_empty_cancel",
    "bid_restored",
    "ask_empty_hit",
    "ask_empty_cancel",
    "ask_restored",
]


def phase_stats(book, labels, name, left, right):
    points = [p for p in book["points"] if left <= p["tick"] <= right]
    changes = [e for e in book["events"] if left <= e["tick"] <= right]
    desks = count_flows(changes, labels)
    totals = Counter()
    for g in ROLES:
        totals.update(desks[g])
    require(totals["net"] == 0, "unbalanced event window")
    spreads = [p["ask"] - p["bid"] for p in points if p["bid"] and p["ask"]]
    prices = [e["price"] for e in changes if e["kind"] == "hit"]
    return {
        "stage": name,
        "start": left,
        "end": right,
        "close": points[-1]["last"],
        "low": min(prices, default=None),
        "high": max(prices, default=None),
        "missing_bids": sum(not p["bid"] for p in points),
        "missing_asks": sum(not p["ask"] for p in points),
        "spread": mean(spreads) if spreads else None,
        **{
            k: mean(p[k] for p in points)
            for k in ("bid_5c", "ask_5c", "bid_2pct", "ask_2pct")
        },
        **{k: totals[k] for k in COLUMNS},
    }, [{"stage": name, "group": g, **{k: desks[g][k] for k in COLUMNS}} for g in ROLES]


def summarize(folders, out):
    info = {}
    evidence = {}
    batches = []
    for folder in folders:
        meta = read(folder / "manifest.json")
        batches.append(meta)
        require(meta["commands"] == commands(meta["commands"]), "changed interventions")
        for name, flags in meta["commands"].items():
            require(name not in info, "duplicate intervention")
            info[name] = (folder / name, flags)
    for key in ("exe_sha256", "scenario_sha256"):
        require(len({item[key] for item in batches}) == 1, "batch mismatch")
    require("replay" in info, "missing factual case")
    base_path = info["replay"][0]
    stamp = read(ROOT / "docs/dividend-lab/five-quotes/s5/replays.json")["learn"][
        "files"
    ]
    for k, v in stamp.items():
        if k != "inspection.json":
            require(digest(base_path / k) == v, "original case did not reproduce")
    base_book = read(base_path / "book.json")
    base_bars = read(base_path / "bars.json")["bars"]
    base_log = read(base_path / "roster.json")
    summary, flows, depth, phases, inventory = [], [], [], [], []
    for name, (path, flags) in info.items():
        j, _, bars, people, log, _, _, _ = load_run(path)
        require(
            j["seed"] == 556204 and j["ticks"] == 6000 and j["threads"] == 1,
            "case identity",
        )
        book = read(path / "book.json")
        require(book["plan"] == j["book_study"], "wrong book")
        plan = book["plan"]
        files = proof(path, j, flags)
        files["book.json"] = digest(path / "book.json")
        evidence[name] = files
        if name != "replay":
            require(
                files["regimes.json"] == digest(base_path / "regimes.json"),
                "changed path",
            )
            first = plan["first"]
            n = first - book["points"][0]["tick"]
            require(
                first <= plan["first_change"] <= plan["last"] and plan["changed"] > 0,
                "inactive filter",
            )
            require(
                book["opening"] == base_book["opening"]
                and book["points"][:n] == base_book["points"][:n],
                "changed pre-intervention book",
            )
            for source, ref in ((book, base_book), (log, base_log)):
                require(
                    [x for x in source["events"] if x["tick"] < first]
                    == [x for x in ref["events"] if x["tick"] < first],
                    "pre-intervention events",
                )
            for series, ref in zip(bars, base_bars, strict=True):
                require(series[: first // 5] == ref[: first // 5], "price history")
        labels = [r["group"] for r in people]
        check_window(book, bars[4], labels)
        reject = sum(g["rejects"] for g in j["groups"].values())
        require(
            not reject and not sum(g["liquidations"] for g in j["groups"].values()),
            "rejection or liquidation",
        )
        depth.extend({"arm": name, **p} for p in book["points"])
        windows = {}
        for k, (left, right) in PHASES.items():
            stat, by_desk = phase_stats(book, labels, k, left, right)
            phases.append({"arm": name, **stat})
            flows.extend({"arm": name, **g} for g in by_desk)
            windows[k] = stat
        if name == "replay":
            inventory = holdings(book, people, PHASES, ROLES)
            by_role = {
                (e["stage"], e["group"]): e for e in flows if e["arm"] == "replay"
            }
            for r in inventory:
                other = by_role[r["stage"], r["group"]]
                require(
                    r["net"] == other["net"] and r["cancel_qty"] == other["cancel_bid"],
                    "inventory and order evidence disagree",
                )

        def low(a, b, events=book["events"]):
            return min(
                (
                    e["price"]
                    for e in events
                    if a <= e["tick"] <= b and e["kind"] == "hit"
                ),
                default=None,
            )

        def close(t, series=bars[4]):
            return series[t // 5]["close"]

        summary.append(
            {
                "arm": name,
                "rule": SWITCHES[name],
                "filtered_decisions": plan["changed"],
                "first_change": plan["first_change"] if plan["changed"] else None,
                "at_5344": close(5344),
                "at_5374": close(5374),
                "at_5424": close(5424),
                "at_5574": close(5574),
                "at_5999": close(5999),
                "low_5345_5374": low(5345, 5374),
                "low_5375_5424": low(5375, 5424),
                "low_5345_5574": low(5345, 5574),
                "bid_empty_hit": windows["fall"]["bid_empty_hit"],
                "bid_empty_cancel": windows["fall"]["bid_empty_cancel"],
                "bid_5c": windows["fall"]["bid_5c"],
                "active_sell": windows["fall"]["active_sell"],
                "undercuts": windows["fall"]["undercuts"],
                "trades": j["trades"],
                "exits": j["roster"]["exits"],
            }
        )
        print(name, summary[-1]["at_5374"], summary[-1]["low_5345_5574"], flush=True)
    out.mkdir(parents=True)
    for key, rows in [
        ("counterfactuals", summary),
        ("phases", phases),
        ("flows", flows),
        ("points", depth),
        ("inventory", inventory),
    ]:
        csv_file(out / (key + ".csv"), rows)
    for key, data in [("batches", batches), ("checksums", evidence)]:
        (out / (key + ".json")).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf8", newline="\n"
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--exe", type=Path, default=DEFAULT)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--arms", choices=SWITCHES, nargs="+", default=list(SWITCHES))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--report",
        nargs="+",
        type=Path,
        help="reconcile existing batches and build CSVs",
    )
    args = p.parse_args()
    if args.report:
        summarize(args.report, args.out)
    else:
        run(args.exe, args.out, args.workers, args.arms)
