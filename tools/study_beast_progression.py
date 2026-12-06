"""Compare the equipment curve and bot policy in matched championship seasons."""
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

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "target/release" / ("beast-market.exe" if os.name == "nt" else "beast-market")
ARMS = ("v8", "curve", "progression")


def rows(directory, filename):
    with (directory / filename).open(encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def summarize(directory):
    report = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    ledger = report["ledger"]
    assert ledger["staked_cents"] == ledger["distributed_stakes"]
    assert ledger["produced_units"] == ledger["extracted_units"]
    accounts = list(rows(directory, "accounts.csv"))
    highest = [0] * len(accounts)
    binds = list(rows(directory, "permanent.csv"))
    for r in binds:
        account = int(r["account"])
        highest[account] = max(highest[account], int(r["level"]))
    for r in rows(directory, "holdings.csv"):
        found = re.search(r"-L(\d+)-D", r["asset"])
        if found:
            account = int(r["account"])
            highest[account] = max(highest[account], int(found[1]))
    result = dict(tables=ledger["tables"], trades=report["trades"], upgrades=report["upgrades"],
                  highest_mean=round(statistics.mean(highest), 3), highest_max=max(highest),
                  binds=len(binds), used_binds=sum(int(r["starts"]) > 0 for r in binds),
                  permanent_starts=sum(int(r["starts"]) for r in binds), audits=ledger["audits"])
    for policy in ("all", "project"):
        selected = [r for r in rows(directory, "routes.csv") if r["policy"] == policy]
        for key in ("cheap_bought", "used_base", "fielded", "first_species"):
            result[f"{policy}_{key}"] = sum(int(r[key]) for r in selected)
        result[f"{policy}_buyers"] = len(selected)
        result[f"{policy}_players"] = sum(int(r["fielded"]) > 0 for r in selected)
    ticks = report["config"]["ticks"]
    last = Counter()
    for r in rows(directory, "trades.csv"):
        if int(r["tick"]) >= 3*ticks//4 and r["asset"].endswith("-L0-D4"):
            last[int(r["price_cents"])] += int(r["qty"])
    cumulative = 0
    result["late_base_median_cents"] = None
    for cents, qty in sorted(last.items()):
        cumulative += qty
        if 2*cumulative >= last.total():
            result["late_base_median_cents"] = cents
            break
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks", type=int, default=2400)
    parser.add_argument("--seeds", nargs="+", type=int, default=[81101, 81102, 81103])
    parser.add_argument("--arms", choices=ARMS, nargs="+", default=ARMS)
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-progression")
    args = parser.parse_args()
    dest = args.out.resolve() / str(args.ticks)
    dest.mkdir(exist_ok=True, parents=True)
    filename = "comparison.csv" if set(args.arms) == set(ARMS) else "comparison-" + "-".join(args.arms) + ".csv"
    with (dest / filename).open("w", encoding="utf-8", newline="") as stream:
        writer = None
        for seed in args.seeds:
            for arm in args.arms:
                directory = dest / f"{seed}-{arm}"
                directory.mkdir(exist_ok=True)
                version = "v8" if arm == "v8" else "v9"
                source = (ROOT / f"crates/beast-market/scenarios/{version}.toml").read_text()
                source = re.sub(r"(?m)^ticks = \d+$", f"ticks = {args.ticks}", source)
                source = re.sub(r"(?m)^seed = \d+$", f"seed = {seed}", source)
                if arm == "curve":
                    source = source.replace("plan_progression = true", "plan_progression = false")
                scenario = directory / "scenario.toml"
                scenario.write_text(source, encoding="utf-8")
                start = time.perf_counter()
                subprocess.run([EXE, "--audit", scenario, "--out", directory], check=True)
                seconds = round(time.perf_counter()-start, 2)
                result = dict(seed=seed, arm=arm, seconds=seconds, **summarize(directory))
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=list(result))
                    writer.writeheader()
                writer.writerow(result)
                stream.flush()
                print(seed, arm, seconds, result["project_fielded"], flush=True)


if __name__ == "__main__":
    main()
