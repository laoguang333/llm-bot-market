"""Same-start budgets, post-order decay, real fills, and responses of incumbent desks."""

from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.measure import AGES
from script.dividend.experiment.buy.plan import LARGE, MAIN, SMALL
from script.dividend.experiment.buy.results import (
    avg,
    cutoffs,
    diff,
    groups,
    load_rows,
    ordinary,
    splits,
    values,
)
from script.dividend.experiment.buy.runs import DEST, ORIGINAL, SEEDS
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.sell.results import save_csv

SIZES = (SMALL, MAIN, LARGE)
DOSE = (
    "paid_yuan",
    "fill",
    "shares",
    "participation",
    "extra_end",
    "extra_incumbent",
    "continued",
    "late",
    "extra_late",
    "helped_flat",
    "extra_follow",
)
FLOW = (
    "shares",
    "participation",
    "active_now",
    "other_buy_during",
    "other_sell_during",
    "combined_active",
    "incumbent_change",
    "other_buy_after",
    "other_sell_after",
    "direct_funds",
    "fund_now",
    "fund_other",
    "fund_change",
    "over",
    "base_over",
    "high_flat",
    "delta_flat",
    "base_follow",
    "follow",
    "extra_follow",
    "followed",
    "would_follow",
    "induced_follow",
    "lost_follow",
    "quiet_end",
    "quiet_gain",
    "flat_durable",
    "kept_half",
    "amplified",
)


def enrich(r):
    r["paid_yuan"] = r["paid"] / 100
    r["participation"] = 100 * r["shares"] / max(1, r["shares"] + r["volume_during"])
    r["active_now"] = r["active_during"] - r["base_active_during"]
    r["combined_active"] = r["active_now"] + r["shares"]
    for phase in ("during", "after"):
        for side, sign in (("buy", 1), ("sell", -1)):
            quantity = []
            for prefix in ("", "base_"):
                both = r[prefix + "volume_" + phase]
                net = r[prefix + "active_" + phase]
                require(
                    both >= abs(net) and (both + net) % 2 == 0, "active volume sign"
                )
                quantity.append((both + sign * net) / 2)
            r["other_" + side + "_" + phase] = quantity[0] - quantity[1]
    r["fund_other"] = r["fund_now"] + r["direct_funds"]
    r["would_follow"] = 100 * int(r["base_follow"] > 0)
    r["followed"] = 100 * int(r["follow"] > 0)
    r["induced_follow"] = 100 * int(r["base_follow"] <= 0 < r["follow"])
    r["lost_follow"] = 100 * int(r["follow"] <= 0 < r["base_follow"])
    r["quiet_end"] = 100 * r["quiet"]
    r["quiet_gain"] = 100 * r["quiet_high"]
    r["flat_durable"] = 100 * int(
        r["high_flat"] and r["late"] > 0 and r["extra_late"] > 0
    )
    r["kept_half"] = 100 * int(
        r["extra_end"] > 0 and 2 * r["extra_late"] >= r["extra_end"]
    )
    r["amplified"] = 100 * int(r["extra_late"] > r["extra_end"] > 0)


def cohort(rows):
    size = defaultdict(dict)
    for r in rows:
        if not r["clock"]:
            continue
        k = (r["seed"], r["at"], r["stock"])
        require(r["budget"] not in size[k], "repeated dose")
        size[k][r["budget"]] = r
    for d in size.values():
        if len(d) == 1:
            require(MAIN in d, "missing reference budget")
            continue
        require(set(d) == set(SIZES), "unpaired budgets")
        for k in ("base_end", "base_late", "base_peak", "start", "base_fund_after"):
            require(len({r[k] for r in d.values()}) == 1, "different untreated path")
        yield d


def budget_table(rows, split):
    cases = list(cohort(rows))
    for tag, arms in (
        ("all", cases),
        ("all_full", [a for a in cases if min(r["fill"] for r in a.values()) >= 0.98]),
    ):
        if not arms:
            continue
        for j, size in enumerate(SIZES):
            q = [a[size] for a in arms]
            prior = SIZES[j - 1] if j else 0
            last = [a[prior] for a in arms] if prior else []
            for k, (gap, low, high) in diff(q, last, DOSE).items():
                value = values(q, k)
                yield {
                    "split": split,
                    "subset": tag,
                    "budget": size // 100,
                    "n": len(arms),
                    "metric": k,
                    "avg": round(float(value.mean()), 6),
                    "median": round(float(np.median(value)), 6),
                    "n_full": sum(r["fill"] >= 0.98 for r in q),
                    "vs_budget": prior // 100 if prior else None,
                    "gap": gap if prior else None,
                    "low": low if prior else None,
                    "high": high if prior else None,
                }


def phases(q, cuts):
    parts = defaultdict(list)
    threshold = cuts["turnover"][1]
    for r in q:
        lo = r["turnover"] <= threshold
        state = int(r["state"])
        parts["all"].append(r)
        parts["low" if lo else "high"].append(r)
        parts[("low" if lo else "high") + "_state" + str(state)].append(r)
        if r["fill"] >= 0.98:
            parts["full"].append(r)
        parts["state" + str(state)].append(r)
        parts["same_day" if r["same_day"] else "overnight"].append(r)
        if r["long"] is not None:
            parts["long"].append(r)
        parts["s" + str(r["stock"] + 1)].append(r)
    return parts


def curves(split, tag, q):
    points = [age for age in AGES if age <= min(r["terminal"] for r in q)]
    keys = [k + str(age) for age in points for k in ("move", "impact")]
    table = diff(q, [], keys)
    for age in points:
        move, lo, hi = table["move" + str(age)]
        gap, l, h = table["impact" + str(age)]
        yield {
            "split": split,
            "group": tag,
            "n": len(q),
            "age": age,
            "move": move,
            "move_low": lo,
            "move_high": hi,
            "untreated": round(move - gap, 5),
            "impact": gap,
            "impact_low": l,
            "impact_high": h,
        }


def mark_exit(r):
    edge = r["upper_edge"]
    require(
        r["shape_recent"]
        and r["shape_age"] == 0
        and edge >= r["start"] >= r["lower_edge"] > 0,
        "old boundary",
    )
    # Four consecutive closes outside during the buy window. Use cents
    # rather than comparing two independently rounded percentage changes.
    for prefix in ("", "base_"):
        passed = r[prefix + "max_floor"] > edge
        above = r[prefix + "late_price"] > edge
        r[prefix + "break"] = 100 * int(passed)
        r[prefix + "outside"] = 100 * int(above)
        r[prefix + "persist"] = 100 * int(passed and above)
    for k in ("break", "outside", "persist"):
        r["delta_" + k] = r[k] - r["base_" + k]


def exits(split, rows, cut):
    parts = defaultdict(list)
    for r in rows:
        if not r["event"].get("new_center") or r["budget"] != MAIN:
            continue
        mark_exit(r)
        parts["all"].append(r)
        parts["state" + str(int(r["state"]))].append(r)
        parts["low" if r["turnover"] <= cut["turnover"][1] else "high"].append(r)
        parts[
            "near" if 100 * (r["upper_edge"] - r["start"]) <= r["start"] else "far"
        ].append(r)
        parts[r["region"]].append(r)
    for tag, q in sorted(parts.items()):
        induced = [r for r in q if r["delta_break"] > 0]
        d = {
            "split": split,
            "group": tag,
            "n": len(q),
            "new_breaks": len(induced),
            "lost_breaks": sum(r["delta_break"] < 0 for r in q),
            "new_then_above": sum(r["outside"] > 0 for r in induced),
            "new_then_above_exclusive": sum(r["delta_outside"] > 0 for r in induced),
        }
        metrics = (
            "break",
            "persist",
            "outside",
            "delta_break",
            "delta_persist",
            "delta_outside",
            "base_break",
            "base_persist",
            "base_outside",
            "extra_end",
            "continued",
            "late",
            "extra_late",
        )
        for k, (avg_value, low, high) in diff(q, [], metrics).items():
            d[k] = avg_value
            if k.startswith("delta_"):
                d[k + "_lo"] = low
                d[k + "_hi"] = high
        yield d


def report(rows, split, cut, amounts, traces, trade, checks, grid, boundaries):
    for r in rows:
        enrich(r)
    amounts.extend(budget_table(rows, split))
    boundaries.extend(exits(split, rows, cut))
    q = ordinary(rows)
    for tag, part in phases(q, cut).items():
        traces.extend(curves(split, tag, part))
        for key, (value, low, high) in diff(part, [], FLOW).items():
            trade.append(
                {
                    "split": split,
                    "group": tag,
                    "n": len(part),
                    "metric": key,
                    "mean": value,
                    "low": low,
                    "high": high,
                }
            )
        paid = values(part, "paid_yuan")
        checks.append(
            {
                "split": split,
                "group": tag,
                "n": len(part),
                "n_full": int((paid >= 9800).sum()),
                "n_under_90": int((paid < 9000).sum()),
                "min_paid": paid.min(),
                "p01_paid": np.quantile(paid, 0.01),
                "median_paid": np.median(paid),
                "mean_paid": paid.mean(),
                "mean_fees": avg(part, "fees") / 100,
                "nonzero": sum(r["shares"] > 0 for r in part),
                "empty_bars": sum(int(r["empty"]) for r in part),
                "blank_controls": sum(int(r["base_empty"]) for r in part),
            }
        )
    for (tag, g), part in groups(rows, cut).items():
        if tag not in (
            "region",
            "macd_-1",
            "macd_1",
            "held_-1",
            "held_1",
            "state",
            "center",
        ):
            continue
        buckets = defaultdict(list)
        for r in part:
            amount = "low" if r["turnover"] <= cut["turnover"][1] else "high"
            buckets[amount].append(r)
        for amount, data in sorted(buckets.items()):
            keys = (
                "extra_end",
                "end",
                "continued",
                "base_continued",
                "delta_continue",
                "late",
                "base_late",
                "extra_late",
                "extra_follow",
                "stable",
                "stable_level",
                "extra_at_stable",
                "high_flat",
                "helped_flat",
                "all_three",
            )
            grid.append(
                {
                    "split": split,
                    "group": tag,
                    "label": g,
                    "amount": amount,
                    "n": len(data),
                    **{
                        k: None if (v := avg(data, k)) is None else round(v, 5)
                        for k in keys
                    },
                }
            )


def publish(rows, destination):
    cuts = cutoffs(ordinary([r for r in rows if r["seed"] == ORIGINAL]))
    files = ("budgets", "trajectory", "response", "fills", "joint", "breakouts")
    tables = {name: [] for name in files}
    for split, q in splits(rows):
        if q:
            report(q, split, cuts, *tables.values())
    for name, table in tables.items():
        save_csv(destination / (name + ".csv"), table)


if __name__ == "__main__":
    publish([r for seed in SEEDS for r in load_rows(seed)], DEST)
