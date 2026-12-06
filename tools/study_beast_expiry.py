"""Compare the four wind/expiry scenarios and audit timed equipment from the event log."""

import argparse
import csv
import json
import math
import os
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median

import duckdb

from build_release import windows_build_budget
from study_beast_progression import EXE, ROOT
from study_beast_wind_prices import CYCLE

ARMS = [(life, wind) for life in ("permanent", "timed") for wind in (24, 48)]
KINDS = ("Mouse", "Leopard", "Tiger", "Lion", "Elephant")


def run_arm(spec):
    folder, seed, life, wind = spec
    folder.mkdir(parents=True, exist_ok=True)
    version = "v16" if life == "timed" else "v15"
    source = (ROOT / f"crates/beast-market/scenarios/{version}.toml").read_text(encoding="utf-8")
    config = "\n".join(
        f"wind_ticks = {wind}" if line.startswith("wind_ticks = ") else line
        for line in source.splitlines()
    )
    scenario = folder / "scenario.toml"
    scenario.write_text(config + "\n", encoding="utf-8")
    subprocess.run([EXE, "--audit", scenario, "--seed", str(seed), "--out", folder], check=True)


def gear_key(account, gear):
    return account, gear["kind"], gear["level"], gear["durability"]


def read_arena(folder, cfg, width, life, ledger):
    ticks, lock = cfg["ticks"], cfg["lock_ticks"]
    seats, bound_seats, total, levels, active = Counter(), Counter(), Counter(), Counter(), {}
    inputs, prizes = Counter(), Counter()
    expired, destroyed = 0, Counter()
    with (folder / "events.jsonl").open("rb") as tape:
        for line in tape:
            if b'"event":"open"' in line:
                table = json.loads(line)
                tick = table["tick"]
                assert table["wind"] == CYCLE[tick // width % len(CYCLE)]
                total[tick] += len(table["entries"])
                for account, entry in table["entries"]:
                    gear = entry["gear"]
                    if gear is None:
                        continue
                    kind = gear["kind"]
                    seats[tick, kind] += 1
                    levels[gear["level"]] += 1
                    if entry["permanent"]:
                        bound_seats[tick, kind] += 1
                        if life is not None:
                            key = gear_key(account, gear)
                            assert table["unlock"] <= active[key], (table["table"], key)
            elif life is not None and b'"event":"bind"' in line:
                row = json.loads(line)
                key = gear_key(row["account"], row["gear"])
                assert key not in active and row["expires_at"] == row["tick"] + life
                active[key] = row["expires_at"]
            elif life is not None and b'"event":"equipment_expired"' in line:
                row = json.loads(line)
                key = gear_key(row["account"], row["gear"])
                assert active.pop(key) == row["tick"]
                assert row["starts"] <= life // lock
                expired += 1
                destroyed[key[1]] += row["destroyed_points"]
            elif b'"event":"award"' in line:
                row = json.loads(line)
                for kind, qty in zip(KINDS, row["base_units"]):
                    if qty:
                        prizes[row["account"], kind] += qty
            elif b'"event":"upgrade"' in line:
                row = json.loads(line)
                main = row["main"]
                inputs[row["account"], main["kind"]] += row["base_copies"]
    assert all(expiry > ticks for expiry in active.values())
    assert sum(total.values()) == 8 * ledger["tables"]
    assert expired == ledger["expired_equipment"]
    assert [destroyed[k] for k in KINDS] == ledger["expired_points"]
    # Generously let each player use all of their own rewards, even ones earned
    # after the upgrade and ones they sold. Any shortfall had to come from trades.
    purchased = Counter()
    for key, qty in inputs.items():
        shortfall = qty - prizes[key] - cfg["opening_per_kind"]
        if shortfall > 0:
            purchased[key[0]] += shortfall
    return seats, bound_seats, total, levels, purchased


def market_windows(sizes, seats, totals, width, ticks, lock):
    def window(start):
        result = {}
        for kind in CYCLE:
            units, cents = map(sum, zip(*(sizes.get((t, kind), (0, 0))
                                         for t in range(start, start + 8))))
            result[kind] = cents / units if units else None
        return result

    offsets = {"before": -8, "opening": 0, "middle": width // 2 - 4,
               "closing": width - 8, "after": width}
    series = {key: [] for key in offsets}
    for switch in range(width, ticks - lock - width - 8 + 1, width):
        if switch - 8 < 240 or switch - 8 < ticks // 2 <= switch + width + 7:
            continue
        new = CYCLE[switch // width % len(CYCLE)]
        old = CYCLE[(switch // width - 1) % len(CYCLE)]
        upcoming = CYCLE[(switch // width + 1) % len(CYCLE)]
        # Keep the same benchmarks through the opening of the following wind.
        peers = sorted(set(CYCLE) - {new, old, upcoming})
        base = window(switch - 8)
        for name, offset in offsets.items():
            start = switch + offset
            prices = window(start)
            kinds = [new, *peers]
            if not all(prices[k] and base[k] for k in kinds):
                break
            changes = {k: math.log(prices[k] / base[k]) for k in kinds}
            own = sum(seats[t, new] for t in range(start, start + 8))
            all_seats = sum(totals[t] for t in range(start, start + 8))
            own_units = sum(sizes.get((t, new), (0, 0))[0] for t in range(start, start + 8))
            all_units = sum(sizes.get((t, kind), (0, 0))[0]
                            for kind in CYCLE for t in range(start, start + 8))
            series[name].append((switch, changes[new], changes[new] - mean(changes[k] for k in peers),
                                 own, all_seats, own_units, all_units))
    result = {}
    for name, values in series.items():
        _, absolute, relative, own, all_seats, own_u, all_u = zip(*values)
        result[name] = dict(n=len(values), absolute_pct=100 * math.expm1(median(absolute)),
                            relative_pct=100 * math.expm1(median(relative)),
                            seat_pct=100 * sum(own) / sum(all_seats),
                            volume_pct=100 * sum(own_u) / sum(all_u))
    after = {row[0]: row[2] for row in series["after"]}
    positives = [row for row in series["closing"] if row[2] > 0 and row[0] in after]
    result["relative_retracements"] = {
        "positive_closes": len(positives),
        "gave_back_half_by_next_open": sum(after[row[0]] <= row[2] / 2 for row in positives),
    }
    return result


def analyze(folder, width, life, seed):
    summary = json.loads((folder / "summary.json").read_bytes())
    cfg, ledger = summary["config"], summary["ledger"]
    ticks, lock = cfg["ticks"], cfg["lock_ticks"]
    assert cfg["seed"] == seed and cfg["championship"]["wind_ticks"] == width
    assert cfg["championship"].get("equipment_lifetime_ticks") == life
    assert ledger["audits"] == ticks + 2
    seats, bound, total, levels, purchased = read_arena(folder, cfg, width, life, ledger)
    with duckdb.connect(config={"threads": 1}) as db:
        trades = db.execute("""
            select tick, split_part(asset, '-', 1) kind, sum(qty), sum(qty*price_cents), count(*)
            from read_csv(?) group by tick, kind
        """, [str(folder / "trades.csv")]).fetchall()
    assert sum(row[4] for row in trades) == summary["trades"]
    sizes = {(t, k): (units, cents) for t, k, units, cents, _ in trades}
    with (folder / "routes.csv").open() as source:
        used = [int(row["used_base"]) for row in csv.DictReader(source) if row["policy"] == "all"]
    with (folder / "books.csv").open() as source:
        depth = [bool(row["buy20_max_fee_cents"]) for row in csv.DictReader(source)
                 if int(row["tick"]) >= ticks - 600]
    supply = Counter()
    value = Counter()
    for (t, k), (n, cents) in sizes.items():
        if t >= ticks - 600:
            supply[k] += n
            value[k] += cents
    starts = sum(total.values())
    return dict(
        seats=starts, tables=ledger["tables"], trades=summary["trades"],
        expired=ledger["expired_equipment"], destroyed_points=sum(ledger["expired_points"]),
        min_purchased_upgrade_materials_per_1000_seats=1000 * sum(purchased.values()) / starts,
        min_buyers_using_purchases=len(purchased),
        traced_discount_materials_per_1000_seats=1000 * sum(used) / starts,
        trade_units=sum(row[2] for row in trades),
        bound_seat_pct=100 * sum(bound.values()) / starts,
        level_14_plus_pct=100 * sum(n for k, n in levels.items() if k >= 14) / starts,
        level_19_plus_pct=100 * sum(n for k, n in levels.items() if k >= 19) / starts,
        late_20_piece_depth_pct=100 * mean(depth),
        late_vwap_yuan={k: value[k] / supply[k] / 100 for k in CYCLE},
        wind=market_windows(sizes, seats, total, width, ticks, lock),
    )


def comparability(specs):
    matched = []
    for folder, _, _, _ in specs:
        cfg = json.loads((folder / "summary.json").read_bytes())["config"]
        cfg["championship"].pop("wind_ticks")
        cfg["championship"].pop("equipment_lifetime_ticks", None)
        matched.append(cfg)
    assert all(cfg == matched[0] for cfg in matched), "the four scenarios differ beyond wind and expiry"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--seed", type=int, default=81101)
    parser.add_argument("--run", action="store_true", help="build and run the four arms before analyzing")
    args = parser.parse_args()
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    specs = [(args.folder / f"{life}-wind{wind}", args.seed, life, wind) for life, wind in ARMS]
    if args.run:
        subprocess.run(["cargo", "build", "--release", "-p", "beast-market", "--jobs", str(budget)],
                       cwd=ROOT, check=True)
        with ThreadPoolExecutor(max_workers=min(len(specs), budget)) as pool:
            list(pool.map(run_arm, specs))
    comparability(specs)
    results = {}
    with ProcessPoolExecutor(max_workers=min(len(specs), budget)) as pool:
        pending = {
            folder.name: pool.submit(analyze, folder, wind, 144 if life == "timed" else None, seed)
            for folder, seed, life, wind in specs
        }
        for name, result in pending.items():
            results[name] = result.result()
            print(name, json.dumps(results[name]), flush=True)
    (args.folder / "report.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
