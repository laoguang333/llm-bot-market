"""Score how third-wave inventory sales and the following retail-only market differ."""

import gzip
import json
import os
import sys
from pathlib import Path

import numpy as np
from distribution_run import CODES, DEST, REGIMES, SEEDS, variants
from retail_run import windows_build_budget


def measure(d, mode, case, code, seed, risk):
    pre = np.asarray(d["idle_prefix"] if mode == "idle" else d["prefix"])
    b = np.asarray(case["bars"])
    f = np.asarray(case["flow"])
    r = np.asarray(case["normal"]["bars"])
    flow = np.asarray(case["normal"]["flow"])
    delay = np.asarray(case["defer"]["bars"])
    unit = float((pre[-20:, 1] - pre[-20:, 2]).mean())
    o, p = int(b[0, 0]), int(b[-1, 3])
    buy = int(b[:, 9].clip(min=0).sum())
    sell = int((-b[:, 9]).clip(min=0).sum())
    q = d["job"]["acceptance"]["distribution"]["dose"]
    drop20 = int(p - r[19, 3])
    rescue = int(delay[19, 3] - r[19, 3])
    second = int(flow[10:20, 9].sum())
    down = unit > 0 and drop20 >= unit and r[59, 3] < p
    halves = [int(flow[i : i + 10, 1].sum()) for i in (0, 10)]
    peak = int(b[:, 1].max())
    # Unconditional price distribution in the absence of a whale.
    series = np.concatenate((pre, b, r))
    early = case["early"]
    early_flow = np.asarray(early["flow"])
    less_second = second - int(early_flow[10:20, 9].sum())
    early_rescue = int(early["bars"][9][3] - r[9, 3])
    chain = bool(down and min(halves) > 0 and second > 0 and rescue >= unit)
    high_second = int(flow[10:20, 14].sum())
    high_saved = high_second - int(early_flow[10:20, 14].sum())
    transmission = bool(chain and early_rescue >= unit and less_second > 0)
    return {
        "code": code,
        "seed": seed,
        "mode": mode,
        "regime": int(risk),
        "unit": unit,
        "first_wave_pct": 100 * (pre[89, 3] / pre[60, 0] - 1),
        "second_wave_pct": 100 * (pre[139, 3] / pre[110, 0] - 1),
        "start": o,
        "end": p,
        "peak": peak,
        "buy": buy,
        "sell": sell,
        "net": sell - buy,
        "held": case["held"],
        "q": q,
        "full_buy": buy >= 0.9 * q / 2,
        "full_sell": sell >= 0.9 * q * (2 if mode == "heavy" else 1),
        "net_reduce": sell > buy,
        "passive": int(f[:, 11].sum()),
        "third_pct": 100 * (p / o - 1),
        "third_volume": int(b[:, 4].sum()),
        "third_profit_sell": int(f[:, 12].sum()),
        "third_profit_buy": int(f[:, 13].sum()),
        "min_after60_pct": 100 * (r[:60, 2].min() / p - 1),
        "peak_pct": 100 * (peak / o - 1),
        "giveback_pct": 100 * (p / peak - 1),
        "third_down": p < o,
        "faded": bool(peak > o and unit > 0 and peak - p >= unit),
        "release20_pct": 100 * (r[19, 3] / p - 1),
        "release60_pct": 100 * (r[59, 3] / p - 1),
        "release120_pct": 100 * (r[-1, 3] / p - 1),
        "reverse20": bool(unit > 0 and drop20 >= unit),
        "persist": bool(down),
        "rescued": bool(unit > 0 and rescue >= unit),
        "rescue_pct": 100 * rescue / p,
        "rescued_price": rescue,
        "sell_close": int(flow[:20, 0].sum()),
        "loss_close": sum(halves),
        "early_loss": halves[0],
        "later_loss": halves[1],
        "high_loss": int(flow[:20, 8].sum()),
        "new_loss": second,
        "new_first10": int(flow[:10, 9].sum()),
        "margin_long": int(flow[:20, 2].sum()),
        "guard_long": int(flow[:20, 3].sum()),
        "open_short": int(r[:20, 11].sum()),
        "margin_short": int(flow[:20, 6].sum()),
        "guard_short": int(flow[:20, 7].sum()),
        "third_long_margin": int(f[:, 2].sum()),
        "third_short_margin": int(f[:, 6].sum()),
        "third_loss": int(f[:, 1].sum()),
        "two_groups": bool(min(halves) > 0 and second > 0),
        "high_new_second": high_second,
        "high_secondary_lots_saved": high_saved,
        "high_transmission": bool(transmission and high_saved > 0),
        "fall_one_pct": bool(r[19, 3] <= 0.99 * p),
        "third_high_loss": int(f[:, 8].sum()),
        "chain": chain,
        "first_cohort_rescue": early_rescue,
        "fewer_secondary_lots": less_second,
        "transmission": transmission,
        "profit_sell": int(flow[:20, 12].sum()),
        "profit_buy": int(flow[:20, 13].sum()),
        "pre_wave_pct": 100 * (o / pre[60, 0] - 1),
        "normal_abs_move": abs(100 * (series[-1, 3] / series[0, 0] - 1)),
        "normal_span_pct": 100
        * (series[:, 1].max() - series[:, 2].min())
        / series[0, 0],
        "normal_max_abs_pct": float(
            np.max(np.abs(100 * (series[:, 3] / series[0, 0] - 1)))
        ),
    }


def group(rs):
    skip = {"code", "seed", "mode", "regime"}
    results = {"n": len(rs)}
    for k in rs[0]:
        if k in skip:
            continue
        vals = [r[k] for r in rs]
        if isinstance(vals[0], bool):
            results[k] = int(sum(vals))
        else:
            results[k] = {
                "mean": float(np.mean(vals)),
                "median": float(np.median(vals)),
            }
    return results


def main(folder):
    rows = []
    for code in CODES:
        for seed in SEEDS:
            for risk in variants(seed):
                with gzip.open(folder / f"{code}-{seed}-{int(risk)}.json.gz") as f:
                    d = json.load(f)
                for mode, a in [
                    ("idle", d["idle"]),
                    *((a["rule"], a) for a in d["cases"]),
                ]:
                    rows.append(measure(d, mode, a, code, seed, risk))
    sections = {}
    for name, start, end in [
        ("seen", 92401, 92404),
        ("fresh", 92501, 92512),
        ("holdout", 92601, 92608),
    ]:
        ss = [r for r in rows if start <= r["seed"] <= end]
        sections[name] = {}
        for risk in variants(start):
            variant = REGIMES[risk]
            sections[name][variant] = {}
            for c in ["all", *CODES]:
                ds = [
                    r
                    for r in ss
                    if r["regime"] == risk and (c == "all" or r["code"] == c)
                ]
                sections[name][variant][c] = {
                    mode: group([r for r in ds if r["mode"] == mode])
                    for mode in dict.fromkeys(r["mode"] for r in ds)
                }
    with gzip.open(DEST / "paths.json.gz", "wt", encoding="utf8") as f:
        json.dump(rows, f, separators=(",", ":"), allow_nan=False)
    (DEST / "summary.json").write_text(
        json.dumps(sections, separators=(",", ":"), allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
