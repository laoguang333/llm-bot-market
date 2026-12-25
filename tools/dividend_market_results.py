"""Summarize paired five-book markets. Compare realized proceeds, not intentions."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from dividend_market_dynamics import concentration, concurrent, segments
from dividend_market_run import BATCHES, commands
from dividend_market_study import HORIZONS, ROLES, SIGNS, roll, study
from dividend_market_tapes import (
    NAMES,
    VIEW,
    WAVES,
    A,
    C,
    D,
    P,
    V,
    control_key,
    mark20,
    require,
    take,
    verify_pairs,
)

# Optional replication arms remain runnable, but aren't needed for the
# published cohort. Keep exact manifest and completion checks for that set.
REPORT_BATCHES = tuple(b for b in BATCHES if b not in {"confirmation", "recruit"})


def runs(mask):
    return int(np.count_nonzero(mask & ~np.r_[False, mask[:-1]]))


def intervals(close, raw, s, lo=0, hi=None):
    """One row per six-bar return, excluding the preceding close from flow."""
    cl = close[lo:hi]
    val = cl[6:] / cl[:-6] - 1
    qty = {
        k: roll(raw[k][s, lo:hi])[1:]
        for k in ("active", "taken", "active_gain", "sold", "trailing")
    }
    active = qty["active"]
    people = raw["sellers_30"][s, lo:hi][6:]
    qualified = (people >= 5) & (active > 0)
    mass = qualified & (5 * qty["taken"] >= active)
    drop5 = 100 * cl[6:] <= 95 * cl[:-6]
    drop10 = 100 * cl[6:] <= 90 * cl[:-6]
    ratio = np.divide(
        qty["taken"], active, out=np.zeros(len(active), dtype=float), where=active > 0
    )
    quantity = qty["taken"]
    peak = int(quantity.argmax())
    burst = int(np.where(qualified, ratio, -1).argmax()) if qualified.any() else None
    worst = int(val.argmin())
    selloff = int(np.where(mass, val, np.inf).argmin()) if mass.any() else None

    def tick(i):
        return (lo + i) * 5 + 4

    mag = np.quantile(np.abs(val), [0.5, 0.95, 0.99])
    stats = {
        "windows": len(val),
        "abs30_p50": float(mag[0]),
        "abs30_p95": float(mag[1]),
        "abs30_p99": float(mag[2]),
        "abs_cents30_p95": float(np.quantile(np.abs(cl[6:] - cl[:-6]), 0.95)),
        "mass": int(mass.sum()),
        "mass_runs": runs(mass),
        "loss5": int(drop5.sum()),
        "loss10": int(drop10.sum()),
        "loss5_runs": runs(drop5),
        "loss10_runs": runs(drop10),
        "mass_loss5": int((mass & drop5).sum()),
        "mass_loss10": int((mass & drop10).sum()),
        "mass_loss5_runs": runs(mass & drop5),
        "mass_loss10_runs": runs(mass & drop10),
        "worst_mass_ret": float(val[selloff]) if selloff is not None else None,
        "worst_mass_tick": tick(selloff) if selloff is not None else None,
        "worst_mass_p0": int(cl[selloff]) if selloff is not None else None,
        "worst_mass_p1": int(cl[selloff + 6]) if selloff is not None else None,
        "worst_mass_after200": int(close[lo + selloff + 46])
        if selloff is not None and lo + selloff + 46 < len(close)
        else None,
        "worst_mass_sellers": int(people[selloff]) if selloff is not None else None,
        "worst_mass_tagged": int(quantity[selloff]) if selloff is not None else None,
        "worst_mass_trailing": int(qty["trailing"][selloff])
        if selloff is not None
        else None,
        "worst_mass_active": int(active[selloff]) if selloff is not None else None,
        "min30": float(val[worst]),
        "min30_tick": tick(worst),
        "min30_tagged": int(quantity[worst]),
        "min30_sellers": int(people[worst]),
        "min30_active": int(active[worst]),
        "min30_at_gain": int(qty["active_gain"][worst]),
        "max_share": None if burst is None else float(ratio[burst]),
        "share_tick": None if burst is None else tick(burst),
        "share_sellers": None if burst is None else int(people[burst]),
        "share_tagged": None if burst is None else int(quantity[burst]),
        "share_active": None if burst is None else int(active[burst]),
        "share_ret": None if burst is None else float(val[burst]),
        "peak_qty": int(quantity[peak]),
        "peak_tick": tick(peak),
        "peak_sellers": int(people[peak]),
        "peak_ret": float(val[peak]),
        "peak_share": float(ratio[peak]),
        "peak_at_gain": int(qty["active_gain"][peak]),
        "peak_active": int(active[peak]),
        "peak_trailing": int(qty["trailing"][peak]),
        "peak_vol": int(qty["sold"][peak]),
        "worst_ret_after_peak_30": float(
            np.min(cl[peak + 6 : peak + 13]) / cl[peak + 6] - 1
        )
        if peak + 12 < len(cl)
        else None,
    }
    return stats


def periods(m, a, raw):
    n = a.shape[-1]
    cal = m["calendar"] // 5
    parts = [
        ("full", 0, n),
        ("lift", cal // 10, cal * 9 // 10),
        ("lift_first", cal // 10, cal // 2),
        ("lift_last", cal // 2, cal * 9 // 10),
        ("late", n * 2 // 5, n),
        ("last40", n * 3 // 5, n),
        ("plateau", cal * 19 // 20, n),
    ]
    for s, name in enumerate(NAMES):
        close = a[s, C]
        for phase, lo, hi in parts:
            if hi - lo <= 6:
                continue
            sl = slice(lo, hi)
            c = close[sl]

            def tot(k, stock=s, window=sl):
                return int(raw[k][stock, window].sum())

            draw = c / np.maximum.accumulate(c) - 1
            trough = int(draw.argmin())
            peak = int(c[: trough + 1].argmax())
            end = int(c[-1])
            win = intervals(close, raw, s, lo, hi)
            yield {
                "stock": name,
                "phase": phase,
                "from_tick": lo * 5,
                "until_tick": hi * 5,
                "last": end,
                "volume": int(a[s, V, sl].sum()),
                "vwap": float(a[s, A, sl].sum() / a[s, V, sl].sum()),
                "dd": float(draw[trough]),
                "dd_peak": (peak + lo) * 5 + 4,
                "dd_bottom": (trough + lo) * 5 + 4,
                "net_trading_only": int(a[s, P, sl].sum()),
                "active": tot("active"),
                "active_gain": tot("active_gain"),
                "positive_disposals": tot("at_gain"),
                "trend_active": tot("trend_hits"),
                "attempts": tot("attempts"),
                "offered": tot("offered"),
                "filled_orders": tot("filled_orders"),
                "tagged": tot("taken"),
                "trailing": tot("trailing"),
                "trend_tagged": tot("taken") - tot("trailing"),
                "tag_fraction": tot("taken") / tot("active") if tot("active") else None,
                "gain_fraction": tot("active_gain") / tot("active")
                if tot("active")
                else None,
                "net_floor_cents": tot("net_floor_cents"),
                "recovered": tot("release"),
                "chase_exits": tot("chase_exit"),
                "rights_net": tot("rights_net") if "rights_net" in raw else None,
                "rights_switch": tot("rights_switch")
                if "rights_switch" in raw
                else None,
                "rights_avg": float(raw["rights_held"][s, sl].mean())
                if "rights_held" in raw
                else None,
                "loss_hits": tot("loss_hits")
                if "loss_hits" in raw and (m.get("rights") or {}).get("tenure")
                else None,
                **win,
            }


def average(x):
    return None if not len(x) else float(x.mean())


def coverage(m, desks, windows):
    """Check aggregate access by account after all same-tick transfers settle."""
    masks = desks[:, 0]
    ids = np.flatnonzero(masks >= 0)
    ticks = m["ticks"]
    transfers = windows if (m.get("rights") or {}).get("tenure") else windows[:0]
    t, s, who, grants = transfers[:, :4].T
    require(np.all(masks[who] >= 0), "noncandidate received a contract")
    code = np.r_[ids * ticks, who.astype(np.int64) * ticks + t]
    delta = np.r_[masks[ids], (2 * grants - 1) * (1 << s)]
    order = np.argsort(code)
    sorted_codes = code[order]
    at = np.flatnonzero(np.r_[True, np.diff(sorted_codes) != 0])
    account, start = np.divmod(sorted_codes[at], ticks)
    running = np.cumsum(np.add.reduceat(delta[order], at))
    begins = np.flatnonzero(start == 0)
    require(np.array_equal(account[begins], ids), "missing candidate")
    state = running - np.repeat(
        np.r_[0, running[begins[1:] - 1]], np.diff(np.r_[begins, len(running)])
    )
    require(np.all((0 <= state) & (state < 32)), "invalid combined rights")
    ends = np.r_[account[1:] != account[:-1], True]
    stop = np.where(ends, ticks, np.roll(start, -1))
    # The opening observation does not earn a payment.
    span = stop - np.maximum(start, 1)
    for s in range(5):
        elapsed = np.bincount(
            account, weights=span * ((state >> s) & 1), minlength=len(masks)
        )
        require(
            np.array_equal(elapsed, desks[:, s + 1]),
            "stock eligibility duration mismatch",
        )
    number = np.array([k.bit_count() for k in range(32)])[state]
    # Aggregate simultaneous changes and join adjacent intervals that have the
    # same count even if the names of the eligible stocks change.
    changed = np.flatnonzero((start == 0) | (number != np.roll(number, 1)))
    total = np.add.reduceat(span, changed)
    candidate = account[changed]
    level = number[changed]
    opened = start[changed] == 0
    closed = np.r_[candidate[1:] != candidate[:-1], True]
    require(total.sum() == (ticks - 1) * len(ids), "eligibility time gap")
    for k in range(6):
        match = level == k
        complete = match & ~opened & ~closed
        original = np.unique(candidate[complete])
        yield {
            "contracts": k,
            "initial": int((opened & match).sum()),
            "closing": int((closed & match).sum()),
            "ever": len(np.unique(candidate[match])),
            "mean_accounts": float(total[match].sum() / (ticks - 1)),
            "completed": int(complete.sum()),
            "with_complete": len(original),
            "initially_eligible_with_complete": int((masks[original] > 0).sum()),
            "median_duration": float(np.median(total[complete]))
            if complete.any()
            else None,
        }


def transitions(m, windows):
    # Match all four horizons on exactly the same untruncated switches.
    # A switch after t-200 or before t+1000 on the same stock would contaminate them.
    if not len(windows):
        return
    covered = (windows[:, 0] >= 200) & (windows[:, 0] <= m["ticks"] - 1000)
    repeat = np.all(windows[1:, 1:3] == windows[:-1, 1:3], axis=1)
    diff = np.diff(windows[:, 0])
    clear = ~(
        np.r_[False, repeat & (diff <= 200)] | np.r_[repeat & (diff < 1000), False]
    )
    data = windows[covered & clear]
    for s, name in enumerate(NAMES):
        for direction, action in enumerate(SIGNS):
            w = data[(data[:, 1] == s) & (data[:, 3] == direction)]
            if not len(w):
                continue
            f = w[:, 5:].reshape(len(w), 4, 4).astype(np.int64)
            before = f[:, 0]
            held = w[:, 4]
            for k, flow in enumerate(
                [before, f[:, 1], f[:, 1:3].sum(axis=1), f[:, 1:].sum(axis=1)]
            ):
                buy, sold, hits, gain = flow.T
                net = buy - sold
                require(
                    (hits <= sold).all() and (gain <= hits).all(),
                    "invalid active sales",
                )
                yield {
                    "stock": name,
                    "side": action,
                    "horizon": HORIZONS[k],
                    "events": len(w),
                    "accounts": len(np.unique(w[:, 2])),
                    "held_before": average(held),
                    "has_shares": average(held > 0),
                    "buys": average(buy),
                    "sales": average(sold),
                    "net": average(net),
                    "net_median": float(np.median(net)),
                    "active_sales": average(hits),
                    "gain_hits": average(gain),
                    "sell_any": average(sold > 0),
                    "hit_any": average(hits > 0),
                    "buy_any": average(buy > 0),
                    "net_sell": average(net < 0),
                    "net_buy": average(net > 0),
                }


def identity(m):
    return {k: m[k] for k in ("key", "seed", "ticks", "policy", "multiple")}


def market_row(m, info):
    head = info["summary"]
    roster = head["roster"]
    return {
        **identity(m),
        "checked_legacy_replay": info["replay"],
        **{k: v for k, v in head.items() if k not in ("stocks", "roster")},
        "cash_x": head["cash"] / head["initial"],
        "exits": roster["exits"],
        "entries": roster["entries"],
        "min_active": roster["min_trading"],
        "max_vacant": roster["max_vacant"],
        "end_active": roster["end_trading"],
    }


def stocks(m, a, info):
    n = a.shape[-1]
    last = slice(n * 19 // 20, n)
    for s, row in enumerate(info["summary"]["stocks"]):
        mid = a[s, D] / 100_000
        yield {
            **row,
            "end_price_cents": int(a[s, C, -1]),
            "mark20_cents": mark20(a[s]),
            "last_vwap_cents": float(a[s, A, last].sum() / a[s, V, last].sum()),
            "center_min": float(mid.min()),
            "center_max": float(mid.max()),
            "center_close": float(mid[-1]),
            "held_fraction": row["end_shares"] / row["float"],
        }


def cases(info):
    for event in info["events"]:
        row = {
            k: v
            for k, v in event.items()
            if k
            not in (
                "bought",
                "sold",
                "recipient_hits",
                "rights_held",
                "rights_net",
                "rights_switch",
                "grant_buys",
            )
        }
        row["tag_fraction"] = row["taken"] / row["active"] if row["active"] else None
        row["private_net"] = sum(row[k] for k in ROLES[:4])
        row["public_net"] = sum(row[k] for k in ROLES[4:])
        yield row


def wealth(p, ident, marks):
    """Keep the opening mandate, including its full history of replacements."""
    from dividend_cycle_resources import backing
    from dividend_market_tapes import people

    accounts = people(p)
    margins = {}
    cohorts = {
        "all": accounts,
        "ordinary": [q for q in accounts if "policy" in q],
        "candidate": [q for q in accounts if q["eligible"]],
        "public": [q for q in accounts if not q["eligible"] and "policy" in q],
    }
    for q in accounts:
        if "policy" in q:
            margins[q["id"]] = backing(q, marks, 4)["margin"]
        cohorts.setdefault(q["group"], []).append(q)
        b = q["statement"]
        require(
            q["excess"] == q["adjusted"] - q["passive"]
            and q["adjusted"]
            == q["marked"]
            + b["withdrawn"]
            - b["deposited"]
            - q.get("outside", {}).get("issue_cost", 0),
            "accounting for external capital",
        )
    for name, rows in cohorts.items():

        def vector(k, group=rows):
            return np.asarray([q[k] for q in group], dtype=np.int64)

        n = len(rows)
        total = vector("adjusted")
        cash = vector("cash")
        relative = vector("excess")
        opening = vector("initial")
        fees = vector("fees")
        refund = np.array([r["statement"]["rebates"] for r in rows])
        payout = vector("dividends")
        advantage = payout - vector("passive_dividends")
        issues = np.array([r.get("outside", {}).get("issue_gain", 0) for r in rows])
        gross = relative - advantage - issues + fees - refund
        ordinary = all(q["id"] in margins for q in rows)
        notional = sum(q["notional"] for q in rows) if ordinary else None
        margin = np.array([margins[q["id"]] for q in rows]) if ordinary else None
        k = (n + 9) // 10
        if name == "all":
            require(gross.sum() == 0, "trading profits do not cancel across five books")
        yield {
            **ident,
            "group": name,
            "accounts": n,
            "positive_excess": int((relative > 0).sum()),
            "positive_net_change": int((total > opening).sum()),
            "negative_cash_change": int((vector("cash_change") < 0).sum()),
            "initial_cents": int(opening.sum()),
            "net_change_cents": int((total - opening).sum()),
            "cash_change_cents": int(vector("cash_change").sum()),
            "excess_cents": int(relative.sum()),
            "gross_trading_cents": int(gross.sum()),
            "fees_cents": int(fees.sum()),
            "rebates_cents": int(refund.sum()),
            "dividends_cents": int(payout.sum()),
            "vs_passive_dividends_cents": int(advantage.sum()),
            "mean_excess_yuan": relative.mean() / 100,
            "median_excess_yuan": np.median(relative) / 100,
            "cash_cents": int(cash.sum()),
            "marked_cents": int(vector("marked").sum()),
            "subscriptions_cents": sum(q["statement"]["deposited"] for q in rows),
            "withdrawals_cents": sum(q["statement"]["withdrawn"] for q in rows),
            "notional_cents": notional,
            "gross_bps": gross.sum() * 10000 / notional if notional else None,
            "net_bps": (gross - fees + refund).sum() * 10000 / notional
            if notional
            else None,
            "below_basket": int((margin < 0).sum()) if ordinary else None,
            "below_before_cost": int((margin + fees - refund < 0).sum())
            if ordinary
            else None,
            "mean_margin_yuan": margin.mean() / 100 if ordinary else None,
            "mean_shortfall_yuan": np.maximum(-margin, 0).mean() / 100
            if ordinary
            else None,
            "mean_adjusted_gain_yuan": (total - opening).mean() / 100,
            "mean_cash_gain_yuan": vector("cash_change").mean() / 100,
            "mean_trading_yuan": gross.mean() / 100,
            "mean_net_fees_yuan": (fees - refund).mean() / 100,
            "top_n": k,
            "top_wealth_fraction": np.sort(total)[-k:].sum() / total.sum()
            if total.sum()
            else None,
            "top_cash_fraction": np.sort(cash)[-k:].sum() / cash.sum()
            if cash.sum()
            else None,
            "p10_adjusted_yuan": np.percentile(total, 10) / 100,
            "median_adjusted_yuan": np.median(total) / 100,
            "p90_adjusted_yuan": np.percentile(total, 90) / 100,
        }


def paths_for(root):
    paths = {}
    for batch in BATCHES:
        path = root / batch
        if (path / "manifest.json").is_file():
            plans = json.loads((path / "manifest.json").read_bytes())["commands"]
            paths.update({k: path / k for k in plans})
    return paths


def accounts_table(root, keys, out):
    paths = paths_for(root)
    rows = []
    for k in keys:
        m, tape = take(root / "tapes", k)
        summary = json.loads((paths[k] / "summary.json").read_bytes())
        marks = [mark20(stock) for stock in tape]
        require(
            marks == [row["mark"] for row in summary["stocks"]],
            "20-tick valuation mismatch",
        )
        rows.extend(wealth(paths[k], identity(m), marks))
    write_csv(out / "wealth.csv", rows)


def purchasing_power(balances, ident, tape, counts, steps=20):
    """Compare available cash with the same five closing prices every 5%.
    These personal-clock samples can still have outstanding trade receipts.
    """
    from collections import defaultdict

    ticks = ident["ticks"]
    require(
        ticks == tape.shape[-1] * 5 and ticks % (50 * steps) == 0, "sampling alignment"
    )
    points = {ticks * i // steps - 1: i for i in range(1, steps + 1)}
    samples = defaultdict(dict)
    for row in balances:
        t = row["tick"]
        if t not in points:
            continue
        group = row["group"]
        require(group in ROLES and group not in samples[t], "unexpected balance group")
        require(
            row["count"] > 0
            and row["available"] >= 0
            and row["count"]
            == row["trading"] + row["unwind"] + row["vacant"] + row.get("holding", 0)
            and 0 <= row["fully_reserved"] <= row["count"]
            and len(row["shares"]) == 5
            and min(row["shares"]) >= 0,
            "bad cash or inventory sample",
        )
        samples[t][group] = row
    require(samples.keys() == points.keys(), "missing sampled time")
    for t, frac in points.items():
        groups = samples[t]
        prices = tape[:, C, t // 5].astype(np.int64)
        require(len(prices) == 5 and min(prices) > 0, "invalid purchasing power prices")
        cohorts = {
            "ordinary": list(groups.values()),
            "candidate": [r for k, r in groups.items() if k in ROLES[:4]],
            "public": [r for k, r in groups.items() if k in ROLES[4:]],
            **{k: [r] for k, r in groups.items()},
        }
        total_free = sum(r["available"] for r in cohorts["ordinary"])
        for name, group in cohorts.items():
            n = sum(r["count"] for r in group)
            if name in counts:
                require(counts[name] == n, "mandate crossed dividend pools")
            require(n > 0, "missing population")
            free = sum(r["available"] for r in group)
            positions = np.sum([r["shares"] for r in group], axis=0)
            yield {
                **ident,
                "tick": t,
                "elapsed_pct": frac * 100 / steps,
                "group": name,
                "accounts": n,
                "trading": sum(r["trading"] for r in group),
                "no_free": sum(r["fully_reserved"] for r in group),
                "mean_free_yuan": free / (100 * n),
                "share_of_free": free / total_free if total_free else None,
                "free_baskets": free / (n * sum(prices)),
                **{f"mean_{s}": q / n for s, q in zip(NAMES, positions, strict=True)},
                **{
                    f"close_{s}_yuan": p / 100
                    for s, p in zip(NAMES, prices, strict=True)
                },
                **{
                    f"free_in_{s}": free / (n * p)
                    for s, p in zip(NAMES, prices, strict=True)
                },
            }


def capacity_tables(root, keys, out):
    paths = paths_for(root)
    rows = []
    for key in keys:
        m, tape = take(root / "tapes", key)
        slots = {
            "candidate": m["earners"],
            "public": m["public"],
            "ordinary": m["earners"] + m["public"],
        }
        balances = json.loads((paths[key] / "balances.json").read_bytes())
        rows.extend(purchasing_power(balances, identity(m), tape, slots))
        del balances
    write_csv(out / "power.csv", rows)


def staff_one(folder):
    """Reconcile generations and policy changes against the five-stock ledger."""
    from dividend_cycle_economy import (
        closing_roles,
        financing,
        hiring,
        operator_accounts,
    )
    from dividend_five_check import load_run

    j, path, _, accounts, log, *_rest = load_run(folder)
    operators = operator_accounts(j, path, accounts, log)
    decisions = hiring(j, accounts, log)
    hiring_rows = closing_roles({"operators": operators, "hiring": decisions["hiring"]})
    return {
        "operators": [
            {("seat_ticks" if k == "ticks" else k): value for k, value in item.items()}
            for item in operators
        ],
        "hiring": hiring_rows,
        "probation": decisions["probation"],
        "subscriptions": financing(j, accounts),
    }


def staff_tables(root, keys, out):
    """Extra offline checks for paired 1x/10x succession and funding cases."""
    paths = paths_for(root)
    rows = {}
    for key in keys:
        policy = key.split("-")[0]
        if (
            policy
            not in (
                "swing",
                "draw",
                "selection",
                "inflow",
                "withdraw90",
                "refund100",
                "both90",
            )
            and key != "trailing-1x-601501"
        ):
            continue
        m, _ = take(root / "tapes", key)
        ident = identity(m)
        for name, items in staff_one(paths[key]).items():
            require(
                not any(record.keys() & ident.keys() for record in items),
                "operator field masks market identity",
            )
            rows.setdefault(name, []).extend({**ident, **record} for record in items)
        print(key, "generation-by-generation verification passed", flush=True)
    for name, items in rows.items():
        write_csv(out / (name + ".csv"), items)


def write_csv(f, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with f.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def pair_keys(key):
    return key, control_key(key)


def compare_cash(markets, stocks_data, window_rows):
    u = {r["key"]: r for r in markets}
    w = {(r["key"], r["stock"]): r for r in stocks_data}
    active = {(r["key"], r["stock"]): r for r in window_rows if r["phase"] == "full"}
    for k, x in u.items():
        group = x["policy"]
        comparisons = {
            "rolling": ("fixed", "trailing", "waves"),
            "trailing": ("swing",)
            if x["multiple"] == 10
            else ("draw", "withdraw90", "refund100"),
            "waves": ("swing",),
            "swing": ("draw", "withdraw90", "refund100"),
            "withdraw90": ("both90",),
            "refund100": ("both90",),
            "draw": ("selection",),
            "selection": ("inflow",),
        }
        for p in comparisons.get(group, ()):
            other = k.replace(group + "-", p + "-")
            if other not in u:
                continue
            y = u[other]
            assert x["initial"] == y["initial"]
            require(
                x["cash"] - y["cash"]
                == sum(
                    (x[f] - y[f]) * sign
                    for f, sign in (
                        ("paid", 1),
                        ("deposited", 1),
                        ("rebates", 1),
                        ("fees", -1),
                        ("withdrawn", -1),
                    )
                ),
                "paired funding bridge",
            )
            for name in NAMES:
                a = w[k, name]
                b = w[other, name]
                l = active[k, name]
                r = active[other, name]
                yield {
                    "key": k,
                    "control": other,
                    "stock": name,
                    "vwap_diff_cents": a["last_vwap_cents"] - b["last_vwap_cents"],
                    "vwap_ratio": a["last_vwap_cents"] / b["last_vwap_cents"],
                    "close_diff_cents": a["end_price_cents"] - b["end_price_cents"],
                    "end_shares_diff": a["end_shares"] - b["end_shares"],
                    "income_diff_cents": a["income_cents"] - b["income_cents"],
                    "avg_shares_diff": l["rights_avg"] - r["rights_avg"],
                    "tagged_diff": l["tagged"] - r["tagged"],
                    "active_diff": l["active"] - r["active"],
                    "dd_diff": l["dd"] - r["dd"],
                    "min30_diff": l["min30"] - r["min30"],
                    "mass_runs_diff": l["mass_runs"] - r["mass_runs"],
                    "loss10_runs_diff": l["loss10_runs"] - r["loss10_runs"],
                }


def match_growth(stocks_data):
    tab = {(r["key"], r["stock"]): r for r in stocks_data}
    for k, s in tab:
        if s != "S5" or "-10x-" not in k:
            continue
        a, b = pair_keys(k)
        if (b, s) not in tab:
            continue
        basket10, basket1 = [
            sum(tab[q, symbol]["last_vwap_cents"] for symbol in NAMES[:4]) / 4
            for q in (a, b)
        ]
        for name in NAMES:
            x, y = tab[a, name], tab[b, name]
            yield {
                "key": a,
                "control": b,
                "stock": name,
                "end10": x["end_price_cents"],
                "end1": y["end_price_cents"],
                "last10": x["last_vwap_cents"],
                "last1": y["last_vwap_cents"],
                "ratio": x["last_vwap_cents"] / y["last_vwap_cents"],
                "basket10": basket10,
                "basket1": basket1,
                "relative10": x["last_vwap_cents"] / basket10,
                "relative1": y["last_vwap_cents"] / basket1,
                "relative_ratio": (x["last_vwap_cents"] / basket10)
                / (y["last_vwap_cents"] / basket1),
                "held10": x["held_fraction"],
                "held1": y["held_fraction"],
                "dividends10": x["income_cents"],
                "dividends1": y["income_cents"],
            }


def verify_waves(m, straight, waves, *, same_strategy=True):
    # Compare the two hidden center series to an independent integer reconstruction.
    ticks = m["calendar"]
    start, full = ticks // 10, ticks * 9 // 10
    span = full - start
    endpoints = np.arange(straight.shape[-1], dtype=np.int64) * 5 + 4
    x = endpoints.clip(start, full) - start
    cell = np.minimum(8 * x // span, 7)
    offset = 8 * x - cell * span
    knots = np.array([0, 6, 6, 2, 9, 16, 12, 12, 18], dtype=np.int64)
    slots = (m["earners"] * m["rights"]["pct"] + 50) // 100
    height = 25 * (m["multiple"] - 1) * slots
    slope = height * x // span
    path = (
        height
        * (knots[cell] * (span - offset) + knots[cell + 1] * offset)
        // (18 * span)
    )
    observed = np.rint((waves[4, D] - straight[4, D]) * slots / 100000).astype(np.int64)
    require(np.array_equal(observed, path - slope), "unexpected S5 dividend lift")
    require(
        np.array_equal(straight[:4, D], waves[:4, D])
        and (
            not same_strategy
            or np.array_equal(straight[:, :, : start // 5], waves[:, :, : start // 5])
        ),
        "unmatched background stocks or opening",
    )


def check_calendars(cache, keys):
    seen = set(keys)
    verify_pairs(cache, [k for k in keys if "-10x-" in k and pair_keys(k)[1] in seen])
    for key in keys:
        if not key.startswith("rolling-"):
            continue
        m, a = take(cache, key)
        _, x = study(cache, key, windows=True)
        stamps = x["windows"][:, :4].copy()
        first_masks = x["desks"][:, 0].copy()
        del x
        for partner in (
            key.replace("rolling-", "fixed-"),
            key.replace("rolling-", "trailing-"),
            *(key.replace("rolling-", p + "-") for p in WAVES),
            key.replace("-10x-", "-1x-"),
        ):
            if key == partner or partner not in seen:
                continue
            other, b = take(cache, partner)
            require(
                other["seed"] == m["seed"]
                and other["ticks"] == m["ticks"]
                and np.array_equal(a[:4, D], b[:4, D]),
                "inconsistent private calendar",
            )
            if other["policy"] in WAVES:
                verify_waves(m, a, b, same_strategy=other["policy"] == "waves")
                if (
                    other["policy"] == "swing"
                    and key.replace("rolling-", "trailing-") in seen
                ):
                    _, reference = take(cache, key.replace("rolling-", "trailing-"))
                    verify_waves(m, reference, b)
            elif m["multiple"] == other["multiple"]:
                require(np.array_equal(a[4, D], b[4, D]), "S5 center mismatch")
            _, z = study(cache, partner, windows=True)
            require(
                np.array_equal(first_masks, z["desks"][:, 0]),
                "opening stock rights changed",
            )
            require(np.array_equal(stamps, z["windows"][:, :4]), "calendar changed")
            del z


def window_contrasts(rows):
    idx = {(r["key"], r["stock"], r["side"], r["horizon"]): r for r in rows}
    for (key, stock, side, h), r in idx.items():
        if not key.startswith("rolling-"):
            continue
        other = key.replace("rolling-", "fixed-")
        if (other, stock, side, h) not in idx:
            continue
        q = idx[other, stock, side, h]
        require(q["events"] == r["events"], "switch count changed")
        yield {
            "key": key,
            "control": other,
            "stock": stock,
            "side": side,
            "horizon": h,
            "events": r["events"],
            "rolling": r["net"],
            "fixed": q["net"],
            "net_diff": r["net"] - q["net"],
            "hits_diff": r["active_sales"] - q["active_sales"],
            "gain_hits_diff": r["gain_hits"] - q["gain_hits"],
            "sell_freq_diff": r["sell_any"] - q["sell_any"],
            "buy_freq_diff": r["buy_any"] - q["buy_any"],
        }


def seed_ranges(rows, group_fields, metrics):
    """Average seed-level ratios with equal weight. Never pool trades across runs."""
    series = {}
    for record in rows:
        group = tuple(record[name] for name in group_fields)
        for name in metrics:
            value = record[name]
            if value is None:
                continue
            samples = series.setdefault((group, name), {})
            seed = int(record["seed"])
            require(seed not in samples, "duplicate opening within a group")
            samples[seed] = float(value)
    for (group, name), values in sorted(series.items()):
        yield {
            **dict(zip(group_fields, group, strict=True)),
            "metric": name,
            "openings": len(values),
            "mean": sum(values.values()) / len(values),
            "min": min(values.values()),
            "max": max(values.values()),
            **{f"seed_{k}": v for k, v in sorted(values.items())},
        }


def summaries(period, growth, markets, stages, switches):
    """Separate individual markets with other time horizons or strategy variants."""
    tracked = {
        m["key"]: m
        for m in markets
        if m["policy"] in {"fixed", "rolling", "waves"} and m["ticks"] == 600000
    }

    def keep(rows):
        return [
            {**identity(tracked[r["key"]]), **r} for r in rows if r["key"] in tracked
        ]

    common = ("policy", "multiple", "stock")
    group = [
        (
            "growth",
            growth,
            common,
            (
                "ratio",
                "relative_ratio",
                "held10",
                "held1",
                "last10",
                "last1",
                "end10",
                "end1",
            ),
        ),
        (
            "orders",
            period,
            (*common, "phase"),
            (
                "dd",
                "min30",
                "abs30_p50",
                "abs30_p95",
                "abs30_p99",
                "abs_cents30_p95",
                "loss5_runs",
                "loss10_runs",
                "mass_loss5_runs",
                "min30_tagged",
                "tag_fraction",
                "peak_qty",
                "peak_share",
                "max_share",
                "rights_avg",
            ),
        ),
        (
            "switch_comparison",
            switches,
            (*common, "side", "horizon"),
            ("events", "rolling", "fixed", "net_diff"),
        ),
        (
            "segments",
            stages,
            (*common, "segment"),
            ("vwap_change", "relative_change", "dd", "profit_fraction"),
        ),
        (
            "markets",
            markets,
            ("policy", "multiple"),
            ("paid", "fees", "cash", "cash_x", "exits", "min_active", "trades"),
        ),
    ]
    for source, records, fields, metrics in group:
        for row in seed_ranges(keep(records), fields, metrics):
            yield {"source": source, **row}


def finish(cache, dest, keys, check=True):
    dest.mkdir(exist_ok=True, parents=True)
    markets, period, events, rights, income, provenance = [], [], [], [], [], []
    simultaneous, thresholds, stages = [], [], []
    counts = []
    if check:
        check_calendars(cache, keys)
    for key in keys:
        m, a = take(cache, key)
        info, raw = study(cache, key, windows=True)
        ident = identity(m)
        provenance.append({**ident, "inputs": info["source"], "replay": info["replay"]})
        markets.append(market_row(m, info))
        periods_of_market = list(periods(m, a, raw))
        period.extend({**ident, **r} for r in periods_of_market)
        simultaneous.extend(
            {**ident, **r} for r in concurrent(m, a, raw, periods_of_market)
        )
        thresholds.extend({**ident, **r} for r in concentration(a, raw))
        stages.extend({**ident, **r} for r in segments(m, a, raw))
        events.extend({**ident, **r} for r in cases(info))
        income.extend({**ident, **r} for r in stocks(m, a, info))
        if "windows" in raw:
            counts.extend(
                {**ident, **r} for r in coverage(m, raw["desks"], raw["windows"])
            )
            rights.extend({**ident, **r} for r in transitions(m, raw["windows"]))
        del raw, a
    growth = list(match_growth(income))
    switches = list(window_contrasts(rights))
    for name, rows in [
        ("markets", markets),
        ("simultaneous", simultaneous),
        ("concentration", thresholds),
        ("segments", stages),
        ("orders", period),
        ("events", events),
        ("switches", rights),
        ("coverage", counts),
        ("stocks", income),
        ("switch_comparison", switches),
        ("growth", growth),
        ("openings", list(summaries(period, growth, markets, stages, switches))),
        ("contrasts", list(compare_cash(markets, income, period))),
    ]:
        write_csv(dest / (name + ".csv"), rows)
    (dest / "checksums.json").write_text(
        json.dumps(provenance, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    print(
        len(markets),
        "studies",
        len(income),
        "stocks",
        len(events),
        "events",
        len(rights),
        "switch windows",
        flush=True,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, default=VIEW / "market")
    p.add_argument("--partial", action="store_true", help="read completed cases only")
    p.add_argument(
        "--staff",
        action="store_true",
        help="audit individual operator changes even during an incomplete research batch",
    )
    args = p.parse_args()
    cache = args.root / "tapes"
    keys = sorted(
        f.stem
        for f in (cache / "studies").glob("*.npz")
        if not f.name.endswith(".partial.npz")
    )
    require(len(keys) > 0, "no studies in cache")
    if not args.partial:
        manifests = {}
        expected = set()
        for batch in BATCHES:
            path = args.root / batch
            if batch not in REPORT_BATCHES and not (path / "manifest.json").exists():
                continue
            obj = json.loads((path / "manifest.json").read_bytes())
            require(obj["commands"] == commands(batch), "unexpected market settings")
            expected.update(obj["commands"])
            # The first audit batch wrote durations alongside each log.
            # Use the captured stopwatch values, never file timestamps.
            wall = obj.setdefault("wall_seconds", {})
            for key in obj["commands"]:
                duration = json.loads((path / (key + ".wall.json")).read_bytes())
                if isinstance(duration, dict):
                    require(duration["code"] == 0, "nonzero return code")
                    duration = duration["seconds"]
                require(
                    duration > 0 and wall.setdefault(key, duration) == duration,
                    "inconsistent duration",
                )
            require(set(wall) == set(obj["commands"]), "missing duration")
            manifests[batch] = obj
        require(expected == set(keys), "wrong study list")
        args.out.mkdir(exist_ok=True, parents=True)
        (args.out / "batches.json").write_text(
            json.dumps(manifests, indent=2) + "\n", encoding="utf8", newline="\n"
        )
    finish(cache, args.out, keys)
    accounts_table(args.root, keys, args.out)
    if not args.partial or args.staff:
        capacity_tables(args.root, keys, args.out)
        staff_tables(args.root, keys, args.out)


if __name__ == "__main__":
    main()
