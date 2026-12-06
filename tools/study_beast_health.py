"""Paired game-market health study. Build beast-market in release mode first."""

import argparse
import csv
import itertools
import json
import os
import subprocess
import time
from pathlib import Path

from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs/beast-health-delay"
SEEDS = range(62001, 62009)
LONG_SEEDS = range(62101, 62104)
WAIT_CASES = {"instant": 0, "event": 5, "ten": 10}
CONTROLS = {"instant": "instant-control", "event": "control", "ten": "ten-control"}
KINDS = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")


def run_seasons(only):
    binary = (
        ROOT
        / "target/release"
        / ("beast-market.exe" if os.name == "nt" else "beast-market")
    )
    source = (ROOT / "crates/beast-market/scenarios/v2.toml").read_text()
    timing_path = OUT / "timings.json"
    timings = (
        json.loads(timing_path.read_text()) if only and timing_path.exists() else []
    )
    long_config = source.replace("ticks = 120\n", "ticks = 1200\n")
    experiments = []
    for case, wait in WAIT_CASES.items():
        cfg = source.replace(
            "purchase_delay_ticks = 5", f"purchase_delay_ticks = {wait}"
        )
        experiments.append((case, SEEDS, cfg))
        experiments.append(
            (CONTROLS[case], SEEDS, cfg.replace("leopard_end = 80", "leopard_end = 40"))
        )
    experiments.extend(
        [
            ("long", LONG_SEEDS, long_config),
            (
                "funded",
                LONG_SEEDS,
                long_config.replace(
                    "treasury_cents = 200000000", "treasury_cents = 2000000000"
                ),
            ),
        ]
    )
    for case, seeds, config in experiments:
        if only and case != only:
            continue
        timings = [row for row in timings if row["case"] != case]
        case_dir = OUT / case
        case_dir.mkdir(parents=True, exist_ok=True)
        path = case_dir / "scenario.toml"
        path.write_text(config)
        for seed in seeds:
            start = time.perf_counter()
            subprocess.run(
                [binary, "--audit", path, "--seed", str(seed), "--out", case_dir / str(seed)],
                check=True,
            )
            timings.append(
                {
                    "case": case,
                    "seed": seed,
                    "seconds": round(time.perf_counter() - start, 3),
                }
            )
    timing_path.write_text(json.dumps(timings, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analyze-only", action="store_true")
    parser.add_argument("--run-only", action="store_true")
    parser.add_argument(
        "--case",
        choices=(*WAIT_CASES, *CONTROLS.values(), "long", "funded"),
        help="rerun just this treatment",
    )
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    if not args.analyze_only:
        run_seasons(args.case)
    if not args.run_only:
        analyze()


def analyze():
    import duckdb

    con = duckdb.connect(config={"threads": 2})
    bins = []
    seasons = []
    games = []
    cases = {c: SEEDS for c in (*WAIT_CASES, *CONTROLS.values())}
    cases.update(long=LONG_SEEDS, funded=LONG_SEEDS)
    for case, seeds in cases.items():
        for seed in seeds:
            folder = OUT / case / str(seed)
            s = json.loads((folder / "summary.json").read_text())
            cfg, ledger = s["config"], s["ledger"]
            for name in ("trades", "books", "accounts", "valuations", "holdings"):
                con.read_csv(folder / (name + ".csv")).create_view(name, replace=True)
            # Both sides of every execution must reconcile to the accepted order flow.
            totals = con.sql("""select sum(bought_on_arrival + sold_on_arrival),
                             (select sum(qty) from trades) from books""").fetchone()
            assert totals[0] == totals[1]
            accounts = con.sql("""select count(*),countif(buys+sells>0),countif(starts>0),
                         min(opening_cents),max(opening_cents),sum(cash_cents) from accounts""").fetchone()
            assert accounts[0] == cfg["players"] and accounts[3] == accounts[4] == 45000
            assert (
                accounts[5] + s["treasury_cents"]
                == s["initial_cash_with_treasury_cents"]
            )
            fallback = con.sql("""select sum(value_cents) filter(where method='discounted_material')::double
                             /sum(value_cents) from holdings join valuations using(asset)""").fetchone()[
                0
            ]
            owners, pieces = con.sql("""select count(distinct account),sum(quantity)
                                 from holdings where asset not like '%-material'""").fetchone()
            seasons.append(
                {
                    "case": case,
                    "seed": seed,
                    "traded": accounts[1],
                    "entered": accounts[2],
                    "trades": s["trades"],
                    "tables": ledger["tables"],
                    "upgrades": s["upgrades"],
                    "audits": ledger["audits"],
                    "treasury": s["treasury_cents"],
                    "fallback": fallback,
                    "equipped_owners": owners,
                    "gear_pieces": pieces,
                    "minted": sum(ledger["minted_points"]),
                    "worn": sum(ledger["worn_points"]),
                    "recovered": sum(ledger["recovered_points"]),
                    "init": sum(s["initial_material_points"]),
                }
            )
            grouped = con.execute(
                """select (tick//10)*10 t, countif(event='open') opened,
                countif(event='award' and "drop" is not null) drops,
                countif(event='award' and "drop"='Leopard') leopards
                from read_json(?,format='newline_delimited', columns={tick:'INTEGER',event:'VARCHAR',"drop":'VARCHAR'})
                group by t order by t""",
                [str(folder / "events.jsonl")],
            ).fetchall()
            games.extend(
                {
                    "case": case,
                    "seed": seed,
                    "tick": t,
                    "opened": o,
                    "drops": d,
                    "leopards": l,
                }
                for t, o, d, l in grouped
            )
            # Retain thin and zero-trade markets. Genesis/absence before the first quote is not an active book.
            result = con.sql("""with b as (
                select asset,(tick//10)*10 t,count(*) snapshots,
                  countif(bid_qty>0 and ask_qty=0) bid_only, countif(ask_qty>0 and bid_qty=0) ask_only,
                  countif(ask_qty>0 and bid_qty>0) two_sided,
                  sum(bid_qty) bids, sum(ask_qty) asks, sum(buy_units) submitted_buy,
                  sum(sell_units) submitted_sell, sum(bought_on_arrival) buy_now,sum(sold_on_arrival) sell_now
                from books group by asset,t
                ), v as (select asset,(tick//10)*10 t, sum(qty) qty, sum(price_cents*qty) notional,
                    sum(case when price_cents=1 and qty=1 then 1 else 0 end) zero_proceeds
                from trades group by asset,t)
                select b.*,coalesce(v.qty,0) qty,coalesce(v.notional,0) notional,coalesce(v.zero_proceeds,0) zero_proceeds
                from b left join v using(asset,t) order by asset,t""")
            columns = result.columns
            bins.extend(
                dict(case=case, seed=seed, **dict(zip(columns, row)))
                for row in result.fetchall()
            )
    for name, records in (
        ("seasons", seasons),
        ("equipment-10-ticks", bins),
        ("arena-10-ticks", games),
    ):
        with (OUT / (name + ".csv")).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)

    def stats(data):
        def total(key):
            return sum(r[key] for r in data)

        def frac(num, den):
            return round(total(num) / total(den), 5) if total(den) else None

        return {
            "qty": total("qty"),
            "vwap": frac("notional", "qty"),
            "bid_only": frac("bid_only", "snapshots"),
            "ask_only": frac("ask_only", "snapshots"),
            "two_sided": frac("two_sided", "snapshots"),
            "buy_now": frac("buy_now", "submitted_buy"),
            "sell_now": frac("sell_now", "submitted_sell"),
            "avg_bids": frac("bids", "snapshots"),
            "avg_asks": frac("asks", "snapshots"),
            "sell_filled_all": frac("qty", "submitted_sell"),
            "zero_proceeds": total("zero_proceeds"),
        }

    short = [r for r in bins if r["case"] == "event" and 10 <= r["t"] < 110]
    liquidity = {
        asset: stats([r for r in short if r["asset"] == asset])
        for asset in sorted({r["asset"] for r in short})
    }
    # Fill-to-submission over the entire season has no orders carried in; pending orders cancel at close.
    full = [r for r in bins if r["case"] == "event"]
    for a, m in liquidity.items():
        m["sell_filled_season"] = stats([r for r in full if r["asset"] == a])[
            "sell_filled_all"
        ]
    trends = []
    effects = []

    def window(pair, which, lo, hi):
        return stats([r for r in pair if r["case"] == which and lo <= r["t"] < hi])

    for case, lag in WAIT_CASES.items():
        for seed in SEEDS:
            subset = [r for r in bins if r["case"] == case and r["seed"] == seed]
            for k in KINDS:
                data = sorted(
                    (
                        r
                        for r in subset
                        if r["asset"] == k + "-L0-D4" and 10 <= r["t"] < 110
                    ),
                    key=lambda r: r["t"],
                )
                assert len(data) == 10 and all(r["qty"] >= 20 for r in data)
                prices = [r["notional"] / r["qty"] for r in data]
                moves = [
                    d / a - 1
                    for a, b, c, d in zip(prices, prices[1:], prices[2:], prices[3:])
                    if a < b < c < d or a > b > c > d
                ]
                longest = streak = last_sign = 0
                for x, y in itertools.pairwise(prices):
                    sign = (y > x) - (y < x)
                    streak = (
                        streak + 1 if sign and sign == last_sign else int(bool(sign))
                    )
                    longest = max(longest, streak)
                    last_sign = sign
                trends.append(
                    {
                        "delay": lag,
                        "seed": seed,
                        "kind": k,
                        "drift": prices[-1] / prices[0] - 1,
                        "span": max(prices) / min(prices) - 1,
                        "same_direction_moves": longest,
                        "trend": any(abs(m) >= 0.05 for m in moves),
                    }
                )
            base = "Leopard-L0-D4"
            pair = [
                r
                for r in bins
                if r["seed"] == seed
                and r["asset"] == base
                and r["case"] in (case, CONTROLS[case])
            ]

            assert window(pair, case, 10, 50) == window(pair, CONTROLS[case], 10, 50)
            for lo, hi in [(50, 90), (90, 110)]:
                a, b = window(pair, case, lo, hi), window(pair, CONTROLS[case], lo, hi)
                effects.append(
                    {
                        "delay": lag,
                        "seed": seed,
                        "start": lo,
                        "end": hi,
                        "qty_ratio": a["qty"] / b["qty"] - 1,
                        "price_ratio": a["vwap"] / b["vwap"] - 1,
                        "event_price": a["vwap"],
                        "control_price": b["vwap"],
                        "event_qty": a["qty"],
                        "control_qty": b["qty"],
                    }
                )
    late = {}
    for case in ("long", "funded"):
        late[case] = [
            [
                sum(
                    r["opened"]
                    for r in games
                    if r["case"] == case
                    and r["seed"] == s
                    and lo <= r["tick"] < lo + 100
                )
                for lo in range(0, 1200, 100)
            ]
            for s in LONG_SEEDS
        ]
    material_late = {
        k: stats([r for r in short if r["asset"] == k + "-material" and r["t"] >= 70])
        for k in KINDS
    }
    result = {
        "liquidity": liquidity,
        "trends": trends,
        "paired_effects": effects,
        "seasons": seasons,
        "long_tables_per_100": late,
        "material_late": material_late,
    }
    (OUT / "study.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    plot(bins, late)
    print("Research outputs:", OUT)


def plot(bins, late):
    import matplotlib

    matplotlib.use("Agg")
    from statistics import mean, median

    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "WenQuanYi Micro Hei",
        "DejaVu Sans",
    ]
    names = dict(zip(KINDS, ["鼠", "豹", "虎", "狮", "象"]))
    fig, axes = plt.subplots(2, 2, figsize=(12, 7.3), layout="constrained")
    ax, volume, materials, long = axes.flat
    ticks = list(range(0, 120, 10))
    for k, ref in zip(KINDS, (800, 1000, 1200, 1400, 1600)):
        data = [r for r in bins if r["case"] == "event" and r["asset"] == k + "-L0-D4"]
        series = [
            median(r["notional"] / r["qty"] / ref * 100 for r in data if r["t"] == t)
            for t in ticks
        ]
        ax.plot(ticks, series, label=names[k])
    ax.set(
        title="五种满耐久基础装备",
        ylabel="成交均价 / 开局参考价（%）",
        xlabel="10 tick 窗口起点",
    )
    ax.axhline(120, color="grey", linestyle=":", linewidth=1)
    ax.legend(ncol=3, fontsize=8)
    for case, label in (("event", "豹掉落活动"), ("control", "正常掉落")):
        data = [r for r in bins if r["case"] == case and r["asset"] == "Leopard-L0-D4"]
        volume.plot(
            ticks,
            [mean(r["qty"] for r in data if r["t"] == t) for t in ticks],
            label=label,
        )
    volume.set(
        title="满耐久基础豹的成交量",
        ylabel="每 10 tick 成交件数",
        xlabel="10 tick 窗口起点",
    )
    for top in (ax, volume):
        top.axvspan(50, 90, color="#d99b27", alpha=0.13)
    volume.legend(fontsize=8)
    for kind in KINDS:
        data = [
            r for r in bins if r["case"] == "event" and r["asset"] == kind + "-material"
        ]
        prices = []
        for t in ticks:
            sample = [
                r["notional"] / r["qty"] / 100
                for r in data
                if r["t"] == t and r["qty"] >= 10
            ]
            prices.append(median(sample) if len(sample) >= 4 else float("nan"))
        materials.plot(ticks, prices, label=names[kind])
    materials.set(
        title="散装升级材料的成交价",
        ylabel="元 / 材料点（对数坐标）",
        xlabel="10 tick 窗口起点",
        yscale="log",
    )
    materials.legend(ncol=3, fontsize=8)
    for case, label in (("long", "原赛事金库"), ("funded", "十倍赛事金库")):
        long.plot(range(0, 1200, 100), [mean(c) for c in zip(*late[case])], label=label)
    long.set(
        title="1,200 tick 赛季开桌情况",
        ylabel="每 100 tick 开桌数",
        xlabel="100 tick 窗口起点",
    )
    long.legend(fontsize=8)
    for a in axes.flat:
        a.grid(axis="y", alpha=0.16)
    fig.savefig(OUT / "health.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
