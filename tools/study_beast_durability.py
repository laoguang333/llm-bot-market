"""Matched championship seasons for graded durability and pre-entry procurement."""
import argparse
import json
import os
import re
import statistics
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from study_beast_matchups import write
from study_beast_progression import EXE, ROOT, rows
from study_beast_units import median


ARMS = {
    "original": (False, 0),
    "durability": (True, 0),
    "procurement": (False, 100),
    "both": (True, 100),
    "mixed": (True, 50),
}


def observe(folder, seed, arm):
    report = json.loads((folder / "summary.json").read_bytes())
    cfg, ledger = report["config"], report["ledger"]
    assert ledger["audits"] == cfg["ticks"] + 2
    assert ledger["produced_units"] == ledger["extracted_units"]
    assert ledger["staked_cents"] == ledger["distributed_stakes"]
    assert (cfg.get("graded_durability", False), cfg.get("procurement_percent", 0)) == ARMS[arm]
    accounts = list(rows(folder, "accounts.csv"))
    assert sum(a["procurement"] == "true" for a in accounts) == cfg["players"] * ARMS[arm][1] // 100
    assert sum(int(a["bound_crowns"]) for a in accounts) == ledger["tables"]
    cohorts = []
    for policy in ("true", "false"):
        for goal in ("true", "false"):
            group = [a for a in accounts if a["procurement"] == policy and a["crown_seeker"] == goal]
            if group:
                cohorts.append(dict(seed=seed, arm=arm, procurement=policy, crown_goal=goal, players=len(group),
                                    crowns=statistics.mean(int(a["bound_crowns"]) for a in group),
                                    starts=statistics.mean(int(a["starts"]) for a in group),
                                    assets_yuan=statistics.mean(int(a["assets_cents"]) for a in group)/100,
                                    median_assets_yuan=statistics.median(int(a["assets_cents"]) for a in group)/100))
    grades, ordinary, seats = Counter(), Counter(), Counter()
    with (folder / "events.jsonl").open("rb") as events:
        for line in events:
            if b'"event":"upgrade"' in line:
                g = json.loads(line)["main"]
                grades[g["level"]+1] += 1
            elif b'"event":"open"' in line:
                for _, entry in json.loads(line)["entries"]:
                    g = entry["gear"]
                    if isinstance(g, dict):
                        assert 0 < g["durability"] <= 4 + (g["level"] if ARMS[arm][0] else 0)
                        seats[g["level"]] += 1
                        if not entry["permanent"]:
                            ordinary[g["level"]] += 1
    prices = Counter()
    with (folder / "trades.csv").open("rb") as trades:
        for line in trades:
            if b"-L0-D4," in line:
                tick, _, price, qty, _ = line.split(b",", 4)
                if int(tick) >= cfg["ticks"] - 600:
                    prices[int(price)] += int(qty)
    flows = list(rows(folder, "routes-by-kind.csv"))
    routes = [r for r in flows if r["policy"] == "project"]
    all_buys = [r for r in flows if r["policy"] == "all"]
    return dict(seed=seed, arm=arm, ticks=cfg["ticks"], tables=ledger["tables"], trades=report["trades"],
                grade6_created=grades[6], grade6_ordinary_starts=ordinary[6], grade7_created=grades[7],
                grade8plus_created=sum(n for g,n in grades.items() if g>=8), peak_played=max(seats, default=0),
                grade7plus_starts=sum(n for g,n in seats.items() if g>=7),
                project_cheap_bought=sum(int(r["bought"]) for r in routes),
                project_cheap_used=sum(int(r["used"]) for r in routes),
                project_items_fielded=sum(int(r["fielded"]) for r in routes),
                all_cheap_bought=sum(int(r["bought"]) for r in all_buys),
                all_cheap_used=sum(int(r["used"]) for r in all_buys),
                all_cheap_fielded=sum(int(r["fielded"]) for r in all_buys),
                partial_buys=sum(int(a["partial_purchases"]) for a in accounts),
                finished_buys=sum(int(a["match_buys"]) for a in accounts),
                finished_uses=sum(int(a["match_uses"]) for a in accounts),
                late_base_median_cents=median(prices), late_base_qty=prices.total()), cohorts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=[81101, 81102, 81103])
    parser.add_argument("--ticks", type=int, default=2400)
    parser.add_argument("--upgrade-fee-cents", type=int, default=2500)
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT/"runs/beast-durability-v12")
    args = parser.parse_args()
    workers = max(1, args.workers)
    if os.name == "nt":
        from build_release import windows_build_budget
        workers = min(workers, windows_build_budget())
    template = (ROOT/"crates/beast-market/scenarios/v12.toml").read_text()
    def run(case):
        seed, arm = case
        folder = args.out / f"{seed}-{arm}"
        if not args.observe_only:
            folder.mkdir(parents=True, exist_ok=True)
            durable, share = ARMS[arm]
            text = template.replace("graded_durability = true", f"graded_durability = {str(durable).lower()}")
            text = text.replace("procurement_percent = 100", f"procurement_percent = {share}")
            text = re.sub(r"(?m)^ticks = \d+$", f"ticks = {args.ticks}", text)
            text = re.sub(r"(?m)^upgrade_fee_cents = \d+$", f"upgrade_fee_cents = {args.upgrade_fee_cents}", text)
            text = re.sub(r"(?m)^seed = \d+$", f"seed = {seed}", text)
            path = folder/"scenario.toml"
            path.write_text(text, encoding="utf-8")
            subprocess.run([EXE, "--audit", path, "--out", folder], check=True)
        result, cohorts = observe(folder, seed, arm)
        assert result["ticks"] == args.ticks
        assert json.loads((folder/"summary.json").read_bytes())["config"]["upgrade_fee_cents"] == args.upgrade_fee_cents
        write(folder/"market.csv", [result])
        write(folder/"cohorts.csv", cohorts)
        print(seed, arm, "verified", flush=True)
        return result, cohorts
    cases = [(seed, arm) for seed in args.seeds for arm in args.arms]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run, cases))
    write(args.out/"market.csv", [r for r,_ in results])
    write(args.out/"cohorts.csv", [group for _, groups in results for group in groups])


if __name__ == "__main__":
    main()
