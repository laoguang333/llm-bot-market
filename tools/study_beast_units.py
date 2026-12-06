"""Compare denomination, thin markets and material-intensive upgrading in matched seasons."""
import argparse
import csv
import json
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

from study_beast_progression import EXE, ROOT, rows, summarize

ARMS = ("v9", "money", "history", "materials", "six", "v10")
KINDS = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")


def median(prices):
    total = prices.total()
    cumulative = 0
    for price, qty in sorted(prices.items()):
        cumulative += qty
        if 2 * cumulative >= total:
            return price
    return None


def observe(directory, ticks):
    totals = summarize(directory)
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    stock = Counter()
    quantities = Counter()
    account_values = Counter()
    prices = {kind: Counter() for kind in KINDS}
    for row in rows(directory, "holdings.csv"):
        quantities[row["asset"]] += int(row["quantity"])
        account_values[row["account"]] += int(row["value_cents"])
        if row["asset"].endswith("-L0-D4"):
            stock[row["asset"].split("-")[0]] += int(row["quantity"])
    for row in rows(directory, "trades.csv"):
        if int(row["tick"]) >= 3 * ticks // 4 and row["asset"].endswith("-L0-D4"):
            prices[row["asset"].split("-")[0]][int(row["price_cents"])] += int(row["qty"])
    for row in rows(directory, "accounts.csv"):
        assert int(row["assets_cents"]) == int(row["cash_cents"]) + account_values[row["account"]]
    for row in rows(directory, "valuations.csv"):
        if "stock_units" in row:
            assert int(row["stock_units"]) == quantities[row["asset"]]
            if ticks - 3 * ticks // 4 == summary["config"]["valuation_history_ticks"] and row["asset"].endswith("-L0-D4"):
                sample = prices[row["asset"].split("-")[0]]
                assert int(row["history_units"]) == sample.total()
                if sample.total() >= summary["config"]["valuation_min_units"]:
                    assert int(row["history_unit_cents"]) == median(sample)
    flows = {r["kind"]: r for r in rows(directory, "routes-by-kind.csv") if r["policy"] == "project"}
    receipts = dict(zip(KINDS, summary["upgrade_purchase_seller_cents"]))
    detail = [dict(kind=k, closing_stock=stock[k], late_median_cents=median(prices[k]),
                   late_units=prices[k].total(), late_floor_units=sum(n for p, n in prices[k].items() if p <= 3),
                   bought=int(flows[k]["bought"]), used=int(flows[k]["used"]),
                   fielded=int(flows[k]["fielded"]), seller_receipts_cents=receipts[k]) for k in KINDS]
    late_units = sum(r["late_units"] for r in detail)
    totals.update(base_stock=stock.total(), late_units=late_units,
                  late_floor_share=sum(r["late_floor_units"] for r in detail) / late_units if late_units else None,
                  seller_receipts_cents=sum(receipts.values()),
                  paid_to_system_cents=summary["binding_fees_cents"] + summary["upgrade_fees_cents"],
                  purse_issued_cents=summary["ledger"]["minted_cash_cents"])
    return totals, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=[81101, 81102, 81103])
    parser.add_argument("--ticks", type=int, default=2400)
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-economy-v10")
    parser.add_argument("--arms", choices=ARMS, nargs="+", default=ARMS)
    args = parser.parse_args()
    dest = args.out.resolve() / str(args.ticks)
    dest.mkdir(parents=True, exist_ok=True)
    scenarios = {}
    for arm in args.arms:
        version = "v9" if arm == "v9" else "v10"
        path = ROOT / f"crates/beast-market/scenarios/{version}.toml"
        source = path.read_text(encoding="utf-8")
        if arm != "v10":
            source = re.sub(r"(?ms)^\[championship\.(?:early|late)_awards\]\n.*?(?=^\[|\Z)", "", source)
        if arm == "six":
            source += "\n[championship.late_awards]\ntop_four = 1\nchampion_extra = 2\n"
        if arm in ("money", "history"):
            source = source.replace("material_intensive = true", "material_intensive = false")
        if arm == "money":
            source = source.replace("valuation_history_ticks = 600", "valuation_history_ticks = 0")
        scenarios[arm] = re.sub(r"(?m)^ticks = \d+$", f"ticks = {args.ticks}", source)
    suffix = "" if set(args.arms) == set(ARMS) else "-" + "-".join(args.arms)
    with (dest / f"comparison{suffix}.csv").open("w", newline="") as summary_file, (dest / f"species{suffix}.csv").open("w", newline="") as species_file:
        overall = species = None
        for seed in args.seeds:
            for arm in args.arms:
                source = scenarios[arm]
                source = re.sub(r"(?m)^seed = \d+$", f"seed = {seed}", source)
                directory = dest / f"{seed}-{arm}"
                directory.mkdir(exist_ok=True)
                scenario = directory / "scenario.toml"
                scenario.write_text(source, encoding="utf-8")
                start = time.perf_counter()
                subprocess.run([EXE, "--audit", scenario, "--out", directory], check=True)
                seconds = round(time.perf_counter() - start, 2)
                totals, details = observe(directory, args.ticks)
                row = dict(seed=seed, arm=arm, seconds=seconds, **totals)
                detail = [dict(seed=seed, arm=arm, **r) for r in details]
                if overall is None:
                    overall = csv.DictWriter(summary_file, fieldnames=list(row))
                    species = csv.DictWriter(species_file, fieldnames=list(detail[0]))
                    overall.writeheader()
                    species.writeheader()
                overall.writerow(row)
                species.writerows(detail)
                summary_file.flush()
                species_file.flush()
                print(seed, arm, seconds, totals["late_base_median_cents"], totals["base_stock"], flush=True)


if __name__ == "__main__":
    main()
