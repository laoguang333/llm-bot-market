"""Rebuild matched 5-tick windows from audited receipts and inspected trades."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dividend_five_check import load_run, matched, read, require
from dividend_five_report import csv_file, proof
from dividend_lab import digest

# The single-stock tape separates the two quoting groups and combines
# the research and fund seats. bars.json does the opposite.
GROUPS = [
    "carry",
    "rotation",
    "discount",
    "shield",
    "trend",
    "fade",
    "spread",
    "flow",
    "seats",
    "maker",
]


def inspect_bar(bar, tape, orders):
    filled = sum(o["filled"] for o in orders)
    sells = sum(r["sell_taker"] for r in tape)
    net = [sum(v) for v in zip(*(r["net"] for r in tape), strict=True)]
    require(len(net) == len(GROUPS), "wrong inspection groups")
    combined = net[:6] + [net[6] + net[9], net[7]]
    require(
        combined == bar["net_slots"]
        and net[8]
        == bar["net_chart"] + bar["net_oracle"] + sum(bar.get("net_funds", ())),
        "inventory flow differs from tape",
    )
    prints = [r for r in tape if r["volume"]]
    require(
        sum(r["volume"] for r in tape) == bar["volume"]
        and sum(r["cents"] for r in tape) == bar["turnover_cents"]
        and 0 <= filled <= sells <= bar["volume"],
        "volume differs from tape",
    )
    if prints:
        require(
            prints[0]["open"] == bar["open"]
            and prints[-1]["close"] == bar["close"]
            and min(r["low"] for r in prints) == bar["low"]
            and max(r["high"] for r in prints) == bar["high"],
            "prices differ from tape",
        )
    return {
        "end": bar["end"],
        "mean_center": bar["mean_center"],
        "close_cents": bar["close"],
        "low_cents": bar["low"],
        "trades": bar["trades"],
        "volume": bar["volume"],
        "active_sell": sells,
        "unwind_sold": filled,
        **dict(zip(GROUPS, net, strict=True)),
    }


def extract(folders, first, last, out):
    require(
        0 <= first <= last and first % 5 == 0 and last % 5 == 4, "use complete bars"
    )
    evidence, controls, observations, orders = {}, {}, [], []
    for folder in folders:
        key = folder.name
        require(key not in evidence, "duplicate run label")
        j, _, bars, people, _, _, _, _ = load_run(folder)
        require(j.get("unwind_audit") and j["threads"] == 1, "use --audit --threads 1")
        tape = read(folder / "inspection.json")
        stock = tape["stock"] - 1
        require(0 <= stock < 5 and j["inspected_stock"] == f"S{stock + 1}", "stock")
        require(last < j["ticks"] == len(tape["timeline"]), "inspection time")
        ref = j["seed"], stock
        require(controls.setdefault("run", ref) == ref, "different seed or stock")
        matched(controls, "episode", people, bars)
        files = proof(folder, j, j["args"][:-2])
        files["inspection.json"] = digest(folder / "inspection.json")
        evidence[key] = {"args": j["args"][:-2], "files": files}
        receipts = {}
        for row in read(folder / "unwind.json"):
            t = row["tick"]
            if row["stock"] == stock and first <= t <= last:
                orders.append({"run": key, **row})
                receipts.setdefault(t // 5, []).append(row)
        for i in range(first // 5, last // 5 + 1):
            section = tape["timeline"][5 * i : 5 * i + 5]
            stat = inspect_bar(bars[stock][i], section, receipts.get(i, []))
            observations.append({"run": key, **stat})
    out.mkdir(parents=True)
    csv_file(out / "bars.csv", observations)
    csv_file(out / "orders.csv", orders)
    (out / "replays.json").write_text(
        json.dumps(evidence, indent=2) + "\n", encoding="utf8", newline="\n"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders", type=Path, nargs="+", help="matched --inspect-stock runs")
    p.add_argument("--first", required=True, type=int, help="inclusive multiple of 5")
    p.add_argument("--last", required=True, type=int, help="inclusive end of final bar")
    p.add_argument("--out", required=True, type=Path, help="new directory")
    args = p.parse_args()
    extract(args.folders, args.first, args.last, args.out)
