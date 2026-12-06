"""Compare v14 wind switches with the same schedule and zero combat bonus."""
import argparse
import csv
import json
import math
import os
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean, median, quantiles

import duckdb

from build_release import windows_build_budget
from study_beast_progression import EXE, ROOT
from study_beast_units import KINDS

OUT = ROOT / "runs/beast-wind-v14"
SEEDS = (81101, 81102, 81103, 91201, 91202)
CYCLE = ("Tiger", "Lion", "Leopard", "Mouse", "Elephant")
PHASES = range(-8, 24, 4)


def source(seed):
    parent = "beast-dealers" if seed in SEEDS[:3] else "beast-dealers-holdout"
    return ROOT / "runs" / parent / f"{seed}-dealers"


def run_control(task):
    out, seed = task
    path = out / f"{seed}-calm"
    path.mkdir(exist_ok=True, parents=True)
    scenario = (source(seed) / "scenario.toml").read_text()
    assert scenario.count("wind_bonus = 0.5") == 1
    cfg = path / "scenario.toml"
    cfg.write_text(scenario.replace("wind_bonus = 0.5", "wind_bonus = 0.0"), encoding="utf-8")
    subprocess.run([EXE, "--audit", cfg, "--out", path], check=True)


def write(path, data):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=data[0])
        writer.writeheader()
        writer.writerows(data)


def read_bars(task):
    folder, dest = task
    summary = json.loads((folder / "summary.json").read_bytes())
    cfg = summary["config"]
    width = cfg["championship"]["wind_ticks"]
    assert width == 24 and summary["ledger"]["audits"] == cfg["ticks"] + 2
    seats, permanent, total = Counter(), Counter(), Counter()
    with (folder / "events.jsonl").open("rb") as events:
        for line in events:
            if b'"event":"open"' in line:
                table = json.loads(line)
                t = table["tick"]
                assert table["wind"] == CYCLE[t // width % 5]
                total[t] += len(table["players"])
                for _, entry in table["entries"]:
                    gear = entry["gear"]
                    if gear:
                        seats[t, gear["kind"]] += 1
                        permanent[t, gear["kind"]] += entry["permanent"]
    # season.rs stably sorts the tape by tick. CSV ordinality retains fill order
    # within each book, even when many counterparties match in the same tick.
    with duckdb.connect(config={"threads": 1}) as db:
        records = db.execute("""
            select tick, asset, arg_min(price_cents, ordinality), max(price_cents),
                   min(price_cents), arg_max(price_cents, ordinality), sum(qty),
                   sum(qty * price_cents), count(*)
            from read_csv(?, parallel=false) with ordinality group by tick, asset
            """, [str(folder / "trades.csv")]).fetchall()
    quotes = {(t, asset): values for t, asset, *values in records}
    assert {s for _, s in quotes} == {f"{k}-L0-D8" for k in KINDS}
    with (folder/"books.csv").open(encoding="utf-8") as f:
        books = {(int(r["tick"]), r["asset"]): (int(r["best_bid"]), int(r["best_ask"]))
                 for r in csv.DictReader(f)}
    data = []
    for t in range(cfg["ticks"]):
        for kind in KINDS:
            o, h, l, c, units, amount, fills = quotes.get((t, f"{kind}-L0-D8"), (None,)*4 + (0,)*3)
            bid, ask = books.get((t, f"{kind}-L0-D8"), (0, 0))
            data.append(dict(tick=t, kind=kind, open_cents=o, high_cents=h, low_cents=l,
                             close_cents=c, units=units, amount_cents=amount, fills=fills,
                             seats=seats[t, kind], permanent_seats=permanent[t, kind],
                             all_seats=total[t], bid_cents=bid, ask_cents=ask))
    assert sum(r["fills"] for r in data) == summary["trades"]
    assert sum(total.values()) == 8 * summary["ledger"]["tables"]
    write(dest, data)


def metrics(path, cfg, seed, arm):
    with path.open(encoding="utf-8") as f:
        bars = {(int(r["tick"]), r["kind"]): r for r in csv.DictReader(f)}

    def window(t):
        result = {}
        for k in CYCLE:
            rows = [bars[i, k] for i in range(t, t+4)]
            units, amount, seats, all_seats, permanent = (sum(int(r[col]) for r in rows)
                for col in ("units", "amount_cents", "seats", "all_seats", "permanent_seats"))
            result[k] = (amount/units if units else None, units, seats, all_seats, permanent)
        return result

    result = []
    end = cfg["ticks"] - cfg["lock_ticks"]
    for switch in range(24, end - 24 + 1, 24):
        if switch - 8 < 240 or switch - 8 < cfg["ticks"] // 2 <= switch + 23:
            continue
        new, old = CYCLE[switch//24 % 5], CYCLE[(switch//24-1) % 5]
        peers = set(CYCLE) - {new, old}
        base = window(switch-4)
        for phase in PHASES:
            current = window(switch + phase)
            changes = {k: math.log(current[k][0] / base[k][0]) for k in CYCLE
                       if current[k][0] and base[k][0]}
            if not peers.issubset(changes):
                continue
            benchmark = mean(changes[k] for k in sorted(peers))
            for role, kind in (("incoming", new), ("outgoing", old)):
                if kind in changes:
                    _, units, seats, all_seats, permanent = current[kind]
                    # One piece at each observed touch. A window ending before
                    # the signal has no forward trading return.
                    ask = int(bars[switch-1, kind]["ask_cents"])
                    bid = int(bars[switch+phase+3, kind]["bid_cents"])
                    net = None
                    if phase >= 0 and bid and ask:
                        net = 100*((bid-(bid+4999)//5000)/(ask+(ask+4999)//5000) - 1)
                    result.append(dict(seed=seed, arm=arm, switch=switch, phase=phase, role=role,
                        kind=kind, log_return=changes[kind], relative=changes[kind]-benchmark,
                        units=units, all_units=sum(v[1] for v in current.values()),
                        seats=seats, all_seats=all_seats, permanent_seats=permanent, one_piece_net_pct=net))
    return result


def pct(log_change):
    return 100 * math.expm1(log_change)


def summarize(events):
    runs = {(r["arm"], r["seed"], r["switch"], r["role"], r["phase"]): r for r in events}
    summary = []
    for role in ("incoming", "outgoing"):
        for phase in PHASES:
            pairs = [(v, runs["calm", seed, sw, rl, ph])
                     for (arm, seed, sw, rl, ph), v in runs.items()
                     if arm == "wind" and rl == role and ph == phase
                     and ("calm", seed, sw, rl, ph) in runs]
            for group in ("all", *SEEDS):
                sample = [(w, c) for w, c in pairs if group == "all" or w["seed"] == group]
                wind, calm = zip(*sample)
                values = [r["relative"] for r in wind]
                delta = [w["relative"] - c["relative"] for w, c in sample]
                lo, _, hi = quantiles(values, n=4, method="inclusive")
                row = dict(role=role, phase=phase, seed=group, n=len(sample),
                           raw_pct=pct(median(r["log_return"] for r in wind)),
                           rel_pct=pct(median(values)), rel_q25=pct(lo), rel_q75=pct(hi),
                           outperform_pct=100*sum(v>0 for v in values)/len(values),
                           calm_rel_pct=pct(median(r["relative"] for r in calm)),
                           paired_effect_pct=pct(median(delta)))
                for name, rows in (("wind", wind), ("calm", calm)):
                    for key in ("seats", "units"):
                        row[f"{name}_{key}_pct"] = 100*sum(r[key] for r in rows)/sum(r[f"all_{key}"] for r in rows)
                    row[f"{name}_permanent_seats_pct"] = 100*sum(r["permanent_seats"] for r in rows)/sum(r["all_seats"] for r in rows)
                    returns = [r["one_piece_net_pct"] for r in rows if r["one_piece_net_pct"] is not None]
                    row[f"{name}_touch_n"] = len(returns)
                    row[f"{name}_touch_net_pct"] = median(returns) if returns else None
                    row[f"{name}_touch_win_pct"] = 100*sum(v>0 for v in returns)/len(returns) if returns else None
                summary.append(row)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--run-controls", action="store_true")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    jobs = min(args.jobs, budget)
    args.out.mkdir(exist_ok=True, parents=True)
    with ProcessPoolExecutor(jobs) as pool:
        if args.run_controls:
            subprocess.run(["cargo","build","--release","-p","beast-market","-j",str(budget)],cwd=ROOT,check=True)
            list(pool.map(run_control, [(args.out, s) for s in SEEDS]))
        tasks = []
        configs = {}
        for seed in SEEDS:
            for arm, folder in (("wind", source(seed)), ("calm", args.out/f"{seed}-calm")):
                cfg = json.loads((folder/"summary.json").read_bytes())["config"]
                configs[seed, arm] = cfg
                tasks.append((folder, args.out/f"{seed}-{arm}-ticks.csv"))
            wind, calm = (configs[seed, a] for a in ("wind","calm"))
            assert wind["championship"]["wind_bonus"] == 0.5 and calm["championship"]["wind_bonus"] == 0
            assert wind == {**calm, "championship": {**calm["championship"], "wind_bonus": 0.5}}
        list(pool.map(read_bars, tasks))
    events = [r for (seed, arm), cfg in configs.items()
              for r in metrics(args.out/f"{seed}-{arm}-ticks.csv", cfg, seed, arm)]
    write(args.out/"wind-events.csv", events)
    write(args.out/"wind-summary.csv", summarize(events))


if __name__ == "__main__":
    main()
