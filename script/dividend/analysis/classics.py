"""Measure public traders by actual operator, including exited tenures.

For each tenure mark its entry shares at exit. Add net external cash to
that passive benchmark, including when a client redeems. The entry snapshot
already contains the new operator's cash and any shares brought in kind.
No hypothetical trades or dividend estimates enter this comparison.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_bytes())


def tenures(summary, people, events):
    from script.dividend.analysis.cycle_economy import operator_accounts

    rows = []
    operator_accounts(summary, None, people, {"events": events}, public_tenures=rows)
    return rows


def cohort(row, split):
    name = row["group"]
    if split and name == "turtle" and row.get("turtle_reset"):
        return "turtle_reset"
    if split and name in {"turtle", "sma"}:
        return name + ("_trail" if row.get("classic_trail") else "_base")
    return name


def by_style(rows, *, split=False):
    groups = defaultdict(list)
    for r in rows:
        groups[cohort(r, split)].append(r)
    for style, group in groups.items():
        n = len(group)
        # Weight by time and starting capital. Retain inactive and losing tenures.
        exposure = sum(r["ticks"] * r["initial"] for r in group)
        if exposure == 0:
            continue

        def total(k, group=group):
            return sum(r[k] for r in group)

        yield {
            "group": style,
            "tenures": n,
            "active": sum(r["trades"] > 0 for r in group),
            "trades": total("trades"),
            "fees": total("fees"),
            "excess": total("excess"),
            "pnl": total("pnl"),
            "mean_pnl": total("pnl") / n / 100,
            "mean_excess": total("excess") / n / 100,
            "mean_cost": total("fees") / n / 100,
            "median_excess": median(r["excess"] for r in group) / 100,
            "after_fee_bps_1000": total("excess") * 10_000_000 / exposure,
            "cost_bps_1000": total("fees") * 10_000_000 / exposure,
        }


def audit_orders(folder, rows, *, split=False):
    """Reconcile the tagged IOC receipts without awarding hypothetical fills."""
    ten = {(r["account"], r["generation"]): r for r in rows}
    sizes = defaultdict(Counter)
    signals = defaultdict(set)
    trailed = {}
    reentries = defaultdict(list)
    owned = Counter()
    proceeds = Counter()
    rich = Counter()
    period = read(folder, "sessions")["period"]
    minimum = {"turtle": 20, "sma": 21, "bollinger": 21, "pairs": 21}
    for order in read(folder, "classic_orders"):
        key = (order["account"], order["generation"])
        name, reason = order["group"], order["reason"]
        row = ten[key]
        bucket = cohort(row, split)
        tick, stock = order["tick"], order["stock"]
        day = tick // period
        if (
            row["group"] != name
            or not row["begin"] <= tick < row["end"]
            or day < minimum[name]
        ):
            raise ValueError("order outside the operator's signal window")
        qty, gross, fees = order["filled"], order["notional"], order["fees"]
        buy = reason in {"enter", "add", "rotate_in", "reverse_in"}
        sign = 1 if buy else -1
        if (
            not 0 <= stock < 5
            or order["submitted"] <= 0
            or not 0 <= qty <= order["submitted"]
            or (qty and gross <= 0)
            or fees < 0
            or (not qty and (gross or fees))
            or sign * (gross - qty * order["limit"]) > 0
        ):
            raise ValueError("invalid execution at tagged limit")
        if name == "pairs":
            valid = reason in {"rotate_out", "rotate_in", "reverse_out", "reverse_in"}
        else:
            valid = (
                reason in {"enter", "exit", "stop"}
                or (reason == "add" and name == "turtle")
                or (
                    reason == "trail"
                    and name in {"turtle", "sma"}
                    and row.get("classic_trail")
                )
            )
        if not valid:
            raise ValueError("invalid order reason for operator")
        if not qty:
            continue
        if reason in {"enter", "rotate_out"}:
            signals[bucket].add((stock, day))
        # Aggregate partial exit fills. Only the next actual entry of this
        # operator and stock counts, at that order's own execution VWAP.
        if reason == "trail":
            _, value, shares = trailed.get((key, stock), (0, 0, 0))
            trailed[key, stock] = (day, value + gross, shares + qty)
        elif reason == "enter" and (key, stock) in trailed:
            sold, value, shares = trailed.pop((key, stock))
            if day <= sold:
                raise ValueError("re-entry on the trailing sale day")
            if day - sold <= 5:
                reentries[bucket].append((gross * shares / (qty * value) - 1) * 100)
        if name == "pairs":
            if reason == "rotate_out":
                rich[key] += qty
                proceeds[key] += gross - fees
            elif reason == "rotate_in":
                proceeds[key] -= gross + fees
            elif reason == "reverse_in":
                rich[key] -= qty
                if not rich[key]:
                    proceeds[key] = 0
            if rich[key] < 0 or proceeds[key] < 0:
                raise ValueError("rotation used unfilled sale proceeds")
        if reason not in {"rotate_out", "reverse_in"}:
            owned[key, stock] += sign * qty
            if owned[key, stock] < 0:
                raise ValueError("exit above actual tactical fills")
        sizes[bucket][reason] += qty
    return {
        name: {
            "entry_stock_days": len(signals[name]),
            "filled_shares": dict(volume),
            "reentries_5d": len(reentries[name]),
            "reentries_higher_5d": sum(v > 0 for v in reentries[name]),
            "median_reentry_change_pct": median(reentries[name])
            if reentries[name]
            else None,
        }
        for name, volume in sizes.items()
    }


def results(folder, *, split=False):
    summary = read(folder, "summary")
    people = [
        json.loads(line)
        for line in (folder / "accounts.jsonl").read_bytes().splitlines()
    ]
    rows = tenures(summary, people, read(folder, "roster")["events"])
    stats = {r["group"]: r for r in by_style(rows, split=split)}
    if summary.get("classic_audit"):
        for name, detail in audit_orders(folder, rows, split=split).items():
            stats[name].update(detail)
    names = summary["population"]["role_order"]
    return [
        stats[g + suffix]
        for g in names
        for suffix in ("", "_base", "_trail", "_reset")
        if g + suffix in stats
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--split",
        action="store_true",
        help="separate base, trailing and pullback-gated exits by actual operator",
    )
    args = parser.parse_args()
    stats = results(args.folder, split=args.split)
    if args.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return
    print(
        "策略          任期  有成交    净盈亏/任    相对原仓/任   费用/任    超额bp/千期"
    )
    for r in stats:
        print(
            f"{r['group']:<12} {r['tenures']:4} {r['active']:6} {r['mean_pnl']:11.2f} "
            f"{r['mean_excess']:12.2f} {r['mean_cost']:9.2f} {r['after_fee_bps_1000']:11.3f}"
        )


if __name__ == "__main__":
    main()
