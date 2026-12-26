"""Decompose the change in market cash when actual entrants bring new capital.

This is an offline comparison of two realized tapes, with a stock-quantity
estimate valued at the common dividend center. It never changes a payment.
"""

import argparse
from pathlib import Path

import numpy as np
from dividend_cycle_effects import cohort
from dividend_cycle_report import SCHEMA, compare
from dividend_five_check import centers, read, require
from dividend_five_report import csv_file
from dividend_lab import digest

CASH = ("dividends", "subscriptions", "fees", "rebates", "distributions", "bad_debt")
SIGNS = (1, 1, -1, 1, -1, 1)


def verify_cash(control, treatment):
    require(
        control["opening_cash"] == treatment["opening_cash"], "changed opening cash"
    )
    delta = {
        k: round((treatment[k] - control[k]) * 100) for k in (*CASH, "closing_cash")
    }
    require(
        sum(delta[k] * sign for k, sign in zip(CASH, SIGNS, strict=True))
        == delta["closing_cash"],
        "paired cash ledger",
    )
    return {k: v / 100 for k, v in delta.items()}


def quantity_path(bars, people, stock):
    public = [a for a in people if "policy" in a and not a["eligible"]]
    private = [a for a in people if a["eligible"]]
    outside = [a for a in people if "policy" not in a]
    changes = np.array(
        [
            [
                b["net_public"],
                b["net_oracle"] + b["net_chart"] + sum(b.get("net_funds", ())),
                sum(b["net_slots"][:4]),
            ]
            for b in bars
        ],
        dtype=np.int64,
    )
    initial, final = [
        np.array(
            [sum(a[k][stock] for a in group) for group in (public, outside, private)],
            dtype=np.int64,
        )
        for k in ("opening_shares", "closing_shares")
    ]
    require(
        len(public) + len(outside) + len(private) == len(people)
        and not changes.sum(axis=1).any(),
        "net shares per candle",
    )
    path = np.cumsum(np.vstack([initial, changes]), axis=0)
    require(
        np.array_equal(path[-1], final) and np.min(path) >= 0,
        "inventory or flow mismatch",
    )
    return path


def load_tape(directory, record):
    files = record["files"]
    for name in ("summary.json", "bars.json", "regimes.json", "accounts.jsonl"):
        require(digest(directory / name) == files[name], "different source " + name)
    j = read(directory / "summary.json")
    require(j["ticks"] % 5 == 0, "only complete 5-tick bars")
    from json import loads

    with (directory / "accounts.jsonl").open("rb") as handle:
        people = [loads(line) for line in handle]
    regime = read(directory / "regimes.json")
    raw = read(directory / "bars.json")
    require(raw["width"] == 5, "expected 5 tick bars")
    levels, _ = centers(j, regime, raw["bars"])
    rates = levels.reshape(5, -1, 5).sum(axis=2) / (100 * regime["scale"])
    paths = [quantity_path(bars, people, i) for i, bars in enumerate(raw["bars"])]
    return {
        "rates": rates,
        "stock": raw["stocks"],
        "paths": paths,
        "combo": sum(a["combo_dividends"] for a in people) / 100,
        "account": record["table"]["markets"][0],
    }


def value_changes(rates, difference):
    """Midpoint of start and end inventories, not a claim of within-bar timing."""
    require(
        len(difference) == len(rates) + 1 and not difference[0].any(),
        "initial inventory",
    )
    d = (difference[:-1] + difference[1:]) / 2
    amounts = rates @ d
    require(abs(amounts.sum()) < 1e-5, "quantity effects must offset")
    return {
        "mean_public_change": float(d[:, 0].mean()),
        "mean_seats_change": float(d[:, 1].mean()),
        "mean_eligible_change": float(d[:, 2].mean()),
        "last_eligible_change": int(difference[-1, 2]),
        "public_component": float(-amounts[0]),
        "seats_component": float(-amounts[1]),
        "quantity": float(amounts[2]),
        "at_start": float(rates @ difference[:-1, 2]),
        "at_end": float(rates @ difference[1:, 2]),
    }


def bridge(a, b):
    require(
        np.array_equal(a["rates"], b["rates"]) and a["stock"] == b["stock"],
        "dividend path mismatch",
    )
    by_stock = []
    for stock, rate, base, funded in zip(
        a["stock"], a["rates"], a["paths"], b["paths"], strict=True
    ):
        by_stock.append({"stock": stock, **value_changes(rate, funded - base)})
    row = verify_cash(a["account"], b["account"])
    for k in by_stock[0]:
        if k != "stock":
            row[k] = sum(s[k] for s in by_stock)
    row["combo"] = b["combo"] - a["combo"]
    row["residual"] = row["dividends"] - row["combo"] - row["quantity"]
    return row, by_stock


def matching_pair(a, b, identity, ref, policy):
    for record, name in ((a, ref), (b, policy)):
        require(
            record["schema"] == SCHEMA
            and record["ident"] == {**identity, "policy": name},
            "stale or mismatched funding cache",
        )
    compare([a, b])  # Same opening mandates, signals, and initial-share dividends.


def analyze(batches, cache, out):
    index = {}
    for folder in batches:
        for name, flags in read(folder / "manifest.json")["commands"].items():
            policy, multiple, s = name.split("-")
            if policy not in ("baseline", "funded", "harvest", "recycle"):
                continue
            ticks = int(flags[flags.index("--ticks") + 1])
            learners = int(flags[flags.index("--learners") + 1])
            source = cache / f"{learners}-{ticks}-{name}.json"
            if not source.exists():
                continue
            key = learners, ticks, int(s), int(multiple[:-1]), policy
            require(key not in index, "duplicate market")
            index[key] = (folder / name, source)
    totals, rows = [], []
    for (learners, n, s, m, policy), (d, p) in sorted(index.items()):
        if policy not in ("funded", "recycle"):
            continue
        ref = "baseline" if policy == "funded" else "harvest"
        other = index.get((learners, n, s, m, ref))
        if other is None:
            continue
        left, right = read(other[1]), read(p)
        identity = {"ticks": n, "seed": s, "learners": learners, "multiple": m}
        matching_pair(left, right, identity, ref, policy)
        a = load_tape(other[0], left)
        b = load_tape(d, right)
        require(
            a["account"]["subscription"] == 0 and b["account"]["subscription"] == 3000,
            "subscription amount",
        )
        tag = {
            **identity,
            "cohort": cohort(n, s),
            "control": ref,
            "policy": policy,
        }
        row, stocks = bridge(a, b)
        totals.append({**tag, **row})
        rows.extend({**tag, **stock} for stock in stocks)
        print(
            n,
            s,
            m,
            policy,
            round(row["dividends"]),
            round(row["quantity"]),
            round(row["closing_cash"]),
            flush=True,
        )
    require(totals, "no verified paired funding markets")
    out.mkdir(parents=True, exist_ok=True)
    csv_file(out / "funding_bridge.csv", totals)
    csv_file(out / "holdings_income.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", type=Path, nargs="+", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    analyze(args.batches, args.cache, args.out)
