"""Reduce private session runs to actual candles, participation and paired market diagnostics."""

from __future__ import annotations

import argparse
import cmath
import csv
import json
import math
import shutil
from functools import lru_cache
from itertools import pairwise
from operator import mul
from pathlib import Path
from statistics import correlation, mean, median, pstdev

from dividend_lab import ROOT, SCENARIO, digest
from dividend_windows import CHECK, SEEDS, STUDY, Job, jobs, read, verify

# S5 begins with a large negative common dividend even in quiet runs.
NEUTRAL = (0, 1, 2, 3, 5, 6, 7, 8, 9)
CHART_SEEDS = (STUDY[0], CHECK[0])
FRACTIONS = (
    "mean_center",
    "mean_sample",
    "positive_fraction",
    "positive_sample_fraction",
)


def pct(a, b):
    return None if not a or not b else 100 * (b / a - 1)


def avg(values):
    nums = [x for x in values if x is not None]
    return mean(nums) if nums else None


def corr(x, y):
    return correlation(x, y) if len(set(x)) > 1 and len(set(y)) > 1 else None


def horizons(stocks):
    """Every five-tick starting phase. Overlapping segments are descriptive, not independent draws."""
    groups = [stocks[i][39:] for i in NEUTRAL]
    result = {}
    for source in ("close", "vwap"):
        prices = [
            [
                bar["close"]
                if source == "close"
                else (bar["turnover_cents"] / bar["volume"] if bar["volume"] else None)
                for bar in series
            ]
            for series in groups
        ]
        result[source] = {}
        for step in (1, 2, 3, 4, 5, 6, 8, 10, 12, 20):
            same, total = 0, 0
            for seq in prices:
                for a, b, c, d in zip(
                    seq, seq[step:], seq[2 * step :], seq[3 * step :]
                ):
                    if a is None or b is None or c is None or d is None:
                        continue
                    total += 1
                    same += a < b < c < d or a > b > c > d
            result[source][str(step * 5)] = {
                "n": total,
                "three_moves_pct": round(100 * same / total, 6) if total else None,
            }
    return result


@lru_cache(maxsize=1)
def harmonics(n):
    """Positive-frequency Fourier basis for the 360 five-tick returns."""
    return [
        [cmath.exp(-2j * math.pi * k * t / n) for t in range(n)]
        for k in range(1, n // 2 + 1)
    ]


def spectrum(stocks):
    # Five-tick trade VWAP avoids overweighting whichever trade happened last.
    # Only complete series can be used. A completely flat market has no peak.
    energy = []
    for i in NEUTRAL:
        rows = stocks[i][39:]
        if any(not b["volume"] for b in rows):
            continue
        series = [math.log(b["turnover_cents"] / b["volume"]) for b in rows]
        returns = [b - a for a, b in pairwise(series)]
        if max(returns) == min(returns):
            continue
        offset = mean(returns)
        centered = [x - offset for x in returns]
        power = [
            abs(sum(map(mul, centered, wave))) ** 2 for wave in harmonics(len(returns))
        ]
        if len(returns) % 2 == 0:
            power[-1] *= 0.5
        total = sum(power)
        if total > 0:
            energy.append([p / total for p in power])
    return energy


def summarize_spectra(samples):
    result = {}
    for key, energy in samples.items():
        if not energy:
            continue
        average = [mean(bins) for bins in zip(*energy, strict=True)]
        peak = max(range(len(average)), key=average.__getitem__)
        result[key] = {
            "series": len(energy),
            "bin": peak + 1,
            "period_ticks": round(1800 / (peak + 1), 4),
            "peak_pct": round(100 * average[peak], 4),
            "peak_and_neighbors_pct": round(
                100 * sum(average[max(0, peak - 1) : peak + 2]), 4
            ),
        }
    return result


def summarize_horizons(samples):
    # Average by run first. Do not pool repeated ticks or different schedules as independent markets.
    by_key = {}
    for variant, mode, values in samples:
        by_key.setdefault(f"{variant}/{mode}", []).append(values)
    return {
        key: {
            "seeds": len(values),
            **{
                source: {
                    step: avg(r[source][step]["three_moves_pct"] for r in values)
                    for step in values[0][source]
                }
                for source in ("close", "vwap")
            },
        }
        for key, values in by_key.items()
    }


def paths(stocks):
    """Fixed, non-overlapping windows per stock. Ignore absent endpoints; flat closes do not count as trends."""
    streaks, efficiency, move, returns, gap = [], [], [], [], []
    for i in NEUTRAL:
        bars = stocks[i]
        closes = [row["close"] for row in bars]
        # First 200 ticks are excluded to reduce opening transients.
        for t in range(39, len(bars) - 12, 12):
            points = closes[t : t + 13 : 4]
            if None not in points:
                deltas = [b - a for a, b in pairwise(points)]
                streaks.append(min(deltas) > 0 or max(deltas) < 0)
        for t in range(39, len(bars) - 20, 20):
            points = closes[t : t + 21 : 4]
            if None in points:
                continue
            travel = sum(abs(b - a) for a, b in pairwise(points))
            distance = abs(points[-1] - points[0])
            efficiency.append(distance / travel if travel else 0)
            move.append(abs(pct(points[0], points[-1])))
            returns.append(math.log(points[-1] / points[0]))
            gap.append(bars[t]["mean_center"] - 25)
    return {
        "three_moves_pct": 100 * mean(streaks) if streaks else None,
        "three_moves_n": len(streaks),
        "efficiency_pct": 100 * mean(efficiency) if efficiency else None,
        "move100_pct": avg(move),
        "move100_n": len(move),
        "center_corr": corr(gap, returns),
    }


def measure(folder, job, info, rows, people):
    groups = info["groups"].values()
    timing = info["activity"]["ordinary"]
    windows = [x["active"] for x in people]
    new = [x["entered"] for x in people]
    centers = info["stocks"]
    vols = [sum(c["volume"] for c in col) for col in zip(*rows)]
    active = [mean(windows[i : i + 5]) for i in range(0, len(people), 5)]

    def changes(i, a, b):
        return pct(rows[i][a // 5]["close"], rows[i][b // 5]["close"])

    def weighted(bars):
        qty = sum(r["volume"] for r in bars)
        return sum(r["turnover_cents"] for r in bars) / qty if qty else None

    last = len(rows[0]) * 3 // 4

    def total(k):
        return sum(g[k] for g in groups)

    result = {
        "seed": job.seed,
        "variant": job.variant,
        "mode": job.mode
        if job.mark_window == 20
        else f"{job.mode}-mark{job.mark_window}",
        "clock_seed": job.clock_seed,
        "mark_window": job.mark_window,
        "mean_active": mean(windows),
        "sd_active": pstdev(windows),
        "min_active": min(windows),
        "max_active": max(windows),
        "mean_entered": mean(new),
        "planned": timing["planned"],
        "actual": timing["active"],
        "actions": timing["actions"],
        "rested": timing["rested"],
        "progressed": timing["progressed"],
        "rechecks": timing["rechecks"],
        "unfilled": timing["unfilled"],
        "delayed_fills": timing["delayed_fills"],
        "repriced": timing["repriced"],
        "seat_actual": info["activity"]["seats"]["active"],
        "trades": info["trades"],
        "volume": sum(vols),
        "late_turnover": mean(s["last_quarter_turnover"] for s in centers),
        "late_active_pct": 100
        * mean(r["trades"] > 0 for series in rows for r in series[last:]),
        "two_sided_pct": 100
        * sum(s["two_sided"] for s in centers)
        / sum(s["book_samples"] for s in centers),
        "spread_cents": avg(s["mean_spread_cents"] for s in centers),
        "volume_cv_pct": 100 * pstdev(vols[40:]) / mean(vols[40:])
        if any(vols[40:])
        else None,
        "volume_corr1": corr(vols[40:-1], vols[41:]),
        "activity_volume_corr": corr(active[40:], vols[40:]),
        "extra_dividends_yuan": (total("paid") - total("passive_paid")) / 100,
        "fees_yuan": total("fees") / 100,
        "net_yuan": (total("marked") - total("hold_marked")) / 100,
        "skipped": total("skipped"),
        "bad_debt": total("bad_debt"),
        "rejects": total("rejects"),
        "liquidations": total("liquidations"),
        "residual_seats": sum(a["residual_abs_shares"] for a in info["seats"]),
        "s1_first100_pct": changes(0, 499, 599),
        "s3_plateau_pct": changes(2, 1099, 1999),
        "s3_first60_pct": changes(2, 799, 859),
        "s3_ramp_pct": changes(2, 859, 1099),
        "s3_early_bought": sum(r["net_early"] for r in rows[2][160:172]),
        "s3_late_bought": sum(r["net_late"] for r in rows[2][160:172]),
        "s3_plateau_center_change": rows[2][399]["mean_center"]
        - rows[2][219]["mean_center"],
        "s3_end20_cents": weighted(rows[2][396:400]),
        "s3_end100_cents": weighted(rows[2][380:400]),
        "s3_end_cents": rows[2][399]["close"],
        "s3_rise_pct": changes(2, 799, 1999),
        "s6_end_cents": centers[5]["mark"],
        "s6_late_turnover": centers[5]["last_quarter_turnover"],
        "s6_varying_bars": sum(c["high"] != c["low"] for c in rows[5][last:]),
        "s6_first_floor_tick": next((r["end"] for r in rows[5] if r["low"] == 1), None),
        **paths(rows),
    }
    return {
        key: round(value, 7) if isinstance(value, float) else value
        for key, value in result.items()
    }


def check_bars(series, info):
    if len(series) != 10:
        raise ValueError("expected ten stocks")
    for candles, summary in zip(series, info["stocks"]):
        if (
            len(candles) * 5 != info["ticks"]
            or sum(c["trades"] for c in candles) != summary["trades"]
        ):
            raise ValueError("bad candle coverage")
        for i, b in enumerate(candles):
            o, h, l, c = (b[k] for k in ("open", "high", "low", "close"))
            if b["end"] != 5 * i + 4 or b.get("net_public", 0) + sum(
                b["net_" + k] for k in ("early", "late", "resilient", "oracle", "chart")
            ):
                raise ValueError("candle time or net flow mismatch")
            if b["trades"]:
                if not (
                    0 < l <= min(o, c) <= max(o, c) <= h and b["volume"] >= b["trades"]
                ):
                    raise ValueError("invalid OHLC")
            elif b["volume"] or any(x is not None for x in (o, h, l, c)):
                raise ValueError("fabricated empty candle")


def series_for_page(rows, people):
    return {
        # Integers in cents, no imputation or averaging prices across seeds.
        "candles": [
            [
                [r[k] for k in ("open", "high", "low", "close", "volume", "trades")]
                for r in bars
            ]
            for bars in rows
        ],
        "activity": [
            [
                sum(v[k] for v in people[i : i + 5])
                for k in ("active", "entered", "actions", "delayed_fills")
            ]
            for i in range(0, len(people), 5)
        ],
    }


def paired(records, high, low, key):
    a = {r["seed"]: r[key] for r in records if r["mode"] == high}
    b = {r["seed"]: r[key] for r in records if r["mode"] == low}
    if not a or set(a) != set(b):
        raise ValueError("unmatched seeds")
    diffs = [a[s] - b[s] for s in a if a[s] is not None and b[s] is not None]
    if not diffs:
        return None
    return {
        "n": len(diffs),
        "mean": round(mean(diffs), 6),
        "median": round(median(diffs), 6),
        "lo": round(min(diffs), 6),
        "hi": round(max(diffs), 6),
        "positive": sum(v > 0 for v in diffs),
    }


def summary(records):
    out = {}
    for item in records:
        label = item["plan"] + "/" + item["variant"] + "/" + item["mode"]
        out.setdefault(label, []).append(item)
    return {
        label: {
            "n": len(group),
            **{
                k: round(mean(items), 6)
                if (items := [r[k] for r in group if r[k] is not None])
                else None
                for k in group[0]
                if k not in ("seed", "clock_seed", "plan", "mode", "variant")
            },
        }
        for label, group in out.items()
    }


def reduce(roots):
    calendar, private, budgets, hashes = {}, {}, {}, {}
    records, charts, sources, audits = [], {}, {}, []
    phases, spectra = [], {}
    for root in roots:
        manifest = read(root / "manifest.json")
        plan = manifest["plan"]
        if plan in sources or plan == "smoke":
            raise ValueError("supply each economic plan once")
        expected = list(jobs(plan, audit=manifest.get("audit_controls", True)))
        if len(expected) != len(manifest["runs"]):
            raise ValueError(f"incomplete plan {root}")
        if plan != "stress" and digest(SCENARIO) != manifest["scenario"]:
            raise ValueError("scenario changed")
        sources[plan] = {
            "exe": manifest["executable"],
            "scenario": manifest["scenario"],
            "ticks": manifest["ticks"],
            "workers": manifest["workers"],
            "runs": len(expected),
        }
        for job, record in zip(expected, manifest["runs"]):
            folder = root / job.name()
            if Job(**record["job"]) != job or any(
                digest(folder / f) != h for f, h in record["hashes"].items()
            ):
                raise ValueError(f"mismatched result {folder}")
            ticks = manifest["ticks"]
            info = verify(folder, job, ticks)
            data = read(folder / "bars.json")
            rows = data["bars"]
            if data["width"] != 5 or info["trades"] != record["trades"]:
                raise ValueError(f"unexpected bar series {folder}")
            check_bars(rows, info)
            people = read(folder / "activity.json")["ordinary"]
            key = (job.seed, job.variant, ticks)
            path = [[tuple(b[k] for k in FRACTIONS) for b in series] for series in rows]
            if private.setdefault(key, path) != path:
                raise ValueError("changed dividend path")
            econ = info["activity"]["ordinary"]["planned"]
            if budgets.setdefault(ticks, econ) != econ:
                raise ValueError("changed learner decision count")
            same = (
                ticks,
                job.seed,
                job.clock_seed,
                info["activity"]["settings"]["mode"],
                info["activity"]["settings"]["clusters"],
                info["activity"]["settings"]["min_active"],
                info["activity"]["settings"]["max_active"],
            )
            openings = [(r["active"], r["entered"]) for r in people]
            if calendar.setdefault(same, openings) != openings:
                raise ValueError("calendar depends on execution or shocks")
            proof = {
                f: record["hashes"][f]
                for f in ("accounts.jsonl", "bars.json", "activity.json")
            }
            if job.audit:
                if hashes[(job.seed, job.variant, job.mode)] != proof:
                    raise ValueError("audit changed economics")
                audits.append(
                    {"mode": job.mode, "ticks": info["audited_account_ticks"]}
                )
                if job.mode == "group-follow":
                    charts["example"] = read(folder / "session.json")
                continue
            hashes[(job.seed, job.variant, job.mode)] = proof
            records.append(dict(plan=plan, **measure(folder, job, info, rows, people)))
            if plan in ("study", "check"):
                phases.append((job.variant, job.mode, horizons(rows)))
            if (
                plan in ("study", "mark")
                and job.variant == "quiet"
                and job.seed in SEEDS
            ):
                spectra.setdefault(f"{job.mode}/{job.mark_window}", []).extend(
                    spectrum(rows)
                )
            # Interventions always use the same world and the same follow strategy.
            # Keep the changed clock or mark length selectable in the offline view.
            chart_key = job.mode if plan in ("study", "check") else None
            if job.mode == "group-follow" and plan == "clocks":
                chart_key = f"time-{job.clock_seed}"
            if job.mode == "group-follow" and plan == "mark":
                chart_key = f"mark-{job.mark_window}"
            if chart_key and job.seed in CHART_SEEDS:
                chart = charts.setdefault(str(job.seed), {}).setdefault(job.variant, {})
                if "center" not in chart:
                    chart["center"] = [
                        [
                            [
                                round(r["mean_center"], 3),
                                round(100 * r["positive_fraction"], 3),
                            ]
                            for r in a
                        ]
                        for a in rows
                    ]
                chart[chart_key] = series_for_page(rows, people)
    if len({v["exe"] for v in sources.values()}) != 1:
        raise ValueError("use a single build for all paired results")
    comparisons = {}
    for plan in ("study", "check"):
        if plan not in sources:
            continue
        for variant in ("base", "quiet"):
            group = [
                r for r in records if r["plan"] == plan and r["variant"] == variant
            ]
            for high, low in (
                ("group-follow", "fixed"),
                ("group", "solo"),
                ("group-follow", "solo-follow"),
                ("group-follow", "group"),
            ):
                comparisons[f"{plan}/{variant}/{high}-{low}"] = {
                    key: paired(group, high, low, key)
                    for key in (
                        "sd_active",
                        "volume_cv_pct",
                        "volume_corr1",
                        "three_moves_pct",
                        "efficiency_pct",
                        "move100_pct",
                        "center_corr",
                        "late_turnover",
                        "spread_cents",
                        "net_yuan",
                        "s3_plateau_pct",
                    )
                }
    return {
        "sources": sources,
        "audits": audits,
        "summary": summary(records),
        "horizons": summarize_horizons(phases),
        "spectra": summarize_spectra(spectra),
        "paired": comparisons,
        "runs": records,
    }, charts


def export_page(folder):
    """Package locally referenced controls and the pinned renderer alongside a fresh report."""
    source = ROOT / "docs" / "dividend-lab"
    if folder.resolve() == source.resolve():
        return
    for name in ("windows.js", "windows-page.js", "windows.css", "first-study.html"):
        shutil.copyfile(source / name, folder / name)
    library = ROOT / "tools" / "debugger" / "vendor"
    (folder / "vendor").mkdir(exist_ok=True)
    for name in (
        "echarts-5.6.0.min.js",
        "ECHARTS-LICENSE",
        "ECHARTS-NOTICE",
        "source.json",
    ):
        shutil.copyfile(library / name, folder / "vendor" / name)
    template = (source / "index.html").read_text(encoding="utf-8")
    html = template.replace("../../tools/debugger/vendor/", "vendor/")
    (folder / "index.html").write_text(html, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report, charts = reduce(args.roots)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "windows.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    with (args.out / "windows.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=report["runs"][0])
        w.writeheader()
        w.writerows(report["runs"])
    # Extra time/mark series need the matching control market in the same bundle.
    charts = {
        key: value
        for key, value in charts.items()
        if key == "example"
        or all("group-follow" in value.get(v, {}) for v in ("base", "quiet"))
    }
    if any(key.isdigit() for key in charts):
        (args.out / "window-data.js").write_text(
            "window.WINDOW_RESULTS="
            + json.dumps(charts, allow_nan=False, separators=(",", ":"))
            + ";\n",
            encoding="utf-8",
        )
        export_page(args.out)
    for k, v in report["summary"].items():
        print(
            k,
            *(
                round(v[key], 3) if v[key] is not None else "-"
                for key in (
                    "sd_active",
                    "volume_cv_pct",
                    "volume_corr1",
                    "three_moves_pct",
                    "efficiency_pct",
                    "move100_pct",
                    "late_turnover",
                    "s3_plateau_pct",
                )
            ),
        )


if __name__ == "__main__":
    main()
