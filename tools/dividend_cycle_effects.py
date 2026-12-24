"""Matched market comparisons for the five-stock experiment.

One seed is one observation. Differences between policies use only their
shared seeds at the same duration, dividend target and initial population.
"""

from collections import defaultdict
from statistics import mean, median

from dividend_five_check import require

# Additional matched controls beyond the reference market.
CONTROLS = {
    "earlyclosed": ("closed", "early"),
    "merit": ("lottery",),
    "combined": ("recycle", "merit"),
    "recycle": ("harvest", "funded"),
    "closed": ("payout",),
    "adaptive": ("maker",),
    "horizon": ("maker",),
    "reserve": ("maker", "horizon"),
    "pacelearn": ("adaptive",),
}


def cohort(ticks, seed):
    if (ticks == 240_000 and seed in (601001, 601002)) or (
        ticks == 600_000 and seed == 601501
    ):
        return "development"
    if (ticks == 240_000 and seed in (602001, 602002, 602003)) or (
        ticks == 600_000 and seed in (603001, 603002)
    ):
        return "confirmation"
    return "other"


def metrics(table):
    row = table["markets"][0]
    out = {
        k: row[k]
        for k in (
            "focus_tail",
            "focus_last",
            "other_tail",
            "focus_relative",
            "focus_dd_pct",
            "focus_vol_pct",
            "cash_multiple",
            "subscriptions",
            "distributions",
            "fees",
            "rebates",
            "investor_return_pct",
            "wealth_top10_pct",
            "including_saved_top10_pct",
            "cash_top10_pct",
            "positive_excess_pct",
            "positive_gain_pct",
            "median_excess",
            "exits",
            "min_trading",
            "switches",
            "per_100k",
            "recovery_pct",
            "worst_dd_pct",
            "depth",
            "spread_cents",
            "two_sided_pct",
            "trades",
        )
    }
    groups = {g["group"]: g for g in table["mandates"]}
    for name in ("private", "public"):
        for k in ("cash", "investor_gain", "excess"):
            out[name + "_" + k] = groups[name][k]
    if row["policy_rule"] == "inherit":
        for name in ("maker", "spread"):
            if name not in groups:
                continue
            for k in (
                "investor_gain",
                "trading_gross",
                "excess",
                "net_cost",
                "trades_per_account",
                "notional_per_account",
                "gross_bps",
                "cost_bps",
            ):
                out[name + "_" + k] = groups[name][k]
    return out


def estimates(a, b):
    """Paired change, not the difference of unpaired means."""
    require(len(a) == len(b) and a, "empty pair")
    d = [y - x for x, y in zip(a, b, strict=True)]
    return {
        "n": len(d),
        "control_mean": mean(a),
        "policy_mean": mean(b),
        "change": mean(d),
        "median_change": median(d),
        "increased": sum(y > 0 for y in d),
        "unchanged": sum(y == 0 for y in d),
        "decreased": sum(y < 0 for y in d),
        "smallest_change": min(d),
        "largest_change": max(d),
    }


def comparisons(records):
    panel = defaultdict(dict)
    for record in records:
        a = record["ident"]
        key = (a["learners"], a["ticks"], a["multiple"], a["policy"])
        seed = a["seed"]
        require(seed not in panel[key], "duplicate comparison")
        panel[key][seed] = metrics(record["table"])
    rows = []
    for (learners, ticks, m, policy), group in sorted(panel.items()):
        if policy == "baseline":
            continue
        for control in ("baseline", *CONTROLS.get(policy, ())):
            reference = panel.get((learners, ticks, m, control), {})
            seeds = sorted(group.keys() & reference.keys())
            for split in ("all", "development", "confirmation"):
                members = [
                    s for s in seeds if split == "all" or cohort(ticks, s) == split
                ]
                if not members or (split != "all" and members == seeds):
                    continue
                for metric in sorted(group[members[0]]):
                    common = [
                        s
                        for s in members
                        if reference[s].get(metric) is not None
                        and group[s].get(metric) is not None
                    ]
                    if not common:
                        continue
                    result = estimates(
                        [reference[s][metric] for s in common],
                        [group[s][metric] for s in common],
                    )
                    rows.append(
                        {
                            "learners": learners,
                            "ticks": ticks,
                            "multiple": m,
                            "policy": policy,
                            "control": control,
                            "cohort": split,
                            "metric": metric,
                            "seeds": " ".join(map(str, common)),
                            **result,
                        }
                    )
    return rows
