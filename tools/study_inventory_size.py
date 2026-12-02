"""Re-run one four-dealer sizing case and measure tradable float, fills and depth."""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import time
import tomllib

from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "scenarios" / "inventory-v2-study.toml"
RETAIL_LOT = {"value": 0.12, "momentum": 0.10, "grid": 0.10, "noise": 0.08}


def set_integer(text, key, value):
    pattern = rf"(?m)(\b{key} = )\d+"
    updated, n = re.subn(pattern, lambda m: m[1] + str(value), text)
    if n != 1:
        raise ValueError(f"expected one {key} in scenario block")
    return updated


def scenario(float_per_stock, ratio, lot_multiple, short, high_quotes=False):
    if float_per_stock <= 0 or float_per_stock % 4 or ratio <= 0 or lot_multiple <= 0:
        raise ValueError("supply must divide into four positive stakes, with positive cash and lots")
    source = BASE.read_text(encoding="utf8")
    cfg = tomllib.loads(source)
    reference = tomllib.loads((ROOT / "scenarios/inventory-v1.toml").read_text(encoding="utf8"))
    high_prices = {s["name"]: 17 * s["initial_price"] for s in reference["stocks"]}
    prices = [high_prices[s["name"]] for s in cfg["stocks"]]
    if not high_quotes:
        prices = [(p + 10) // 20 for p in prices]  # half up in cents
    opening_value = sum(prices) * float_per_stock
    cash_per_dealer = opening_value // 16
    retail_n = sum(g["count"] for g in cfg["bots"] if "owner" not in g)
    retail_cash = round((opening_value + 4 * cash_per_dealer) * ratio / retail_n)
    header, *groups = source.split("[[bots]]")
    head, *stocks = header.split("[[stocks]]")
    head = set_integer(head, "min_quote_cents", 5001 if high_quotes else 251)
    head = set_integer(head, "dividend_scale", 100 if high_quotes else 2000)
    stocks = [set_integer(section, "initial_price", price)
              for section, price in zip(stocks, prices, strict=True)]
    header = "[[stocks]]".join([head, *stocks])
    if short:
        header = set_integer(set_integer(header, "ticks", 1000), "reset_ticks", 125)
    for i, (group, settings) in enumerate(zip(groups, cfg["bots"], strict=True)):
        dealer = "owner" in settings
        group = set_integer(group, "cash", cash_per_dealer if dealer else retail_cash)
        group = set_integer(group, "shares_each", float_per_stock // 4 if dealer else 0)
        bot = settings["bot"]
        if bot in RETAIL_LOT:
            key = "max_qty" if bot == "noise" else "lot"
            size = (float_per_stock * 12 // 1000 if dealer else
                    round(float_per_stock / retail_n * RETAIL_LOT[bot] * lot_multiple))
            group = set_integer(group, key, max(1, size))
        groups[i] = group
    return "[[bots]]".join([header, *groups])


def rows(path):
    with path.open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def measure(folder):
    with (folder / "summary.json").open(encoding="utf8") as f:
        summary = json.load(f)
    accounts = summary["accounts"]
    large = [a for a in accounts if a["holder"]["dealer"]]
    small = [a for a in accounts if not a["holder"]["dealer"]]
    total = sum(sum(a["initial_shares"]) for a in large)
    initial_cash = sum(a["initial_cash"] for a in accounts)
    if initial_cash != summary["treasury"] + sum(a["cash"] for a in accounts):
        raise ValueError("cash mismatch at close")
    if initial_cash != summary["treasury_after_tail"] + sum(a["holder"]["cash_after_tail"] for a in accounts):
        raise ValueError("cash mismatch after tail")
    for i, burnt in enumerate(summary["shares_burned"]):
        if burnt or sum(a["shares"][i] for a in accounts) != sum(a["initial_shares"][i] for a in large):
            raise ValueError(f"stock {i} does not reconcile")

    flows = list(rows(folder / "inventory_flows.csv"))
    bought = sum(int(r["bought_from_retail"]) for r in flows)
    # Only count net inflows to the whole dealer cohort within a stock/window.
    net_flow = {}
    holdings = {}
    for r in flows:
        tick = int(r["tick_end"])
        key = (tick, r["stock"])
        net_flow[key] = net_flow.get(key, 0) + int(r["bought_from_retail"]) - int(r["sold_to_retail"])
        if r["dealer"] == large[0]["owner"]:
            holdings[tick] = holdings.get(tick, 0) + int(r["retail_shares_close"])
    ticks = summary["ticks"]
    mid = max(t for t in holdings if t < ticks // 2)
    bars = [r for r in rows(folder / "bars.csv") if r["low"]]
    volume = sum(int(r["volume"]) for r in bars)
    late_volume = sum(int(r["volume"]) for r in bars if int(r["tick"]) >= 3 * ticks // 4)
    books = [r for r in rows(folder / "books.csv") if r["bid"] and r["ask"]]
    stock_float = large[0]["initial_shares"][0] * len(large)
    checks = {q["name"]: q["value"] for q in summary["quality"]["checks"]}
    participants = [a for a in small if a["stats"]["trades"] > 0]
    return dict(seed=summary["seed"], ticks=ticks, threads=summary["threads"],
                engine_seconds=round(summary["wall_seconds"], 3), audits=summary["audits"],
                dealers=len(large), retail=len(small), float_per_stock=stock_float,
                retail_asset_multiple=sum(a["initial_equity"] for a in small)/sum(a["initial_equity"] for a in large),
                initial_dealer_yuan=large[0]["initial_equity"]/100, initial_retail_yuan=small[0]["initial_cash"]/100,
                trades=summary["trades"], turnover=volume/total, shares_per_fill=volume/summary["trades"],
                late_turnover=late_volume/total, both_sides=checks["two_sided_share"],
                bid_depth_pct=100*median(int(r["bid_shares_2pct"]) for r in books)/stock_float if books else None,
                min_price_yuan=min(int(r["low"]) for r in bars)/100,
                retail_ever_traded_pct=100*len(participants)/len(small),
                traded_retail_flat_at_close_pct=100*sum(not any(a["shares"]) for a in participants)/len(participants),
                retail_liquidated_accounts=sum(a["stats"]["liquidations"]>0 for a in small),
                retail_half_pct=100*holdings[mid]/total, retail_close_pct=100*holdings[max(holdings)]/total,
                dealer_buyback_pct=100*bought/total,
                dealer_net_accumulation_pct=100*sum(max(0, v) for v in net_flow.values())/total,
                atlas_close_yuan=next(a["holder"]["score"]/100 for a in large if a["owner"]=="Atlas"),
                skipped=sum(a["stats"]["skipped"] for a in accounts),
                errors=sum(a["stats"]["bot_errors"] for a in accounts), disabled=sum(bool(a["disabled"]) for a in accounts))


def fill_sizes(folder):
    """Count actual units per execution without loading the trade tape into memory."""
    sizes = Counter()
    with (folder / "trades.csv").open(encoding="utf8", newline="") as f:
        reader = csv.reader(f)
        quantity = next(reader).index("qty")
        for row in reader:
            sizes[int(row[quantity])] += 1
    count = sum(sizes.values())
    rank = (count + 1) // 2
    cumulative = 0
    for shares, n in sorted(sizes.items()):
        cumulative += n
        if cumulative >= rank:
            return dict(median_fill_shares=shares, one_share_fill_pct=100*sizes[1]/count)
    raise ValueError("empty trade tape")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--float", type=int, required=True, dest="supply")
    parser.add_argument("--ratio", type=float, required=True)
    parser.add_argument("--lot-multiple", type=float, default=1)
    parser.add_argument("--high-quotes", action="store_true", help="reproduce high nominal price comparison")
    parser.add_argument("--fill-sizes", action="store_true", help="also measure median size from the trade tape")
    parser.add_argument("--short", action="store_true", help="1000 trading ticks, private draws every 125 ticks")
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    config_text = scenario(args.supply, args.ratio, args.lot_multiple, args.short, args.high_quotes)
    args.out.mkdir(parents=True, exist_ok=False)
    cfg = args.out / "case.toml"
    cfg.write_text(config_text, encoding="utf8")
    exe = ROOT / "target" / "release" / ("llm-market.exe" if os.name == "nt" else "llm-market")
    run = args.out / "match"
    then = time.perf_counter()
    subprocess.run([exe, "run", cfg, "--seed", str(args.seed), "--out", run], check=True)
    elapsed = time.perf_counter() - then
    result = measure(run)
    result["cli_seconds"] = round(elapsed, 3)
    if args.fill_sizes:
        result.update(fill_sizes(run))
    content = json.dumps(result, ensure_ascii=False, indent=2)
    (args.out / "metrics.json").write_text(content + "\n", encoding="utf8")
    print(content)


if __name__ == "__main__":
    main()
