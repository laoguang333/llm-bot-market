"""Compute volume, resistance and post-release outcomes from recorded trades."""

import gzip
import json
import os
import sys
from pathlib import Path

import numpy as np
from retail_run import windows_build_budget
from waves_run import CODES, DEST, FRESH, OLD


def divide(x, y):
    return float(x / y) if y else None


def stop(b, start):
    end = start + 30
    o, c = b[start, 0], b[end - 1, 3]
    unit = (b[start - 20 : start, 1] - b[start - 20 : start, 2]).mean()
    paths = {}
    for h in (20, 50, 120, 190):
        pause = b[end : end + h]
        move = int(pause[-1, 3] - c)
        closes = np.r_[c, pause[:, 3]]
        peaks = np.maximum.accumulate(closes)
        local_peak = closes[:-10].max()
        threshold = max(2 * unit, 0.005 * local_peak)
        ten_high = np.lib.stride_tricks.sliding_window_view(closes[1:], 10).max(axis=1)
        level = peaks[:-10] - np.maximum(2 * unit, 0.005 * peaks[:-10])
        paths[str(h)] = {
            "change": move,
            "change_pct": float(100 * move / c),
            "reverse": bool(move <= -unit) if unit > 0 else None,
            "up": bool(move >= unit) if unit > 0 else None,
            "touched": bool(pause[:, 2].min() <= c - unit) if unit > 0 else None,
            "giveback": bool(c > o and move <= -0.5 * (c - o) and move <= -unit)
            if unit > 0
            else None,
            "last5_volume": int(pause[-5:, 4].sum()),
            "peak_drawdown_pct": float((100 * (peaks - closes) / peaks).max()),
            "sustained_from_peak": bool(closes[-10:].max() <= local_peak - threshold),
            "any_ten_below_peak": bool((ten_high <= level).any()),
        }
    return paths


def one(world):
    cases = world["cases"]
    idle = np.asarray(cases[0]["bars"])
    idle_cohort = {p["minute"]: p for p in cases[0]["cohort"]}
    rows = []
    for offset in (1, 4):
        arms = cases[offset : offset + 3]
        five = arms[2]
        b = np.asarray(five["bars"])
        e = np.asarray(five["episode"])
        ie = np.asarray(cases[0]["episode"])
        cohort = {p["minute"]: p for p in five["cohort"]}
        baseline = None
        first_complete = False
        for wave in range(1, 6):
            t = 60 + 50 * (wave - 1)
            end = t + 30
            z = b[t:end]
            counts = e[t - 60 : end - 60].sum(axis=0)
            idle_counts = ie[t - 60 : end - 60].sum(axis=0)
            fill = int(z[:, 9].sum())
            change = int(z[-1, 3] - z[0, 0])
            idle_change = int(idle[end - 1, 3] - idle[t, 0])
            impact = divide(1000 * (change - idle_change), fill)
            complete = fill >= 0.9 * five["dose"]
            if wave == 1:
                first_complete, baseline = complete, impact
            resistance = None
            if first_complete and complete and baseline is not None and baseline > 0:
                resistance = bool(impact <= 0.75 * baseline)
            row = {
                "wave": wave,
                "dose": five["dose"],
                "fill": fill,
                "volume": int(z[:, 4].sum()),
                "complete": complete,
                "impact": impact,
                "resistance": resistance,
                "raw_change": change,
                "idle_change": idle_change,
                "price_start": int(z[0, 0]),
                "price_end": int(z[-1, 3]),
                "new_active": int(counts[0]),
                "idle_new_active": int(idle_counts[0]),
                "new_passive": int(counts[1]),
                "passive_short": int(counts[2]),
                "notional": int(counts[3]),
                "vwap": divide(counts[3], fill),
                "ask_availability": float(counts[4] / 900),
                "ask_depth": float(counts[5] / 900),
                "loss_covers": int(counts[6]),
                "covers": int(counts[7]),
                "forced_buy": int(counts[8]),
                "profit_lots": int(counts[9]),
                "active_long": int(z[:, 10].sum()),
                "active_short": int(z[:, 11].sum()),
                "flat_cohort": cohort[t]["flat"],
                "flat_capacity": cohort[t]["buy_capacity_lots"],
                "flat_equity": cohort[t]["equity"],
                "idle_flat_capacity": idle_cohort[t]["buy_capacity_lots"],
                "idle_flat_equity": idle_cohort[t]["equity"],
                "idle_flat": idle_cohort[t]["flat"],
                "waiting_bids": cohort[t]["lower_bids_lots"],
            }
            if wave >= 4:
                shorter = np.asarray(arms[wave - 4]["bars"])
                advance = int(z[-1, 3] - shorter[end - 1, 3])
                extra = divide(advance * 1000, fill)
                row.update(
                    extra_points=advance,
                    extra_per_1000=extra,
                    paired_resistance=bool(extra <= 0.75 * baseline)
                    if resistance is not None
                    else None,
                )
            if wave >= 3:
                stopped = np.asarray(arms[wave - 3]["bars"])
                row["stop"] = stop(stopped, t)
            rows.append(row)
    return rows


def stats(rows):
    a = {}
    for field in rows[0]:
        if field in ("stop", "code", "seed", "arm"):
            continue
        x = [r[field] for r in rows if r[field] is not None]
        a[field] = float(np.mean(x)) if x else None
    a["n"] = len(rows)
    a["completed"] = sum(r["complete"] for r in rows)
    a["resisted"] = sum(r["resistance"] is True for r in rows)
    a["resistance_eligible"] = sum(r["resistance"] is not None for r in rows)
    a["filled_paths"] = sum(r["fill"] > 0 for r in rows)
    if "extra_points" in rows[0]:
        a["paired_resisted"] = sum(r["paired_resistance"] is True for r in rows)
        a["positive_extra"] = sum(r["extra_points"] > 0 for r in rows)
        a["median_extra_points"] = float(np.median([r["extra_points"] for r in rows]))
    if "stop" in rows[0]:
        a["stop"] = {}
        for h in ("20", "50", "120", "190"):
            paths = [r["stop"][h] for r in rows]
            a["stop"][h] = {
                k: sum(p[k] is True for p in paths)
                for k in (
                    "touched",
                    "reverse",
                    "giveback",
                    "up",
                    "sustained_from_peak",
                    "any_ten_below_peak",
                )
            }
            a["stop"][h].update(
                eligible=sum(p["reverse"] is not None for p in paths),
                zero_volume_last5=sum(p["last5_volume"] == 0 for p in paths),
                median_change_pct=float(np.median([p["change_pct"] for p in paths])),
                largest_peak_drawdown_pct=max(p["peak_drawdown_pct"] for p in paths),
            )
    return a


def summarize(rows):
    return {
        arm: [
            stats([r for r in rows if r["arm"] == arm and r["wave"] == wave])
            for wave in range(1, 6)
        ]
        for arm in ("low", "high")
    }


def main(folder):
    rows = []
    for code in CODES:
        for seed in [*OLD, *FRESH]:
            with gzip.open(folder / f"{code}-{seed}.json.gz") as f:
                world = json.load(f)
            for i, row in enumerate(one(world)):
                rows.append(
                    dict(row, code=code, seed=seed, arm="low" if i < 5 else "high")
                )
    reports = {}
    for label, seeds in [("previous", OLD), ("fresh", FRESH)]:
        ds = [r for r in rows if r["seed"] in seeds]
        reports[label] = {
            code: summarize([r for r in ds if code == "all" or code == r["code"]])
            for code in [*CODES, "all"]
        }
    with gzip.open(DEST / "paths.json.gz", "wt", encoding="utf8") as f:
        json.dump(rows, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (DEST / "summary.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        "utf8",
    )


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
