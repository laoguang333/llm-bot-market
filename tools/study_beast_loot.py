"""Run paired equipment-specialty seasons and the randomized market-access experiment."""
import argparse
import csv
import json
import os
import subprocess
import time
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "crates/beast-market/scenarios/v7.toml"
PROGRAM = ROOT / "target/release" / ("beast-market.exe" if os.name == "nt" else "beast-market")
KINDS = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")
BASE = {name + "-L0-D4": 1 << i for i, name in enumerate(KINDS)}


def records(path):
    with path.open(newline="", encoding="utf-8") as stream:
        yield from csv.DictReader(stream)


def metrics(run):
    report = json.loads((run / "summary.json").read_text())
    accounts = {int(r["account"]): r for r in records(run / "accounts.csv")}
    permits = {i: int(r["equip_mask"]) for i, r in accounts.items()}
    bounds = Counter()
    cross = base_units = 0
    for r in records(run / "trades.csv"):
        asset = r["asset"]
        if asset not in BASE:
            continue
        buyer, seller = int(r["taker"]), int(r["maker"])
        if r["side"] == "Sell":
            buyer, seller = seller, buyer
        qty = int(r["qty"])
        base_units += qty
        if permits[buyer] & BASE[asset] and not permits[seller] & BASE[asset]:
            cross += qty
            bounds[buyer, asset] += qty
        bounds[seller, asset] -= qty
    for r in records(run / "holdings.csv"):
        if r["asset"] in BASE:
            bounds[int(r["account"]), r["asset"]] -= int(r["quantity"])
    # A bought base piece can only be sold, kept, equipped or used for an upgrade.
    # Subtract even sales that predate the purchase to obtain a conservative bound.
    row = dict(trades=report["trades"], base_units=base_units, cross_units=cross,
               cross_used_min=sum(max(0, n) for n in bounds.values()),
               tables=report["ledger"]["tables"], retreats=report["ledger"]["retreats"],
               extractions=sum(report["ledger"]["extracted_units"]), upgrades=report["upgrades"],
               upgrade_fees=report["upgrade_fees_cents"] / 100)
    for access, label in [("true", "access"), ("false", "self")]:
        group = [r for r in accounts.values() if r["market_access"] == access]
        row[label + "_players"] = len(group)
        row[label + "_crowns"] = sum(int(r["bound_crowns"]) for r in group)
        row[label + "_starts"] = sum(int(r["starts"]) for r in group)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-loot-v7")
    parser.add_argument("--seeds", nargs="+", type=int, default=[71001, 71002, 71003])
    parser.add_argument("--ticks", type=int, default=120)
    parser.add_argument("--modes", nargs="+", choices=["all", "three", "access"],
                        default=["all", "three", "access"])
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = SCENARIO.read_text(encoding="utf-8")
    with (out / "comparison.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = None
        for seed in args.seeds:
            for mode in args.modes:
                run = out / f"{seed}-{mode}"
                run.mkdir(exist_ok=True)
                cfg = source.replace("ticks = 120\n", f"ticks = {args.ticks}\n", 1)
                if mode == "all":
                    cfg = cfg.replace("specialties = true", "specialties = false")
                if mode == "access":
                    cfg += "\nmarket_access_percent = 50\n"
                path = run / "scenario.toml"
                path.write_text(cfg, encoding="utf-8")
                start = time.perf_counter()
                subprocess.run([PROGRAM, "--audit", path, "--out", run, "--seed", str(seed)], check=True)
                elapsed = round(time.perf_counter() - start, 3)
                row = dict(seed=seed, mode=mode, ticks=args.ticks, seconds=elapsed, **metrics(run))
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()


if __name__ == "__main__":
    main()
