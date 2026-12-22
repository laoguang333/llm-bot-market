"""Reduce private-dividend runs to reproducible research tables and a standalone chart."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from itertools import product
from pathlib import Path
from statistics import mean, median

from dividend_lab import HOLDOUT, SEEDS, digest, jobs, validate


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def learning(folder):
    # Preserve the distinction between center > 0 and one realized payment > 0.
    timeline = defaultdict(lambda: [0] * 6)
    visibility = defaultdict(lambda: [0] * 3)
    with (folder / "learning.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            t, s, held, n = (int(row[k]) for k in ("tick", "stock_index", "held", "n"))
            c = row["cohort"]
            if t >= 100:
                v = visibility[held]
                v[0] += n
                v[1] += float(row["sum_abs_signal_error"])
                v[2] += float(row["sum_abs_error"])
            if s > 1:
                continue
            for label in (c, "all"):
                r = timeline[(s, label, t)]
                for i, k in enumerate(
                    (
                        "n",
                        "positive",
                        "expects_positive",
                        "wrong_sign",
                        "sum_center",
                        "sum_estimate",
                    )
                ):
                    r[i] += float(row[k])
    trace = {}
    for (s, label, t), (n, p, e, w, center, estimate) in sorted(timeline.items()):
        trace.setdefault(f"S{s + 1}-{label}", []).append(
            [
                t,
                round(p / n, 5),
                round(e / n, 5),
                round(w / n, 5),
                round(center / n, 3),
                round(estimate / n, 3),
            ]
        )
    return trace, {
        str(h): {"count": n, "signal_mae": err / n, "estimate_mae": est / n}
        for h, (n, err, est) in visibility.items()
    }


def evaluate(folder, job):
    d = read(folder / "summary.json")
    validate(
        folder,
        d["earners"],
        job["name"].startswith("audit")
        or (job["name"] == "smoke" and "learning.csv" in job["hashes"]),
    )
    if any(digest(folder / f) != h for f, h in job["hashes"].items()):
        raise ValueError(f"raw result changed in {folder}")
    b = read(folder / "bars.json")["bars"]
    groups = d["groups"]

    def total(key):
        return sum(g[key] for g in groups.values())

    def excess(g):
        return 100 * (g["marked"] - g["hold_marked"]) / g["start"]

    stats = d["stocks"]
    quarter = d["ticks"] * 3 // 4
    end = [x for series in b for x in series if x["end"] >= quarter]
    if sum(v["trades"] for series in b for v in series) != d["trades"]:
        raise ValueError(f"{folder}: bar trade count")
    for series in b:
        for v in series:
            if sum(
                v[k]
                for k in (
                    "net_early",
                    "net_late",
                    "net_resilient",
                    "net_oracle",
                    "net_chart",
                )
            ):
                raise ValueError(f"{folder}: nonzero group flow")
            if v["trades"]:
                if not (
                    v["low"]
                    <= min(v["open"], v["close"])
                    <= max(v["open"], v["close"])
                    <= v["high"]
                ):
                    raise ValueError("bad trade prices")
            elif any(v[k] is not None for k in ("open", "high", "low", "close")):
                raise ValueError("fake empty bar")
    gain = total("paid") - total("passive_paid")
    seats = d["seats"]
    investor_returns = defaultdict(list)
    # This plan gives 100 shares of each stock to each learner, 500 to each trader.
    final_positions = [[] for _ in stats]
    with (folder / "accounts.jsonl").open(encoding="utf-8") as f:
        for line in f:
            acc = json.loads(line)
            if (
                acc["excess"]
                != acc["cash_change"] + acc["residual_mark"] - acc["passive_dividends"]
            ):
                raise ValueError(f"{folder}: bad account benchmark {acc['id']}")
            learner = acc["group"].startswith("learner_")
            for positions, delta in zip(
                final_positions, acc["inventory_change"], strict=True
            ):
                positions.append((100 if learner else 500) + delta)
            if learner:
                investor_returns[acc["group"]].append(
                    acc["excess"] * 100 / acc["initial"]
                )
    if sum(map(len, investor_returns.values())) != d["earners"]:
        raise ValueError(f"{folder}: unaccounted learning seats")
    for st, positions in zip(stats, final_positions, strict=True):
        if min(positions) < 0 or sum(positions) != st["initial_shares"]:
            raise ValueError(f"{folder}: stock quantity mismatch {st['stock']}")
    out = {
        "variant": d["variant"],
        "seed": d["seed"],
        "ticks": d["ticks"],
        "earners": d["earners"],
        "threads": d["threads"],
        "engine_s": round(d["engine_seconds"], 5),
        "wall_s": round(job["wall"], 5),
        "ring_bytes": d["sample_capacity_bytes"],
        "tape_used_bytes": d.get("tape_used_bytes"),
        "tape_capacity_bytes": d.get("tape_capacity_bytes"),
        "audits": d["audits"],
        "audit_rows": d["audited_account_ticks"],
        "trades": d["trades"],
        "archived_trades": d.get("archived_trades", 0),
        "decisions": total("decisions"),
        "skips": total("skipped"),
        "over_budget": total("over_budget"),
        "rejects": total("rejects"),
        "liquidations": total("liquidations"),
        "bad_debt": total("bad_debt"),
        "late_active_pct": 100 * mean(v["trades"] > 0 for v in end),
        "late_turnover": mean(s["last_quarter_turnover"] for s in stats),
        "turnover": mean(s["turnover"] for s in stats),
        "two_sided_pct": 100
        * sum(s["two_sided"] for s in stats)
        / sum(s["book_samples"] for s in stats),
        "average_depth": mean(s["mean_thinner_depth"] or 0 for s in stats),
        "payout_gain_yuan": gain / 100,
        "fees_yuan": total("fees") / 100,
        "net_yuan": (total("marked") - total("hold_marked")) / 100,
        "tail_imbalance": sum(s["residual_abs_shares"] for s in seats),
        "cash_per_trader_yuan": {
            k: mean(r["cash_change"] for r in seats if r["group"] == k) / 100
            for k in sorted({r["group"] for r in seats})
        },
        "excess_pct": {k: excess(v) for k, v in groups.items()},
        "learner_beat_hold_pct": {
            k: 100 * mean(v > 0 for v in values)
            for k, values in investor_returns.items()
        },
        "learner_median_pct": {
            k: median(values) for k, values in investor_returns.items()
        },
        "hashes": {
            **job["hashes"],
            "summary.json": digest(folder / "summary.json"),
            **(
                {"learning.csv": digest(folder / "learning.csv")}
                if d["audited_account_ticks"]
                else {}
            ),
        },
    }
    if (
        d["ticks"] == 10000
        or d["variant"] in ("base", "instant", "quiet", "fixed", "clear")
    ) and d["threads"] == 1:
        out["stocks"] = []
        for st, series, positions in zip(stats, b, final_positions, strict=True):
            prices = {v["end"]: v["close"] for v in series}
            late_bars = [v for v in series if v["end"] >= quarter]
            late_qty = sum(v["volume"] for v in late_bars)

            def change(t1, t2, prices=prices):
                if prices[t1] and prices[t2]:
                    return round(100 * (prices[t2] / prices[t1] - 1), 5)

            out["stocks"].append(
                {
                    "name": st["stock"],
                    "min_positive": st["min_positive"],
                    "mark_cents": st["mark"],
                    "last_close_cents": next(
                        (v["close"] for v in reversed(series) if v["close"]), None
                    ),
                    "late_floor_volume_min_pct": (
                        100
                        * sum(v["volume"] for v in late_bars if v["high"] == 1)
                        / late_qty
                        if late_qty
                        else None
                    ),
                    "late_floor_volume_max_pct": (
                        100
                        * sum(v["volume"] for v in late_bars if v["low"] == 1)
                        / late_qty
                        if late_qty
                        else None
                    ),
                    "late_varying_bars": sum(v["high"] != v["low"] for v in late_bars),
                    "first_floor_bar_end": next(
                        (v["end"] for v in series if v["low"] == 1), None
                    ),
                    "initial_resilient_end_shares": (d["earners"] // 10) * 100
                    + sum(v["net_resilient"] for v in series),
                    "top_positions_pct": 100
                    * sum(sorted(positions, reverse=True)[: d["earners"] // 10])
                    / st["initial_shares"],
                    "holder_count": sum(q > 0 for q in positions),
                    "effective_holders": st["initial_shares"] ** 2
                    / sum(q * q for q in positions),
                    "final_quarter_positive_pct": 100
                    * mean(
                        v["positive_fraction"] for v in series if v["end"] >= quarter
                    ),
                    "final_quarter_realized_positive_pct": 100
                    * mean(
                        v["positive_sample_fraction"]
                        for v in series
                        if v["end"] >= quarter
                    ),
                    "last_positive": series[-1]["positive_fraction"],
                    "late_active_bars": sum(
                        v["trades"] > 0 for v in series if v["end"] >= quarter
                    ),
                    "longest_empty_bars": st["longest_empty_bars"],
                    "last_trade": st["last_trade_tick"],
                    "late_turnover": st["last_quarter_turnover"],
                    "two_sided_pct": 100 * st["two_sided"] / st["book_samples"],
                    "min_cents": min(
                        (v["low"] for v in series if v["low"]), default=None
                    ),
                    "max_cents": max(
                        (v["high"] for v in series if v["high"]), default=None
                    ),
                    "first100_pct": change(499, 599),
                    "shock_pct": change(499, 1399),
                    "recovery_pct": change(1399, 1999),
                    "net_500_599": [
                        sum(v["net_" + g] for v in series if 500 <= v["end"] <= 599)
                        for g in ("early", "late", "resilient", "oracle", "chart")
                    ],
                }
            )
    return out, b


def reduce_runs(roots):
    results, snapshots, traces, visibility = {}, {}, {}, {}
    sources = {}
    for root in roots:
        manifest = read(root / "manifest.json")
        plan = manifest["plan"]
        expected = list(jobs(plan, audit=manifest.get("audit_controls", True)))
        if [j["name"] for j in manifest["jobs"]] != [j[0] for j in expected]:
            raise ValueError(f"{root}: experiment incomplete")
        sources[plan] = {k: v for k, v in manifest.items() if k != "jobs"}
        for job, (_, seed, arm, threads, n, audit) in zip(
            manifest["jobs"], expected, strict=True
        ):
            name = job["name"]
            if name in results:
                raise ValueError(f"duplicate experiment {name}")
            folder = root / name
            if digest(folder / "input.toml") != manifest["scenario_sha256"]:
                raise ValueError(f"{folder}: changed scenario")
            row, bars = evaluate(folder, job)
            if job.get("observed_peak_working_set_bytes"):
                row["observed_peak_working_set_bytes"] = job[
                    "observed_peak_working_set_bytes"
                ]
            expected_ticks = 10000 if plan in ("long", "exposure", "rotation") else 2000
            if (
                row["seed"],
                row["variant"],
                row["earners"],
                row["ticks"],
                bool(row["audit_rows"]),
            ) != (seed, arm, n, expected_ticks, audit):
                raise ValueError(f"{folder}: plan mismatch")
            if threads == 1 and row["threads"] != threads:
                raise ValueError(
                    f"{folder}: single-worker control ran with multiple workers"
                )
            if (
                job["trades"] != row["trades"]
                or round(job["engine"], 5) != row["engine_s"]
            ):
                raise ValueError(f"{folder}: summary mismatch")
            results[name] = row
            if name.startswith("audit-"):
                trace, signal = learning(folder)
                if name == "audit-base":
                    traces = trace
                visibility[name] = signal
            elif row["seed"] == SEEDS[0] and row["ticks"] == 10000:
                snapshots.setdefault("long", {})[row["variant"]] = [
                    [
                        series[i - 1]["end"],
                        series[i - 1]["close"],
                        sum(v["volume"] for v in series[i - 20 : i]),
                    ]
                    for series in [bars[5]]
                    for i in range(20, len(series) + 1, 20)
                ]
            elif (
                row["seed"] == SEEDS[0] and row["threads"] == 1 and row["ticks"] == 2000
            ):
                if row["variant"] == "base":
                    snapshots["ohlc"] = [
                        [
                            [v[k] for k in ("open", "high", "low", "close", "volume")]
                            + [
                                round(v["positive_fraction"] * 1000),
                                round(v["positive_sample_fraction"] * 1000),
                            ]
                            for v in series
                        ]
                        for series in bars
                    ]
                if row["variant"] in ("instant", "quiet", "clear"):
                    snapshots[row["variant"]] = [
                        [v["close"] for v in series] for series in bars
                    ]
    for a, b in (
        ("clear-samples-73101", "clear-73101"),
        ("seats-base-74601", "swap-74601"),
        ("audit-base", "base-73101"),
        ("audit-equal-view", "equal-view-73101"),
    ):
        if a in results and b in results:
            for filename in ("accounts.jsonl", "bars.json"):
                if results[a]["hashes"][filename] != results[b]["hashes"][filename]:
                    raise ValueError(f"{a} differs from {b} in {filename}")
    return (
        {
            "inputs": sources,
            "groups": aggregate(results),
            "benchmarks": benchmarks(results),
            "runs": results,
            "visibility": visibility,
        },
        snapshots,
        traces,
    )


def aggregate(rows):
    """Keep development, check, and long-run diagnostics independent."""
    data = defaultdict(list)
    for name, row in rows.items():
        if name.startswith("long-"):
            panel = "long"
        elif name.startswith("seats-"):
            panel = "seats"
        elif name == f"{row['variant']}-{row['seed']}":
            panel = "check" if row["seed"] in HOLDOUT else "study"
        else:
            continue
        data[(panel, row["variant"])].append(row)
    out = {}
    for (panel, arm), group in sorted(data.items()):
        table = {"seeds": sorted(g["seed"] for g in group)}
        for k in (
            "late_turnover",
            "late_active_pct",
            "two_sided_pct",
            "payout_gain_yuan",
            "fees_yuan",
            "net_yuan",
        ):
            table[k] = mean(g[k] for g in group)
        table["excess_pct"] = {
            k: mean(g["excess_pct"][k] for g in group) for k in group[0]["excess_pct"]
        }
        table["restored"] = sum(g["tail_imbalance"] == 0 for g in group)
        if "oracle" in table["excess_pct"]:
            gaps = [g["excess_pct"]["oracle"] - g["excess_pct"]["chart"] for g in group]
            table.update(oracle_gap_pp=mean(gaps), oracle_wins=sum(d > 0 for d in gaps))
        if panel == "long":
            table["S6"] = {
                k: mean(g["stocks"][5][k] for g in group)
                for k in (
                    "mark_cents",
                    "late_floor_volume_min_pct",
                    "late_floor_volume_max_pct",
                    "late_varying_bars",
                    "late_turnover",
                    "top_positions_pct",
                    "holder_count",
                    "effective_holders",
                    "final_quarter_positive_pct",
                    "final_quarter_realized_positive_pct",
                    "late_active_bars",
                    "initial_resilient_end_shares",
                )
                if all(g["stocks"][5][k] is not None for g in group)
            }
        elif "stocks" in group[0]:
            table["S1"] = {
                k: mean(g["stocks"][0][k] for g in group)
                for k in ("first100_pct", "shock_pct")
                if all(g["stocks"][0][k] is not None for g in group)
            }
            table["S1"]["net_500_599"] = [
                mean(g["stocks"][0]["net_500_599"][i] for g in group) for i in range(5)
            ]
        out.setdefault(panel, {})[arm] = table
    return out


def benchmarks(rows):
    summary = {}
    for mode, n in product(("bench", "full"), (4000, 10000)):
        group = [r for k, r in rows.items() if k.startswith(f"{mode}-{n}-")]
        if not group:
            continue
        medians = {
            k: median(r[k] for r in group)
            for k in (
                "engine_s",
                "wall_s",
                "trades",
                "ring_bytes",
                "tape_used_bytes",
                "tape_capacity_bytes",
                "observed_peak_working_set_bytes",
            )
            if all(r.get(k) is not None for r in group)
        }
        summary[f"{mode}-{n}"] = {
            "runs": len(group),
            "medians": medians,
            "wall_range_s": [
                min(r["wall_s"] for r in group),
                max(r["wall_s"] for r in group),
            ],
            "skipped": sum(r["skips"] for r in group),
            "over_budget": sum(r["over_budget"] for r in group),
        }
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("roots", nargs="+", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    records, charts, traces = reduce_runs(args.roots)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "results.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    rows = records["runs"]
    for panel, arms in records["groups"].items():
        for arm, g in arms.items():
            print(
                panel,
                arm,
                len(g["seeds"]),
                f"turnover={g['late_turnover']:.4f}",
                f"net={g['net_yuan']:.2f}",
                f"gap_pp={g['oracle_gap_pp']:.4f}" if "oracle_gap_pp" in g else "",
                f"S6={g['S6']['mark_cents']:.2f}c" if panel == "long" else "",
            )
    for name, group in records["benchmarks"].items():
        print(name, group["medians"])
    if "ohlc" in charts and all(k in charts for k in ("instant", "quiet")):
        if "long" in charts:
            charts["pressureStats"] = {
                arm: record["S6"] for arm, record in records["groups"]["long"].items()
            }
        template = (
            Path(__file__).with_name("dividend_plot.html").read_text(encoding="utf-8")
        )
        payload = json.dumps(
            {"charts": charts, "learning": traces}, separators=(",", ":")
        )
        for variant in ("base", "instant", "quiet"):
            result = rows[f"{variant}-{SEEDS[0]}"]["stocks"][0]
            template = template.replace(
                f"__{variant.upper()}__", f"{result['first100_pct']:+.2f}%"
            )
            if variant == "base":
                early, late = result["net_500_599"][:2]
                template = template.replace("__EARLY__", f"{early:+,}").replace(
                    "__LATE__", f"{late:+,}"
                )
        # The offline session dashboard now owns index.html in the project.
        name = (
            "first-study.html" if (args.out / "windows.js").exists() else "index.html"
        )
        (args.out / name).write_text(
            template.replace("__DATA__", payload), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
