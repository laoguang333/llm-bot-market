"""Out-of-sample test of pacing on thin bids versus unconstrained defensive sales.

All policies retain the same valuation, clock and mandatory exit schedule.
A separate switch changes the quote learning of the two public quoting roles.
"""

import argparse
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median

from dividend_cycle_economy import pct
from dividend_cycle_events import aggregate, study
from dividend_cycle_prices import drawdown
from dividend_five_check import load_run, matched, read, require
from dividend_five_report import csv_file, proof
from dividend_lab import DEFAULT, ROOT, digest

SEEDS = (556204, *range(608101, 608111))
ARMS = ("base", "paced", "learn", "pacelearn")


def jobs(seeds):
    for seed in seeds:
        for arm in ARMS:
            flags = [
                "--five",
                "--threads",
                "1",
                "--learners",
                "4000",
                "--ticks",
                "6000",
                "--seed",
                str(seed),
                "--balances",
                "--audit",
                "--defense-study",
            ]
            if "learn" in arm:
                flags += ["--learn-quotes", "both"]
            if arm.startswith("pace"):
                flags += ["--pace-sales"]
            yield f"{seed}-{arm}", flags


def run(exe, workers, out, seeds):
    import subprocess
    import time

    cap = os.cpu_count() or 1
    require(
        1 <= workers <= (max(1, cap // 2) if os.name == "nt" else cap), "CPU budget"
    )
    plan = dict(jobs(seeds))
    require(len(plan) == len(seeds) * len(ARMS), "duplicate seeds")
    out = out.resolve()
    out.mkdir(parents=True)
    meta = {
        "seeds": seeds,
        "exe_sha256": digest(exe),
        "scenario_sha256": digest(ROOT / "scenarios/dividend-five.toml"),
        "workers": workers,
        "commands": plan,
    }
    (out / "manifest.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n"
    )

    def execute(name):
        start = time.monotonic()
        subprocess.run(
            [exe.resolve(), *plan[name], "--out", out / name], cwd=ROOT, check=True
        )
        summary = read(out / name / "summary.json")
        print(
            name,
            "trades",
            summary["trades"],
            "exits",
            summary["roster"]["exits"],
            flush=True,
        )
        return name, time.monotonic() - start

    with ThreadPoolExecutor(max_workers=workers) as pool:
        wall = dict(pool.map(execute, plan))
    (out / "wall.json").write_text(
        json.dumps(wall, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def reduction(file, j, people):
    """Measure inventory using *entry* marks, so a crash cannot count as a sale."""
    require(j["defense_horizons"] == [30, 90], "unknown horizons")
    book = defaultdict(Counter)
    events = Counter()
    latest = {}
    with file.open(encoding="utf8") as f:
        for line in f:
            e = json.loads(line)
            i, t, g, name = e["account"], e["tick"], e["generation"], e["role"]
            require(
                people[i]["group"] == name and 0 <= t < j["ticks"], "defense identity"
            )
            require(
                latest.get(i, -1) < t
                and 0 <= g <= people[i]["policy"]["tenure"]["generation"],
                "risk timing",
            )
            latest[i] = t
            events[i, g] += 1
            require(e["risk_event"] == events[i, g], "risk count")
            require(
                min(e["marks"]) > 0 and min(e["initial"]) >= 0,
                "invalid initial position",
            )

            def value(v, marks=e["marks"]):
                return sum(q * p for q, p in zip(v, marks, strict=True))

            initial = value(e["initial"])
            for gap, snap in zip(j["defense_horizons"], e["later"], strict=True):
                require(
                    (snap is None) == (t + gap >= j["ticks"]), "follow-up censoring"
                )
                if snap is None:
                    continue
                require(
                    snap["tick"] == t + gap
                    and snap["generation"] == g
                    and min(snap["shares"]) >= 0,
                    "mismatched follow-up",
                )
                ongoing = snap["phase"] == "trading"
                end = value(snap["shares"])
                for key in (
                    name,
                    "public" if not people[i]["eligible"] else "private",
                    "all",
                ):
                    stats = book[key, gap]
                    stats["count"] += 1
                    stats["ongoing"] += int(ongoing)
                    stats["start"] += initial
                    stats["end"] += end
                    stats["reduced"] += int(end < initial)
                    stats["trading_start"] += initial * ongoing
                    stats["trading_end"] += end * ongoing
    for p in people:
        if "policy" in p:
            gen = p["policy"]["tenure"]["generation"]
            require(
                events[p["id"], gen] == p["policy"]["risk_events"],
                "unobserved risk episode",
            )

    def removed(a, b):
        return pct(a - b, a)

    table = [
        {
            "role": name,
            "delay": gap,
            "episodes": s["count"],
            "ongoing": s["ongoing"],
            "initial_yuan": s["start"] / 100,
            "residual_yuan": s["end"] / 100,
            "reduced_pct": pct(s["reduced"], s["count"]),
            "trim_pct": removed(s["start"], s["end"]),
            "trading_trim_pct": removed(s["trading_start"], s["trading_end"]),
        }
        for (name, gap), s in sorted(book.items())
    ]
    return sum(events.values()), table


def analyze(directory, flags, cache):
    j, path, bars, people, log, levels, _, _ = load_run(directory)
    require(
        j["threads"] == 1
        and j["ticks"] == 6000
        and j["audited_account_ticks"] == j["ticks"] * j["accounts"],
        "audit",
    )
    matched(cache, "current", people, bars)
    files = proof(directory, j, flags)
    files["defense.jsonl"] = digest(directory / "defense.jsonl")
    n, episodes = reduction(directory / "defense.jsonl", j, people)
    crashes, counts = study(j, bars, levels)
    exits = {
        (e["account"], e["generation"]): e["tick"]
        for e in log["events"]
        if e["kind"] == "stop"
    }
    closed = [e for e in log["events"] if e["kind"] == "exit"]
    duration = [e["tick"] - exits[e["account"], e["generation"]] for e in closed]
    paced = sum(e.get("paced_sells", 0) for e in closed) + sum(
        p["policy"].get("paced_sells", 0)
        for p in people
        if "policy" in p and p["policy"]["tenure"]["state"] != "vacant"
    )
    require(bool(paced) == ("--pace-sales" in flags), "unexpected or inactive policy")
    dd = [
        drawdown(b, opening)["drawdown_pct"]
        for b, opening in zip(bars, path["opening"], strict=True)
    ]
    result = {
        "trades": j["trades"],
        "exits": len(closed),
        "min_trading": j["roster"]["min_trading"],
        "risk_episodes": n,
        "paced": paced,
        "mean_dd": mean(dd),
        "worst_dd": max(dd),
        "s5_dd": dd[4],
        "mean_exit_ticks": mean(duration) if duration else None,
        "p50_exit_ticks": median(duration) if duration else None,
        "depth": mean(s["mean_thinner_depth"] for s in j["stocks"]),
        "spread": mean(s["mean_spread_cents"] for s in j["stocks"]),
        "two_sided_pct": 100
        * mean(s["two_sided"] / s["book_samples"] for s in j["stocks"]),
        "rejects": sum(g["rejects"] for g in j["groups"].values()),
        "liquidations": sum(g["liquidations"] for g in j["groups"].values()),
        **aggregate(counts),
    }
    for key in ["all", "shield", "rotation", "trend", "flow", "private", "public"]:
        for gap in (30, 90):
            v = next(
                (a for a in episodes if a["role"] == key and a["delay"] == gap), {}
            )
            result[f"{key}_trim_{gap}"] = v.get("trim_pct")
    return result, files, episodes, crashes


def paired(markets):
    """A fresh seed, not a selloff or an individual episode, is one replicate."""
    panel = {(r["seed"], r["arm"]): r for r in markets}
    rows = []
    groups = sorted({r["development"] for r in markets})
    for dev in groups:
        seeds = sorted({r["seed"] for r in markets if r["development"] == dev})
        for left, right in (("base", "paced"), ("learn", "pacelearn")):
            contrasts = [(panel[s, left], panel[s, right]) for s in seeds]
            for field in (
                "events",
                "per_100k",
                "n_recovered",
                "mean_dd",
                "worst_dd",
                "s5_dd",
                "all_trim_30",
                "all_trim_90",
                "private_trim_90",
                "public_trim_90",
                "risk_episodes",
                "mean_exit_ticks",
                "exits",
                "depth",
                "spread",
                "two_sided_pct",
                "trades",
            ):
                points = [
                    (a[field], b[field])
                    for a, b in contrasts
                    if a[field] is not None and b[field] is not None
                ]
                if not points:
                    continue
                differences = [b - a for a, b in points]
                rows.append(
                    {
                        "development": dev,
                        "control": left,
                        "treatment": right,
                        "metric": field,
                        "n": len(points),
                        "control_mean": mean(a for a, b in points),
                        "paced_mean": mean(b for a, b in points),
                        "change": mean(differences),
                        "median_change": median(differences),
                        "decreased": sum(d < 0 for d in differences),
                        "equal": sum(d == 0 for d in differences),
                        "increased": sum(d > 0 for d in differences),
                        "min_change": min(differences),
                        "max_change": max(differences),
                    }
                )
    return rows


def summarize(src, out):
    meta = read(src / "manifest.json")
    require(meta["commands"] == dict(jobs(meta["seeds"])), "experiment identity")
    evidence, markets, actions, events = {}, {}, [], []
    for seed in meta["seeds"]:
        common = {}
        for arm in ARMS:
            name = f"{seed}-{arm}"
            row, files, episodes, falls = analyze(
                src / name, meta["commands"][name], common
            )
            info = {"seed": seed, "arm": arm, "development": int(seed == 556204)}
            markets[name] = {**info, **row}
            evidence[name] = files
            actions.extend({**info, **r} for r in episodes)
            events.extend({**info, **r} for r in falls)
            print(
                name, round(row["worst_dd"], 2), row["events"], row["paced"], flush=True
            )
    out.mkdir(parents=True)
    csv_file(out / "markets.csv", list(markets.values()))
    csv_file(out / "paired.csv", paired(list(markets.values())))
    csv_file(out / "exposure.csv", actions)
    csv_file(out / "selloffs.csv", events)
    for stem, data in [("manifest", meta), ("checksums", evidence)]:
        (out / (stem + ".json")).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf8", newline="\n"
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--exe", type=Path, default=DEFAULT)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--seeds", nargs="+", type=int, default=SEEDS)
    p.add_argument("--report", type=Path)
    args = p.parse_args()
    if args.report:
        summarize(args.report, args.out)
    else:
        run(args.exe, args.workers, args.out, args.seeds)
