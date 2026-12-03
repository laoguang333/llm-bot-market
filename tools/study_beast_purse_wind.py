"""Audit matched purse/wind seasons, actual passive fills and purchases brought to a table."""
import argparse
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import median

import duckdb

from run_beast_purse_wind import DEFAULT
from study_beast_progression import rows
from study_beast_units import KINDS, median as unit_median


def named(query):
    return [dict(zip([c[0] for c in query.description], row)) for row in query.fetchall()]


def wind_windows(cfg):
    """Match the incoming species against itself before and after each public switch."""
    cycle = ("Tiger", "Lion", "Leopard", "Mouse", "Elephant")
    width = cfg["championship"]["wind_ticks"]
    out = defaultdict(list)
    for switch in range(width, cfg["ticks"], width):
        if switch - 8 < 240 or switch + width > cfg["ticks"] - cfg["lock_ticks"]:
            continue
        target = cycle[switch // width % 5]
        outgoing = cycle[(switch // width - 1) % 5]
        for tick in range(switch - 8, switch + 8):
            out[tick].append((switch, (tick-switch+8)//4, target, outgoing))
        for tick in range(switch+width-4,switch+width):
            out[tick].append((switch,4,target,outgoing))
    return out


def basket_stats(db, ticks):
    total = named(db.execute("""
        select count(*) as attempts, count_if(outcome='complete') as complete,
               count_if(outcome='cancelled') as cancelled, count_if(outcome='close') as at_close,
               count_if(outcome<>'complete' and filled=0) as never_filled,
               count_if(outcome<>'complete' and filled>0) as partial,
               count_if(posted<=? - 5) as four_tick_eligible,
               count_if(posted<=? - 5 and outcome='complete' and "end"-posted<=4) as within_four,
               count_if(sampled=1) as samples, count(distinct buyer) filter(where outcome='complete') as buyers,
               count_if(sampled=1 and used_base>0) as upgraded,
               count_if(sampled=1 and fielded>0) as fielded,
               sum(retained) as retained, sum(used_base) as materials,
               median(first_entry-"end") filter(where fielded>0) as field_wait,
               median("end") filter(where sampled=1) as sample_tick,
               count_if(outcome='complete' and "end"<posted or used_base>retained
                    or (fielded>0 and (used_base=0 or first_entry<upgrade_tick or upgrade_tick<"end")))
                    as inconsistent
        from bids""", [ticks, ticks]))[0]
    assert total["attempts"] == total["complete"] + total["cancelled"] + total["at_close"]
    assert total["buyers"] == total["samples"] and not total["inconsistent"]
    hist = db.execute("""select "end"-posted,count(*) from bids where outcome='complete'
                         group by 1 order by 1""").fetchall()
    exact = named(db.execute("""select count(*) as attempts, count_if(outcome='complete') as complete,
                      median("end"-posted) filter(where outcome='complete') as median_wait
                      from bids where resting_qty=20"""))[0]
    example = named(db.execute("""select * from bids where fielded>0 and "end">posted
                                order by buyer, "order" limit 1"""))
    late = named(db.execute("""select count(*) as attempts, count_if(outcome='complete') as complete,
                         median("end"-posted) filter(where outcome='complete') as median_wait
                         from bids where posted>=?""", [ticks-600]))[0]
    replacements = named(db.execute("""
        with changes as (select *, lead(posted) over w as next_post,lead(limit_cents) over w as next_price
            from bids window w as (partition by buyer,kind order by posted,"order"))
        select count_if(next_post="end") as reposted,
               count_if(next_post="end" and next_price=limit_cents) as same_price,
               median("end"-posted) as cancelled_wait from changes where outcome='cancelled'"""))[0]
    return dict(**total, histogram=dict(hist), exact_size=exact, late=late, example=example,
                replacements=replacements)


def goal_stats(db, ticks):
    totals = named(db.execute("""
        select count(*) as attempts, count_if(complete) as complete,
               count_if(complete and orders_filled>1) as multiple,
               count_if(posted<=? - 5) as four_tick_eligible,
               count_if(posted<=? - 5 and complete and "end"-posted<=4) as within_four,
               count_if(complete<>(filled=20) or "end"<posted) as inconsistent
        from goals""", [ticks,ticks]))[0]
    assert not totals["inconsistent"]
    hist = db.execute("""select "end"-posted,count(*) from goals where complete
                         group by 1 order by 1""").fetchall()
    return dict(**totals, histogram=dict(hist))


def read_arena(folder, cfg, windows):
    late = cfg["ticks"] - 600
    last = cfg["ticks"] - cfg["lock_ticks"]
    stats = Counter()
    levels = Counter()
    seats = Counter()
    upgrades = Counter()
    with (folder / "events.jsonl").open("rb") as events:
        for line in events:
            if b'"event":"upgrade"' in line:
                e = json.loads(line)
                t = e["tick"]
                if t >= late:
                    stats["late_upgrades"] += 1
                    stats["late_materials"] += e["base_copies"]
                for switch, phase, _, _ in windows.get(t, ()):
                    upgrades[switch, phase, e["main"]["kind"]] += 1
            elif b'"event":"open"' in line:
                e = json.loads(line)
                t = e["tick"]
                purse = e["purse_cents"]
                a, b = cfg.get("purse_range_cents", (cfg["purse_cents"], cfg["purse_cents"]))
                assert purse == (a*(last-t)+b*t+last//2)//last
                stats["purses"] += purse
                stats["tables"] += 1
                if t >= late:
                    stats["late_stakes"] += e["stakes_cents"]
                    stats["late_tables"] += 1
                    stats["late_purses"] += purse
                    for _, g in e["players"]:
                        levels[g["level"] if g else -1] += 1
                for switch, phase, target, outgoing in windows.get(t, ()):
                    assert e["wind"] == (target if t >= switch else outgoing)
                    seats[switch, phase, "total"] += len(e["players"])
                    seats[switch, phase, target] += sum(
                        bool(g and g["kind"] == target) for _, g in e["players"])
    return dict(stats, late_entry_level=unit_median(levels)), seats, upgrades


def wind_stats(db, windows, seats, upgrades):
    db.execute("create table windows(tick int, sw int, phase int, target varchar, outgoing varchar)")
    db.executemany("insert into windows values(?,?,?,?,?)", [(t, *w) for t,ws in windows.items() for w in ws])
    db.execute("""create temp table wind_prices as
        with p as (select sw, phase, split_part(asset,'-',1) as kind, price_cents, sum(qty) as n
                  from trades join windows using(tick) group by all),
        ranks as (select *,sum(n) over z as running,sum(n) over w as total from p
                  window w as (partition by sw,phase,kind),
                  z as (partition by sw,phase,kind order by price_cents))
        select sw,phase,kind,min(price_cents) filter(where running*2>=total) as price,max(total) as units
        from ranks group by all""")
    tape = db.execute("from wind_prices").fetchall()
    prices = {(s,p,k): v for s,p,k,v,_ in tape}
    units = {(s,p,k): q for s,p,k,_,q in tape}
    bid_qty = {(s,p,k): n for s,p,k,n in db.execute("""
        select sw, phase, split_part(asset,'-',1),sum(bid_qty)
        from books join windows using(tick) group by all""").fetchall()}
    new_bids = {(s,p,k): n for s,p,k,n in db.execute("""
        select sw, phase, kind,count(*) from bids join windows on posted=tick group by all""").fetchall()}
    out = []
    for switch, phase, target, outgoing in sorted({w for ws in windows.values() for w in ws}):
        key = switch, phase, target
        peers = [k for k in KINDS if k not in (target,outgoing)]
        controls = [prices.get((switch,phase,k)) for k in peers]
        book_total = sum(bid_qty.get((switch,phase,k),0) for k in KINDS)
        out.append(dict(switch=switch, phase=phase, target=target, price=prices.get(key),
                        peers=controls, bid_qty_share=bid_qty.get(key,0)/book_total if book_total else None,
                        bid_count=new_bids.get(key,0),
                        bid_count_all=sum(new_bids.get((switch,phase,k),0) for k in KINDS),
                        units=units.get(key,0),all_units=sum(units.get((switch,phase,k),0) for k in KINDS),
                        seats=seats[key], all_seats=seats[switch,phase,"total"],
                        upgrades=upgrades[key], all_upgrades=sum(upgrades[switch,phase,k] for k in KINDS)))
    return out


def analyze(folder):
    summary = json.loads((folder / "summary.json").read_bytes())
    cfg, ledger = summary["config"], summary["ledger"]
    ticks = cfg["ticks"]
    assert cfg["players"] == 4000 and ticks == 4800 and ledger["audits"] == ticks + 2
    assert ledger["distributed_stakes"] == ledger["staked_cents"]
    assert ledger["extracted_units"] == ledger["produced_units"]
    highest = [0] * cfg["players"]
    for r in rows(folder, "holdings.csv"):
        i = int(r["account"])
        highest[i] = max(highest[i], int(r["asset"].split("-")[1][1:]))
    for r in rows(folder, "permanent.csv"):
        i = int(r["account"])
        highest[i] = max(highest[i], int(r["level"]))
    windows = wind_windows(cfg)
    arena, seats, upgrades = read_arena(folder, cfg, windows)
    assert arena["purses"] == ledger["minted_cash_cents"] and arena["tables"] == ledger["tables"]
    with duckdb.connect(config={"threads": 1}) as db:
        for view, name in (("bids","advance-bids"),("trades","trades"),("books","books")):
            db.read_csv(str(folder / f"{name}.csv")).create_view(view)
        basket = basket_stats(db, ticks)
        db.read_csv(str(folder / "procurement-goals.csv")).create_view("goals")
        goals = goal_stats(db, ticks)
        wind = wind_stats(db, windows, seats, upgrades)
        late = db.execute("""select split_part(asset,'-',1),price_cents,sum(qty)
            from trades where tick>=? group by all""", [ticks-600]).fetchall()
    prices = {k: Counter() for k in KINDS}
    for kind, price, qty in late:
        prices[kind][price] = qty
    combined = sum(prices.values(), Counter())
    result = dict(seed=cfg["seed"], period=cfg["championship"]["wind_ticks"],
                  purse="rising" if "purse_range_cents" in cfg else "fixed",
                  arena=arena, bids=basket, goals=goals, wind=wind, highest_median=median(highest),
                  late_price_cents=unit_median(combined), late_units=combined.total(),
                  late_by_kind={k: unit_median(p) for k,p in prices.items()},
                  upgrades=summary["upgrades"], trades=summary["trades"])
    (folder / "purse-wind-study.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(folder.name, "analyzed", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seasons", type=Path, nargs="*")
    parser.add_argument("--root", type=Path, default=DEFAULT)
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    dirs = args.seasons or sorted(p.parent for p in args.root.glob("*/summary.json"))
    if not dirs or args.jobs < 1:
        parser.error("provide completed seasons and a positive --jobs")
    budget = os.cpu_count() or 1
    if os.name == "nt":
        from build_release import windows_build_budget
        budget = windows_build_budget()
    with ProcessPoolExecutor(min(budget, args.jobs)) as pool:
        list(pool.map(analyze, dirs))


if __name__ == "__main__":
    main()
