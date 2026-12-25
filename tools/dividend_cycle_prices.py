"""Use actual completed five-tick candles only. No interpolation over a dry book."""

import math
from itertools import groupby, pairwise
from statistics import mean, median

import numpy as np
from dividend_cycle_economy import pct
from dividend_five_check import require

# Candle fields, for offline charting. Price and turnover in cents, center
# and sample in 1/result["scale"] cents. Zero marks a missing price only.
FIELDS = [
    "end",
    "open",
    "close",
    "low",
    "high",
    "volume",
    "turnover",
    "center",
    "sample",
    "public",
    "trades",
    "other",
    "private_net",
    "trend",
    "fade",
    "quotes",
]


def candle(rows, background, center, public_start):
    traded = [b for b in rows if b["trades"]]
    slots = [sum(b["net_slots"][i] for b in rows) for i in range(8)]
    total = sum(b["net_public"] for b in rows)
    return [
        rows[-1]["end"],
        traded[0]["open"] if traded else 0,
        traded[-1]["close"] if traded else 0,
        min((b["low"] for b in traded), default=0),
        max((b["high"] for b in traded), default=0),
        sum(b["volume"] for b in rows),
        sum(b["turnover_cents"] for b in rows),
        round(float(center), 5),
        round(mean(b["mean_sample"] for b in rows), 5),
        public_start + total,
        sum(b["trades"] for b in rows),
        round(background, 2) if background else 0,
        sum(slots[:4]),
        slots[4],
        slots[5],
        slots[6],
    ]


def stock_entries(people, focus):
    """Issue time, new float, and the part assigned to public traders."""
    return iter(
        sorted(
            (v["tick"], v["qty"], 0 if a["eligible"] else v["qty"])
            for a in people
            for v in a.get("outside", {}).get("issues", [])
            if v["stock"] == focus
        )
    )


def series_data(result, levels, bars, people, focus, width):
    require(width > 0 and width % 5 == 0, "candle width must be a multiple of 5")
    others = [v for i, v in enumerate(bars) if i != focus]
    reference = [
        sum(b["close"] for b in row) / len(row)
        if all(b["trades"] for b in row)
        else None
        for row in zip(*others, strict=True)
    ]
    public = sum(
        a["opening_shares"][focus]
        for a in people
        if "policy" in a and not a["eligible"]
    )
    series = bars[focus]
    candles = []
    issues = stock_entries(people, focus)
    issue = next(issues, None)
    n = width // 5
    for i in range(0, len(series), n):
        part = series[i : i + n]
        back = next((v for v in reversed(reference[i : i + n]) if v is not None), None)
        end = part[-1]["end"]
        while issue and issue[0] <= end:
            public += issue[2]
            issue = next(issues, None)
        x = candle(part, back, levels[focus, end], public)
        candles.append(x)
        public = x[9]
    require(
        public
        == sum(
            a["closing_shares"][focus]
            for a in people
            if "policy" in a and not a["eligible"]
        ),
        "ownership from matched fills",
    )
    return candles


def drawdown(series, opening):
    peak, peak_at = opening, -1
    worst = {
        "drawdown_pct": 0.0,
        "peak": opening / 100,
        "peak_at": -1,
        "trough": opening / 100,
        "trough_at": -1,
        "recovery_at": None,
    }
    for b in series:
        close = b["close"]
        if close is None:
            continue
        if close >= peak:
            peak, peak_at = close, b["end"]
        dd = 100 * (1 - close / peak)
        if dd > worst["drawdown_pct"]:
            worst.update(
                drawdown_pct=dd,
                peak=peak / 100,
                peak_at=peak_at,
                trough=close / 100,
                trough_at=b["end"],
                recovery_at=None,
            )
    if worst["drawdown_pct"]:
        worst["recovery_at"] = next(
            (
                b["end"]
                for b in series
                if b["end"] > worst["trough_at"]
                and b["close"] is not None
                and b["close"] >= round(worst["peak"] * 100)
            ),
            None,
        )
    return worst


def window(rows):
    closes = [b["close"] for b in rows if b["trades"]]
    volume = sum(b["volume"] for b in rows)
    turnover = sum(b["turnover_cents"] for b in rows)
    return {
        "first": closes[0] / 100 if closes else None,
        "last": closes[-1] / 100 if closes else None,
        "median": median(closes) / 100 if closes else None,
        "p10": float(np.percentile(closes, 10)) / 100 if closes else None,
        "p90": float(np.percentile(closes, 90)) / 100 if closes else None,
        "high": max((b["high"] for b in rows if b["trades"]), default=0) / 100
        if closes
        else None,
        "low": min((b["low"] for b in rows if b["trades"]), default=0) / 100
        if closes
        else None,
        "vwap": turnover / volume / 100 if volume else None,
        "volume": volume,
        "trades": sum(b["trades"] for b in rows),
        "active_pct": pct(len(closes), len(rows)),
        "net_public": sum(b["net_public"] for b in rows),
    }


def prices(result, path, levels, bars, stock):
    t = result["ticks"]
    rows = bars[stock]
    st = result["stocks"][stock]
    opening = path["opening"][stock]
    tt = t * 19 // 20
    tail = window(rows[(tt + 4) // 5 :])
    # Changes are close-to-close in nonoverlapping 500-tick intervals with
    # a real last close. Do not bridge missing end candles.
    clock = [b["close"] for b in rows if (b["end"] + 1) % 500 == 0]
    chg = [100 * math.log(y / x) for x, y in pairwise(clock) if x and y]
    last = window(rows)
    ramp_at = result["settings"]["five"].get("growth_ticks", t) // 50
    first = window(rows[:ramp_at])
    after = rows[ramp_at:]
    target = levels[stock]
    return {
        "stock": st["stock"],
        "open_price": opening / 100,
        "mark": st["mark"] / 100,
        "center0": float(target[0]),
        "center1": float(target[-1]),
        "min_center": float(target.min()),
        "max_center": float(target.max()),
        "center_down_ticks": int(np.sum(np.diff(target) < 0)),
        **last,
        "pre_vwap": first["vwap"],
        "pre_close": first["last"],
        "tail_vwap": tail["vwap"],
        "tail_median": tail["median"],
        "tail_low": tail["low"],
        "tail_high": tail["high"],
        "tail_p10": tail["p10"],
        "tail_p90": tail["p90"],
        "tail_active_pct": tail["active_pct"],
        "tail_volume": tail["volume"],
        "tail_trades": tail["trades"],
        "tail_net_public": tail["net_public"],
        "tail_multiple": tail["vwap"] * 100 / opening if tail["vwap"] else None,
        "vwap_from_pre": tail["vwap"] / first["vwap"]
        if tail["vwap"] and first["vwap"]
        else None,
        "volatility_500_pct": float(np.std(chg, ddof=1)) if len(chg) > 1 else None,
        "down_500_pct": pct(sum(x < 0 for x in chg), len(chg)),
        "largest_drop_500_pct": 100 * math.expm1(min(chg) / 100) if chg else None,
        "big_drop_count": sum(x < 100 * math.log(0.9) for x in chg),
        **drawdown(rows, opening),
        "post_dd_pct": drawdown(after, round((first["last"] or opening / 100) * 100))[
            "drawdown_pct"
        ],
        "spread_cents": st["mean_spread_cents"],
        "depth": st["mean_thinner_depth"],
        "two_sided_pct": pct(st["two_sided"], st["book_samples"]),
        "last_trade_tick": st["last_trade_tick"],
        "longest_gap": 5 * st["longest_empty_bars"],
    }


def phases(result, levels, bars, focus, people):
    """Twenty equal windows. The last 5% has an exactly constant center."""
    n = len(bars[focus])
    public = sum(
        a["opening_shares"][focus]
        for a in people
        if "policy" in a and not a["eligible"]
    )
    supply = result["stocks"][focus]["initial_shares"]
    issues = stock_entries(people, focus)
    issue = next(issues, None)
    out = []
    for k in range(20):
        l, r = k * n // 20, (k + 1) * n // 20
        rows = bars[focus][l:r]
        part = window(rows)
        end = rows[-1]["end"]
        centers = levels[focus, l * 5 : end + 1]
        rest = [window(s[l:r])["vwap"] for i, s in enumerate(bars) if i != focus]
        while issue and issue[0] <= end:
            supply += issue[1]
            public += issue[2]
            issue = next(issues, None)
        public += part["net_public"]
        other = mean(rest) if all(rest) else None
        out.append(
            {
                "fraction_pct": 5 * (k + 1),
                "start": l * 5,
                "end": end,
                "center": float(centers[-1]),
                "center_mean": float(centers.mean()),
                "others_vwap": other,
                "relative": part["vwap"] / other if part["vwap"] and other else None,
                "public_pct": pct(public, supply),
                **part,
            }
        )
    return out


def squeeze_balances(balances, bars, focus, width):
    """A linked after-step view, in personal tick time. Not a clearing ledger."""
    data = []
    for t, group in groupby(balances, key=lambda row: row["tick"]):
        if (t + 1) % width != 0 and t != bars[focus][-1]["end"]:
            continue
        rows = {a["group"]: a for a in group}
        data.append(
            [
                t,
                *[
                    rows.get(name, {}).get("trading", 0)
                    for name in (
                        "carry",
                        "rotation",
                        "discount",
                        "shield",
                        "trend",
                        "fade",
                        "spread",
                        "flow",
                        "maker",
                    )
                ],
                *[
                    sum(row.get(k, 0) for row in rows.values())
                    for k in (
                        "cash",
                        "available",
                        "received",
                        "combos",
                        "fees",
                        "deposited",
                        "withdrawn",
                        "rebates",
                    )
                ],
                sum(
                    row["shares"][focus]
                    for name, row in rows.items()
                    if name in {"carry", "rotation", "discount", "shield"}
                ),
                sum(row["fully_reserved"] for row in rows.values()),
            ]
        )
    return data
