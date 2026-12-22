"""Event definitions. Only the descriptive peak label can read future prices."""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from dividend_reversals import vwap
from dividend_turn_metrics import require
from dividend_windows import read

# Each measurement is indexed by a completed 20-tick bar. The caller also
# checks missing trades. Never let an empty bar represent a flat return.
UNIVERSE = tuple(s for s in range(10) if s != 4)
OPEN = 1200
FLOAT = 402000


def prices(rows):
    return [vwap(rows, i) for i in range(3, len(rows), 4)]


def price_change(a, b):
    return 100 * (b / a - 1) if a and b is not None else None


def time_at(i):
    return 20 * i + 19


def period(rows, i, j):
    """Both 20-tick end indices included, returning the underlying five-tick rows."""
    return rows[4 * i : 4 * (j + 1)]


def locked(series):
    count = basis = 0
    out = []
    for j, r in enumerate(series):
        count += r["qualified"] - r["unqualified"]
        basis += r["qualified_basis_delta"]
        if j % 4 == 3:
            out.append((count, basis / count if count else None))
    return out


@dataclass(frozen=True)
class Pattern:
    prior: int = 3
    burst: int = 4
    plunge: int = 6
    # 100 ticks for two consecutive prices under the drawdown threshold.
    horizon: int = 5
    elevated: bool = True


MAIN = Pattern()
BROAD = Pattern(elevated=False)
SEVERE = Pattern(burst=6, plunge=10)
SLOW = Pattern(horizon=8)
BORDER = Pattern(prior=2, burst=3, plunge=5)


def accelerating(p, i, rule=MAIN):
    """A trailing 240 ticks only. No reference to a future local maximum."""
    if i < 12 or i >= len(p) or None in p[i - 12 : i + 1]:
        return False
    a, b, c = p[i - 12], p[i - 3], p[i]
    # Filter a deep rebound even if it punctures the original opening price.
    if rule.elevated and (
        b < OPEN or c * 100 < 105 * OPEN or min(p[i - 12 : i - 2]) * 100 < 97 * OPEN
    ):
        return False
    return (
        b * 100 >= a * (100 + rule.prior)
        and c * 100 >= b * (100 + rule.burst)
        and 2 * (c - b) * a >= (b - a) * b
        and c >= max(p[i - 12 : i])
        and sum(p[j + 1] > p[j] for j in range(i - 12, i - 3)) >= 5
    )


def confirm(p, i, rule=MAIN):
    """An ex-post A shape. No later higher high within the specified horizon."""
    end = i + rule.horizon
    if (
        end >= len(p)
        or not accelerating(p, i, rule)
        or None in p[i + 1 : end + 1]
        or max(p[i + 1 : end + 1]) > p[i]
    ):
        return None
    for j in range(i + 2, end + 1):
        if 100 * max(p[j - 1], p[j]) <= (100 - rule.plunge) * p[i]:
            return j
    return None


def first(p, rule=MAIN, start=0):
    for i in range(max(12, start), len(p) - rule.horizon):
        end = confirm(p, i, rule)
        if end is not None:
            return i, end
    return None


def sustained(p, i):
    """Ask whether the *earlier* 300 ticks, excluding the 60-tick burst,
    gained 5% and advanced by at least 0.5% in three separate blocks."""
    if i < 18 or i >= len(p) or None in p[i - 18 : i - 2]:
        return False
    levels = p[i - 18 : i - 2 : 3]
    return (
        100 * levels[-1] >= 105 * levels[0]
        and sum(1000 * end >= 1005 * start for start, end in itertools.pairwise(levels))
        >= 3
    )


def alignment(bars, start=0):
    """Vary how the tape is binned, never resample the price of a single print.

    The main event is always the first one on the original grid. On another
    grid *any* peak within one bar of that peak counts as a match. Later
    unrelated A shapes on the same path do not rescue a missing match.
    """
    result = {}
    peak = None
    matches = 0
    for offset in range(4):
        p = prices(bars[offset:])
        hits = [
            i
            for i in range(12, len(p) - MAIN.horizon)
            if 20 * i + 5 * offset >= start and confirm(p, i) is not None
        ]
        result[f"shift{5 * offset}"] = int(bool(hits))
        if not offset:
            trends = [i for i in hits if sustained(p, i)]
            result["lead300"] = int(bool(trends))
            erased = [i for i in trends if min(p[i + 1 : i + 3]) <= p[i - 3]]
            result["lead300_retraced"] = int(bool(erased))
            if erased:
                result["lead300_retraced_tick"] = time_at(erased[0])
        if not offset and hits:
            i = hits[0]
            peak = time_at(i)
            tail = p[i + 1 : i + 6]
            result.update(
                peak_tick=peak,
                advance_pct=price_change(p[i - 12], p[i - 3]),
                surge_pct=price_change(p[i - 3], p[i]),
                fall40=-price_change(p[i], p[i + 2]),
                fall100=-price_change(p[i], min(tail)),
                retraced40=int(min(tail[:2]) <= p[i - 3]),
                retraced100=int(min(tail) <= p[i - 3]),
                below_start=int(min(tail) <= p[i - 12]),
            )
        if peak is not None:
            matches += any(abs(time_at(j) + 5 * offset - peak) <= 20 for j in hits)
    result["matches"] = matches
    return result


def first_anchor(prices_by_stock, records, arm):
    """Choose the first opportunity per seed; stock number resolves ties.
    Decisions use no later trades. Require time to measure the next 200 ticks.
    """
    require(
        arm in ("original", "hold", "rotate", "high", "high_s3"), "unknown treatment"
    )
    balance = {s: locked(records[s]) for s in UNIVERSE} if arm == "hold" else {}
    start = 25 if arm == "high_s3" else 12
    universe = (2,) if arm == "high_s3" else UNIVERSE
    for i in range(start, len(prices_by_stock[0]) - 10):
        for s in universe:
            p = prices_by_stock[s]
            if None in p[i - 5 : i + 1]:
                continue
            if arm == "hold":
                n, avg = balance[s][i]
                hit = (
                    n * 40 >= FLOAT
                    and avg
                    and 97 * avg <= 100 * p[i] < 100 * avg
                    and 100 * p[i] >= 101 * p[i - 3]
                )
            elif arm in ("rotate", "high", "high_s3"):
                hit = (
                    accelerating(p, i, BROAD if arm == "rotate" else MAIN)
                    and p[i] >= 1.05 * OPEN
                    and sum(
                        r["chase_filled"] + r["chase_passive"]
                        for r in period(records[s], i - 2, i)
                    )
                    >= 1000
                )
            else:
                hit = p[i] * 1000 >= OPEN * 1025 and p[i] * 1000 >= p[i - 5] * 1025
            if hit:
                return i, s
    return None


def anchor(folder, arm):
    rows = read(folder / "bars.json")["bars"]
    pressure = read(folder / "pressure.json") if arm != "original" else None
    return first_anchor([prices(r) for r in rows], pressure, arm)


def future(p, i, basis=None):
    """All branches have exactly 200 ticks after the common decision time."""
    window = p[i : i + 11]
    require(len(window) == 11 and all(window), "incomplete matched future")
    start = window[0]
    peak = max(window)
    high = window.index(peak)
    # Maximum 40-tick fall. Denominators and horizon stay fixed even when
    # one path reaches its high later. No artificial drop for missing bars.
    draw = [max(0, -price_change(window[k - 2], window[k])) for k in range(2, 11)]
    marker = next(
        (k for k in range(1, 11) if window[k] * 100 <= 94 * max(window[:k])), None
    )
    crest = next((j for j in range(i, i + 6) if confirm(p, j) is not None), None)
    result = {
        "peak200_cents": peak,
        "runup100": price_change(start, max(window[:6])),
        "runup200": price_change(start, peak),
        "peak_delay": high * 20,
        "drop40": max(draw),
        "drop6_by60": int(marker is not None and marker <= 3),
        "drop6_by100": int(marker is not None and marker <= 5),
        "drop6_by200": int(marker is not None),
        "high_a": int(crest is not None),
        "retraced40": int(
            crest is not None and min(p[crest + 1 : crest + 3]) <= p[crest - 3]
        ),
        "retraced100": int(
            crest is not None and min(p[crest + 1 : crest + 6]) <= p[crest - 3]
        ),
        "broad_a": int(any(confirm(p, j, BROAD) is not None for j in range(i, i + 6))),
    }
    if basis is not None:
        result.update(
            reach_cost=int(peak >= basis),
            clear_cost=int(100 * peak >= basis * 101),
            excess_cost=price_change(basis, peak),
        )
    for n in (20, 40, 60, 100, 200):
        result["ret" + str(n)] = price_change(start, window[n // 20])
    return result


def pressure_sums(rows):
    data = {k: sum(r[k] for r in rows) for k in rows[0]}
    chase = data["chase_filled"] + data["chase_passive"]

    def ratio(n, d):
        return n / d if d else None

    return {
        **data,
        "chase": chase,
        "mean_bid": ratio(data["bid_depth"], data["samples"]),
        "mean_ask": ratio(data["ask_depth"], data["samples"]),
        "two_sides": ratio(100 * data["two_sided"], data["samples"]),
        "spread": ratio(data["spread_sum"], data["two_sided"]),
        "full_pct": ratio(100 * data["at_capacity"], data["rush_decisions"]),
        "recovery_age": ratio(data["recovered_age_qty"], data["recovered"]),
        "net_premium": ratio(data["release_floor"] * 100, data["release_basis"]),
    }


def selected_window(rows, prefix):
    return {
        prefix + k: v
        for k, v in pressure_sums(rows).items()
        if k
        in (
            "chase",
            "chase_passive",
            "sprint_filled",
            "release_filled",
            "within_1pct",
            "above_2pct",
            "release_to_earners",
            "release_to_trend",
            "release_to_fade",
            "sprint_to_earners",
            "sprint_to_fade",
            "recovered",
            "net_premium",
            "stop_pullback",
            "stop_stale",
            "stop_risk",
            "mean_bid",
            "mean_ask",
        )
    }


def fork_effect(source, branch, i, s, kind):
    """Validate full, ten-stock history before making a single-stock comparison."""
    off, off_flows, off_log = source
    on, on_flows, on_log = branch
    for a, b in ((off, on), (off_flows, on_flows), (off_log, on_log)):
        for prev, now in zip(a, b, strict=True):
            require(prev[: 4 * (i + 1)] == now[: 4 * (i + 1)], "fork changed history")
    require(
        first_anchor([prices(col) for col in off], off_log, kind) == (i, s),
        "not first available opportunity",
    )
    p = prices(off[s])
    q, basis = locked(off_log[s])[i] if kind == "hold" else (0, None)
    result = {
        "stock": s + 1,
        "tick": time_at(i),
        "start_cents": p[i],
        # All six possible 240-tick uptrends contain these completed bars.
        "common_floor_cents": min(p[i - 7 : i - 2])
        if None not in p[i - 7 : i - 2]
        else None,
        "locked_shares": q,
        "basis_cents": basis,
    }
    values = []
    for side, (a, f, log) in zip(("before", "after"), (source, branch), strict=True):
        val = future(prices(a[s]), i, basis)
        val.update(selected_window(period(log[s], i + 1, i + 10), ""))
        val.update(selected_window(period(log[s], i + 1, i + 2), "early_"))
        rows = period(a[s], i + 1, i + 10)
        val.update(
            income_net=sum(sum(b["net_slots"][:4]) for b in rows),
            trend_net=sum(b["net_slots"][4] for b in rows),
            flow_net=sum(b["net_slots"][7] for b in rows),
            profit=sum(x["profit_filled"] for x in period(f[s], i + 1, i + 10)),
        )
        result.update({side + "_" + key: v for key, v in val.items()})
        values.append(val)
    for key, value in values[1].items():
        if value is not None and values[0][key] is not None:
            result["diff_" + key] = value - values[0][key]
    return result


def by_stock(bars):
    rows = []
    for s in UNIVERSE:
        p = prices(bars[s])
        peak = first(p)
        rises = sum(accelerating(p, i) for i in range(12, len(p) - MAIN.horizon))
        valid = list(filter(None, p))
        rows.append(
            {
                "stock": s + 1,
                "high_a": int(peak is not None),
                "first_peak": time_at(peak[0]) if peak else None,
                "broad_a": int(bool(first(p, BROAD))),
                "severe": int(bool(first(p, SEVERE))),
                "relaxed": int(bool(first(p, BORDER))),
                "slower": int(bool(first(p, SLOW))),
                "accelerating": int(rises > 0),
                "full_windows": sum(
                    None not in p[i - 12 : i + 6] for i in range(12, len(p) - 5)
                ),
                "empty": len(p) - len(valid),
                "minimum": min(valid) if valid else None,
                "maximum": max(valid) if valid else None,
                "close": p[-1],
            }
        )
    return rows


def anatomy(bars, flows, log, i, j):
    raw = period(bars, i, j)
    flow = period(flows, i, j)
    pressure = pressure_sums(period(log, i, j))
    vol = sum(r["volume"] for r in raw)
    return {
        **pressure,
        "from_tick": time_at(i) - 19,
        "to_tick": time_at(j),
        "volume": vol,
        "seller_taker": vol - pressure["buy_taker"],
        "income_net": sum(sum(b["net_slots"][:4]) for b in raw),
        "trend_net": sum(b["net_slots"][4] for b in raw),
        "fade_net": sum(b["net_slots"][5] for b in raw),
        "flow_net": sum(b["net_slots"][7] for b in raw),
        "maker_net": sum(f["maker_net"] for f in flow),
        "profit": sum(f["profit_filled"] for f in flow),
    }


def classify(bars, flows, log, start=0):
    p = prices(bars)
    peak = first(p, start=start)
    if not peak:
        return
    i, j = peak
    meta = {
        "peak_tick": time_at(i),
        "confirmed": time_at(j),
        "begin_cents": p[i - 12],
        "launch_cents": p[i - 3],
        "peak_cents": p[i],
        "after_cents": p[i + 2],
        "trough_cents": min(p[i + 1 : i + 6]),
        "prior_pct": price_change(p[i - 12], p[i - 3]),
        "burst_pct": price_change(p[i - 3], p[i]),
        "after40_pct": price_change(p[i], p[i + 2]),
        "draw100_pct": price_change(p[i], min(p[i + 1 : i + 6])),
    }
    for phase, a, b in (
        ("advance", i - 11, i - 3),
        ("surge", i - 2, i),
        ("last20", i, i),
        ("first20", i + 1, i + 1),
        ("first40", i + 1, i + 2),
        ("fall", i + 1, i + 5),
    ):
        yield {**meta, "phase": phase, **anatomy(bars, flows, log, a, b)}
