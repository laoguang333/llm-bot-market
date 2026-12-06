"""Matched long seasons for the matchup rule and finished-equipment shoppers."""
import argparse
import csv
import json
import os
import re
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path

from study_beast_progression import EXE, ROOT, rows
from study_beast_units import KINDS, median


def observe(directory, seed, arm, seconds):
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    c, ledger = summary["config"], summary["ledger"]
    assert ledger["audits"] == c["ticks"] + 2
    assert c["championship"]["uniform_matchups"] == (arm != "v10")
    assert ledger["staked_cents"] == ledger["distributed_stakes"]
    assert ledger["produced_units"] == ledger["extracted_units"]
    accounts = list(rows(directory, "accounts.csv"))
    assert len(accounts) == c["players"]
    assert sum(a["equipment_planner"] == "true" for a in accounts) == c["players"] * c.get("equipment_planner_percent", 0) // 100
    assert sum(int(a["bound_crowns"]) for a in accounts) == ledger["tables"]
    assert all(0 <= int(a["match_uses"]) <= int(a["match_buys"]) for a in accounts)
    assert all(int(a["assets_cents"]) == int(a["cash_cents"]) + int(a["inventory_cents"]) for a in accounts)
    results = []
    for policy in ("true", "false"):
        for goal in ("true", "false"):
            group = [a for a in accounts if a["equipment_planner"] == policy and a["crown_seeker"] == goal]
            if not group:
                continue
            avg = lambda key: statistics.mean(int(a[key]) for a in group)
            results.append(dict(seed=seed, arm=arm, planner=policy, crown_goal=goal, players=len(group),
                                crowns=avg("bound_crowns"), starts=avg("starts"), assets=avg("assets_cents")/100,
                                median_assets=statistics.median(int(a["assets_cents"]) for a in group)/100,
                                bought=sum(int(a["match_buys"]) for a in group),
                                used=sum(int(a["match_uses"]) for a in group)))
    prices = {k: Counter() for k in KINDS}
    for row in rows(directory, "trades.csv"):
        if int(row["tick"]) >= c["ticks"] * 3 // 4 and row["asset"].endswith("-L0-D4"):
            prices[row["asset"].split("-")[0]][int(row["price_cents"])] += int(row["qty"])
    totals = dict(seed=seed, arm=arm, seconds=seconds, audits=ledger["audits"], tables=ledger["tables"],
                  trades=summary["trades"], upgrades=summary["upgrades"],
                  **{k: median(v) for k, v in prices.items()})
    seats, crowns, active = Counter(), Counter(), {}
    with (directory / "events.jsonl").open("rb") as events:
        for line in events:
            if b'"event":"open"' in line:
                e = json.loads(line)
                if e["tick"] < c["ticks"] * 3 // 4:
                    continue
                kinds = {owner: g["kind"] if isinstance(g, dict) else "Unarmed"
                         for owner, g in e["players"]}
                active[e["table"]] = kinds
                seats.update(kinds.values())
            elif b'"event":"award"' in line and b'"rank":1,' in line:
                e = json.loads(line)
                kinds = active.pop(e["table"], None)
                if kinds:
                    crowns[kinds[e["account"]]] += 1
    assert not active and sum(seats.values()) == 8 * sum(crowns.values())
    arena = [dict(seed=seed, arm=arm, kind=k, starts=seats[k], crowns=crowns[k])
             for k in (*KINDS, "Unarmed")]
    return totals, results, arena


def write(path, records):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seeds", type=int, nargs="+", default=[81101, 81102, 81103])
    p.add_argument("--ticks", type=int, default=2400)
    p.add_argument("--arms", nargs="+", choices=["v10", "uniform", "counter", "shopping", "mixed", "all"], default=["v10", "uniform", "counter", "shopping", "mixed", "all"])
    p.add_argument("--exe", type=Path, default=EXE)
    p.add_argument("--out", type=Path, default=ROOT / "runs/beast-matchups-v11")
    p.add_argument("--observe-only", action="store_true", help="Recheck the existing season logs")
    args = p.parse_args()
    if os.name == "nt":
        from build_release import windows_build_budget
        windows_build_budget()
    dest = args.out / str(args.ticks)
    for seed in args.seeds:
        for arm in args.arms:
            source = (ROOT / "crates/beast-market/scenarios/v11.toml").read_text()
            source = re.sub(r"(?m)^seed = \d+$", f"seed = {seed}", source)
            source = re.sub(r"(?m)^ticks = \d+$", f"ticks = {args.ticks}", source)
            share = dict(v10=0, uniform=0, counter=0, shopping=50, mixed=50, all=100)[arm]
            source = source.replace("equipment_planner_percent = 100", f"equipment_planner_percent = {share}")
            if arm == "shopping":
                source = source.replace("equipment_planner_percent = 50", "equipment_planner_percent = 50\nactive_campaign = false")
            if arm in ("v10", "uniform"):
                source = source.replace("mouse_counter_chance = 0.75", "mouse_counter_chance = 0.60")
            if arm == "v10":
                source = source.replace("uniform_matchups = true", "uniform_matchups = false")
            directory = dest / f"{seed}-{arm}"
            if args.observe_only:
                seconds = float(next(rows(directory, "market.csv"))["seconds"])
                config = json.loads((directory / "summary.json").read_text())["config"]
                assert config["seed"] == seed and config["ticks"] == args.ticks
                assert config.get("equipment_planner_percent", 0) == share
                assert config.get("active_campaign", True) == (arm != "shopping")
                assert config["championship"].get("mouse_counter_chance", 0.60) == (0.60 if arm in ("v10", "uniform") else 0.75)
            else:
                directory.mkdir(exist_ok=True, parents=True)
                scenario = directory / "scenario.toml"
                scenario.write_text(source, encoding="utf-8")
                start = time.perf_counter()
                subprocess.run([args.exe, "--audit", scenario, "--out", directory], check=True)
                seconds = round(time.perf_counter()-start, 2)
            t, groups, arena = observe(directory, seed, arm, seconds)
            write(directory / "market.csv", [t])
            write(directory / "cohorts.csv", groups)
            write(directory / "arena.csv", arena)
            print(seed, arm, t, flush=True)
    for name in ("market", "cohorts", "arena"):
        records = []
        for directory in sorted(dest.glob("*-*")):
            if (directory / f"{name}.csv").is_file():
                records.extend(rows(directory, f"{name}.csv"))
        write(dest / f"{name}.csv", records)


if __name__ == "__main__":
    main()
