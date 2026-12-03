"""Measure immediately executable 20-piece baskets and reconcile dealers to the public tape."""
import argparse
import csv
import json
from collections import Counter, deque
from pathlib import Path
from statistics import median, quantiles


class RoundTrips:
    """FIFO pair sales and purchases in either order, allocating every cent once."""

    def __init__(self):
        self.buys = 0
        self.sells = 0
        self.cash = 0
        self.net_units = 0
        self.lots = deque()
        self.matched = 0
        self.pnl = 0

    def fill(self, buy, qty, price):
        gross = qty * price
        fee = (gross + 4999) // 5000
        cash = -gross - fee if buy else gross - fee
        self.cash += cash
        self.buys += qty if buy else 0
        self.sells += 0 if buy else qty
        while qty and self.lots and (self.net_units < 0) == buy:
            old_qty, old_cash = self.lots[0]
            take = min(old_qty, qty)
            old_alloc = old_cash * take // old_qty
            new_alloc = cash * take // qty
            self.matched += take
            self.pnl += old_alloc + new_alloc
            cash -= new_alloc
            qty -= take
            self.net_units += take if buy else -take
            if take == old_qty:
                self.lots.popleft()
            else:
                self.lots[0] = old_qty - take, old_cash - old_alloc
        if qty:
            self.lots.append((qty, cash))
            self.net_units += qty if buy else -qty


def dealer_results(path, cfg):
    with (path / "dealers.csv").open() as f:
        records = {int(r["account"]): r for r in csv.DictReader(f)}
    ledgers = {k: RoundTrips() for k in records}
    inventory = Counter()
    with (path / "holdings.csv").open() as f:
        for r in csv.DictReader(f):
            owner = int(r["account"])
            if owner in ledgers:
                inventory[owner] += int(r["value_cents"])
    with (path / "trades.csv").open() as f:
        rows = csv.reader(f)
        next(rows)
        for _, asset, price, qty, taker, maker, side in rows:
            assert taker != maker
            assert int(taker) not in ledgers, "dealer crossed a resting order"
            maker = int(maker)
            if maker in ledgers:
                assert asset == records[maker]["asset"]
                ledgers[maker].fill(side == "Sell", int(qty), int(price))
    for k, t in ledgers.items():
        r = records[k]
        assert (t.buys, t.sells) == (int(r["buys"]), int(r["sells"]))
        assert t.net_units == int(r["units"]) - int(r["opening_units"])
        assert t.cash == int(r["cash_cents"]) - int(r["opening_cash_cents"])
        assert t.pnl + sum(c for _, c in t.lots) == t.cash
        species = (k - cfg["players"]) // cfg["market_makers"]["per_kind"]
        initial_inventory = int(r["opening_units"]) * cfg["base_prices_cents"][species]
        r.update(roundtrip_units=t.matched, roundtrip_net_cents=t.pnl,
                 asset_change_from_open_cents=t.cash + inventory[k] - initial_inventory)
    return list(records.values())


def depth(rows):
    sums = Counter()
    slip = []
    costs = []
    for r in rows:
        sums["samples"] += 1
        sums["best20"] += int(r["best_ask_qty"]) >= 20
        for key in ("block_requests", "block_depth", "block_marketable", "block_got20",
                    "ioc_requests", "ioc_got20", "ioc_exact20", "ioc_exact20_filled"):
            sums[key] += int(r[key])
        if r["buy20_max_fee_cents"]:
            best = int(r["best_ask"])
            cost = int(r["buy20_max_fee_cents"])
            premium = cost / (20 * (best + (best + 4999) // 5000)) - 1.
            costs.append(cost / 100)
            slip.append(100 * premium)
    n = sums["samples"]
    return {**sums, "available20_pct": 100 * len(costs) / n, "best20_pct": 100 * sums["best20"] / n,
            "within_1pct": 100 * sum(s <= 1 + 1e-9 for s in slip) / n,
            "basket_median_yuan": median(costs) if costs else None,
            "slippage_median_pct": median(slip) if slip else None,
            "slippage_p90_pct": quantiles(slip, n=10, method="inclusive")[8] if len(slip) > 1 else None}


def write(path, rows):
    if rows:
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=rows[0])
            w.writeheader()
            w.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path("runs/beast-dealers"))
    args = parser.parse_args()
    books = []
    dealers = []
    for path in sorted(args.root.glob("*-*")):
        if not path.is_dir():
            continue
        summary = json.loads((path / "summary.json").read_text())
        last = summary["config"]["ticks"]
        seed, arm = path.name.split("-", 1)
        with (path / "books.csv").open() as f:
            tail = [r for r in csv.DictReader(f) if int(r["tick"]) >= last - 600]
        for asset in ["all"] + sorted({r["asset"] for r in tail}):
            rows = tail if asset == "all" else [r for r in tail if r["asset"] == asset]
            books.append(dict(seed=seed, arm=arm, asset=asset, **depth(rows)))
        if arm == "dealers":
            dealers.extend(dict(seed=seed, **r) for r in dealer_results(path, summary["config"]))
    write(args.root / "depth-comparison.csv", books)
    write(args.root / "dealer-performance.csv", dealers)


if __name__ == "__main__":
    main()
