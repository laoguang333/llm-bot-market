"""Ex-post checks and event measurements. No lookahead in event selection."""

from __future__ import annotations

import hashlib
import itertools
import json
from collections import defaultdict
from statistics import mean

from dividend_reversals import EXITS, triggers, vwap
from dividend_windows import read

STYLES = ("carry", "rotation", "discount", "shield", "trend", "fade", "spread", "flow")
SIGNALS = (
    "mean_center",
    "mean_sample",
    "positive_fraction",
    "positive_sample_fraction",
)
ROLE_FIELDS = (
    "source",
    "price_memory",
    "valuation_interval",
    "entry_bps",
    "exit_bps",
    "drawdown_limit_bps",
    "cooldown",
)


def change(before, after):
    return 100 * (after / before - 1) if before and after is not None else None


def percent(num, den):
    return 100 * num / den if den else None


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def same(book, key, value):
    v = hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).digest()
    require(book.setdefault(key, v) == v, f"paired inputs differ {key}")


def portfolio(folder, m, u, bars, flows, pairs):
    """Check all 4,004 accounts without retaining their histories."""
    positions = defaultdict(lambda: [0] * 10)
    totals = defaultdict(lambda: [0] * 7)
    assignments = []
    params = []
    hold = []
    with (folder / "accounts.jsonl").open(encoding="utf8") as file:
        for i, line in enumerate(file):
            r = json.loads(line)
            g = r["group"]
            require(
                r["id"] == i
                and r["excess"]
                == r["marked"] - r["passive"]
                == r["cash_change"] + r["residual_mark"] - r["passive_dividends"],
                "account equation",
            )
            if g not in ("oracle", "chart"):
                p = r["policy"]
                slot = r["slot"]
                require(
                    (STYLES[slot] == g or (slot == 6 and g == "maker"))
                    and p["style"] == g
                    and p["trading_only"] == (slot >= 4)
                    and r["initial"] == 2_400_000
                    and min(r["inventory_change"]) >= -100,
                    "role/account mismatch",
                )
                if slot >= 4:
                    require(
                        r["dividends"] == r["passive_dividends"] == 0, "income leak"
                    )
                # Membership, actual buy-and-hold payout and parameters.
                assignments.append((i, 4 if slot in (4, 5) else slot))
                params.append((i, slot, *(p[k] for k in ROLE_FIELDS)))
                hold.append(r["passive_dividends"])
            for j, d in enumerate(r["inventory_change"]):
                positions[g][j] += d
            for j, k in enumerate(
                (
                    "marked",
                    "passive",
                    "cash_change",
                    "dividends",
                    "fees",
                    "residual_mark",
                    "residual_abs_shares",
                )
            ):
                totals[g][j] += r[k]
    require(
        len(assignments) == 4000 and set(totals) == set(u["groups"]), "missing people"
    )
    same(pairs, ("roles", m.seed, m.pct), assignments)
    same(pairs, ("prefs", m.seed, m.pct, m.trend), params)
    same(pairs, ("hold", m.seed, m.pct, m.ticks, m.case), hold)
    for s, series in enumerate(bars):
        require(sum(q[s] for q in positions.values()) == 0, "missing inventory")
        for j, g in enumerate(STYLES):
            actual = positions[g][s] + (positions["maker"][s] if j == 6 else 0)
            require(
                sum(b["net_slots"][j] for b in series) == actual,
                "flow differs from portfolio",
            )
        if flows:
            require(
                sum(r["maker_net"] for r in flows[s]) == positions["maker"][s],
                "maker inventory",
            )
    out = {}
    for g, (marked, passive, cash, paid, fees, mark, units) in totals.items():
        q = u["groups"][g]
        require(
            (marked, passive, paid, fees)
            == (q["marked"], q["hold_marked"], q["paid"], q["fees"]),
            "group finance",
        )
        out[g] = {
            "count": q["count"],
            "absolute_yuan": (marked - q["start"]) / 100,
            "excess_yuan": (marked - passive) / 100,
            "cash_change_yuan": cash / 100,
            "residual_yuan": mark / 100,
            "extra_income_yuan": (paid - q["passive_paid"]) / 100,
            "fees_yuan": fees / 100,
            "residual_shares": units,
            "excess_per_bot": (marked - passive) / (100 * q["count"]),
        }
    return out


def verify_pairs(folder, m, u, bars, flows, pairs):
    people = read(folder / "activity.json")
    for k in ("ordinary", "seats"):
        require(len(people[k]) == m.ticks, "wrong clock horizon")
        if m.threads == 1:
            same(
                pairs,
                ("activity", m.seed, m.ticks, k),
                [(x["active"], x["entered"]) for x in people[k]],
            )
    same(
        pairs,
        ("contracts", m.seed, m.pct, m.case, m.ticks),
        [[tuple(b[k] for k in SIGNALS) for b in col] for col in bars],
    )
    if m.case in ("step", "flat", "instant"):
        same(pairs, ("s3-prefix", m.seed, m.arm), [b[:100] for b in bars])
        same(pairs, ("s3-trades", m.seed, m.arm), [b[:100] for b in flows])
        same(
            pairs,
            ("other-earnings", m.seed, m.pct),
            [
                [tuple(b[k] for k in SIGNALS) for b in col]
                for s, col in enumerate(bars)
                if s != 2
            ],
        )
        s3 = bars[2]
        plateau = {"step": 159, "flat": 0, "instant": 100}[m.case]
        expected = 0 if m.case == "flat" else 18
        require(
            abs(s3[-1]["mean_center"] - s3[0]["mean_center"] - expected) < 1e-8,
            "wrong S3 income",
        )
        require(
            all(b["mean_center"] == s3[-1]["mean_center"] for b in s3[plateau:]),
            "late shock",
        )
        require(
            all(b["mean_center"] == b["mean_sample"] for col in bars for b in col),
            "unexpected cash noise",
        )
        require(
            u["groups"]["chart"]["count"] == 4 and "oracle" not in u["groups"],
            "informed seat",
        )
    if m.case in ("fixed", "static", "neutral"):
        require(
            all(b["mean_center"] == col[0]["mean_center"] for col in bars for b in col),
            "center moved",
        )
        if m.case == "neutral":
            require(
                u["groups"]["chart"]["count"] == 4 and "oracle" not in u["groups"],
                "informed seat",
            )
            require(
                all(col[0]["mean_center"] > 0 for col in bars), "negative stock left"
            )
        if m.case != "static":
            require(
                all(b["mean_center"] == b["mean_sample"] for col in bars for b in col),
                "noisy fixed market",
            )
    return portfolio(folder, m, u, bars, flows, pairs)


def net(window):
    return {k: sum(b["net_slots"][i] for b in window) for i, k in enumerate(STYLES)}


def legs(bars, flows):
    """Gross deliveries and actual two-party volumes, including the 4 seats."""
    r = net(bars)
    r["income_net"] = sum(r[k] for k in STYLES[:4])
    r["seat_net"] = sum(b["net_oracle"] + b["net_chart"] for b in bars)
    if "net_early" in bars[0]:
        for k in ("net_early", "net_late", "net_resilient"):
            r[k] = sum(b[k] for b in bars)
        require(
            r["net_early"] + r["net_late"] + r["net_resilient"] == r["income_net"],
            "cohort versus policy exposure",
        )
    if flows:
        r.update({k: sum(b[k] for b in flows) for k in flows[0]})
        r["spread"] -= r["maker_net"]
        require(
            r["profit_filled"] == sum(r["profit_to_" + k] for k in EXITS),
            "profit counterparties",
        )
        require(
            r["income_net"] == r["outsider_to_earner"] - r["earner_to_outsider"],
            "payer exposure",
        )
    return r


def anatomy(bars, width):
    body = spread = doji = traded = flat = 0
    for col in bars:
        for i in range(0, len(col), width):
            chunk = [b for b in col[i : i + width] if b["volume"]]
            if not chunk:
                continue
            traded += 1
            value = abs(chunk[0]["open"] - chunk[-1]["close"])
            extent = max(r["high"] for r in chunk) - min(r["low"] for r in chunk)
            body += value
            spread += extent
            flat += extent == 0
            doji += value == 0
    return {
        f"{k}{width * 5}": v
        for k, v in {
            "range": spread / traded,
            "body": body / traded,
            "wick": (spread - body) / traded,
            "doji_pct": percent(doji, traded),
            "flat_pct": percent(flat, traded),
            "body_share": percent(body, spread),
            "traded_pct": percent(traded * width, sum(map(len, bars))),
        }.items()
    }


def market_summary(bars, flows, u):
    st = u["stocks"]
    samples = sum(s["book_samples"] for s in st)
    two = sum(s["two_sided"] for s in st)

    def bookmean(k):
        return sum(s["two_sided"] * (s[k] or 0) for s in st) / two if two else None

    result = {
        "threads": u["threads"],
        "ticks": u["ticks"],
        "trades": u["trades"],
        "orders": sum(d["orders"] for d in u["groups"].values()),
        "skipped": sum(d["skipped"] for d in u["groups"].values()),
        "rejects": sum(d["rejects"] for d in u["groups"].values()),
        "over_budget": sum(d["over_budget"] for d in u["groups"].values()),
        "active": u["activity"]["ordinary"]["active"],
        "rechecks": u["activity"]["ordinary"]["rechecks"],
        "delayed": u["activity"]["ordinary"]["delayed_fills"],
        "late_turnover": mean(s["last_quarter_turnover"] for s in st),
        "two_sided_pct": percent(two, samples),
        "spread_cents": bookmean("mean_spread_cents"),
        "thin_depth": bookmean("mean_thinner_depth"),
        "book_samples": samples,
        "penny_stocks": sum(any(b["low"] == 1 for b in col) for col in bars),
        "excess_yuan": sum(g["marked"] - g["hold_marked"] for g in u["groups"].values())
        / 100,
        "fees_yuan": sum(g["fees"] for g in u["groups"].values()) / 100,
    }
    for width in (1, 4, 10):
        result.update(anatomy(bars, width))
    if flows:
        result.update(
            legs([b for col in bars for b in col], [f for col in flows for f in col])
        )
        result["profit_earner_pct"] = percent(
            result["profit_to_earner"], result["profit_filled"]
        )
        result["maker_passive_pct"] = percent(result["maker_passive"], result["volume"])
    return result


def interval(series, flows, i, j):
    """Half-open for slices, inclusive tick boundaries for report readers."""
    return {
        "from": series[i]["end"] - 4,
        "to": series[j - 1]["end"],
        **legs(series[i:j], flows[i:j]),
    }


def outcome(col, f, i, stock):
    """Measure prices from an observable trigger, not the eventual peak."""
    prev, trigger = vwap(col, i - 20), vwap(col, i)
    require(prev and trigger, "missing trigger price")
    obs = [vwap(col, j) for j in range(i, i + 81, 4)]
    if not all(obs):
        raise ValueError("missing outcome price: no imputation")
    high = max(obs)
    peak = i + 4 * obs.index(high)
    cut = trigger * 0.985
    # Require two consecutive, non-overlapping VWAP observations to guard
    # against a wick or one transient print on a thin book.
    r = {
        "stock": stock + 1,
        "tick": col[i]["end"],
        "start_cents": prev,
        "at_cents": trigger,
        "rise_pct": change(prev, trigger),
        "center": col[i]["mean_center"],
        "center_range": max(b["mean_center"] for b in col[i - 20 : i + 81])
        - min(b["mean_center"] for b in col[i - 20 : i + 81]),
        "peak_tick": col[peak]["end"],
        "peak_cents": high,
        "more_up_pct": change(trigger, high),
        "from_peak_pct": change(high, obs[-1]),
        "reverse_ever": int(any(max(x, y) <= cut for x, y in itertools.pairwise(obs))),
        "half_retraced": int(max(obs[-2:]) <= (prev + trigger) / 2),
        "below_open": int(obs[-1] < 1200),
    }
    for horizon in (100, 200, 400):
        j = horizon // 20
        r[f"vwap{horizon}"] = obs[j]
        r[f"return{horizon}"] = change(trigger, obs[j])
        r[f"reverse{horizon}"] = int(max(obs[j - 1 : j + 1]) <= cut)
    r.update(legs(col[i + 1 : i + 81], f[i + 1 : i + 81]))
    return r


def phases(col, f, i):
    for label, a, b in (
        ("rise", -20, 0),
        ("first", 0, 12),
        ("next", 12, 40),
        ("late", 40, 80),
    ):
        yield {"phase": label, **interval(col, f, i + a + 1, i + b + 1)}


def rolling_recovery(col, i, horizon=800):
    """First 3% fall by +400, then two 20-tick VWAPs 3% above the running low.

    Stop at the first confirmation. A low at the end of the sample is
    never assumed to be a bottom. Keep short follow-ups separate.
    """
    if horizon < 400 or horizon % 20:
        raise ValueError("recovery horizon needs complete candles")
    last = i + horizon // 5
    hi = lo = i
    high = prev = vwap(col, i)
    require(high, "missing initial price")
    result = {"complete": int(last < len(col)), "fell": 0, "confirmed": 0}
    low = None
    for j in range(i + 4, min(last + 1, len(col)), 4):
        px = vwap(col, j)
        if not px:
            result["complete"] = 0
            result["missing_tick"] = col[j]["end"]
            break
        if low is None:
            if j > i + 80:
                break
            if px > high:
                high, hi = px, j
            if px <= high * 0.97:
                low, lo = px, j
                result.update(
                    fell=1,
                    peak_tick=col[hi]["end"],
                    fall_tick=col[j]["end"],
                    peak_cents=high,
                )
        elif px < low:
            low, lo = px, j
        elif min(prev, px) >= low * 1.03:
            result.update(
                confirmed=1,
                low_tick=col[lo]["end"],
                confirm_tick=col[j]["end"],
                low_cents=low,
                peak_drop=change(high, low),
                rebound=change(low, px),
                duration=(j - i) * 5,
            )
            break
        prev = px
    return result


def recovery_phases(col, f, result):
    if not result["confirmed"]:
        return
    peak = result["peak_tick"] // 5
    trough = result["low_tick"] // 5
    end = result["confirm_tick"] // 5
    yield from describe_swing(col, f, peak, trough, (("recovery", trough, end),))


def swing_phases(col, f, i):
    """Window lows are not necessarily local minima. See rolling_recovery."""
    peak = max(range(i, i + 81, 4), key=lambda j: vwap(col, j))
    trough = min(range(peak, i + 81, 4), key=lambda j: vwap(col, j))
    if peak == trough:
        return
    low, high = vwap(col, trough), vwap(col, peak)
    if low > 0.97 * high:
        return
    yield from describe_swing(col, f, peak, trough)


def describe_swing(col, f, peak, trough, extra=()):
    low, high = vwap(col, trough), vwap(col, peak)
    for label, a, b in (
        ("into_peak", peak - 20, peak),
        ("down", peak, trough),
        ("low", max(peak, trough - 20), trough),
        ("after_low", trough, trough + 20),
        ("to_end", trough, len(col) - 1),
        *extra,
    ):
        if b >= len(col) or b <= a:
            continue
        metrics = interval(col, f, a + 1, b + 1)
        holding = sum(sum(bar["net_slots"][:4]) for bar in col[: b + 1])
        buyers = {
            k: metrics[k]
            for k in (
                "income_net",
                "trend",
                "fade",
                "spread",
                "maker_net",
                "flow",
                "seat_net",
            )
        }
        largest = max(buyers, key=buyers.get)
        tied = sum(x == buyers[largest] for x in buyers.values()) > 1
        separate = {k: metrics[k] for k in (*STYLES, "maker_net", "seat_net")}
        largest_style = max(separate, key=separate.get)
        if sum(x == separate[largest_style] for x in separate.values()) > 1:
            largest_style = "tie"
        yield {
            "phase": label,
            "peak_cents": high,
            "trough_cents": low,
            "peak_drop": change(high, low),
            "peak_tick": col[peak]["end"],
            "trough_tick": col[trough]["end"],
            "return_pct": change(vwap(col, a), vwap(col, b)),
            "ticks": 5 * (b - a),
            "earner_change_since_open": holding,
            "earner_terminal_change": sum(sum(bar["net_slots"][:4]) for bar in col),
            "top_net_buyer": "tie" if tied else largest,
            "top_strategy": largest_style,
            **metrics,
        }


def stock_rows(bars, flows):
    for s, (col, f) in enumerate(zip(bars, flows, strict=True)):
        prices = [vwap(col, j) for j in range(3, len(col), 4)]
        valid = [p for p in prices if p]
        yield {
            "stock": s + 1,
            "low_cents": min(valid) if valid else None,
            "high_cents": max(valid) if valid else None,
            "last_cents": prices[-1],
            "first_center": col[0]["mean_center"],
            "last_center": col[-1]["mean_center"],
            "first_penny": next((b["end"] for b in col if b["low"] == 1), None),
            **legs(col, f),
        }


def event_rows(bars, flows):
    for i, s in triggers(bars):
        yield outcome(bars[s], flows[s], i, s)


def pricing(col, reference):
    out = {}
    for t in [499, 559, 799, 999, 1199, 1599, 1999]:
        i = t // 5
        v = vwap(col, i)
        out[f"v{t}"] = v
        out[f"premium{t}"] = change(vwap(reference, i), v)
    out["after_pct"] = change(out["v799"], out["v1999"])
    out["center_change"] = col[-1]["mean_center"] - col[99]["mean_center"]
    pp = [vwap(col, i) for i in range(159, len(col), 4)]
    require(all(pp), "missing S3 price")
    peak = max(pp)
    out["peak_tick"] = 799 + 20 * pp.index(peak)
    out["peak_cents"] = peak
    out["from_peak_pct"] = change(peak, pp[-1])
    # Maximum peak-to-later-trough loss after the positive shock is complete.
    # The last observation alone would miss crashes followed by a rebound.
    out["max_drawdown_after799"] = min(
        change(prev, now)
        for prev, now in zip(itertools.accumulate(pp, max), pp, strict=True)
    )
    out["drawdown10_after799"] = int(out["max_drawdown_after799"] <= -10)
    out["below799"] = int(max(pp[-2:]) <= pp[0] * 0.985)
    out["rise799"] = change(out["v499"], out["v799"])
    final_v = vwap(col, len(col) - 1, 80)
    final_ref = vwap(reference, len(reference) - 1, 80)
    require(final_v and final_ref, "missing final valuation")
    out["final400_cents"] = final_v
    out["premium_final400"] = change(final_ref, final_v)
    out["above_flat_final400"] = int(final_v > final_ref)
    return out


def verify_prefix(m, base, current):
    before, borders = base
    after, aorders = current
    n = m.start // 5
    require(n > 0 and not m.start % 5, "unmatched split time")
    for lhs, rhs in ((before, after), (borders, aorders)):
        require(
            all(a[:n] == b[:n] for a, b in zip(lhs, rhs, strict=True)),
            "pre-exit order changes",
        )
    crossings = triggers(before)
    i, s = crossings[0]
    require(i == n - 1, "future-dependent activation")
    return i, s
