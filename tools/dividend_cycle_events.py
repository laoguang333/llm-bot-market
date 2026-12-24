"""Independent screen for sudden selloffs in every stock of each long market.

Only five-tick closes are used for episode selection. No conditioning on the
identity or inventory of the eventual seller, recovery, or dividend regime.
"""

from collections import Counter
from statistics import median

import numpy as np
from dividend_cycle_check import ROLES

LAG = 6
FORWARD = 40
# Slot six contains both single-sided spreads and two-sided makers.
SLOTS = [*ROLES[:6], "quotes", ROLES[7]]


def detect(rows):
    """First 10% loss across six contiguous bars, embargo 200 ticks."""
    close = np.asarray([r["close"] or 0 for r in rows], dtype=np.int64)
    missing = np.cumsum(np.r_[0, close == 0])
    valid = missing[1 + LAG :] == missing[: -1 - LAG]
    candidates = np.flatnonzero(valid & (10 * close[LAG:] <= 9 * close[:-LAG])) + LAG
    eligible = 2 * LAG
    episodes = []
    for trigger in candidates.tolist():
        if trigger < eligible:
            continue
        start = trigger - LAG
        if missing[start + 1] != missing[start - LAG]:
            continue
        eligible = trigger + FORWARD + LAG + 1
        # Require full history, count right-censored recoveries separately.
        horizon = min(trigger + FORWARD, len(close) - 1)
        if missing[horizon + 1] != missing[trigger + 1]:
            horizon = next(
                k - 1 for k in range(trigger + 1, horizon + 1) if not close[k]
            )
        trough = trigger + int(np.argmin(close[trigger : horizon + 1]))
        goal = float(close[start] - (close[start] - close[trigger]) * 0.10)
        recovery = next(
            (k for k in range(trigger + 1, horizon + 1) if close[k] >= goal), None
        )
        episodes.append((start, trigger, trough, horizon, recovery))
    return episodes, int(valid.sum())


def flows(rows, label):
    total = sum(r["volume"] for r in rows)
    out = {label + "volume": total}
    for i, k in enumerate(SLOTS):
        out[label + k] = sum(r["net_slots"][i] for r in rows)
    out[label + "private"] = sum(out[label + k] for k in SLOTS[:4])
    out[label + "public"] = sum(out[label + k] for k in SLOTS[4:])
    return out


def study(result, bars, levels):
    episodes, by_stock = [], []
    for i, rows in enumerate(bars):
        selected, exposure = detect(rows)
        stock = result["stocks"][i]["stock"]
        data = []
        for start, trigger, low, end, hit in selected:
            base = rows[start]["close"]
            close = rows[trigger]["close"]
            low_price = rows[low]["close"]
            left, t = rows[start]["end"], rows[trigger]["end"]
            after = rows[trigger + 1 : min(end, trigger + 10) + 1]
            data.append(
                {
                    "stock": stock,
                    "start": left,
                    "tick": t,
                    "price_start": base / 100,
                    "price_trigger": close / 100,
                    "price_low": low_price / 100,
                    "drop_pct": 100 * (1 - close / base),
                    "worst_pct": 100 * (1 - low_price / base),
                    "center_delta": float(levels[i, t] - levels[i, left]),
                    "low_at": rows[low]["end"],
                    "follow_ticks": rows[end]["end"] - t,
                    "back_ticks": rows[hit]["end"] - t if hit is not None else None,
                    "complete": int(end - trigger == FORWARD),
                    "price_200": rows[end]["close"] / 100
                    if end - trigger == FORWARD
                    else None,
                    **flows(rows[start - LAG + 1 : start + 1], "pre_"),
                    **flows(rows[start + 1 : trigger + 1], "fall_"),
                    **flows(after, "next50_"),
                }
            )
        full = [e for e in data if e["complete"]]
        episodes.extend(data)
        by_stock.append(
            {
                "events": len(data),
                "exposure": exposure * 5,
                "per_100k": len(data) * 100_000 / (5 * exposure) if exposure else None,
                "n_complete": len(full),
                "n_recovered": sum(x["back_ticks"] is not None for x in full),
                "n_flat_or_rising": sum(x["center_delta"] >= 0 for x in data),
                "n_worse20": sum(x["worst_pct"] >= 20 - 1e-8 for x in data),
            }
        )
    return episodes, by_stock


def by_phase(record, calendar):
    """Assign each S5 trigger once. The follow-up can cross a phase boundary."""
    ident = record["ident"]
    data = record["table"]
    focus = data["markets"][0]["focus"]
    events = [v for v in data["selloffs"] if v["stock"] == focus]
    splits = (
        0,
        calendar // 10,
        9 * calendar // 10,
        19 * calendar // 20,
        ident["ticks"],
    )
    rows = []
    for name, start, stop in zip(
        ("pre", "ramp", "taper", "tail"), splits[:-1], splits[1:], strict=True
    ):
        selected = [v for v in events if start <= v["tick"] < stop]
        seen = [v for v in selected if v["complete"]]
        n = len(selected)
        rows.append(
            {
                **ident,
                "stock": focus,
                "phase": name,
                "start": start,
                "end": stop - 1,
                "events": n,
                "n_complete": len(seen),
                "n_recovered": sum(v["back_ticks"] is not None for v in seen),
                "n_flat_or_rising": sum(v["center_delta"] >= 0 for v in selected),
                "n_worse20": sum(v["worst_pct"] >= 20 - 1e-8 for v in selected),
                "median_worst_pct": median(v["worst_pct"] for v in seen)
                if seen
                else None,
                "median_pre_volume": median(v["pre_volume"] for v in selected)
                if n
                else None,
                "median_fall_volume": median(v["fall_volume"] for v in selected)
                if n
                else None,
                **{
                    f"fall_{k}_net": sum(v["fall_" + k] for v in selected)
                    for k in SLOTS
                },
                **{
                    f"fall_{k}_selling": sum(v["fall_" + k] < 0 for v in selected)
                    for k in SLOTS
                },
            }
        )
    return rows


def aggregate(stock_counts):
    sums = Counter()
    for c in stock_counts:
        sums.update({k: v for k, v in c.items() if k != "per_100k"})
    return {
        **dict(sums),
        "per_100k": sums["events"] * 100_000 / sums["exposure"]
        if sums["exposure"]
        else None,
        "recovery_pct": 100 * sums["n_recovered"] / sums["n_complete"]
        if sums["n_complete"]
        else None,
    }
