"""Price changes and inventory attribution in private-stock cycle reports.

A group mark-to-market identity is sampled at multiple horizons. It does
not require valuation at a future fundamental or a forced final auction.
"""

from collections import defaultdict

import numpy as np
from dividend_cycle_check import ROLES
from dividend_cycle_economy import pct
from dividend_five_check import require


def association(x, y):
    """Signed correlation. Count only finite pairs, not carried prices."""
    good = np.isfinite(x) & np.isfinite(y)
    x, y = x[good], y[good]
    if len(x) < 3 or not np.ptp(x) or not np.ptp(y):
        return None
    return float(np.corrcoef(x, y)[0, 1])


def dynamics(j, levels, bars, focus, stock):
    """Nonoverlapping price changes inside the ramp and constant tail.

    Price changes use the previous close. Each phase starts with its own
    first center, so tapering never counts as a change in the tail. A missing
    endpoint drops both of its neighbouring returns, including for lags.
    A lag of +1 means the price change is one window *after* the center.
    """
    ticks = j["ticks"]
    calendar = j.get("settings", {}).get("five", {}).get("growth_ticks", ticks)
    center = levels[focus]
    out = []
    opening = round(stock["open_price"] * 100)
    tape = bars[focus]
    closes = np.asarray([b["close"] or np.nan for b in tape])
    threshold = np.flatnonzero(closes >= 10 * opening)
    peak, trough = (stock[k + "_at"] for k in ("peak", "trough"))
    require((ticks + 4) // 5 == len(tape), "tape width")
    for phase, start, end in [
        ("pre", 0, calendar // 10),
        ("ramp", calendar // 10, 9 * calendar // 10),
        ("tail", 19 * calendar // 20, ticks),
    ]:
        # Use only complete 500-tick windows ending inside the selected phase.
        left = (start + 499) // 500
        right = end // 500
        if left >= right:
            continue
        bounds = np.arange(left, right + 1) * 500
        p = closes[bounds // 5 - 1].copy()
        c = center[bounds - 1].copy()
        if bounds[0] == 0:
            p[0] = opening
        if bounds[0] == start:
            c[0] = center[start]
        change = np.diff(c)
        r = 100 * np.diff(np.log(p))
        valid = np.isfinite(r)
        up = valid & (change > 0)
        down = valid & (change < 0)
        sel = closes[(start + 4) // 5 : end // 5]
        keep = np.isfinite(sel)
        out.append(
            {
                "phase": phase,
                "start": start,
                "end": end - 1,
                "windows": len(r),
                "usable": int(valid.sum()),
                "rise": int(up.sum()),
                "fall": int(down.sum()),
                "mean_500_pct": float(np.mean(r[valid])) if valid.any() else None,
                "vol_500_pct": float(np.std(r[valid], ddof=1))
                if valid.sum() >= 2
                else None,
                "fall_500_pct": pct(int(np.sum(r < 0)), int(valid.sum())),
                "adverse_given_rise_pct": pct(int(np.sum(up & (r < 0))), int(up.sum())),
                "rise_given_fall_pct": pct(
                    int(np.sum(down & (r > 0))), int(down.sum())
                ),
                "mean_if_rise": float(r[up].mean()) if up.any() else None,
                "mean_if_fall": float(r[down].mean()) if down.any() else None,
                "corr_before": association(change[1:], r[:-1]),
                "corr_now": association(change, r),
                "corr_next": association(change[:-1], r[1:]),
                "global_first_close_10x": tape[int(threshold[0])]["end"]
                if len(threshold)
                else None,
                "close_10x_pct": pct(int((sel >= 10 * opening).sum()), int(keep.sum())),
                "global_peak_center": float(center[max(peak, 0)]),
                "global_trough_center": float(center[max(trough, 0)]),
            }
        )
    return out


def attribution(prices, holdings, initial, gross, cost, focus, n):
    """Previous inventory times subsequent price change, in integer cents.

    The final price is the reported settlement mark. The closing inventory
    isn't needed. A positive contribution means this part beat opening hold.
    """
    require(len(prices) == len(holdings) + 1 and n > 0, "inventory horizon")
    deviation = holdings - initial
    delta = np.diff(prices, axis=0)
    positional = np.sum(deviation * delta, axis=0)
    typical = deviation.mean(axis=0)
    drift = typical * (prices[-1] - prices[0])
    carry = int(positional.sum())
    within = gross - carry
    # Check the same identity in changes of inventory instead of price.
    revalued = int(np.sum(np.diff(deviation, axis=0) * (prices[-1] - prices[1:-1])))
    require(revalued == carry and not deviation[0].any(), "inventory identity")

    def per_account(cents):
        return float(cents) / n / 100

    return {
        "opening_focus": int(initial[focus]) / n,
        "mean_delta_focus": float(typical[focus]) / n,
        "mean_delta_other": float(typical.sum() - typical[focus]) / n,
        "mean_delta_total": float(typical.sum()) / n,
        "underweight_pct": pct(int((deviation[:, focus] < 0).sum()), len(deviation)),
        "focus_carry": per_account(positional[focus]),
        "other_carry": per_account(carry - positional[focus]),
        "carry": per_account(carry),
        "focus_drift": per_account(drift[focus]),
        "drift": per_account(drift.sum()),
        "timing": per_account(carry - drift.sum()),
        "within": per_account(within),
        "gross": per_account(gross),
        "cost": per_account(cost),
        "net": per_account(gross - cost),
    }


def inventories(j, path, balances, bars, people, focus):
    """All tenures under the same strategy, including periods without a trader.

    Do not compute this comparison when the role can change. Transferring a
    mandate is not a trade. The five-tick series uses actual matched flow
    when role-specific fields are available. Coarser series read post-step
    balances, which can exclude receipts in transit.
    """
    from dividend_cycle_economy import budget

    if j["population"].get("succession", "inherit") != "inherit":
        return []
    ticks = j["ticks"]
    by_name = defaultdict(list)
    for a in people:
        if "policy" in a:
            by_name[a["group"]].append(a)
    snapshots = defaultdict(list)
    for row in balances:
        snapshots[row["group"]].append(row)
    all_prices = np.array(
        [[b["close"] or 0 for b in s] for s in bars], dtype=np.int64
    ).T
    # Carry a past trade solely for marking prior inventory during a gap.
    points = np.vstack((path["opening"], all_prices))
    indices = np.maximum.accumulate(
        np.where(points > 0, np.arange(len(points))[:, None], 0), axis=0
    )
    prices = np.take_along_axis(points, indices, axis=0)
    final = [s["mark"] for s in j["stocks"]]
    out = []
    flows = "net_roles" in bars[0][0]
    freq = j["balances_every"]
    require(freq == 50, "post-step balances expected every 50 ticks")
    if flows:
        fills = np.asarray([[b["net_roles"] for b in s] for s in bars], dtype=np.int64)
    for role, group in by_name.items():
        n = len(group)
        initial = np.sum([a["opening_shares"] for a in group], axis=0)
        amounts = [budget(a) for a in group]
        gross = sum(r["trading_gross"] for r in amounts)
        cost = sum(r["net_cost"] for r in amounts)
        rows = snapshots[role]
        require(all(a["count"] == n for a in rows), "changing group size")
        require(
            [r["tick"] for r in rows if r["tick"] < ticks - 1]
            == list(range(freq - 1, ticks - 1, freq)),
            "irregular balance sampling",
        )
        samples = np.array([s["shares"] for s in rows], dtype=np.int64)
        # Gross trading P&L excludes shares brought from outside. Remove the
        # same cumulative endowment from each sampled position before attribution.
        issued = np.zeros_like(initial)
        if j.get("outside", {}).get("stock_entries"):
            by_date = np.zeros_like(samples)
            for a in group:
                for issue in a["outside"]["issues"]:
                    date = issue["tick"] // freq
                    by_date[date, issue["stock"]] += issue["qty"]
            issued = by_date.sum(axis=0)
            samples -= by_date.cumsum(axis=0)
        for width in (5, 50, 500, 2000):
            if width >= ticks or (width == 5 and not flows):
                continue
            bounds = np.arange(width, ticks, width)
            p = np.vstack((path["opening"], prices[bounds // 5], final))
            if width == 5:
                order = j["population"].get("role_order", ROLES)
                q = initial + np.cumsum(fills[:, :, order.index(role)].T, axis=0)
                require(
                    np.array_equal(
                        q[-1] + issued,
                        np.sum([a["closing_shares"] for a in group], axis=0),
                    ),
                    "fine shares reconciliation",
                )
                previous = q[:-1]
            else:
                previous = samples[bounds // freq - 1]
            out.append(
                {
                    "group": role,
                    "n": n,
                    "width": width,
                    "source": "fills" if width == 5 else "personal",
                    **attribution(
                        p,
                        np.vstack((initial, previous)),
                        initial,
                        gross,
                        cost,
                        focus,
                        n,
                    ),
                }
            )
    return out


def timeline(j, log, windows, snapshots, selloffs):
    """Track how often fresh money and operators can still arrive late in a run.

    Transitions use the roster's exact event time. The cash sample is the last
    post-step personal balance at or before the end of the window. These can
    have outstanding receipts, unlike the final market settlement.
    """
    from bisect import bisect_left, bisect_right
    from collections import Counter

    ends = [w["end"] for w in windows]
    dates = [b[0] for b in snapshots]
    require(ends[-1] == j["ticks"] - 1 and dates[-1] == ends[-1], "period bounds")
    counts = [Counter() for w in windows]
    for e in log["events"]:
        k = e["kind"]
        if k in ("exit", "entry", "stop"):
            counts[bisect_left(ends, e["tick"])][k] += 1
    for e in selloffs:
        counts[bisect_left(ends, e["tick"])]["selloffs"] += 1
    # Changes record membership after all transitions for the tick.
    changes = log["changes"]
    i = 0
    active = j["roster"]["initial"]
    out = []
    for w, count in zip(windows, counts, strict=True):
        start, end = w["start"], w["end"]
        low = active
        cursor = start
        weighted = 0
        while i < len(changes) and changes[i]["tick"] <= end:
            t = changes[i]["tick"]
            require(t >= cursor, "out of order membership")
            if cursor == start and t == start:
                low = changes[i]["trading"]
            weighted += (t - cursor) * active
            active = changes[i]["trading"]
            low = min(low, active)
            cursor = t
            i += 1
        weighted += (end + 1 - cursor) * active
        slot = bisect_right(dates, end) - 1
        b = snapshots[slot] if slot >= 0 and dates[slot] >= start else None
        out.append(
            {
                "fraction_pct": w["fraction_pct"],
                "start": start,
                "end": end,
                "stops": count["stop"],
                "exits": count["exit"],
                "entries": count["entry"],
                "per_100k_exits": 100000 * count["exit"] / (end - start + 1),
                "min_trading": low,
                "mean_trading": weighted / (end - start + 1),
                "end_trading": active,
                "selloffs": count["selloffs"],
                "focus_vwap": w["vwap"],
                "focus_volume": w["volume"],
                "focus_trades": w["trades"],
                "public_pct": w["public_pct"],
                "sample_tick": b[0] if b else None,
                "fully_reserved": b[-1] if b else None,
                **{
                    k: b[ix] / 100 if b else None
                    for ix, k in enumerate(
                        (
                            "cash",
                            "available",
                            "paid_base",
                            "paid_combo",
                            "fees",
                            "deposited",
                            "withdrawn",
                            "rebates",
                        ),
                        10,
                    )
                },
            }
        )
    for name in ("exits", "entries", "stops"):
        require(sum(r[name] for r in out) == j["roster"][name], "period " + name)
    require(sum(r["selloffs"] for r in out) == len(selloffs), "period selloffs")
    require(active == j["roster"]["end_trading"], "terminal trading population")
    return out
