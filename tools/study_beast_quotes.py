"""Compare adaptive sellers with v4 on matched seasons using a release binary."""
import argparse
import csv
import json
import os
import re
import subprocess
import time
from itertools import takewhile

import duckdb
from audit_beast_trading import audit, write
from build_release import windows_build_budget
from study_beast_open import BIN, ROOT, SCENARIOS

OUT = ROOT / "runs/beast-quotes"


def cases(stage):
    if stage == "prior":
        for seed in (64211, 64212):
            yield seed, 2400, "standard"
        return
    first, n, nlong = (65101, 2, 1) if stage == "dev" else (65201, 6, 2)
    for seed in range(first, first + n):
        yield seed, 120, "standard"
    for seed in range(first, first + 2):
        yield seed, 120, "empty"
    for seed in range(first + 10, first + 10 + nlong):
        yield seed, 2400, "standard"


def summarize(run, ticks, case, version):
    summary = json.loads((run / "summary.json").read_text())
    cfg = summary["config"]
    result = dict(trades=summary["trades"], tables=summary["ledger"]["tables"])
    with duckdb.connect(config={"threads": 1}) as db:
        for name in ("trades", "accounts", "books"):
            db.read_csv(str(run / f"{name}.csv")).create_view(name)
        lo, hi = ticks - 110, ticks - 10
        cur = db.execute("""
            select count(*) observations, count_if(best_bid>0 and best_ask=0)/500 bid_only,
             count_if(best_bid>0 and best_ask>0)/500 two_sided,
             median(2.*(best_ask-best_bid)/(best_ask+best_bid))
               filter(where best_ask>0 and best_bid>0) spread,
             sum(bought_on_arrival)/nullif(sum(buy_units),0) buy_fill,
             sum(sold_on_arrival)/nullif(sum(sell_units),0) sell_fill,
             sum(bought_on_arrival) bought_now, sum(sold_on_arrival) sold_now,
             sum(bought_on_arrival+sold_on_arrival) base_units
             from books where ends_with(asset,'-L0-D4') and tick>=? and tick<?""", [lo, hi])
        result.update(zip([c[0] for c in cur.description], cur.fetchone()))
        assert result["observations"] <= 500
        cash, traders = db.execute("select sum(cash_cents),count_if(buys+sells>0) from accounts").fetchone()
        expected = summary["initial_cash_with_treasury_cents"] + summary["ledger"]["minted_cash_cents"]
        assert cash + summary["treasury_cents"] == expected
        units, self_fills, minimum = db.execute(
            "select sum(qty),count_if(maker=taker),min(qty*price_cents) from trades"
        ).fetchone()
        assert self_fills == 0 and minimum > 1
        assert units == db.execute("select sum(bought_on_arrival+sold_on_arrival) from books").fetchone()[0]
        result["traders"] = traders
        cur = db.execute("""select asset, sum(price_cents*qty)/sum(qty)/100 vwap, sum(qty) units
                from trades where tick>=50 and tick<90 and ends_with(asset,'-L0-D4')
                group by asset order by asset""")
        by_kind = [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchall()]
    quotes = summary.get("adaptive_quotes", {})
    for key in (
        "raised_orders", "raised_units_offered", "raised_units_filled",
        "raised_units_cancelled", "fast_ask_units",
    ):
        result[key] = quotes.get(key, 0)
    assert result["raised_units_filled"] + result["raised_units_cancelled"] == result["raised_units_offered"]
    result.update(close_losses=None, stale_fills=None, early_net_yuan=None)
    if case == "standard" and ticks == 120:
        data = {k: [] for k in ("books", "seasons", "accounts", "crafts", "categories")}
        audit(run, version, data)
        result.update(
            close_losses=sum(a["last_craft_loss"] for a in data["accounts"]),
            stale_fills=sum(a["stale_fills"] for a in data["accounts"]),
            early_net_yuan=sum(a["early_net_cents"] for a in data["accounts"]) / 100,
        )
        if cfg.get("adaptive_market"):
            assert all(c["known_delta"] > 0 for c in data["crafts"])
            assert data["seasons"][0]["close_active_bad"] == 0 and result["stale_fills"] == 0
    return result, by_kind


def supply_check(out, seed):
    shocked = out / f"v5-{seed}-standard"
    ordinary = out / f"v5-{seed}-ordinary"
    ordinary.mkdir(parents=True, exist_ok=True)
    path = ordinary / "scenario.toml"
    path.write_text((shocked / "scenario.toml").read_text() + "\nleopard_drop_chance = 0.0\n")
    start = time.perf_counter()
    subprocess.run([BIN, "--audit", path, "--out", ordinary], check=True, stdout=subprocess.DEVNULL)
    seconds = time.perf_counter() - start
    # Before the first affected table pays out, both worlds expose identical information.
    def before_reward(run):
        with (run / "trades.csv").open() as f:
            return list(takewhile(lambda row: int(row["tick"]) < 50, csv.DictReader(f)))
    assert before_reward(ordinary) == before_reward(shocked)
    result = dict(seed=seed, ordinary_seconds=seconds)
    with duckdb.connect(config={"threads": 1}) as db:
        for name, run in (("ordinary", ordinary), ("shock", shocked)):
            db.read_csv(str(run / "trades.csv")).create_view(name)
            price, units = db.sql(f"""select sum(price_cents*qty)/sum(qty)/100, sum(qty)
                        from {name} where asset='Leopard-L0-D4' and tick>=50 and tick<90""").fetchone()
            result[name + "_vwap"] = price
            result[name + "_units"] = units
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["dev", "holdout", "prior"])
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    out = OUT / args.stage
    rows, prices = [], []
    for seed, ticks, case in cases(args.stage):
        for version in ("v4", "v5"):
            scenario = (SCENARIOS / f"{version}.toml").read_text()
            changes = {"ticks": ticks, "seed": seed}
            if case == "empty":
                changes.update(opening_cash_cents=0, opening_per_kind=0)
            for key, value in changes.items():
                scenario = re.sub(rf"(?m)^{key} = [0-9]+$", f"{key} = {value}", scenario)
            run = out / f"{version}-{seed}-{case}"
            run.mkdir(parents=True, exist_ok=True)
            path = run / "scenario.toml"
            path.write_text(scenario)
            start = time.perf_counter()
            subprocess.run([BIN, "--audit", path, "--out", run], check=True, stdout=subprocess.DEVNULL)
            seconds = time.perf_counter() - start
            metrics, by_kind = summarize(run, ticks, case, version)
            label = dict(version=version, seed=seed, ticks=ticks, case=case)
            rows.append(label | dict(seconds=seconds) | metrics)
            prices.extend(label | r for r in by_kind)
            keys = ("bid_only", "buy_fill", "base_units", "trades", "raised_units_filled")
            print(seed, ticks, case, version, {k: metrics[k] for k in keys}, flush=True)
            write(out / "results.csv", rows)
            if prices:
                write(out / "drop_window.csv", prices)

    if args.stage == "holdout":
        write(out / "supply_check.csv", [supply_check(out, seed) for seed in (65201, 65202)])


if __name__ == "__main__":
    main()
