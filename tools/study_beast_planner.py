"""Compare the craft planner with ordinary adaptive bots in the same release season."""
import argparse
import csv
import json
import os
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path

from build_release import windows_build_budget

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release" / ("beast-market.exe" if os.name == "nt" else "beast-market")
SCENARIO = ROOT / "crates/beast-market/scenarios/v6.toml"
OUT = ROOT / "runs/beast-planner"


def schedules(stage):
    if stage == "dev":
        return [(67101, 120), (67102, 120), (67111, 2400)]
    if stage == "minority":
        return [(i, 120) for i in range(67301, 67304)] + [(67311, 2400), (67312, 2400)]
    return [(i, 120) for i in range(67201, 67207)] + [(i, 2400) for i in range(67211, 67214)]


def read_groups(run):
    report = json.loads((run / "summary.json").read_text())
    cfg = report["config"]
    with (run / "accounts.csv").open() as f:
        accounts = list(csv.DictReader(f))
    with (run / "valuations.csv").open() as f:
        thin = {r["asset"] for r in csv.DictReader(f) if r["method"] == "discounted_material"}
    fallback = Counter()
    with (run / "holdings.csv").open() as f:
        for r in csv.DictReader(f):
            if r["asset"] in thin:
                fallback[int(r["account"])] += int(r["value_cents"])
    assert len(accounts) == cfg["players"]
    assert len({r["opening_cents"] for r in accounts}) == 1
    assert sum(int(r["cash_cents"]) for r in accounts) + report["treasury_cents"] == (
        report["initial_cash_with_treasury_cents"] + report["ledger"]["minted_cash_cents"]
    )
    results = []
    for policy in ("use_value", "craft_planner"):
        group = [r for r in accounts if r["strategy"] == policy]
        planner_count = cfg["players"] * cfg["planner_percent"] // 100
        assert len(group) == (planner_count if policy == "craft_planner" else cfg["players"] - planner_count)
        result = dict(policy=policy, players=len(group))
        for k in ("assets_cents", "cash_cents", "inventory_cents", "prize_cents", "upgrades", "forges", "starts"):
            divisor = 100 if k.endswith("_cents") else 1
            result[k.removesuffix("_cents")] = statistics.mean(int(r[k]) for r in group) / divisor
        result["median_assets"] = statistics.median(int(r["assets_cents"]) for r in group) / 100
        result["without_thin"] = result["assets"] - statistics.mean(fallback[int(r["account"])] for r in group) / 100
        result["top_quarter_share"] = sum(int(r["rank"]) <= cfg["players"] // 4 for r in group) / (cfg["players"] // 4)
        result["net_trade_cash"] = (result["cash"] - cfg["opening_cash_cents"] / 100 - result["prize"]
                                    + cfg["upgrade_fee_cents"] / 100 * (result["upgrades"] + result["forges"]))
        results.append(result)
    return results, {int(r["account"]) for r in accounts if r["strategy"] == "craft_planner"}


def paired_results(rows):
    """Each seed gets one vote after exchanging the two cohorts' assignments."""
    metrics = ("assets", "cash", "inventory", "prize", "net_trade_cash", "median_assets",
               "without_thin", "upgrades", "forges", "starts", "top_quarter_share")
    result = []
    for seed in dict.fromkeys(int(r["seed"]) for r in rows):
        runs = [r for r in rows if int(r["seed"]) == seed]
        assert len(runs) == 4
        planner = [r for r in runs if r["policy"] == "craft_planner"]
        ordinary = [r for r in runs if r["policy"] == "use_value"]
        diff = {k: statistics.mean(float(r[k]) for r in planner) -
                   statistics.mean(float(r[k]) for r in ordinary) for k in metrics}
        result.append(dict(seed=seed, ticks=runs[0]["ticks"], **diff))
    return result


def write_rows(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def scenario_text(source, seed, ticks, percent, mirror):
    settings = {"seed": seed, "ticks": ticks, "planner_percent": percent}
    lines = []
    for line in source.splitlines():
        key = line.partition("=")[0].strip()
        lines.append(f"{key} = {settings[key]}" if key in settings else line)
    lines.append(f"mirror_planners = {str(mirror).lower()}")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("dev", "holdout", "minority"))
    args = parser.parse_args()
    if os.name == "nt":
        windows_build_budget()
    source = SCENARIO.read_text()
    percent = 5 if args.stage == "minority" else 50
    out = OUT / args.stage
    rows = []
    for seed, ticks in schedules(args.stage):
        first_group = None
        for mirror in (False, True):
            run = out / f"{ticks}-{seed}-{int(mirror)}"
            run.mkdir(parents=True, exist_ok=True)
            path = run / "scenario.toml"
            path.write_text(scenario_text(source, seed, ticks, percent, mirror))
            start = time.perf_counter()
            subprocess.run([BIN, "--audit", path, "--out", run], check=True,
                           stdout=subprocess.DEVNULL)
            seconds = time.perf_counter() - start
            metrics, group = read_groups(run)
            if mirror:
                assert group.isdisjoint(first_group)
            else:
                first_group = group
            rows.extend(dict(seed=seed, ticks=ticks, mirror=int(mirror), seconds=seconds, **m) for m in metrics)
            print(ticks, seed, int(mirror), "planner minus ordinary",
                  {k: round(metrics[1][k] - metrics[0][k], 2)
                   for k in ("assets", "cash", "without_thin", "upgrades")}, flush=True)
            write_rows(out / "groups.csv", rows)
    write_rows(out / "paired.csv", paired_results(rows))


if __name__ == "__main__":
    main()
