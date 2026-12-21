"""Post-run account and OHLC checks. Does not enter the decision path."""

from collections import defaultdict
from itertools import pairwise
from math import log
from statistics import mean, median, quantiles

from dividend_profiles import ARMS, EARN, PUBLIC
from dividend_window_report import NEUTRAL, avg, check_bars, corr, paths, pct
from dividend_windows import read

RANGES = (
    "price_memory",
    "valuation_interval",
    "entry_bps",
    "exit_bps",
    "drawdown_limit_bps",
)


def rounded(data):
    return {k: round(v, 6) if isinstance(v, float) else v for k, v in data.items()}


def activity(folder, m, u):
    result = read(folder / "activity.json")
    for k in ("ordinary", "seats"):
        people = result[k]
        if len(people) != m.ticks or any(
            sum(r[f] for r in people) != u["activity"][k][f] for f in people[0]
        ):
            raise ValueError(f"schedule counts disagree in {folder}")
        if any(
            r["active"] < max(r["entered"], r["actions"], r["rechecks"])
            or r["progressed"] + r["unfilled"] != r["rechecks"]
            for r in people
        ):
            raise ValueError(f"invalid session accounting in {folder}")
    return result["ordinary"]


def load_accounts(folder, m, u, bars):
    """Validate eligibility, transaction accounting, positions and individually paired tags."""
    import json

    rows = defaultdict(list)
    slots = [[0] * 10 for _ in range(8)]
    everyone = [0] * 10
    signature = []
    with (folder / "accounts.jsonl").open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            r = json.loads(line)
            group = r["group"]
            if (
                r["id"] != i
                or r["excess"]
                != r["cash_change"] + r["residual_mark"] - r["passive_dividends"]
                or r["excess"] != r["marked"] - r["passive"]
            ):
                raise ValueError(f"invalid cash and inventory in {folder} account {i}")
            for j, x in enumerate(r["inventory_change"]):
                everyone[j] += x
            if group in ("chart", "oracle"):
                if r["dividends"] or r["initial"] != 12_000_000:
                    raise ValueError("unpaired seats")
                continue
            p = r["policy"]
            slot = r["slot"]
            zero = slot >= 4
            family = ARMS[m.arm][0]
            expected = (
                PUBLIC[slot - 4]
                if zero
                else (EARN[slot] if family == "mixed" else family)
            )
            if (
                r["initial"] != 2400000
                or r["initial_cash"] != 1200000
                or min(r["inventory_change"]) < -100
                or group != expected
                or p["style"] != group
                or p["trading_only"] != zero
                or p["relative_risk"] != zero
                or (zero and (r["dividends"] or r["passive_dividends"]))
                or (m.arm == "norisk40" and (p["risk_events"] or p["defensive_ticks"]))
                or (
                    m.arm == "common40"
                    and (p["source"], p["price_memory"], p["valuation_interval"])
                    != ("mark", 150, 1)
                )
            ):
                raise ValueError(f"invalid policy or dividends in {folder} account {i}")
            for j, x in enumerate(r["inventory_change"]):
                slots[slot][j] += x
            signature.append(
                (
                    i,
                    slot,
                    r["passive_dividends"],
                    group,
                    p["source"],
                    *(p[k] for k in RANGES),
                    p["cooldown"],
                )
            )
            rows[group].append(r)
    if len(signature) != 4000 or any(everyone):
        raise ValueError(f"incorrect inventory totals in {folder}")
    for stock, col in enumerate(bars):
        for b in col:
            net = b["net_slots"]
            if (
                sum(net[4:]) != b["net_public"]
                or sum(net[:4]) != b["net_early"] + b["net_late"] + b["net_resilient"]
            ):
                raise ValueError("unbalanced strategy flow in candle")
        for slot in range(8):
            if sum(b["net_slots"][slot] for b in col) != slots[slot][stock]:
                raise ValueError("flow did not reconcile to final account inventories")
    for label, people in rows.items():
        if (
            len(people) != u["groups"][label]["count"]
            or sum(r["fees"] for r in people) != u["groups"][label]["fees"]
        ):
            raise ValueError("invalid group totals")
    return rows, signature


def cohort(name, v):
    pol = [r["policy"] for r in v]
    dds = [p["worst_drawdown_bps"] / 100 for p in pol]
    result = {
        "style": name,
        "n": len(v),
        "active_pct": 100 * mean(r["trades"] > 0 for r in v),
        "net": mean(r["excess"] for r in v) / 100,
        "relative_pct": 100 * mean(r["excess"] / r["initial"] for r in v),
        "absolute": mean(r["marked"] - r["initial"] for r in v) / 100,
        "absolute_wins_pct": 100 * mean(r["marked"] > r["initial"] for r in v),
        "wins_pct": 100 * mean(r["excess"] > 0 for r in v),
        "median": median(r["excess"] for r in v) / 100,
        "cash_change": mean(r["cash_change"] for r in v) / 100,
        "extra_dividends": mean(r["dividends"] - r["passive_dividends"] for r in v)
        / 100,
        "dividends": mean(r["dividends"] for r in v) / 100,
        "residual_mark": mean(r["residual_mark"] for r in v) / 100,
        "residual_shares": mean(r["residual_abs_shares"] for r in v),
        "fees": mean(r["fees"] for r in v) / 100,
        "fills": mean(r["trades"] for r in v),
        "notional": mean(r["notional"] for r in v) / 100,
        "dd_pct": mean(dds),
        "p90_dd_pct": quantiles(dds, n=10, method="inclusive")[8],
        "triggered_pct": 100 * mean(p["risk_events"] > 0 for p in pol),
        "defensive_ticks": mean(p["defensive_ticks"] for p in pol),
        "updates": mean(p["updates"] for p in pol),
        "bid_ticks": mean(p["bid_ticks"] for p in pol),
        "ask_ticks": mean(p["ask_ticks"] for p in pol),
    }
    for k in RANGES:
        values = [p[k] for p in pol]
        result.update({f"{k}_min": min(values), f"{k}_max": max(values)})
    for source in ("mark", "mid", "last", "recent_vwap"):
        result[source] = sum(p["source"] == source for p in pol)
    return rounded(result)


def cohorts(groups):
    rows = [cohort(name, v) for name, v in groups.items()]
    public = [r for k in PUBLIC for r in groups.get(k, ())]
    if public:
        rows.append(cohort("public", public))
    rows.append(
        cohort("earning", [r for k, v in groups.items() if k not in PUBLIC for r in v])
    )
    return rows


def preference_slices(groups):
    """Compare realized behaviour inside each style without ranking by outcomes.

    Keep ties (e.g. one vs two ticks). The no-drawdown market retains the same
    sampled preferences, so each selection can be compared with its own control.
    """
    for style, rows in sorted(groups.items()):
        for key in (*RANGES, "source"):
            subsets = defaultdict(list)
            if key == "source":
                for r in rows:
                    subsets[r["policy"][key]].append(r)
            else:
                values = sorted(r["policy"][key] for r in rows)
                k = len(values) // 4
                if not k or values[k - 1] >= values[-k]:
                    raise ValueError(f"no disjoint tails for {style}/{key}")
                lo, hi = values[k - 1], values[-k]
                subsets["low"] = [r for r in rows if r["policy"][key] <= lo]
                subsets["high"] = [r for r in rows if r["policy"][key] >= hi]
            for band, members in sorted(subsets.items()):
                agg = cohort(style, members)
                yield {
                    "style": style,
                    "parameter": key,
                    "band": band,
                    "value": None
                    if key == "source"
                    else round(mean(r["policy"][key] for r in members), 6),
                    **{
                        k: agg[k]
                        for k in (
                            "n",
                            "updates",
                            "fills",
                            "notional",
                            "fees",
                            "triggered_pct",
                            "defensive_ticks",
                            "dd_pct",
                            "net",
                            "absolute",
                        )
                    },
                }


def divergence(series):
    # Unchanged central income and opposite-signed moves are different tests.
    flat = []
    clear = []
    tail = []
    baseline = []
    center = []
    returns = []
    # Levels answer the literal "does the price trace the center?" question.
    # Keep each of the seven event names separate before averaging. The
    # short-window tests below ask about changes and lead/lag instead.
    levels = {}
    for i, col in enumerate(series[:7]):
        valid = [b for b in col[39:] if b["close"] is not None]
        levels[f"s{i + 1}_level_corr"] = corr(
            [b["mean_center"] for b in valid], [b["close"] for b in valid]
        )
    for i in NEUTRAL:
        col = series[i]
        for t in range(39, len(col) - 20, 20):
            a, b = col[t], col[t + 20]
            if a["close"] is None or b["close"] is None:
                continue
            # Subtract integer cents first so that an exact 10% drop counts.
            change = 100 * (b["close"] - a["close"]) / a["close"]
            # Centers are sums of integers divided by at most 4,000 people.
            # Discard subtraction noise around the exact 2 and 10 cutoffs.
            step = round(b["mean_center"] - a["mean_center"], 10)
            tail.append(abs(change))
            if i >= 7:
                baseline.append(abs(change))
            center.append(step)
            returns.append(log(b["close"] / a["close"]))
            if abs(step) <= 2:
                flat.append(abs(change) >= 1)
            if abs(step) >= 10:
                clear.append(step * change < 0)
    return {
        "level_corr": avg(levels.values()),
        **levels,
        "flat_n": len(flat),
        "flat_move_pct": 100 * mean(flat) if flat else None,
        "opposite_n": len(clear),
        "opposite_pct": 100 * mean(clear) if clear else None,
        "change_corr": corr(center, returns),
        "untreated_move_pct": avg(baseline),
        "over10_pct": 100 * mean(x >= 10 for x in tail) if tail else None,
        "median_abs_change": median(tail) if tail else None,
        "max_abs_change": max(tail, default=None),
    }


def endpoint(col, t):
    return col[t // 5]["close"]


def stage_flows(col):
    values = {}
    for start, end, name in [
        (800, 860, "first"),
        (860, 1100, "ramp"),
        (1100, 2000, "after"),
    ]:
        sub = col[start // 5 : end // 5]
        for group in ("early", "late", "resilient", "oracle", "chart", "public"):
            values[f"{name}_{group}"] = sum(r["net_" + group] for r in sub)
        for slot in range(8):
            values[f"{name}_slot{slot}"] = sum(r["net_slots"][slot] for r in sub)
    return values


def measures(m, u, series, people):
    check_bars(series, u)
    stocks = u["stocks"]
    counts = u["activity"]["ordinary"]
    lasts = [c for col in series for c in col[len(col) * 3 // 4 :]]
    lows = [b["low"] for col in series for b in col if b["volume"]]
    highs = [b["high"] for col in series for b in col if b["volume"]]
    s3 = series[2]
    result = {
        "ticks": m.ticks,
        "over_budget": sum(g["over_budget"] for g in u["groups"].values()),
        "trading_only": u["trading_only"],
        "decisions": counts["active"],
        "trades": u["trades"],
        "rejects": sum(v["rejects"] for v in u["groups"].values()),
        "min_active": min(r["active"] for r in people),
        "max_active": max(r["active"] for r in people),
        "volume": sum(r["volume"] for col in series for r in col),
        "late_active_pct": 100 * mean(b["volume"] > 0 for b in lasts),
        "late_turnover": mean(s["last_quarter_turnover"] for s in stocks),
        "two_sided_pct": 100
        * sum(s["two_sided"] for s in stocks)
        / sum(s["book_samples"] for s in stocks),
        "spread_cents": avg(s["mean_spread_cents"] for s in stocks),
        "thinner_depth": avg(s["mean_thinner_depth"] for s in stocks),
        "floor_stocks": sum(any(b["low"] == 1 for b in col) for col in series),
        "floor_bars": sum(r["low"] == 1 for col in series for r in col),
        "min_low": min(lows, default=None),
        "max_high": max(highs, default=None),
        "s6_mark": stocks[5]["mark"],
        "s6_late_turnover": stocks[5]["last_quarter_turnover"],
        "s6_late_varying_pct": 100
        * mean(r["high"] != r["low"] for r in series[5][len(series[5]) * 3 // 4 :]),
        "s3_center_change_after": s3[399]["mean_center"] - s3[219]["mean_center"],
        **paths(series),
        **divergence(series),
        **stage_flows(s3),
    }
    for name in ("oracle", "chart"):
        seats = [r for r in u["seats"] if r["group"] == name]
        result[f"{name}_net"] = mean(r["excess"] for r in seats) / 100
        result[f"{name}_residual"] = mean(r["residual_abs_shares"] for r in seats)
    for a, b in pairwise([799, 859, 1099, 1999]):
        result[f"s3_{a}_{b}"] = pct(endpoint(s3, a), endpoint(s3, b))
    for t in [799, 804, 819, 839, 859, 899, 999, 1099, 1199, 1499, 1999]:
        result[f"s3_p{t}"] = endpoint(s3, t)
    return rounded(result)
