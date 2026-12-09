"""Compare autonomous V6 bars, three matched interventions and executed strategy trades."""

import gzip
import json
import os
import sys
from pathlib import Path

from acceptance_run import CODES, OUT, save
from retail_run import windows_build_budget
from shape_compare import GROUPS, features, np, real, score


def bounded(x, low, high):
    return bool(low <= x <= high)


def interval(values):
    values = np.asarray(values, dtype=float)
    rng = np.random.default_rng(92201)
    return np.quantile(
        rng.choice(values, (4000, len(values))).mean(1), [0.025, 0.975]
    ).tolist()


def reference(first, last):
    bars, labels, _ = real(first, last)
    return {
        c: bars[[i for i, s in enumerate(labels) if s.startswith(c.upper() + " ")]]
        for c in CODES
    }


def native_reference(code):
    """Exchange-source opens as a sensitivity check on bar alignment."""
    from activity_data import segments
    from retail_data import SOURCE, duckdb

    with duckdb.connect(config={"threads": 2}) as db:
        a = db.execute(
            """select day,minute,contract,raw_open,raw_high,raw_low,raw_close,volume_source
            from read_parquet(?) where day between 20260901 and 20261030 order by day,minute""",
            [str(SOURCE / f"{code}.parquet")],
        ).fetchnumpy()
    seg, _, _ = segments(a)
    starts = np.flatnonzero(np.r_[True, np.diff(seg) != 0])
    offsets = [
        i
        for lo, hi in zip(starts, np.r_[starts[1:], len(seg)], strict=True)
        for i in range(lo + 1, hi - 59, 60)
    ]
    ix = np.asarray(offsets)[:, None] + np.arange(60)
    bars = np.stack(
        [
            a[k][ix]
            for k in ("raw_open", "raw_high", "raw_low", "raw_close", "volume_source")
        ],
        axis=-1,
    )
    return events(bars)


def events(windows):
    records = {"bull": [], "break": []}
    possible = 0
    for w in windows:
        for t in range(20, 50):
            pre = w[t - 20 : t]
            future = w[t + 1 : t + 11]
            unit = (pre[:, 1] - pre[:, 2]).mean()
            if unit <= 0 or pre[:, 4].mean() <= 0:
                continue
            possible += 1
            o, _h, _l, c, v = w[t, :5]
            upper = pre[:, 1].max()
            dx = (future[-1, 3] - c) / unit
            up = float(dx >= 1)
            down = float(dx <= -1)
            flat = 1 - up - down
            expanded = float(future[:, 4].mean() > pre[:, 4].mean())
            # Ten-bar net displacement and a stricter two-sided oscillation.
            centered = future[:, 3] - np.median(future[:, 3])
            signed = np.sign(centered[centered != 0])
            crossings = (signed[1:] * signed[:-1] < 0).sum()
            base = {
                "up": up,
                "down": down,
                "sideways": flat,
                "oscillating": float(flat and crossings >= 2),
                "stand": float(future[-1, 3] > upper),
                "volume_up": expanded,
                "immediate_volume": v / pre[:, 4].mean(),
                "post_volume": future[:, 4].mean() / pre[:, 4].mean(),
            }
            if w.shape[1] > 10:
                base["buy_open_increase"] = float(
                    future[:, 10].mean() > pre[:, 10].mean()
                )
                base["follow_and_up"] = float(base["buy_open_increase"] > 0 and up > 0)
            if c - o >= 1.5 * unit:
                records["bull"].append(base)
            if c > upper:
                records["break"].append(base)
    result = {}
    for k, rows in records.items():
        result[k] = {
            "count": len(rows),
            "rate": len(rows) / possible,
            "eligible": possible,
        }
        if rows:
            result[k].update({m: float(np.mean([r[m] for r in rows])) for m in rows[0]})
    return result


def ranging(windows):
    c = windows[:, :, 3]
    unit = (windows[:, :, 1] - windows[:, :, 2]).mean(1)
    span = windows[:, :, 1].max(1) - windows[:, :, 2].min(1)
    midpoint = (windows[:, :, 1].max(1) + windows[:, :, 2].min(1)) * 0.5
    sides = np.sign(c - midpoint[:, None])
    crosses = np.array([np.count_nonzero(np.diff(s[s != 0])) for s in sides])
    chosen = (
        (span >= 4 * unit)
        & (crosses >= 2)
        & (abs(c[:, -1] - windows[:, 0, 0]) <= 0.5 * span)
        & (unit > 0)
    )
    center = c[:, -20:].mean(1) - c[:, :20].mean(1)
    return {
        "frequency": float(chosen.mean()),
        "up_given_range": float((center[chosen] > unit[chosen]).mean())
        if chosen.any()
        else None,
        "down_given_range": float((center[chosen] < -unit[chosen]).mean())
        if chosen.any()
        else None,
    }


def natural(data, calibration, test, event_data):
    ref = features(test)
    drift = score(features(calibration), ref)
    scored = score(features(data[:, :, :5]), ref)
    limits = {k: max(0.5, 2 * drift[k]) for k in GROUPS}
    a, b = events(event_data), events(test)
    validation = {}
    for k, fields in [
        ("bull", ["up", "down", "sideways", "volume_up"]),
        ("break", ["stand", "volume_up"]),
    ]:
        frequency = (
            bounded(a[k]["rate"] / b[k]["rate"], 0.5, 2) if b[k]["rate"] > 0 else None
        )
        conditional = None
        if min(a[k]["count"], b[k]["count"]) >= 30:
            conditional = all(abs(a[k][f] - b[k][f]) <= 0.15 for f in fields)
        validation[k] = {"frequency": frequency, "conditional": conditional}
    statuses = [item for v in validation.values() for item in v.values()]
    event_ok = False if False in statuses else (None if None in statuses else True)
    return {
        "score": scored,
        "drift": drift,
        "limits": limits,
        "pass": all(scored[k] <= limits[k] for k in GROUPS),
        "event_pass": event_ok,
        "event_checks": validation,
        "real_range": ranging(test),
        "sim_range": ranging(data),
        "real_events": b,
        "sim_events": a,
        "windows": [len(calibration), len(test), len(data)],
        "event_windows": len(event_data),
    }


def waves(idle, case):
    b = np.asarray(case["bars"])
    r = np.asarray(idle["bars"])
    rows = []
    for k in range(3):
        start = 60 + 50 * k
        end = start + 30
        push = b[start:end]
        pause = b[end : end + 20]
        control = r[start:end]
        previous = b[start - 20 : start]
        unit = (previous[:, 1] - previous[:, 2]).mean()
        filled = push[:, 9].sum()
        change = push[-1, 3] - push[0, 0]
        natural_change = control[-1, 3] - control[0, 0]
        pause_change = pause[-1, 3] - push[-1, 3]
        retrace = ratio(pause_change, unit)
        profits, closed, entrants = case["phase_flow"][2 * k]
        idle_profit, idle_closed, idle_entrants = idle["phase_flow"][2 * k]
        retail = push[:, 4].sum() - filled
        volume_before = control[:, 4].sum()
        rest = pause[:, 3]
        center = np.sign(rest - np.median(rest))
        center = center[center != 0]
        crosses = int((center[1:] * center[:-1] < 0).sum())
        pause_span = pause[:, 1].max() - pause[:, 2].min()
        idle_pause = r[end : end + 20]
        idle_span = idle_pause[:, 1].max() - idle_pause[:, 2].min()
        # A bounded two-sided range may form above the pre-push price.
        zone = bool(
            crosses >= 2 and pause_span > 0 and abs(pause_change) <= 0.5 * pause_span
        )
        values = {
            "first_price": push[0, 0],
            "end_price": push[-1, 3],
            "pause_price": pause[-1, 3],
            "raw_return_pct": 100 * change / push[0, 0],
            "pause_range": ratio(pause_span, unit),
            "pause_span_vs_idle": ratio(pause_span, idle_span),
            "higher_range_zone": float(
                zone and np.median(rest) >= np.median(previous[:, 3]) + unit
            ),
            "strict_oscillation": float(abs(retrace) < 1 and crosses >= 2)
            if unit
            else np.nan,
            "dip_one_unit": float(pause[:, 2].min() <= push[-1, 3] - unit)
            if unit
            else np.nan,
            "forced_lots": push[:, 12].sum(),
            "losing_short_covers": sum(
                row[0] for row in case["retail_closes"][start:end]
            ),
            "pause_forced_lots": pause[:, 12].sum(),
            "control_delta": natural_change,
            "fill": filled,
            "completion": filled / case["dose"],
            "participation": ratio(filled, push[:, 4].sum()),
            "participation_idle": ratio(filled, volume_before),
            "advance": change,
            "material": float(unit > 0 and change >= 2 * unit),
            "unit": unit,
            "impact": ratio((change - natural_change) * 1000, filled),
            "release": retrace,
            "reverse": float(retrace <= -1) if unit else np.nan,
            "sideways": float(abs(retrace) < 1) if unit else np.nan,
            "second": float(retrace >= 1) if unit else np.nan,
            "giveback": float(change > 0 and -pause_change >= 0.5 * change),
            "profit_lots": profits,
            "profit_share": ratio(profits, closed),
            "profit_excess": ratio(profits, closed) - ratio(idle_profit, idle_closed),
            "entrants": entrants,
            "entry_density": ratio(1000 * entrants, retail),
            "entry_excess": 1000
            * (ratio(entrants, retail) - ratio(idle_entrants, volume_before)),
            "buy_open": push[:, 10].sum(),
            "pause_buy_open": pause[:, 10].mean(),
            "pause_volume": pause[:, 4].mean(),
            "push_volume_ratio": ratio(push[:, 4].sum(), volume_before),
            "pause_volume_ratio": ratio(pause[:, 4].sum(), r[end : end + 20, 4].sum()),
        }
        rows.append({key: float(value) for key, value in values.items()})
    return rows


def ratio(numerator, denominator):
    return numerator / denominator if denominator > 0 else np.nan


def observed_mean(values):
    observed = [v for v in values if np.isfinite(v)]
    return float(np.mean(observed)) if observed else None


def mean_rows(rows):
    return {k: observed_mean(r[k] for r in rows) for k in rows[0]}


def last_bull_follow(worlds, arm):
    comparisons = []
    for world in worlds:
        case = world["cases"][arm]
        b = np.array(case["bars"])
        control = np.array(world["cases"][0]["bars"])
        closing = np.array(case["retail_closes"])
        for t in (89, 139, 189):
            previous = b[t - 20 : t]
            unit = (previous[:, 1] - previous[:, 2]).mean()
            if unit <= 0 or b[t, 3] - b[t, 0] < 1.5 * unit:
                continue
            post = b[t + 1 : t + 11]
            base = control[t + 1 : t + 11]
            new = post[:, 10].sum() - base[:, 10].sum()
            comparisons.append(
                [
                    new,
                    new > 0,
                    post[:, 4].sum() - base[:, 4].sum(),
                    closing[t + 1 : t + 11, 0].sum(),
                    post[-1, 3] > b[t, 3],
                ]
            )
    avg = np.mean(comparisons, axis=0).tolist() if comparisons else [None] * 5
    return {
        "count": len(comparisons),
        **dict(
            zip(
                [
                    "extra_buy_open_lots",
                    "more_buy_open",
                    "extra_volume",
                    "losing_short_covers",
                    "continued",
                ],
                avg,
                strict=True,
            )
        ),
    }


def summarize_waves(worlds, arm):
    paths = [waves(d["cases"][0], d["cases"][arm]) for d in worlds]
    ordered = list(zip(*paths, strict=True))
    means = [mean_rows(r) for r in ordered]
    tests = {"impact": -1, "reverse": 1, "profit_share": 1, "entry_density": -1}
    delta = {}
    for key, direction in tests.items():
        v = [
            p[2][key] - p[0][key]
            for p in paths
            if np.isfinite(p[2][key]) and np.isfinite(p[0][key])
        ]
        delta[key] = {
            "pairs": len(v),
            "mean": observed_mean(v),
            "interval": interval(v) if v else None,
            "expected": len(v) == len(paths) and bool(direction * np.mean(v) > 0),
        }
    min_fill = min(r["completion"] for p in paths for r in p)
    full = [p for p in paths if min(r["completion"] for r in p) >= 0.9]
    full_delta = (
        {k: observed_mean(p[2][k] - p[0][k] for p in full) for k in tests}
        if full
        else {}
    )
    return {
        "means": means,
        "follow_after_last_bull": last_bull_follow(worlds, arm),
        "last_pause_50min_reverse": observed_mean(
            d["cases"][arm]["bars"][239][3]
            <= d["cases"][arm]["bars"][189][3] - p[-1]["unit"]
            for d, p in zip(worlds, paths, strict=True)
            if p[-1]["unit"] > 0
        ),
        "complete_paths": len(full),
        "complete_delta": full_delta,
        "delta": delta,
        "min_fill": min_fill,
        "first_material": means[0]["material"],
        "residual_count": sum(d["cases"][arm]["residual"] != 0 for d in worlds),
        "qualified": min_fill >= 0.9
        and means[0]["material"] >= 0.75
        and all(v["expected"] for v in delta.values()),
    }


def strategies(groups):
    report = {}
    for j, original in enumerate(groups[0][0]["rules"]):
        rows = [[d["rules"][j] for d in ds] for ds in groups]
        net = np.array([[r["net"] for r in rs] for rs in rows])
        flat = [r for rs in rows for r in rs]
        ci = interval(net.mean(0))
        pos = int((net.mean(1) > 0).sum())
        mark = sum(r["residual"] != 0 for r in flat)
        report[original["rule"]] = {
            "net": float(net.mean()),
            "median": float(np.median(net)),
            "win": float((net > 0).mean()),
            "interval": ci,
            "positive_products": pos,
            "net_by_product": dict(zip(CODES, net.mean(1).tolist(), strict=True)),
            "avg_drawdown": float(np.mean([r["dd"] for r in flat])),
            "max_dd": max(r["dd"] for r in flat),
            "worst": float(net.min()),
            "residuals": mark,
            "volume": float(np.mean([r["volume"] for r in flat])),
            "flag": bool(
                pos >= 4
                and np.median(net) > 400
                and (net > 0).mean() >= 0.75
                and ci[0] > 0
            ),
        }
    return report


def main(folder):
    scales = json.loads((OUT / "scale.json").read_text("utf8"))
    cal = reference(20260701, 20260831)
    ref = reference(20260901, 20261030)
    report = {}
    native = {c: native_reference(c) for c in CODES}
    for name in ["small", "capacity"]:
        products = {}
        groups = []
        for code in CODES:
            s = scales[code]
            n = 4000 if name == "small" else s["population"]
            ds = []
            for seed in range(92101, 92113):
                with gzip.open(folder / f"{code}-{n}-{seed}.json.gz") as f:
                    ds.append(json.load(f))
            groups.append(ds)
            idle = [d["cases"][0] for d in ds]
            b = np.array([d["bars"] for d in idle]).reshape(-1, 60, 13)
            md = np.median([d["quote_medians"] for d in idle], axis=0)
            values = dict(zip(["bid", "ask", "spread"], md.tolist(), strict=True))
            values["reference_volume"] = float(np.median(b[:, :, 4]))
            ratio = {k: v / s[k] for k, v in values.items()}
            event_data = b
            if name == "capacity":
                with gzip.open(folder / f"events-{code}.json.gz") as f:
                    extra = np.asarray(json.load(f)).reshape(-1, 60, 13)
                event_data = np.concatenate([b, extra])
            products[code] = {
                "population": n,
                "median_trade_close": float(np.median(b[:, :, 3])),
                "natural": natural(b, cal[code], ref[code], event_data),
                "native_real_events": native[code],
                "quantity": values,
                "ratios": ratio,
                "sampled_two_sides": float(b[:, :, 5].mean() / 30),
                "quantity_pass": all(bounded(v, 0.5, 2) for v in ratio.values()),
                "low": summarize_waves(ds, 1),
                "high": summarize_waves(ds, 2),
            }
        by_rule = strategies(groups)
        counts = {
            "shape": sum(x["natural"]["pass"] for x in products.values()),
            "events": sum(
                x["natural"]["event_pass"] is True for x in products.values()
            ),
            "scale": sum(x["quantity_pass"] for x in products.values()),
            "waves": sum(
                x["low"]["qualified"] and x["high"]["qualified"]
                for x in products.values()
            ),
        }
        report[name] = {
            "products": products,
            "rules": by_rule,
            "passes_of_five": counts,
            "strategy_pass": not any(x["flag"] for x in by_rule.values())
            and all(x["residuals"] == 0 for x in by_rule.values()),
        }
    save("results.json", report)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    main(Path(sys.argv[1]))
