"""Run the free-entry tournament experiments with the release binary, seasons in series."""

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
SCENARIOS = ROOT / "crates/beast-market/scenarios"
OUT = ROOT / "runs/beast-open"
BIN = (
    ROOT
    / "target/release"
    / ("beast-market.exe" if os.name == "nt" else "beast-market")
)


def cases(stage):
    if stage == "dev":
        for seed in range(64101, 64104):
            for chance in (0.15, 0.25, 0.30, 0.35):
                yield seed, "standard", chance, 120
                yield seed, "empty", chance, 120
        return
    selected = tomllib.loads((SCENARIOS / "v4.toml").read_text())["unarmed_win_chance"]
    for seed in range(64201, 64207):
        yield seed, "standard", selected, 120
        yield seed, "empty", selected, 120
    for seed in (64211, 64212):
        yield seed, "standard", selected, 2400
        yield seed, "v3", None, 2400


def marked_returns(run):
    # Use the same final marks for both sides of every inventory change.
    with (run / "valuations.csv").open() as f:
        marks = {r["asset"]: int(r["unit_cents"]) for r in csv.DictReader(f)}
    kinds = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")
    base = dict(zip(kinds, (800, 1000, 1200, 1400, 1600)))
    with (run / "valuations.csv").open() as f:
        for r in csv.DictReader(f):
            if r["method"] == "volume_weighted_median" and r["asset"].endswith(
                "-L0-D4"
            ):
                base[r["asset"].split("-")[0]] = int(r["unit_cents"])

    def value(g):
        if not g or not g["durability"]:
            return 0
        k, lv, d = g["kind"], g["level"], g["durability"]
        return marks.get(f"{k}-L{lv}-D{d}", base[k] * (2 << lv) * d * 3 // 32)

    mats = [marks.get(f"{k}-material", base[k] * 3 // 32) for k in kinds]
    tables = {}
    totals, entries = [0, 0], [0, 0]
    with (run / "events.jsonl").open() as f:
        for line in f:
            e = json.loads(line)
            if e["event"] == "open":
                tables[e["table"]] = dict(e["players"])
            elif e["event"] == "award":
                seats = tables[e["table"]]
                before = seats.pop(e["account"])
                armed = int(before is not None)
                prize = e["cash_cents"] + sum(
                    q * p for q, p in zip(e["material"], mats)
                )
                if e["drop"]:
                    prize += value({"kind": e["drop"], "level": 0, "durability": 4})
                totals[armed] += prize + value(e["returned"]) - value(before)
                entries[armed] += 1
                if not seats:
                    del tables[e["table"]]
    assert not tables
    return {
        name: total / n / 100 if n else None
        for name, total, n in zip(("bare_marked", "gear_marked"), totals, entries)
    }


def summarize(run, seconds):
    summary = json.loads((run / "summary.json").read_text())
    cfg = summary["config"]
    ticks = cfg["ticks"]
    ledger = summary["ledger"]
    row = {
        "seconds": seconds,
        "tables": ledger["tables"],
        "trades": summary["trades"],
        "entrants": summary["participants"],
        "issued_yuan": ledger["minted_cash_cents"] / 100,
        "audits": ledger["audits"],
        "bare_with_ready": ledger["unarmed_with_ready_gear"],
    }
    with duckdb.connect(config={"threads": 1}) as con:
        for f in ("accounts", "trades", "books"):
            con.read_csv(str(run / f"{f}.csv")).create_view(f)
        columns = {
            "tick": "INTEGER",
            "event": "VARCHAR",
            "table": "INTEGER",
            "account": "INTEGER",
            "rank": "INTEGER",
            "cash_cents": "BIGINT",
            "returned": "JSON",
            "drop": "VARCHAR",
            "material": "BIGINT[]",
            "round": "INTEGER",
            "a": "INTEGER",
            "b": "INTEGER",
            "winner": "INTEGER",
        }
        con.read_json(
            str(run / "events.jsonl"), format="newline_delimited", columns=columns
        ).create_view("events")
        con.execute("""create temp table awards as select tick, "table" as tid,account,rank,cash_cents,
            (returned is null or json_type(returned)='NULL') as bare,"drop" is not null as drop_gear,
            list_sum(material) as loot from events where event='award'""")

        def metrics(sql):
            result = con.execute(sql)
            row.update(zip((c[0] for c in result.description), result.fetchone()))

        metrics("""select count_if(bare) bare_entries, count_if(bare and rank<=4) bare_top4,
            count_if(bare and rank=1) bare_wins,
            avg(cash_cents) filter(where bare)/100 bare_cash,
            avg(cash_cents) filter(where not bare)/100 gear_cash,
            avg((rank<=4)::int) filter(where not bare) gear_top4_rate,
            avg(bare::int) bare_share,
            avg((rank<=4)::int) filter(where bare) bare_top4_rate from awards""")
        metrics(f"""select count_if(bare and tick<{cfg["lock_ticks"]}+10) first10_bare,
            avg(bare::int) filter(where tick>={ticks}-100+{cfg["lock_ticks"]}) late_bare_share
            from awards""")
        metrics(f"""select count_if(event='open' and tick<100) first100_tables,
            count_if(event='open' and tick>={ticks}-100) last100_tables from events""")
        metrics("""select sum(cash_cents) wallets, sum(entry_fees_cents) entry_paid,
            count_if(buys+sells>0) traders from accounts""")
        metrics(f"""select count_if(tick>={ticks}-100) last100_trades from trades""")
        assert (
            row["wallets"] + summary["treasury_cents"]
            == summary["initial_cash_with_treasury_cents"] + ledger["minted_cash_cents"]
        )
        assert (
            con.sql(
                "select sum(bought_on_arrival+sold_on_arrival) from books"
            ).fetchone()[0]
            == con.sql("select sum(qty) from trades").fetchone()[0]
        )
        if cfg["arena_rules"] == "open":
            assert (
                row["entry_paid"] == 0
                and row["bare_entries"] == ledger["unarmed_starts"]
            )
            assert (
                ledger["minted_cash_cents"]
                == ledger["base_prizes"]
                == ledger["tables"] * cfg["purse_cents"]
            )
            bad = con.sql("""with losers as (select "table" tid, if(winner=a,b,a) account
                from events where event='duel' and round=1)
                select count(*) from awards x left join losers l using(tid,account)
                where (l.account is not null) != (x.rank>4) or
                (x.rank<=4) != (x.cash_cents>0) or (x.rank>4 and (x.loot>0 or x.drop_gear))""").fetchone()[
                0
            ]
            assert bad == 0
        if cfg["opening_per_kind"] == cfg["opening_cash_cents"] == 0:
            # A first purchase made solely with prize money, before any owned gear or sales.
            metrics("""with earned as (select account,min(tick) filter(where bare and cash_cents>0) paid,
                    min(tick) filter(where drop_gear) dropped from awards group by account),
                buys as (select if(side='Buy',taker,maker) account,min(tick) bought
                    from trades where asset not like '%-material' group by 1),
                sales as (select if(side='Buy',maker,taker) account,min(tick) sold from trades group by 1),
                forging as (select account,min(tick) forged from events where event='forge' group by 1),
                firsts as (select *,least(dropped,bought,forged) first_gear,
                    paid<=bought and bought<coalesce(dropped,2147483647) and
                    bought<coalesce(forged,2147483647) and bought<coalesce(sold,2147483647) prize_buy
                    from earned left join buys using(account) left join sales using(account)
                    left join forging using(account))
                select count(paid) ever_bare_paid,count(first_gear) obtained_gear,
                    median(first_gear) first_gear_tick,count_if(prize_buy) first_gear_prize_buy,
                    median(bought) filter(where prize_buy) prize_buy_tick from firsts""")
    if ticks == 120:
        row.update(marked_returns(run))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["dev", "holdout"])
    parser.add_argument("--analyze-only", action="store_true")
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    root = OUT / args.stage
    root.mkdir(parents=True, exist_ok=True)
    rows = []
    for seed, case, chance, ticks in cases(args.stage):
        run = root / f"{seed}-{case}-{chance}"
        run.mkdir(exist_ok=True)
        source = (SCENARIOS / ("v3.toml" if case == "v3" else "v4.toml")).read_text()
        settings = {"seed": seed, "ticks": ticks}
        if chance is not None:
            settings["unarmed_win_chance"] = chance
        if case == "empty":
            settings.update(opening_per_kind=0, opening_cash_cents=0)
        for key, value in settings.items():
            source, n = re.subn(rf"(?m)^{key} = .+$", f"{key} = {value}", source)
            assert n == 1
        if not args.analyze_only:
            (run / "scenario.toml").write_text(source)
            start = time.perf_counter()
            subprocess.run([BIN, "--audit", run / "scenario.toml", "--out", run], check=True)
            (run / "wall.txt").write_text(str(time.perf_counter() - start))
        cfg = json.loads((run / "summary.json").read_text())["config"]
        assert all(cfg[k] == v for k, v in tomllib.loads(source).items())
        metrics = summarize(run, float((run / "wall.txt").read_text()))
        rows.append(dict(seed=seed, case=case, chance=chance, ticks=ticks, **metrics))
        with (root / "results.csv").open("w", newline="") as output:
            writer = csv.DictWriter(
                output, fieldnames=list(dict.fromkeys(k for r in rows for k in r))
            )
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
