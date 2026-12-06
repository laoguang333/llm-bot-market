"""Reproduce the 4,000-player v3 economy experiment, one release season at a time."""

import argparse
import csv
import json
import os
import re
import subprocess
import time
import tomllib
from pathlib import Path

import duckdb
from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "crates/beast-market/scenarios/v2.toml"
OUT = ROOT / "runs/beast-economy"
BINARY = (
    ROOT
    / "target/release"
    / ("beast-market.exe" if os.name == "nt" else "beast-market")
)
ARMS = ("v2", "rules", "bot", "combined")


# (entry cents, allow forging, percentage using the new bot)
POLICIES = {
    "v2": (0, False, 0),
    "rules": (500, True, 0),
    "bot": (0, False, 100),
    "combined": (500, True, 100),
    "mixed": (500, True, 50),
    "fee_only_bot": (500, False, 100),
    "forge_only_bot": (0, True, 100),
    "higher_fee": (800, True, 100),
}


def design(stage):
    if stage == "extended":
        for seed in (63311, 63312):
            for arm in ("combined", "higher_fee"):
                yield seed, arm, 2400, "supply", 5
        return
    seeds = range(63101, 63104) if stage == "dev" else range(63201, 63207)
    long_seeds = (63111,) if stage == "dev" else (63211, 63212, 63213)
    for seed in seeds:
        for arm in ARMS:
            yield seed, arm, 120, "supply", 5
        for arm in ("v2", "combined"):
            yield seed, arm, 120, "ordinary", 5
        yield seed, "mixed", 120, "supply", 5
        yield seed, "combined", 120, "field", 5
        for delay in (0, 10):
            yield seed, "combined", 120, "supply", delay
    for seed in long_seeds:
        for arm in (
            (*ARMS, "fee_only_bot", "forge_only_bot")
            if stage == "dev"
            else ("v2", "combined", "fee_only_bot", "forge_only_bot")
        ):
            yield seed, arm, 1200, "supply", 5


def summarize(dir, seconds, expected):
    report = json.loads((dir / "summary.json").read_text())
    cfg, ledger = report["config"], report["ledger"]
    assert all(cfg[k] == v for k, v in expected.items()), (
        f"configuration mismatch in {dir}"
    )
    ticks = cfg["ticks"]
    row = {
        "seconds": seconds,
        "trades": report["trades"],
        "tables": ledger["tables"],
        "treasury": report["treasury_cents"] / 100,
        "forges": ledger["forged"],
        "upgrades": report["upgrades"],
        "entrants": report["participants"],
        "audits": ledger["audits"],
    }
    with duckdb.connect(config={"threads": 1}) as db:
        for name in ("trades", "books", "accounts", "holdings", "valuations"):
            db.read_csv(str(dir / f"{name}.csv"), header=True).create_view(name)

        def collect(sql):
            result = db.execute(sql)
            row.update(zip((c[0] for c in result.description), result.fetchone()))

        collect("""SELECT count_if(price_cents*qty=1) zero_net, sum(qty) units,
                   count_if(asset like '%-material') material_fills FROM trades""")
        collect("""SELECT 100*avg((best_bid>0 and best_ask>0)::INT) two_sided,
                   100*avg((best_bid>0 and best_ask=0)::INT) bid_only,
                   100*avg((best_ask>0 and best_bid=0)::INT) ask_only,
                   median(200.0*(best_ask-best_bid)/(best_ask+best_bid))
                    FILTER(WHERE best_bid>0 and best_ask>0) spread,
                   sum(sold_on_arrival)/nullif(sum(sell_units),0) sell_immediate,
                   sum(bought_on_arrival)/nullif(sum(buy_units),0) buy_immediate
                   FROM books WHERE tick BETWEEN 10 AND 109 AND asset LIKE '%-L0-D4'""")
        collect("""SELECT sum(qty) leopard_volume, sum(price_cents*qty)/sum(qty)/100 leopard_price
                   FROM trades WHERE asset='Leopard-L0-D4' AND tick BETWEEN 50 AND 89""")
        collect("""SELECT sum(price_cents*qty)/sum(qty)/100 field_price, sum(qty) field_volume
                   FROM trades WHERE asset='Leopard-L0-D4' AND tick BETWEEN 40 AND 79""")
        collect(f"""WITH pairs AS (SELECT asset,
                   sum(price_cents*qty) FILTER(WHERE tick BETWEEN {ticks}-10 AND {ticks}-1)/
                   sum(qty) FILTER(WHERE tick BETWEEN {ticks}-10 AND {ticks}-1) tail,
                   sum(price_cents*qty) FILTER(WHERE tick BETWEEN {ticks}-20 AND {ticks}-11)/
                   sum(qty) FILTER(WHERE tick BETWEEN {ticks}-20 AND {ticks}-11) prev
                   FROM trades WHERE asset LIKE '%-L0-D4' GROUP BY asset)
                   SELECT max(tail/prev) largest_close_ratio FROM pairs""")
        collect("""WITH bins AS (SELECT asset, tick//10 AS bin, sum(qty) n,
                   sum(price_cents*qty)/sum(qty) price FROM trades WHERE asset LIKE '%-L0-D4'
                   AND tick BETWEEN 10 AND 109 GROUP BY ALL), seq AS
                   (SELECT *, lag(price) OVER w p1, lag(price,2) OVER w p2,
                   lag(price,3) OVER w p3, min(n) OVER (PARTITION BY asset ORDER BY bin
                   ROWS BETWEEN 3 PRECEDING AND CURRENT ROW) min_n, lag(bin,3) OVER w b3
                   FROM bins WINDOW w AS (PARTITION BY asset ORDER BY bin))
                   SELECT count(DISTINCT asset) strong_moves FROM seq WHERE bin=b3+3
                   AND min_n>=20 AND abs(price/p3-1)>=0.05 AND
                   ((price>p1 AND p1>p2 AND p2>p3) OR (price<p1 AND p1<p2 AND p2<p3))""")
        collect("""SELECT count_if(buys+sells>0) traders, sum(cash_cents) cash,
                    sum(starts) starts FROM accounts""")
        collect("""SELECT avg(assets_cents) FILTER(WHERE strategy='use_value')/100 use_assets,
                   avg(assets_cents) FILTER(WHERE strategy='reference')/100 old_assets,
                   avg(cash_cents) FILTER(WHERE strategy='use_value')/100 use_cash,
                   avg(cash_cents) FILTER(WHERE strategy='reference')/100 old_cash,
                   count_if(strategy='use_value' AND rank<=400) use_top400,
                   avg(starts) FILTER(WHERE strategy='use_value') use_starts,
                   avg(starts) FILTER(WHERE strategy='reference') old_starts,
                   sum(forge_fees_cents) forge_paid FROM accounts""")
        collect("""SELECT count(distinct account) FILTER (WHERE asset NOT LIKE '%-material'
                    AND ready_qty>0) equipped, sum(value_cents) FILTER (WHERE
                    method='discounted_material')/nullif(sum(value_cents),0) fallback_share
                    FROM holdings JOIN valuations USING(asset)""")
        db.read_json(
            str(dir / "events.jsonl"),
            format="newline_delimited",
            columns={"tick": "INTEGER", "event": "VARCHAR"},
        ).create_view("events")
        collect(f"""SELECT count_if(event='open' AND tick>={ticks}-100) late_tables,
                   count_if(event='open' AND tick<100) early_tables FROM events""")
        markets = db.sql("""WITH flow AS (SELECT asset, tick//10 AS bin, sum(qty) volume,
                    sum(qty*price_cents)/sum(qty)/100 price FROM trades WHERE asset LIKE '%-L0-D4'
                    GROUP BY ALL), depth AS (SELECT asset,tick//10 AS bin, avg(bid_qty) bid_depth,
                    avg(ask_qty) ask_depth, avg((best_bid>0 AND best_ask=0)::int) bid_only,
                    avg((best_ask>0 AND best_bid=0)::int) ask_only FROM books WHERE asset LIKE '%-L0-D4'
                    GROUP BY ALL) SELECT asset,bin,volume,price,bid_depth,ask_depth,bid_only,ask_only
                    FROM depth LEFT JOIN flow USING(asset,bin) ORDER BY asset,bin""").fetchall()
        flow = db.execute(
            "SELECT sum(bought_on_arrival+sold_on_arrival) FROM books"
        ).fetchone()[0]
    assert row["units"] == flow and row["audits"] == ticks + 2
    assert (
        row["cash"] + report["treasury_cents"]
        == report["initial_cash_with_treasury_cents"]
    )
    assert row["starts"] * cfg["entry_fee_cents"] == ledger["entry_fees"]
    assert row["forge_paid"] == report["forge_fees_cents"]
    return row, markets


def chart(root):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "DejaVu Sans",
    ]
    fig, (price, depth) = plt.subplots(1, 2, figsize=(11.4, 4.1), layout="constrained")
    with duckdb.connect(config={"threads": 1}) as db:
        db.read_csv(str(root / "markets.csv")).create_view("market")
        for event, label, color in (
            ("ordinary", "普通场地与掉落", "#526879"),
            ("supply", "额外掉豹", "#168477"),
            ("field", "豹场地加一级", "#b14d23"),
        ):
            series = db.execute(
                """SELECT bin*10,median(price) FROM market
                WHERE ticks=120 AND delay=5 AND arm='combined' AND asset='Leopard-L0-D4'
                AND event=? GROUP BY bin ORDER BY bin""",
                [event],
            ).fetchall()
            price.plot(
                *zip(*series), marker="o", markersize=3.0, label=label, color=color
            )
        price.set(
            title="基础豹的成交价",
            ylabel="每件成交均价（元）",
            xlabel="10 tick 窗口起点",
        )
        price.set_xticks(range(0, 120, 20))
        price.legend(frameon=False)
        series = {
            asset.split("-")[0]: (bid, ask)
            for asset, bid, ask in db.execute("""
            SELECT asset,avg(bid_depth),avg(ask_depth) FROM market WHERE ticks=120 AND delay=5
            AND arm='combined' AND event='supply' AND bin BETWEEN 5 AND 8 GROUP BY asset""").fetchall()
        }
        order = ["Mouse", "Leopard", "Tiger", "Lion", "Elephant"]
        x = range(len(order))
        depth.bar(
            [i - 0.2 for i in x],
            [series[k][0] for k in order],
            width=0.4,
            label="待买件数",
            color="#526879",
        )
        depth.bar(
            [i + 0.2 for i in x],
            [series[k][1] for k in order],
            width=0.4,
            label="待售件数",
            color="#d89b51",
        )
        depth.set_xticks(list(x), ["鼠", "豹", "虎", "狮", "象"])
        depth.set(
            title="额外豹到账期间的基础装备盘口",
            ylabel="tick 末平均挂单件数",
            xlabel="品种",
        )
        depth.legend(frameon=False)
    for ax in (price, depth):
        ax.grid(axis="y", alpha=0.2)
        ax.spines[["right", "top"]].set_visible(False)
    fig.savefig(root / "economy.png", dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["dev", "holdout", "extended"])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--analyze-only", action="store_true")
    mode.add_argument("--chart-only", action="store_true")
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    root = OUT / args.stage
    if args.chart_only:
        if args.stage == "extended":
            parser.error("the chart compares short seasons in dev or holdout")
        chart(root)
        return
    root.mkdir(exist_ok=True, parents=True)
    rows = []
    market_rows = []
    for seed, arm, ticks, event, delay in design(args.stage):
        name = f"{seed}-{arm}-{event}-{delay}"
        dir = root / name
        dir.mkdir(exist_ok=True)
        source = re.sub(r"(?m)^ticks = \d+$", f"ticks = {ticks}", BASE.read_text())
        source = source.replace(
            "purchase_delay_ticks = 5", f"purchase_delay_ticks = {delay}"
        )
        if event == "field":
            source = source.replace(
                "featured_level_bonus = 0.0", "featured_level_bonus = 1.0"
            )
            source += "\nleopard_drop_chance = 0.0\n"
        if event == "ordinary":
            source = source.replace("leopard_end = 80", "leopard_end = 40")
        fee, forge, share = POLICIES[arm]
        source += f"\nentry_fee_cents = {fee}\nallow_forging = {str(forge).lower()}\n"
        source += f"use_value_percent = {share}\n"
        if not args.analyze_only:
            (dir / "scenario.toml").write_text(source)
            start = time.perf_counter()
            subprocess.run(
                [BINARY, "--audit", dir / "scenario.toml", "--out", dir, "--seed", str(seed)],
                check=True,
            )
            (dir / "wall.txt").write_text(str(time.perf_counter() - start))
        row = {"seed": seed, "arm": arm, "ticks": ticks, "event": event, "delay": delay}
        metrics, markets = summarize(
            dir,
            float((dir / "wall.txt").read_text()),
            tomllib.loads(source) | {"seed": seed},
        )
        market_rows.extend((*row.values(), *m) for m in markets)
        row.update(metrics)
        rows.append(row)
        with (root / "results.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=row)
            writer.writeheader()
            writer.writerows(rows)
    with (root / "markets.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "seed",
                "arm",
                "ticks",
                "event",
                "delay",
                "asset",
                "bin",
                "volume",
                "price",
                "bid_depth",
                "ask_depth",
                "bid_only",
                "ask_only",
            ]
        )
        writer.writerows(market_rows)
    if args.stage != "extended":
        chart(root)


if __name__ == "__main__":
    main()
