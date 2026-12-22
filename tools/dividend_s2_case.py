"""Measure the quiet interval and the overshoot in horizon market 6, S2.

Read finished replays only. All comparisons require the full ten-stock
prehistory of bars, counterparty flows and pressure to be identical.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from dividend_horizon_diagnostics import package, unpack
from dividend_lab import digest
from dividend_pressure_inspect import check_timeline
from dividend_pressure_metrics import prices
from dividend_reversal_report import write_csv
from dividend_s2_replay import (
    BALANCED,
    CONTROL,
    LATE,
    MARKET,
    PULSE,
    SAME,
    SEED,
    START,
    TARGET,
    paired_input,
    require,
)
from dividend_windows import read

BASE = 12000
TOP = 13250
STOCK = 1
LABELS = (
    "carry",
    "rotation",
    "discount",
    "shield",
    "trend",
    "fade",
    "spread",
    "flow",
    "seat",
    "maker",
)


def load_tapes(folder):
    return {k: read(folder / (k + ".json")) for k in ("bars", "pressure", "flows")}


def market(tapes):
    return tapes["bars"]["bars"][STOCK], tapes["pressure"][STOCK], tapes["flows"][STOCK]


def verify_prefix(original, alt, cut):
    require(cut % 5 == 0, "incomplete bar")
    n = cut // 5
    for kind in ("bars", "flows", "pressure"):
        a, b = original[kind], alt[kind]
        if kind == "bars":
            require(
                a["stocks"] == b["stocks"] and a["width"] == b["width"] == 5,
                "stock names",
            )
            a, b = a["bars"], b["bars"]
        require(len(a) == len(b) == 10, "missing stocks")
        for j, (x, y) in enumerate(zip(a, b, strict=True)):
            require(
                len(x) == len(y) == 3000 and x[:n] == y[:n],
                f"changed prior {kind} on S{j + 1}",
            )


def timeline(d, tapes):
    bars, pressure, _ = market(tapes)
    data = read(d / "inspection.json")
    require(data["stock"] == STOCK + 1, "wrong inspection")
    check_timeline(bars, pressure, data["timeline"])
    return data["timeline"]


def replay(root, ref, ins, name, cut):
    dest = root / name
    u = read(dest / "summary.json")
    require(
        u["threads"] == 1
        and u["ticks"] == 15000
        and u["seed"] == SEED
        and u["pressure_log"]
        and u["earners"] == 1600
        and u["accounts"] == 4004
        and u["args"][4:] == TARGET.args()
        and not any((dest / n).exists() for n in ("session.json", "learning.csv"))
        and u["audited_account_ticks"] == 0
        and u["audits"] == 1
        and not u["settings"]["shocks"]
        and not any(g["skipped"] or g["bad_debt"] for g in u["groups"].values()),
        "invalid run",
    )
    alt = load_tapes(dest)
    verify_prefix(ref, alt, cut)
    b, p, f = market(alt)
    t = timeline(dest, alt)
    require(t[:cut] == ins[:cut], "changed pre-intervention tape for " + name)
    return b, p, f, t


def clip(rows, start, stop):
    require(
        0 <= start < stop <= 15000 and start % 5 == stop % 5 == 0, "5 tick boundary"
    )
    return rows[start // 5 : stop // 5]


def add(rows, name):
    return sum(row[name] for row in rows)


def range_pct(series):
    return 100 * (max(series) / min(series) - 1)


def segment(bars, logs, flows, start, stop):
    b, p, f = [clip(x, start, stop) for x in (bars, logs, flows)]
    vol = add(b, "volume")
    buys = add(p, "buy_taker")
    ch = add(p, "chase_filled")
    resting = add(p, "chase_passive")
    quick = add(p, "sprint_filled")
    net = [sum(r["net_slots"][i] for r in b) for i in range(8)]
    require(
        sum(net) + add(b, "net_chart") + add(b, "net_oracle") == 0, "net flow mismatch"
    )
    qualified = sum(row["qualified"] - row["unqualified"] for row in logs[: start // 5])
    return {
        "first": start,
        "last": stop - 1,
        "trades": add(b, "trades"),
        "volume": vol,
        "vwap": add(b, "turnover_cents") / vol / 100,
        "low": min(r["low"] for r in b) / 100,
        "high": max(r["high"] for r in b) / 100,
        "center_last": b[-1]["mean_center"],
        "center_min": min(r["mean_center"] for r in b),
        "center_max": max(r["mean_center"] for r in b),
        "positive_pct": 100 * np.mean([r["positive_fraction"] for r in b]),
        "sells": vol - buys,
        "active_sell_pct": 100 * (1 - buys / vol),
        "avg_bid2": add(p, "bid_depth") / add(p, "samples"),
        "avg_ask2": add(p, "ask_depth") / add(p, "samples"),
        "bid_ask_pct": 100 * add(p, "two_sided") / add(p, "samples"),
        "spread_cents": add(p, "spread_sum") / add(p, "two_sided")
        if add(p, "two_sided")
        else None,
        "net_income": sum(net[:4]),
        "net_trend": net[4],
        "net_fade": net[5],
        "net_flow": net[7],
        "net_maker": add(f, "maker_net"),
        "net_spread": net[6] - add(f, "maker_net"),
        "net_seats": add(b, "net_oracle") + add(b, "net_chart"),
        "trend_buy": add(f, "trend_buy"),
        "trend_sell": add(f, "trend_sell"),
        "profit": add(f, "profit_filled"),
        "rush_entries": add(p, "rush_starts"),
        "capacity": add(p, "at_capacity"),
        "chase_decisions": add(p, "rush_decisions"),
        "chase_taker": ch,
        "chase_passive": resting,
        "chase_pct": 100 * (ch + resting) / vol,
        "exit": quick,
        "exit_pct_sells": 100 * quick / (vol - buys) if buys < vol else None,
        "stop_pullback": add(p, "stop_pullback"),
        "stop_stale": add(p, "stop_stale"),
        "stop_risk": add(p, "stop_risk"),
        "waiting_start": qualified,
        "waiting_end": qualified + add(p, "qualified") - add(p, "unqualified"),
        "recovered": add(p, "recovered"),
        "forced_release": add(p, "release_filled"),
    }


def read_prints(folder, ticks, flows):
    prints = read(folder / "s2_prints.json")
    flags = read(folder / "s2_profit_flags.json")
    tag = {}
    rows = []
    for sequence, ((t, q, f), tp) in enumerate(zip(prints, flags, strict=True)):
        require(
            12950 <= t < 13360 and not (tp and (f["buy_taker"] or f["seller"] != 4)),
            "invalid trade",
        )
        k = t // 5
        tag[k] = tag.get(k, 0) + q * int(tp)
        rows.append(
            {
                "sequence": sequence,
                "tick": t,
                "price": f["price"] / 100,
                "shares": q,
                "initiator": "buy" if f["buy_taker"] else "sell",
                "buyer": LABELS[f["buyer"]],
                "seller": LABELS[f["seller"]],
                "chase": int(f["chase"]),
                "fast": int(f["fast"]),
                "ambiguous": int(f["ambiguous"]),
                "profit": int(tp),
            }
        )
    require(
        all(
            x <= y
            for x, y in zip([r["tick"] for r in rows], [r["tick"] for r in rows[1:]])
        ),
        "non-monotone prints",
    )
    for k in range(12950 // 5, 13360 // 5):
        require(tag[k] == flows[k]["profit_filled"], "profit tag differed")
    window = ticks[12950:13360]
    require(
        add(rows, "shares") == add(window, "volume")
        and sum(round(r["price"] * 100) * r["shares"] for r in rows)
        == add(window, "cents"),
        "tick totals",
    )
    return rows


def intervals(raw):
    """100/200/500/1000 ticks. No prior endpoint or cross-path transitions."""
    data = np.asarray(raw, dtype=float)
    require(data.shape[:2] == (90, 3000), "expected all 90 positive-base names")
    bars = data.reshape(90, 750, 4, -1)
    volume = bars[:, :, :, 4].sum(axis=2)
    require(np.all(volume > 0), "empty VWAP")
    price = bars[:, :, :, 5].sum(axis=2) / volume
    for step in (5, 10, 25, 50):
        blocks = price.reshape(90, -1, step)
        ranges = 100 * (blocks.max(axis=2) / blocks.min(axis=2) - 1)
        for stage in (0, 1, 2, 3):
            x = ranges if stage == 0 else np.split(ranges, 3, axis=1)[stage - 1]
            yield {
                "ticks": 20 * step,
                "stage": stage,
                "n": x.size,
                "p10_pct": np.percentile(x, 10),
                "median_pct": np.median(x),
                "p90_pct": np.percentile(x, 90),
                "below_half": int((x < 0.5).sum()),
                "below_one": int((x < 1).sum()),
                "above_five": int((x >= 5).sum()),
                "below_half_pct": 100 * (x < 0.5).mean(),
                "above_five_pct": 100 * (x >= 5).mean(),
            }


def quiet_ranks(horizon):
    pack = package(horizon)
    rows = []
    for r in pack["windows"]:
        if r["stock"] == 5:
            continue
        rows.append(
            {k: r[k] for k in ["seed", "stock", "stage", "start", "range_pct", "kind"]}
        )
    cache = {}
    for row in rows:
        key = (row["seed"], row["stock"])
        if key not in cache:
            cache[key] = np.asarray(unpack(pack, *key), dtype=float)
        j = row["start"] // 5
        a = cache[key][j : j + 200]
        v = a[:, 4].reshape(-1, 4).sum(axis=1)
        x = a[:, 5].reshape(-1, 4).sum(axis=1) / v
        row.update(
            inner_pct=range_pct(x),
            intrabar_pct=100 * (a[:, 3].max() / a[:, 2].min() - 1),
            volume=int(a[:, 4].sum()),
            trades=int(a[:, 6].sum()),
            center_std=a[:, 7].std(),
            chase_pct=100 * a[:, 16].sum() / a[:, 4].sum(),
        )
    require(len(rows) == 1350, "missing windows")
    return sorted(rows, key=lambda r: r["range_pct"]), list(
        intervals(list(cache.values()))
    )


def candle_row(name, r):
    return {
        "arm": name,
        "end": r["end"],
        "open": r["open"] / 100,
        "high": r["high"] / 100,
        "low": r["low"] / 100,
        "close": r["close"] / 100,
        "volume": r["volume"],
        "center": r["mean_center"],
    }


def controls(root, source, horizon, out):
    ref = load_tapes(source)
    baseline = root / "baseline"
    require(
        all(
            digest(source / n) == digest(baseline / n) == digest(root / "unchanged" / n)
            for n in SAME
        ),
        "baseline differs",
    )
    ins = timeline(baseline, ref)
    b, p, f = market(ref)
    spans = [
        (12000, 13000),
        (12800, 12960),
        (12960, 13000),
        (13000, 13040),
        (13040, 13120),
        (13120, 13180),
        (13180, 13240),
        (13240, 13250),
        (13245, 13250),
        (13250, 13255),
        (13250, 13260),
        (13260, 13300),
        (13300, 13360),
    ]
    reports = [segment(b, p, f, i, j) for i, j in spans]
    tape = read_prints(root / "unchanged", ins, f)
    top = max(tape, key=lambda v: v["price"])
    require(top["tick"] == TOP and top["price"] == 18.91, "unexpected peak")
    summary = []
    candles = []
    moments = []
    for name in CONTROL:
        cut = START[name]
        h, w, g, t = replay(root, ref, ins, name, cut)
        prices20 = prices(h)
        peak = max(range(13180, 13400), key=lambda i: t[i]["high"])
        j = next(
            (i * 5 for i, (v, x) in enumerate(zip(b, h, strict=True)) if v != x), None
        )
        require(j is None or j >= cut, "early change")
        if name == "freeze":
            require(
                all(v["mean_center"] == b[2599]["mean_center"] for v in h[2600:]),
                "wrong lock",
            )
        else:
            require(
                all(
                    v["mean_center"] == x["mean_center"]
                    and v["mean_sample"] == x["mean_sample"]
                    for x, v in zip(b, h, strict=True)
                ),
                "dividends changed",
            )
        if name == "rotate":
            require(t[TOP] == ins[TOP], "the first peak tick changed")
        if name in ("no_new_chase", "no_chase"):
            require(not add(w[cut // 5 :], "rush_starts"), "still starting")
        if name == "no_profit":
            require(not add(g[cut // 5 :], "profit_filled"), "still taking profit")
        summary.append(
            dict(
                arm=name,
                cut=cut if name != "unchanged" else None,
                first_changed_5t_start=j,
                peak_tick=peak,
                peak=t[peak]["high"] / 100,
                low_after=min(v["low"] for v in t[peak:13400]) / 100,
                **{
                    f"close_{i}": t[i]["close"] / 100
                    for i in (
                        13179,
                        13249,
                        13250,
                        13251,
                        13254,
                        13259,
                        13269,
                        13299,
                        13359,
                        13399,
                    )
                },
                **{
                    f"vwap_{i}": prices20[i // 20] / 100
                    for i in (13179, 13199, 13239, 13259, 13299, 13359, 13399)
                },
                sprint_10=add(t[13250:13260], "sprint_filled"),
                profit_70=add(g[13180 // 5 : 13250 // 5], "profit_filled"),
                chase_70=add(t[13180:13250], "chase_filled"),
                passive_70=add(t[13180:13250], "chase_passive"),
            )
        )
        candles.extend(candle_row(name, r) for r in clip(h, 12900, 13460))
        if name in ("unchanged", "rotate"):
            moments.extend(
                dict(
                    arm=name,
                    tick=i,
                    **{
                        k: r[k]
                        for k in (
                            "open",
                            "high",
                            "low",
                            "close",
                            "volume",
                            "chase_filled",
                            "chase_passive",
                            "sprint_filled",
                            "sell_taker",
                        )
                    },
                )
                for i, r in enumerate(t[13220:13320], 13220)
            )
        print(name, summary[-1]["peak"], summary[-1]["close_13259"], flush=True)
    ranking, scales = quiet_ranks(horizon)
    for key, rows in [
        ("controls", summary),
        ("time", reports),
        ("peak_prints", [v for v in tape if 13249 <= v["tick"] <= 13254]),
        ("control_candles", candles),
        ("ticks", moments),
        ("windows", ranking),
        ("intervals", scales),
        (
            "detail",
            [
                dict(
                    candle_row("unchanged", r),
                    **segment(b, p, f, r["end"] - 4, r["end"] + 1),
                )
                for r in clip(b, 12000, 13460)
            ],
        ),
    ]:
        write_csv(out / (key + ".csv"), rows)


def late(root, source, out):
    ref = load_tapes(source)
    ins = timeline(root / "baseline", ref)
    b, _, _ = market(ref)
    work = root / "late"
    require(
        all(digest(source / n) == digest(work / "unchanged" / n) for n in SAME),
        "late no-op differs",
    )
    results = []
    candles = []
    for name, cut in LATE.items():
        h, w, g, t = replay(work, ref, ins, name, cut)
        if name == "freeze_late":
            require(
                all(v["mean_center"] == b[2635]["mean_center"] for v in h[2636:]),
                "wrong late lock",
            )
        else:
            require(
                all(
                    v["mean_center"] == x["mean_center"]
                    and v["mean_sample"] == x["mean_sample"]
                    for x, v in zip(b, h, strict=True)
                ),
                "late dividends changed",
            )
        if name == "no_profit_at_peak":
            require(
                not add(g[cut // 5 :], "profit_filled"), "late profit signal active"
            )
        peak = max(range(13180, 13400), key=lambda i: t[i]["high"])
        stop = clip(w, 13250, 13260)
        candles.extend(candle_row(name, row) for row in clip(h, 13180, 13400))
        last = clip(w, 13245, 13250)
        current = t[13250:13260]
        results.append(
            dict(
                arm=name,
                cut=cut if name != "unchanged" else None,
                peak_tick=peak,
                peak=t[peak]["high"] / 100,
                **{
                    f"close_{i}": t[i]["close"] / 100
                    for i in (
                        13179,
                        13249,
                        13250,
                        13251,
                        13254,
                        13259,
                        13269,
                        13299,
                        13359,
                        13399,
                    )
                },
                capacity_prior5=add(last, "at_capacity"),
                decisions_prior5=add(last, "rush_decisions"),
                capacity_10=add(stop, "at_capacity"),
                decisions_10=add(stop, "rush_decisions"),
                chased_10=add(current, "chase_filled") + add(current, "chase_passive"),
                passive_10=add(current, "chase_passive"),
                sprint_10=add(current, "sprint_filled"),
                profit_10=add(clip(g, 13250, 13260), "profit_filled"),
                pullback_10=add(stop, "stop_pullback"),
                net_trend_10=sum(u["net_slots"][4] for u in clip(h, 13250, 13260)),
            )
        )
        print(name, results[-1]["peak"], results[-1]["close_13259"], flush=True)
    write_csv(out / "late.csv", results)
    write_csv(out / "late_candles.csv", candles)


def period_summary(name, rep, b, p, ref):
    rows = clip(b, BASE, 13000)
    px = np.asarray(prices(rows)) / 100
    v = add(rows, "volume")
    c = np.array([x["mean_center"] for x in rows])
    delta = c - np.array([x["mean_center"] for x in clip(ref, BASE, 13000)])
    samples = np.array([x["mean_sample"] for x in rows])
    orig = np.array([x["mean_sample"] for x in clip(ref, BASE, 13000)])
    require(
        np.allclose(samples - orig, delta, rtol=0, atol=1e-9),
        "base realization noise no longer shared",
    )
    if name.endswith("_slow"):
        require(
            np.allclose(delta.reshape(-1, 20).std(axis=1), 0, atol=1e-9)
            and abs(delta.mean()) < 1e-9,
            "unbalanced block or shifted redrawing",
        )
    if name.startswith("group_"):
        require(np.max(abs(abs(delta) - 6)) < 2.5, "group center scale")
    pre = prices(clip(ref, BASE - 20, BASE))[0] / 100
    log = clip(p, BASE, 13000)
    meta = {
        "arm": name,
        "rep": rep,
        "inner_range_pct": range_pct(px),
        "with_boundary_pct": range_pct([pre, *px]),
        "high": max(r["high"] for r in rows) / 100,
        "low": min(r["low"] for r in rows) / 100,
        "mean_abs20_pct": float(np.abs(np.diff(px) / px[:-1]).mean() * 100),
        "center_std": float(c.std()),
        "center_added_std": float(delta.std()),
        "sample_std": float(samples.std()),
        "turnover": v,
        "trades": add(rows, "trades"),
        "rush_buys": add(log, "chase_filled") + add(log, "chase_passive"),
        "trend_buy_taker": add(log, "trend_lift"),
        "trend_sell_taker": add(log, "trend_hit"),
        "exit": add(log, "sprint_filled"),
    }
    seq = []
    for i in range(50):
        sub = rows[4 * i : 4 * i + 4]
        seq.append(
            {
                "arm": name,
                "rep": rep,
                "end": sub[-1]["end"],
                "open": sub[0]["open"] / 100,
                "high": max(r["high"] for r in sub) / 100,
                "low": min(r["low"] for r in sub) / 100,
                "close": sub[-1]["close"] / 100,
                "vwap": px[i],
                "volume": add(sub, "volume"),
                "center": c[4 * i + 3],
                "center_change": delta[4 * i + 3],
                "center_mean": c[4 * i : 4 * i + 4].mean(),
            }
        )
    return meta, seq


def pulse(root, source, out, reps):
    ref = load_tapes(source)
    ins = timeline(root / "baseline", ref)
    b, p, _ = market(ref)
    default, seq = period_summary("unchanged", -1, b, p, b)
    stats = [default]
    binary = read(root / "controls.json")[0]["binary"]
    for rep in reps:
        batch = read(root / f"pulse-{rep}.json")
        require(
            {m["name"] for m in batch} == {f"{arm}-{rep}" for arm in PULSE}
            and all(m["binary"] == binary for m in batch),
            "different binary or incomplete batch",
        )
        for arm in PULSE:
            tag = arm + "-" + str(rep)
            path = root / (tag + ".bin")
            data = np.fromfile(path, dtype=np.uint8).reshape((4005, 1000))
            require(
                data.max() == 1 and (data.sum(axis=1) == 500).all(), "unequal exposure"
            )
            if arm.startswith("group_"):
                paired = path.with_name(path.name.replace("group_", "private_"))
                require(
                    digest(path) == digest(paired), "different underlying random draws"
                )
            alt, w, _, _ = replay(root, ref, ins, tag, BASE)
            require(
                all(
                    r["mean_center"] == v["mean_center"]
                    and r["mean_sample"] == v["mean_sample"]
                    for r, v in zip(alt[2600:], b[2600:], strict=True)
                ),
                "persistent exogenous changes",
            )
            current, bars = period_summary(arm, rep, alt, w, b)
            stats.append(current)
            seq.extend(bars)
            print(
                tag,
                round(current["inner_range_pct"], 3),
                round(current["center_std"], 2),
                current["turnover"],
                flush=True,
            )
    write_csv(out / "pulse.csv", stats)
    write_csv(out / "pulse_candles.csv", seq)


def balanced(root, source, out):
    ref = load_tapes(source)
    ins = timeline(root / "baseline", ref)
    b, _, _ = market(ref)
    work = root / "balanced"
    require(
        all(digest(source / n) == digest(work / "unchanged" / n) for n in SAME),
        "balanced no-op differs",
    )
    batch = read(work / "balanced.json")
    expect = {arm + "-" + str(rep) for arm in BALANCED for rep in range(5)}
    require(
        {row["name"] for row in batch} == expect | {"unchanged"}
        and len({r["binary"] for r in batch}) == 1,
        "incomplete matched comparisons",
    )
    stats, seq = [], []
    for rep in range(5):
        for arm in BALANCED:
            tag = arm + "-" + str(rep)
            require(
                digest(work / (tag + ".bin")) == digest(root / f"group_slow-{rep}.bin"),
                "balanced random panel changed",
            )
            alt, w, _, _ = replay(work, ref, ins, tag, BASE)
            require(
                all(
                    r["mean_center"] == v["mean_center"]
                    and r["mean_sample"] == v["mean_sample"]
                    for r, v in zip(alt, b, strict=True)
                ),
                "aggregate earnings drift",
            )
            current, bars = period_summary(arm, rep, alt, w, b)
            stats.append(current)
            seq.extend(bars)
            print(
                tag,
                round(current["inner_range_pct"], 3),
                current["turnover"],
                flush=True,
            )
    write_csv(out / "balanced.csv", stats)
    write_csv(out / "balanced_candles.csv", seq)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True, help="replay output root")
    parser.add_argument(
        "--source", type=Path, required=True, help="ten-market study root"
    )
    parser.add_argument(
        "--horizon", type=Path, default=Path("docs/dividend-lab/horizon")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--part",
        choices=("controls", "late", "pulse", "balanced", "all"),
        default="all",
    )
    parser.add_argument("--reps", type=int, default=5)
    opt = parser.parse_args()
    opt.out.mkdir(exist_ok=True, parents=True)
    source = opt.source / "horizon" / MARKET.name
    paired_input(source)
    if opt.part in ("controls", "all"):
        controls(opt.runs, source, opt.horizon, opt.out)
    if opt.part in ("late", "all"):
        late(opt.runs, source, opt.out)
    if opt.part in ("pulse", "all"):
        require(opt.reps > 0, "need at least one paired experiment")
        pulse(opt.runs, source, opt.out, range(opt.reps))
    if opt.part in ("balanced", "all"):
        balanced(opt.runs, source, opt.out)


if __name__ == "__main__":
    main()
