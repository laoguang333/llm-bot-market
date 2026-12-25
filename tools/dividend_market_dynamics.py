"""Show all five prices at the same time and compare long rises, pauses and reversals."""

from __future__ import annotations

import numpy as np
from dividend_market_study import ROLES, roll
from dividend_market_tapes import NAMES, WAVES, A, C, D, L, V, require

PHASES = ("rise", "pause", "fall", "rise", "rise", "fall", "pause", "rise")


def landmarks(m, a):
    """Exact boundary VWAPs, computed before any browser downsampling."""
    if m["calendar"] != 600000:
        return None
    mid = (
        np.array([0, 6, 6, 2, 9, 16, 12, 12, 18], dtype=float)
        if m["policy"] in WAVES
        else np.linspace(0, 18, 9)
    )
    mid = 25 + mid * (m["multiple"] - 1) * 25 / 18
    times = np.arange(1, 10) * m["calendar"] // 10
    prices = []
    for index in times // 5:
        sl = slice(index - 200, index)
        prices.append((a[:, A, sl].sum(axis=1) / a[:, V, sl].sum(axis=1)).tolist())
    return {"knots": mid.tolist(), "times": times.tolist(), "vwap": prices}


def segments(m, a, raw):
    """Each segment starts and ends at a knot. Returns compare preceding 1000-tick VWAPs."""
    marks = landmarks(m, a)
    if not marks:
        return
    mid = marks["knots"]
    cal = m["calendar"]
    for j, kind in enumerate(PHASES):
        left = (j + 1) * cal // 10
        right = (j + 2) * cal // 10
        lo, hi = left // 5, right // 5
        basket0, basket1 = (sum(marks["vwap"][k][:4]) / 4 for k in (j, j + 1))
        for s, name in enumerate(NAMES):
            c = a[s, C, lo - 1 : hi]
            dd = c / np.maximum.accumulate(c) - 1
            trough = int(dd.argmin())
            peak = int(c[: trough + 1].argmax())
            p0, p1 = marks["vwap"][j][s], marks["vwap"][j + 1][s]
            r30 = c[6:] / c[:-6] - 1
            v = raw["active"][s, lo:hi].sum()
            tp = raw["taken"][s, lo:hi].sum()
            yield {
                "stock": name,
                "segment": j + 1,
                "wave_phase": kind,
                "from_tick": left,
                "until_tick": right,
                "s5_base0": mid[j],
                "s5_base1": mid[j + 1],
                "center0": a[s, D, lo - 1] / 100000,
                "center1": a[s, D, hi - 1] / 100000,
                "center_avg": a[s, D, lo:hi].mean() / 100000,
                "p0": int(c[0]),
                "p1": int(c[-1]),
                "change": float(c[-1] / c[0] - 1),
                "vwap0": p0,
                "vwap1": p1,
                "vwap_change": p1 / p0 - 1,
                "basket_change": basket1 / basket0 - 1,
                "relative_change": (p1 / basket1) / (p0 / basket0) - 1,
                "dd": float(dd[trough]),
                "dd_peak": left - 1 + peak * 5,
                "dd_bottom": left - 1 + trough * 5,
                "min30": float(r30.min()),
                "sales": int(v),
                "profit": int(tp),
                "profit_fraction": float(tp / v) if v else None,
                "active_gain": int(raw["active_gain"][s, lo:hi].sum()),
                "rights_avg": float(raw["rights_held"][s, lo:hi].mean())
                if "rights_held" in raw
                else None,
                "rights_net": int(raw["rights_net"][s, lo:hi].sum())
                if "rights_net" in raw
                else None,
                "net_trend": int(raw["trend"][s, lo:hi].sum()),
            }


def concurrent(m, a, raw, records):
    """For every S5 highlight also report contemporaneous behavior in S1 to S4."""
    main = next(r for r in records if r["phase"] == "full" and r["stock"] == "S5")
    for label, key in (
        ("drop", "min30_tick"),
        ("profit", "peak_tick"),
        ("cluster", "share_tick"),
    ):
        t = main[key]
        if t is None or (label == "profit" and main["peak_qty"] == 0):
            continue
        i = int(t) // 5
        last = i + 6
        rng = slice(i + 1, last + 1)
        for s, stock in enumerate(NAMES):

            def amount(k, stock_index=s, section=rng):
                return int(raw[k][stock_index, section].sum())

            c = a[s, C]
            profit = amount("taken")
            total = amount("active")
            sellers = int(raw["sellers_30"][s, last])
            require(
                0 <= sellers <= profit <= total, "unreconciled simultaneous order flow"
            )
            yield {
                "s5_event": label,
                "stock": stock,
                "from_tick": int(t),
                "to_tick": int(t) + 30,
                "p0": int(c[i]),
                "p1": int(c[last]),
                "change": float(c[last] / c[i] - 1),
                "min_price": int(a[s, L, rng].min()),
                "p200": int(c[last + 40]) if last + 40 < len(c) else None,
                "center0": a[s, D, i] / 100000,
                "center1": a[s, D, last] / 100000,
                "volume": int(a[s, V, rng].sum()),
                "active": total,
                "active_gain": amount("active_gain"),
                "profit": profit,
                "sellers": sellers,
                "profit_fraction": profit / total if total else None,
                "trail": amount("trailing"),
                "recent_loss_active_sales": amount("loss_hits")
                if (m["rights"] or {}).get("tenure")
                else None,
                "recent_grant_active_buys": amount("grant_buys")
                if (m["rights"] or {}).get("tenure")
                else None,
                **{f"net_{k}": amount(k) for k in ROLES},
                "net_research": -sum(amount(k) for k in ROLES),
            }


def concentration(a, raw):
    """The preselected 30-tick windows and shorter 5-tick sensitivity check."""
    for width in [6, 1]:
        yield from window_stats(a, raw, width)


def window_stats(a, raw, width):
    for s, stock in enumerate(NAMES):
        c = a[s, C]
        active = roll(raw["active"][s], width)[1:]
        taken = roll(raw["taken"][s], width)[1:]
        sellers = raw[f"sellers_{width * 5}"][s, width:]
        drop = c[width:] / c[:-width] - 1
        loss5 = 100 * c[width:] <= 95 * c[:-width]
        loss10 = 100 * c[width:] <= 90 * c[:-width]
        peak = int(taken.argmax())
        follow = 100 * c[width + 1 :] <= 95 * c[width:-1]
        follow30 = 100 * c[width + 6 :] <= 95 * c[width:-6]
        after_peak = peak + width
        for pct in (10, 20, 30):
            choose = (sellers >= 5) & (active > 0) & (taken * 100 >= active * pct)
            share = np.divide(
                taken, active, out=np.zeros(len(taken), dtype=float), where=active > 0
            )
            yield {
                "stock": stock,
                "width": 5 * width,
                "minimum_sellers": 5,
                "complete_next5": int(choose[:-1].sum()),
                "complete_next30": int(choose[:-6].sum()),
                "next5_fall5": int((follow & choose[:-1]).sum()),
                "next30_fall5": int((follow30 & choose[:-6]).sum()),
                "peak_qty": int(taken[peak]),
                "peak_sellers": int(sellers[peak]),
                "peak_start": peak * 5 + 4,
                "peak_active": int(active[peak]),
                "peak_ret": float(drop[peak]),
                "peak_follow5": float(c[after_peak + 1] / c[after_peak] - 1)
                if after_peak + 1 < len(c)
                else None,
                "peak_follow30": float(c[after_peak + 6] / c[after_peak] - 1)
                if after_peak + 6 < len(c)
                else None,
                "peak_internal_dd": float(
                    (
                        c[peak : after_peak + 1]
                        / np.maximum.accumulate(c[peak : after_peak + 1])
                        - 1
                    ).min()
                ),
                "min_share_pct": pct,
                "windows": len(active),
                "selected": int(choose.sum()),
                "down5": int((loss5 & choose).sum()),
                "down10": int((loss10 & choose).sum()),
                "up": int((choose & (drop > 0)).sum()),
                "min_ret": float(drop[choose].min()) if choose.any() else None,
                "median_ret": float(np.median(drop[choose])) if choose.any() else None,
                "down5_total": int(loss5.sum()),
                "any_tp_down5": int((loss5 & (taken > 0)).sum()),
                "down10_total": int(loss10.sum()),
                "any_tp_down10": int((loss10 & (taken > 0)).sum()),
                "max_share_down5": float(share[loss5].max()) if loss5.any() else None,
                "max_share_down10": float(share[loss10].max())
                if loss10.any()
                else None,
            }
