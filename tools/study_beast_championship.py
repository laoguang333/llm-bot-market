"""Run v8 full-access seasons and randomized within-table binding trials."""
import argparse
import csv
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "target/release" / ("beast-market.exe" if os.name == "nt" else "beast-market")
SCENARIO = ROOT / "crates/beast-market/scenarios/v8.toml"
KINDS = ["Mouse", "Leopard", "Tiger", "Lion", "Elephant"]


def gear_only_strength(a, b, wind, bonus, unarmed_chance):
    import math
    if a is None and b is None:
        return 0.
    if a is None:
        return -gear_only_strength(b, a, wind, bonus, unarmed_chance)
    strength = a["level"] + bonus * (a["kind"] == wind)
    if b is None:
        return strength + math.log((1 - unarmed_chance) / unarmed_chance, 3)
    pair = (a["kind"], b["kind"])
    matchup = {("Mouse", "Elephant"): 1, ("Elephant", "Mouse"): -1}.get(
        pair, (KINDS.index(pair[0]) - KINDS.index(pair[1])) / 4)
    return strength - b["level"] - bonus * (b["kind"] == wind) + matchup


def audit_events(directory, cfg):
    tables = {}
    wind_duels = wind_wins = turned = turned_wins = 0
    with (directory / "events.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["event"] == "open":
                stakes = {player: entry["stake"] for player, entry in row["entries"]}
                assert sum(stakes.values()) == row["stakes_cents"]
                tables[row["table"]] = (stakes, row["tick"], [])
            elif row["event"] == "duel":
                assert row["new_base_units"] == row["recovered"] == 0
                if row["stake_a"] == row["stake_b"]:
                    continue
                less, more = ("a", "b") if row["stake_a"] < row["stake_b"] else ("b", "a")
                low, high = row["gear_" + less], row["gear_" + more]
                if (low and low["kind"] == row["wind"]) and (not high or high["kind"] != row["wind"]):
                    wind_duels += 1
                    wind_wins += row["winner"] == row[less]
                actual = row["p_a"] if more == "a" else 1 - row["p_a"]
                if actual > 0.5 and gear_only_strength(high, low, row["wind"],
                        cfg["championship"]["wind_bonus"], cfg["unarmed_win_chance"]) < 0:
                    turned += 1
                    turned_wins += row["winner"] == row[more]
            elif row["event"] == "award":
                stakes, start, awards = tables[row["table"]]
                awards.append((row["account"], row["rank"], row["cash_cents"]))
                lots = cfg["championship"]["late_drop_multiplier"] if start * 2 >= cfg["ticks"] else 1
                assert sum(row["base_units"]) == lots * (2 if row["rank"] == 1 else int(row["rank"] <= 4))
                if len(awards) == 8:
                    awards.sort(key=lambda rec: rec[1])
                    refund = stakes[awards[0][0]]
                    pot = cfg["purse_cents"] + sum(stakes.values()) - refund
                    payouts = [pot * weight // 100 for weight in [45, 25, 15, 15, 0, 0, 0, 0]]
                    payouts[0] += refund + pot - sum(payouts)
                    assert [a[2] for a in awards] == payouts
                    del tables[row["table"]]
    assert not tables
    return dict(wind_light_duels=wind_duels, wind_light_wins=wind_wins,
                heavy_reversals=turned, heavy_reversal_wins=turned_wins)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks", type=int, default=120)
    parser.add_argument("--seeds", nargs="+", type=int, default=[81001, 81002, 81003])
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-championship")
    parser.add_argument("--flat-supply", action="store_true", help="all players can bind, keep five reward units per table all season")
    args = parser.parse_args()
    out = args.out.resolve() / str(args.ticks)
    if args.flat_supply:
        out = out / "flat-supply"
    out.mkdir(parents=True, exist_ok=True)
    source = SCENARIO.read_text(encoding="utf-8")
    with (out / "comparison.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = None
        for seed in args.seeds:
            for access in ((100,) if args.flat_supply else (100, 50)):
                path = out / f"{seed}-{access}"
                path.mkdir(exist_ok=True)
                config = source.replace("ticks = 120\n", f"ticks = {args.ticks}\n", 1)
                if args.flat_supply:
                    config = config.replace("late_drop_multiplier = 2", "late_drop_multiplier = 1")
                scenario = path / "scenario.toml"
                scenario.write_text(config + f"\nbinding_access_percent = {access}\n", encoding="utf-8")
                start = time.perf_counter()
                subprocess.run([EXE, "--audit", scenario, "--seed", str(seed), "--out", path], check=True)
                seconds = round(time.perf_counter() - start, 2)
                report = json.loads((path / "summary.json").read_text())
                ledger = report["ledger"]
                assert ledger["staked_cents"] == ledger["distributed_stakes"]
                assert ledger["produced_units"] == ledger["extracted_units"]
                with (path / "accounts.csv").open() as f:
                    accounts = list(csv.DictReader(f))
                assert sum(int(a["prize_cents"]) for a in accounts) == ledger["staked_cents"] + ledger["minted_cash_cents"]
                assert sum(int(a["cash_cents"]) for a in accounts) + report["treasury_cents"] == report["initial_cash_with_treasury_cents"] + ledger["minted_cash_cents"]
                row = dict(seed=seed, access=access, seconds=seconds, tables=ledger["tables"],
                           trades=report["trades"], upgrades=report["upgrades"],
                           mean_stake=ledger["staked_cents"] / (800 * ledger["tables"]),
                           bindings=sum(int(a["permanent_count"]) for a in accounts))
                with (path / "permanent.csv").open() as f:
                    pieces = list(csv.DictReader(f))
                row["bound_starts"] = sum(int(p["starts"]) for p in pieces)
                row["bound_crowns"] = sum(int(p["crowns"]) for p in pieces)
                row["minted_base_units"] = sum(ledger["produced_units"])
                best = [0] * len(accounts)
                for p in pieces:
                    i = int(p["account"])
                    best[i] = max(best[i], int(p["level"]))
                with (path / "holdings.csv").open() as f:
                    for p in csv.DictReader(f):
                        i = int(p["account"])
                        level = int(p["asset"].split("-L")[1].split("-")[0])
                        best[i] = max(best[i], level)
                row["mean_best_owned_level"] = statistics.mean(best)
                for flag, name in [("true", "eligible"), ("false", "ineligible")]:
                    group = [a for a in accounts if a["binding_access"] == flag]
                    row[name+"_players"] = len(group)
                    row[name+"_assets"] = statistics.mean(int(a["assets_cents"]) / 100 for a in group) if group else None
                    row[name+"_crowns"] = sum(int(a["bound_crowns"]) for a in group)
                    row[name+"_starts"] = sum(int(a["starts"]) for a in group)
                if args.ticks <= 120:
                    row.update(audit_events(path, report["config"]))
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()


if __name__ == "__main__":
    main()
