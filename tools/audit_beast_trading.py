"""Audit v4's published fills, terminal decisions and season-end accounts."""

import argparse
import csv
import json
import os
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT / "runs/beast-open/holdout"
OUT = ROOT / "runs/beast-trading-audit"
KINDS = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")
BASE = {k: 800 + i * 200 for i, k in enumerate(KINDS)}
SEEDS = range(64201, 64207)


def records(db, sql, args=()):
    cur = db.execute(sql, args)
    keys = [c[0] for c in cur.description]
    return [dict(zip(keys, r)) for r in cur.fetchall()]


def write(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0])
        w.writeheader()
        w.writerows(rows)


def gear(g):
    return f"{g['kind']}-L{g['level']}-D{g['durability']}"


def points(asset):
    if asset.endswith("material"):
        return 1
    _, level, d = asset.split("-")
    return (2 << int(level[1:])) * int(d[1:])


class Marks:
    def __init__(self, tape, minimum):
        self.prices = {}
        for asset, hist in tape.items():
            volume = sum(hist.values())
            if volume >= minimum:
                seen = 0
                for p, n in sorted(hist.items()):
                    seen += n
                    if seen * 2 >= volume:
                        self.prices[asset] = p
                        break

    def __getitem__(self, asset):
        if asset in self.prices:
            return self.prices[asset]
        kind = asset.split("-")[0]
        base = self.prices.get(f"{kind}-L0-D4", BASE[kind])
        return base * points(asset) * 3 // 32


def conversion_parts(e):
    if e["event"] == "forge":
        k = e["kind"]
        return {f"{k}-L0-D4": 1, f"{k}-material": -8}
    main = e["main"]
    feed = e["feed"]
    assets = Counter({gear(main): -1})
    assets[gear(dict(main, level=main["level"] + 1))] += 1
    if feed:
        assets[gear(feed)] -= 1
    assets[main["kind"] + "-material"] += (points(gear(feed)) if feed else 0) - points(
        gear(main)
    )
    return {k: n for k, n in assets.items() if n}


def audit(run, case, output):
    s = json.loads((run / "summary.json").read_text())
    cfg = s["config"]
    seed, ticks = cfg["seed"], cfg["ticks"]
    label = {"case": case, "seed": seed}
    last = ticks - 1
    before, after = defaultdict(Counter), defaultdict(Counter)
    forged = defaultdict(set)
    terminal = []
    with (run / "events.jsonl").open("rb") as f:
        for line in f:
            is_forge = b'"event":"forge"' in line
            if not is_forge and b'"event":"upgrade"' not in line:
                continue
            e = json.loads(line)
            if is_forge:
                forged[(e["account"], e["kind"] + "-L0-D4")].add(e["tick"])
            if e["tick"] == last:
                terminal.append(e)
    with duckdb.connect(config={"threads": 1}) as db:
        for table in ("trades", "books", "accounts", "valuations", "holdings"):
            db.read_csv(str(run / f"{table}.csv")).create_view(table)
        for r in records(
            db,
            "select tick,asset,price_cents,sum(qty) n from trades where tick>=? group by all",
            [last - cfg["valuation_ticks"]],
        ):
            if r["tick"] < last:
                before[r["asset"]][r["price_cents"]] += r["n"]
            if r["tick"] >= ticks - cfg["valuation_ticks"]:
                after[r["asset"]][r["price_cents"]] += r["n"]
        prior_marks = Marks(before, cfg["valuation_min_units"])
        final_marks = Marks(after, cfg["valuation_min_units"])
        for r in records(db, "select * from valuations"):
            assert final_marks[r["asset"]] == r["unit_cents"]
        accounting = records(
            db,
            """select account,rank,assets_cents,buys+sells as traded_units,prize_cents,
            starts,upgrades,forges from accounts order by account""",
        )
        for a in accounting:
            a.update(
                fills=0,
                fees_cents=0,
                trade_marked_cents=0,
                early_resales=0,
                early_losses=0,
                early_net_cents=0,
                last_craft_loss=0,
                last_craft_delta_cents=0,
                stale_fills=0,
                stale_loss_cents=0,
            )
        windows = [("middle", 10, 110), ("drops", 50, 90), ("close", ticks - 10, ticks)]
        if ticks > 120:
            windows.append(("late", ticks - 110, ticks - 10))
        for phase, lo, hi in windows:
            rows = records(
                db,
                """with series as (select concat(k,'-L0-D4') asset,t.range tick
                from unnest(?) x(k) cross join range(?,?) t), b as
                (select g.asset,g.tick,coalesce(best_bid,0) bid,coalesce(best_ask,0) ask,
                 coalesce(bid_qty,0) bq,coalesce(ask_qty,0) aq,
                 coalesce(buy_units,0) bu,coalesce(sell_units,0) su,
                 coalesce(bought_on_arrival,0) bi,coalesce(sold_on_arrival,0) si
                 from series g left join books using(asset,tick)), snap as
                (select asset,count(*) samples,count_if(bid>0 and ask>0) two_sided,
                 count_if(bid>0 and ask=0) bid_only,count_if(bid=0 and ask>0) ask_only,
                 count_if(bid=0 and ask=0) empty,avg(bq) depth_bid,avg(aq) depth_ask,
                 median(200.*(ask-bid)/(ask+bid)) filter(where bid>0 and ask>0) spread_pct,
                 sum(bu) buys,sum(su) sells,sum(bi) buy_immediate,sum(si) sell_immediate
                 from b group by asset), printed as (select asset,sum(qty) units,
                 sum(qty*price_cents) notional from trades where tick>=? and tick<? group by asset)
                 select * from snap left join printed using(asset) order by asset""",
                [list(KINDS), lo, hi, lo, hi],
            )
            output["books"].extend(label | {"phase": phase} | r for r in rows)
        buckets = records(
            db,
            """with categories as (
            select *,case when ends_with(asset,'-material') then 'material'
               when ends_with(asset,'-L0-D4') then 'base'
               when contains(asset,'-L0-') then 'used_base' else 'upgraded' end category
               from valuations), owned as (
               select asset,sum(value_cents) held from holdings group by asset),
            printed as (select asset,count(*) fills,sum(qty*price_cents) notional
               from trades group by asset)
            select category,sum(coalesce(fills,0)) fills,sum(coalesce(notional,0)) notional,
               sum(coalesce(held,0)) held_value,
               sum(if(method='discounted_material',coalesce(held,0),0)) fallback_value
               from categories left join owned using(asset) left join printed using(asset)
               group by category""",
        )
        output["categories"].extend(label | r for r in buckets)
        # A table locks its reward distribution at entry. Prices::prices reads the
        # books before the new tick's applications, after the preceding tick's quotes.
        start, end = cfg["leopard_start"], cfg["leopard_end"]
        override = cfg["leopard_drop_chance"]
        bias = records(
            db,
            """with grid as (select t.range tick,k,coalesce(best_bid,0) bid
                from range(?,?) t cross join unnest(?) s(k)
                left join books b on b.tick=t.range-1 and b.asset=concat(k,'-L0-D4')),
            per_tick as (select tick,avg(bid) uniform_bid,
                sum(bid) filter(where k='Leopard') leopard from grid group by tick)
            select avg(uniform_bid)/100 model_drop_bid,
                avg((1-?)*uniform_bid+?*leopard)/100 weighted_drop_bid from per_tick""",
            [start, end, list(KINDS), override, override],
        )[0]
        total = records(
            db,
            """select count(*) fills,sum(qty) units,sum(qty*price_cents) notional,
             count_if(qty*price_cents=1) zero_net,count_if(taker=maker) self_fills,
             count_if(asset like '%-material') material_fills from trades""",
        )[0]
        assert (
            db.execute(
                "select sum(bought_on_arrival+sold_on_arrival) from books"
            ).fetchone()[0]
            == total["units"]
        )
    previous = {}
    last_touched = defaultdict(set)
    terminal_exec = Counter()
    with (run / "trades.csv").open() as f:
        for r in csv.DictReader(f):
            tick, p, q, taker, maker = map(
                int, (r["tick"], r["price_cents"], r["qty"], r["taker"], r["maker"])
            )
            sku = r["asset"]
            is_buy = r["side"] == "Buy"
            buyer, seller = (taker, maker) if is_buy else (maker, taker)
            charge = (p * q + 4999) // 5000
            for id, side in ((buyer, 1), (seller, -1)):
                a = accounting[id]
                a["fills"] += 1
                a["fees_cents"] += charge
                a["trade_marked_cents"] += side * q * (final_marks[sku] - p) - charge
                if tick == last:
                    last_touched[id].add(sku)
                    at_quote = side * q * (prior_marks[sku] - p) - charge
                    at_close = side * q * (final_marks[sku] - p) - charge
                    if id == maker and at_quote < 0 and at_close < 0:
                        a["stale_fills"] += 1
                        a["stale_loss_cents"] -= at_close
                    if id == taker:
                        terminal_exec["active"] += 1
                        terminal_exec["active_bad_at_quote"] += int(at_quote < 0)
            if sku.endswith("-material"):
                continue
            # The simulator delivers the newest waiting unit first. Only immediate
            # consecutive buy/sale legs in this account and SKU are identified.
            leg = previous.pop((seller, sku), None)
            if leg and q == 1:
                bought, paid = leg
                if tick - bought < cfg["purchase_delay_ticks"] and not any(
                    t in forged.get((seller, sku), ()) for t in range(bought, tick + 1)
                ):
                    a = accounting[seller]
                    net = p - charge - paid
                    a["early_resales"] += 1
                    a["early_losses"] += int(net < 0)
                    a["early_net_cents"] += net
            if q == 1:
                previous[(buyer, sku)] = (tick, p + charge)
            else:
                previous.pop((buyer, sku), None)
    for e in terminal:
        id = e["account"]
        parts = conversion_parts(e)
        old = sum(n * prior_marks[k] for k, n in parts.items()) - e["fee_cents"]
        close = sum(n * final_marks[k] for k, n in parts.items()) - e["fee_cents"]
        isolated = not (set(parts) & last_touched[id])
        bad = isolated and old < 0 and close < 0
        if bad:
            accounting[id]["last_craft_loss"] += 1
            accounting[id]["last_craft_delta_cents"] += close
        output["crafts"].append(
            label
            | {
                "account": id,
                "tick": last,
                "event": e["event"],
                "inputs_outputs": json.dumps(parts),
                "fee_cents": e["fee_cents"],
                "known_delta": old,
                "final_delta": close,
                "no_related_fill": isolated,
                "loss_both": bad,
            }
        )
    fees = sum(a["fees_cents"] for a in accounting)
    assert (
        fees == s["trade_fees_cents"]
        and sum(a["trade_marked_cents"] for a in accounting) == -fees
    )
    assert len(accounting) == cfg["players"] and all(
        a["account"] == i for i, a in enumerate(accounting)
    )
    assert sum(a["fills"] for a in accounting) == 2 * total["fills"] == 2 * s["trades"]
    output["seasons"].append(
        label
        | total
        | bias
        | {
            "ticks": ticks,
            "accounts": len(accounting),
            "active": sum(a["fills"] > 0 for a in accounting),
            "fees": fees,
            "audits": s["ledger"]["audits"],
            "close_active": terminal_exec["active"],
            "close_active_bad": terminal_exec["active_bad_at_quote"],
        }
    )
    output["accounts"].extend(label | a for a in accounting)


def shock(seed, mode, replay):
    home = ORIGINAL / f"{seed}-standard-0.35"
    if mode == "supply":
        return home
    run = OUT / f"{seed}-{mode}"
    run.mkdir(parents=True, exist_ok=True)
    source = (home / "scenario.toml").read_text()
    if mode == "ordinary":
        source = source.replace("leopard_end = 80", "leopard_end = 40")
    else:
        source = source.replace(
            "featured_level_bonus = 0.0", "featured_level_bonus = 1.0"
        )
        source += "\nleopard_drop_chance = 0.0\n"
    if not replay:
        (run / "scenario.toml").write_text(source)
        binary = (
            ROOT
            / "target/release"
            / ("beast-market.exe" if os.name == "nt" else "beast-market")
        )
        start = time.perf_counter()
        subprocess.run([binary, "--audit", run / "scenario.toml", "--out", run], check=True)
        (run / "wall.txt").write_text(str(time.perf_counter() - start))
    return run


def compare(seed, replay):
    rows = []
    prefixes = {}
    standard = json.loads(
        (ORIGINAL / f"{seed}-standard-0.35" / "summary.json").read_text()
    )["config"]
    changes = {
        "ordinary": {"leopard_end": 40},
        "supply": {},
        "field": {"featured_level_bonus": 1.0, "leopard_drop_chance": 0.0},
    }
    for mode in ("ordinary", "supply", "field"):
        d = shock(seed, mode, replay)
        assert json.loads((d / "summary.json").read_text())["config"] == (
            standard | changes[mode]
        )
        with duckdb.connect(config={"threads": 1}) as db:
            db.read_csv(str(d / "trades.csv")).create_view("t")
            for window, lo, hi in (("drop", 50, 90), ("field", 40, 80)):
                r = records(
                    db,
                    """select sum(qty) units,sum(qty*price_cents)/sum(qty)/100 price
                    from t where asset='Leopard-L0-D4' and tick>=? and tick<?""",
                    [lo, hi],
                )[0]
                rows.append({"seed": seed, "mode": mode, "window": window} | r)
            for cutoff in (40, 50):
                prefixes[(mode, cutoff)] = db.execute(
                    "select * from t where tick<?", [cutoff]
                ).fetchall()
    assert prefixes["ordinary", 40] == prefixes["field", 40]
    assert prefixes["ordinary", 50] == prefixes["supply", 50]
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse-controls", action="store_true")
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    OUT.mkdir(parents=True, exist_ok=True)
    controls = [r for seed in SEEDS for r in compare(seed, args.reuse_controls)]
    write(OUT / "shocks.csv", controls)
    data = {k: [] for k in ("books", "seasons", "accounts", "crafts", "categories")}
    for seed in SEEDS:
        for case in ("standard", "empty"):
            audit(ORIGINAL / f"{seed}-{case}-0.35", case, data)
    for seed in (64211, 64212):
        audit(ORIGINAL / f"{seed}-standard-0.35", "long", data)
    for name, rows in data.items():
        write(OUT / f"{name}.csv", rows)


if __name__ == "__main__":
    main()
