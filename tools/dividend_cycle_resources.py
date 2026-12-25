"""How much inventory can a desk still finance in the five-stock lab?

Accounting diagnostics only. Valuations do not submit an order or assume
that the book could absorb one. Cash values in the tables are in yuan.
"""

from collections import defaultdict
from itertools import groupby

from dividend_cycle_economy import budget, pct
from dividend_five_check import require


def backing(a, marks, focus):
    b = budget(a)
    basket = sum(q * price for q, price in zip(a["opening_shares"], marks, strict=True))
    actual = sum(q * price for q, price in zip(a["closing_shares"], marks, strict=True))
    require(
        actual + b["cash"] == b["equity"]
        and basket + a["initial_cash"] + a["passive_dividends"] == a["passive"],
        "endowment marks differ from the settlement",
    )
    margin = b["equity"] - basket
    require(
        margin
        == a["initial_cash"]
        + b["capital"]
        - b["saved"]
        + b["paid"]
        + b["trading_net"]
        + b["issue_cost"]
        + b["issue_gain"]
        + b["bad_debt"],
        "unreconciled endowment margin",
    )
    return {
        "basket": basket,
        "margin": margin,
        "shortfall": max(0, -margin),
        "cash": b["cash"],
        "capital": b["capital"],
        "saved": b["saved"],
        "gross": b["trading_gross"],
        "cost": b["net_cost"],
        "gain": b["investor_gain"],
        "excess": b["excess"],
        "paid": b["paid"],
        "focus": a["closing_shares"][focus],
        "shares": sum(a["closing_shares"]),
        "generations": a["policy"]["tenure"]["generation"],
    }


def endowment_groups(people, marks, focus):
    """Opening mandates, including those empty or reassigned by the end."""
    cohorts = defaultdict(list)
    for a in people:
        if "policy" not in a:
            continue
        x = backing(a, marks, focus)
        state = "replaced" if x["generations"] else "never_replaced"
        for label in (a["group"], "private" if a["eligible"] else "public"):
            cohorts[label, "all"].append(x)
            cohorts[label, state].append(x)
    out = []
    for (label, state), seats in sorted(cohorts.items()):
        n = len(seats)
        short = sum(b["margin"] < 0 for b in seats)
        # This add-back holds orders and prices fixed. It is not a rebate
        # market, where that money is available to pay for new orders.
        before_cost = sum(b["margin"] + b["cost"] < 0 for b in seats)
        out.append(
            {
                "group": label,
                "replacements": state,
                "n": n,
                "below_basket": short,
                "below_pct": pct(short, n),
                "below_before_cost": before_cost,
                "below_before_cost_pct": pct(before_cost, n),
                "entries": sum(b["generations"] for b in seats),
                "mean_focus": sum(b["focus"] for b in seats) / n,
                "mean_shares": sum(b["shares"] for b in seats) / n,
                **{
                    k: sum(b[k] for b in seats) / (100 * n)
                    for k in (
                        "basket",
                        "margin",
                        "shortfall",
                        "cash",
                        "capital",
                        "saved",
                        "gross",
                        "cost",
                        "gain",
                        "excess",
                        "paid",
                    )
                },
            }
        )
    return out


def desk_balances(balances, prices, focus, windows):
    """Last available post-step balance inside each 5% interval.

    Seats are classified at observation time. Cumulative payments follow
    the account through a handover, not the current operator's own tenure.
    """
    ends = [w["end"] for w in windows]
    k = 0
    snapshots = {}
    for t, batch in groupby(balances, key=lambda a: a["tick"]):
        while k < len(ends) and ends[k] < t:
            k += 1
        require(k < len(windows) and windows[k]["start"] <= t, "balance outside period")
        snapshots[k] = t, list(batch)
    out = []
    for k, (t, rows) in snapshots.items():
        w = windows[k]
        bar = prices[t // 5]
        require(bar["end"] == t, "desks require unaggregated price alignment")
        close = bar["close"]
        for r in sorted(rows, key=lambda x: x["group"]):
            n = r["count"]
            require(
                n > 0
                and n == r["trading"] + r["vacant"] + r["unwind"] + r.get("holding", 0),
                "desk population",
            )
            out.append(
                {
                    "fraction_pct": w["fraction_pct"],
                    "start": w["start"],
                    "end": w["end"],
                    "tick": t,
                    "group": r["group"],
                    "n": n,
                    "trading": r["trading"],
                    "cash": r["cash"] / (100 * n),
                    "free": r["available"] / (100 * n),
                    "zero_free_pct": pct(r["fully_reserved"], n),
                    "fees": r["fees"] / (100 * n),
                    "net_cost": (r["fees"] - r.get("rebates", 0)) / (100 * n),
                    "subscriptions": r.get("deposited", 0) / (100 * n),
                    "paid": (r["received"] + r["combos"]) / (100 * n),
                    "saved": r.get("withdrawn", 0) / (100 * n),
                    "mean_shares": sum(r["shares"]) / n,
                    "mean_focus": r["shares"][focus] / n,
                    "focus_close": close / 100 if close else None,
                    "free_in_focus_shares": r["available"] / (n * close)
                    if close
                    else None,
                }
            )
    return out
