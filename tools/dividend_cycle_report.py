"""Reconcile, compact, and compare long private-stock markets out of process.

The per-market cache can be built in batches. Re-reading a batch verifies
its raw file hashes. No simulator or bot is run by these commands.
"""

from __future__ import annotations

import argparse
import itertools
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import mean

import dividend_cycle_events as events
import numpy as np
from dividend_cycle import SCENARIO, growth_calendar, jobs
from dividend_cycle_dynamics import dynamics, inventories, timeline
from dividend_cycle_economy import (
    closing_roles,
    financing,
    hiring,
    opening_groups,
    operator_accounts,
)
from dividend_cycle_effects import comparisons, quote_effects
from dividend_cycle_horizons import late_periods, paired_scales
from dividend_cycle_prices import phases, prices, series_data, squeeze_balances
from dividend_cycle_resources import desk_balances, endowment_groups
from dividend_five_check import load_run, read, require
from dividend_five_report import compact, csv_file, packed, proof
from dividend_lab import digest

SCHEMA = 7
TABLES = (
    "markets",
    "stocks",
    "windows",
    "mandates",
    "dynamics",
    "timeline",
    "inventory",
    "financing",
    "backing",
    "desk_balances",
    "operators",
    "transitions",
    "selloffs",
    "hiring",
    "probation",
)


def fingerprint(data):
    return sha256(compact(data).encode()).hexdigest()


def signatures(result, path, bars, people, log, focus):
    """Exact paired opportunity checks, including the common pre-lift tape."""
    ticks = result["ticks"]
    background = sha256()
    full = sha256()
    for s, rows in enumerate(bars):
        panel = np.array(
            [
                [
                    b[k]
                    for k in (
                        "mean_center",
                        "mean_sample",
                        "positive_fraction",
                        "positive_sample_fraction",
                    )
                ]
                for b in rows
            ],
            dtype="<f8",
        )
        full.update(panel.tobytes())
        if s == focus:
            # The treatment shifts current centers and the same realized samples
            # together. Remove this shift and compare integer residual sums.
            sizes = np.full(len(rows), 5, dtype=np.int64)
            sizes[-1] = ticks - 5 * (len(rows) - 1)
            recipients = result["earners"]
            if result.get("settings", {}).get("five", {}).get("rights"):
                recipients = sum((a["rights_open"] >> focus) & 1 for a in people)
            residual = (panel[:, 1] - panel[:, 0]) * recipients * sizes
            require(np.max(abs(residual - residual.round())) < 1e-4, "sample precision")
            background.update(residual.round().astype("<i8").tobytes())
        else:
            background.update(panel.tobytes())
    init = [
        (
            p["id"],
            p["eligible"],
            p["group"],
            p.get("slot"),
            p["initial_cash"],
            p["opening_shares"],
        )
        for p in people
    ]
    prefix = result["settings"]["five"].get("growth_ticks", ticks) // 10
    return {
        "mandates": fingerprint(init),
        "segments": fingerprint([path["segments"], path["pairs"], path["opening"]]),
        "background": background.hexdigest(),
        "samples": full.hexdigest(),
        "hold": fingerprint([a["passive_stock_dividends"] for a in people]),
        "pre_lift_bars": fingerprint([rows[: prefix // 5] for rows in bars]),
        "pre_lift_roster": fingerprint(
            [e for e in log["events"] if e["tick"] < prefix]
        ),
    }


def market_summary(j, people, log, group_rows, stock_rows, focus):
    ordinary = next(r for r in group_rows if r["group"] == "ordinary")
    payments = [a.get("statement", {}) for a in people]

    def all_cash(k):
        return sum(s.get(k, 0) for s in payments) / 100

    selected = stock_rows[focus]
    others = [s["tail_vwap"] for i, s in enumerate(stock_rows) if i != focus]
    other = mean(others) if all(others) else None
    vwap = selected["tail_vwap"]
    growth = j["settings"]["five"]["growth"]
    cfg = j["settings"]["five"].get("capital", {})
    funded = sum(a["initial_cash"] for a in people) / 100
    saved, capital, refund = (
        all_cash(k) for k in ("withdrawn", "deposited", "rebates")
    )
    cash = sum(a["cash"] for a in people) / 100
    dividends = sum(a["dividends"] for a in people) / 100
    fees = sum(a["fees"] for a in people) / 100
    debt = sum(a["bad_debt"] for a in people) / 100
    initial = sum(a["initial"] for a in people) / 100
    require(
        abs(cash - funded - dividends - capital + saved + fees - refund - debt) < 0.005,
        "cash circuit",
    )
    switches, entrants = 0, 0
    labels = {a["id"]: a["group"] for a in people}
    for e in log["events"]:
        if e["kind"] == "entry":
            entrants += 1
            switches += int(e["group"] != labels[e["account"]])
            labels[e["account"]] = e["group"]
    require(entrants == j["roster"]["entries"], "entrants")
    return {
        "focus": selected["stock"],
        "target": growth["multiple"],
        "policy_rule": j["population"].get("succession", "inherit"),
        "subscription": cfg.get("entry_cents", 0) / 100,
        "withdraw_pct": cfg.get("withdraw_pct", 0),
        "refund_pct": cfg.get("refund_pct", 0),
        "focus_mark": selected["mark"],
        "focus_last": selected["last"],
        "focus_pre": selected["pre_vwap"],
        "focus_tail": vwap,
        "focus_low": selected["low"],
        "focus_high": selected["high"],
        "focus_tail_multiple": selected["tail_multiple"],
        "other_tail": other,
        "focus_relative": vwap / other if other and vwap else None,
        "focus_dd_pct": selected["drawdown_pct"],
        "focus_vol_pct": selected["volatility_500_pct"],
        "focus_public_change": selected["net_public"],
        "focus_tail_volume": selected["tail_volume"],
        "focus_last_trade": selected["last_trade_tick"],
        "worst_dd_pct": max(s["drawdown_pct"] for s in stock_rows),
        "two_sided_pct": mean(
            s["two_sided_pct"] for s in stock_rows if s["two_sided_pct"] is not None
        ),
        "spread_cents": mean(
            s["spread_cents"] for s in stock_rows if s["spread_cents"] is not None
        ),
        "depth": mean(s["depth"] for s in stock_rows if s["depth"] is not None),
        "initial_equity": initial,
        "opening_cash": funded,
        "closing_cash": cash,
        "dividends": dividends,
        "fees": fees,
        "rebates": refund,
        "subscriptions": capital,
        "net_cash_from_outside": capital - saved,
        "distributions": saved,
        "bad_debt": debt,
        "closing_equity": sum(a["marked"] for a in people) / 100,
        "cash_multiple": cash / funded,
        "investor_return_pct": 100 * ordinary["investor_gain"] / ordinary["initial"],
        **{
            k: ordinary[k]
            for k in (
                "wealth_gini",
                "wealth_top10_pct",
                "wealth_top1_pct",
                "including_saved_gini",
                "including_saved_top10_pct",
                "cash_gini",
                "cash_top10_pct",
                "positive_excess_pct",
                "positive_gain_pct",
                "median_excess",
            )
        },
        "trades": j["trades"],
        "switches": switches,
        "paced_sells": sum(
            e.get("paced_sells", 0) for e in log["events"] if e["kind"] == "exit"
        )
        + sum(
            a["policy"].get("paced_sells", 0)
            for a in people
            if "policy" in a and a["policy"]["tenure"]["state"] != "vacant"
        ),
        **{
            k: j["roster"][k]
            for k in (
                "min_trading",
                "end_trading",
                "reviews",
                "exits",
                "entries",
                "stops",
            )
        },
        "rejects": sum(g["rejects"] for g in j["groups"].values()),
        "liquidations": sum(g["liquidations"] for g in j["groups"].values()),
        "engine_seconds": j["engine_seconds"],
        "through_report_seconds": j["through_report_seconds"],
    }


def recruitment(people, log):
    labels = {a["id"]: a["group"] for a in people}
    combos = defaultdict(int)
    for e in log["events"]:
        if e["kind"] != "entry":
            continue
        i = e["account"]
        combos[(labels[i], e["group"])] += 1
        labels[i] = e["group"]
    return [
        {"previous": a, "current": b, "n": n} for (a, b), n in sorted(combos.items())
    ]


def extract(folder, ident, files, exe):
    j, path, bars, people, log, levels, _, balances = load_run(folder)
    focus = j["settings"]["five"]["growth"]["stock"]
    require(
        j["threads"] == 1 and balances and j["ticks"] >= 100, "research market identity"
    )
    matching = signatures(j, path, bars, people, log, focus)
    groups = opening_groups(people, focus)
    operators = operator_accounts(j, path, people, log)
    stocks = [prices(j, path, levels, bars, i) for i in range(5)]
    crashes, incidence = events.study(j, bars, levels)
    for row, counts in zip(stocks, incidence, strict=True):
        row.update(counts)
    table = {
        "selloffs": crashes,
        **hiring(j, people, log),
        "markets": [
            {
                **market_summary(j, people, log, groups, stocks, focus),
                **events.aggregate(incidence),
            }
        ],
        "stocks": stocks,
        "windows": phases(j, levels, bars, focus, people),
        "mandates": groups,
        "financing": financing(j, people),
        "backing": endowment_groups(people, [s["mark"] for s in j["stocks"]], focus),
        "dynamics": dynamics(j, levels, bars, focus, stocks[focus]),
        "inventory": inventories(j, path, balances, bars, people, focus),
        "operators": operators,
        "transitions": recruitment(people, log),
    }
    # Retain 5-tick detail in reference markets. Every candle keeps its own
    # closing timestamp. The price overlay is the equal-weight S1..S4 mean.
    width = 5 if ident["policy"] == "baseline" else 50
    curves = series_data(j, levels, bars, people, focus, width)
    snapshots = squeeze_balances(
        balances, bars, focus, 500 if j["ticks"] >= 5000 else 50
    )
    table["timeline"] = timeline(j, log, table["windows"], snapshots, crashes)
    table["desk_balances"] = desk_balances(
        balances, bars[focus], focus, table["windows"]
    )
    return {
        "schema": SCHEMA,
        "ident": ident,
        "files": files,
        "exe": exe,
        "matching": matching,
        "table": table,
        "view": {
            "width": width,
            "begin": path["opening"][focus],
            "supply": j["stocks"][focus]["initial_shares"],
            "candles": packed(curves),
            "balances": packed(snapshots),
        },
    }


def plan(name, j):
    growth = j["settings"]["five"]["growth"]
    ident = {
        "ticks": j["ticks"],
        "seed": j["seed"],
        "learners": j["roster"]["initial"],
        "policy": name.split("-")[0],
        "multiple": growth["multiple"],
    }
    args = list(
        jobs(
            j["ticks"],
            j["seed"],
            j["stocks"][growth["stock"]]["stock"],
            ident["learners"],
            [ident["policy"]],
            [ident["multiple"]],
        )
    )
    require(args[0][0] == name, "job label")
    require(
        j["population"].get("maker_reserve", False) == (ident["policy"] == "reserve"),
        "maker reserve setting",
    )
    require(
        j["settings"]["five"].get("growth_ticks", j["ticks"])
        == growth_calendar(j["ticks"], ident["policy"]),
        "growth calendar",
    )
    return ident, args[0][1]


def collect(batches, cache, completed_only=False):
    cache.mkdir(parents=True, exist_ok=True)
    for batch in batches:
        meta = read(batch / "manifest.json")
        require(meta["scenario_sha256"] == digest(SCENARIO), "scenario mismatch")
        for name, cmd in meta["commands"].items():
            d = batch / name
            if completed_only and not (d / "summary.json").is_file():
                print("pending", name, flush=True)
                continue
            j = read(d / "summary.json")
            ident, expected = plan(name, j)
            require(expected == cmd, "experimental options changed")
            dst = cache / f"{ident['learners']}-{ident['ticks']}-{name}.json"
            files = proof(d, j, cmd)
            files["summary.json"] = digest(d / "summary.json")
            require(files["input.toml"] == meta["scenario_sha256"], "input digest")
            if dst.is_file():
                old = read(dst)
                require(
                    old["schema"] == SCHEMA
                    and old["files"] == files
                    and old["exe"] == meta["exe_sha256"],
                    "changed market or schema, use a new cache",
                )
                print("verified hashes", dst.name, flush=True)
                continue
            print("reconciling", name, flush=True)
            data = extract(d, ident, files, meta["exe_sha256"])
            tmp = dst.with_suffix(".tmp")
            tmp.write_text(compact(data), encoding="utf8")
            tmp.replace(dst)
            m = data["table"]["markets"][0]
            print(
                "verified",
                dst.name,
                "last",
                m["focus_last"],
                "tail",
                m["focus_tail"],
                "exits",
                m["exits"],
                flush=True,
            )


def group_id(ident):
    return tuple(ident[k] for k in ("learners", "ticks", "seed"))


def compare(records):
    """Verify the pairing *before* computing cross-market effects."""
    shared = {}
    paths = {}
    matched = {}
    for run in records:
        a, sig = run["ident"], run["matching"]
        key = group_id(a)
        m = a["multiple"]
        policy = a["policy"]
        calendar = growth_calendar(a["ticks"], policy)
        for fields, ref, group in [
            (("mandates", "segments", "background"), shared, key),
            (("samples", "hold"), paths, (key, m, calendar)),
            (("pre_lift_bars", "pre_lift_roster"), matched, (key, policy)),
        ]:
            current = [sig[k] for k in fields]
            require(
                ref.setdefault(group, current) == current,
                f"unmatched {group}: {fields}",
            )
    rows = []
    for (_, _, _, policy), g in itertools.groupby(
        records, key=lambda r: (*group_id(r["ident"]), r["ident"]["policy"])
    ):
        trials = list(g)
        arms = {r["ident"]["multiple"]: r["table"]["markets"][0] for r in trials}
        require(len(arms) == len(trials), "duplicate trial")
        if 1 not in arms:
            continue
        base = arms[1]
        for other, run in arms.items():
            if other == 1:
                continue

            def ratio(k, run=run, base=base):
                return run[k] / base[k] if run[k] is not None and base[k] else None

            rows.append(
                {
                    **trials[0]["ident"],
                    "multiple": other,
                    "growth_ticks": growth_calendar(
                        trials[0]["ident"]["ticks"], policy
                    ),
                    "base_tail": base["focus_tail"],
                    "growth_tail": run["focus_tail"],
                    "tail_ratio": ratio("focus_tail"),
                    "other_ratio": ratio("other_tail"),
                    "relative_ratio": ratio("focus_relative"),
                    "base_close": base["focus_last"],
                    "growth_close": run["focus_last"],
                    "close_ratio": ratio("focus_last"),
                    "base_vol_pct": base["focus_vol_pct"],
                    "growth_vol_pct": run["focus_vol_pct"],
                    "base_dd_pct": base["focus_dd_pct"],
                    "growth_dd_pct": run["focus_dd_pct"],
                    "base_trades": base["trades"],
                    "growth_trades": run["trades"],
                    "base_exits": base["exits"],
                    "growth_exits": run["exits"],
                }
            )
    return rows


def batches_for_report(batches):
    """Preserve the batch commands and measured wall time without local paths."""
    out = {}
    for path in batches:
        require(path.name not in out, "duplicate batch label")
        run = read(path / "manifest.json")
        elapsed = path / "wall.json"
        run["wall_seconds"] = read(elapsed) if elapsed.is_file() else {}
        if run["wall_seconds"]:
            require(
                run["wall_seconds"].keys() == run["commands"].keys(),
                "missing wall time",
            )
        out[path.name] = run
    return out


def tagged_row(ident, table, row):
    """Keep duration of the market separate from accumulated person-time."""
    if table == "operators":
        row = row.copy()
        row["seat_ticks"] = row.pop("ticks")
    require(ident.keys().isdisjoint(row), "overlapping market fields in " + table)
    return {**ident, **row}


def summarize(cache, out):
    require(cache.is_dir(), "missing cache")
    records = [read(f) for f in cache.glob("*.json")]
    require(records and all(r["schema"] == SCHEMA for r in records), "cache schema")
    records.sort(
        key=lambda r: (
            *group_id(r["ident"]),
            r["ident"]["policy"],
            r["ident"]["multiple"],
        )
    )
    pairs = compare(records)
    out.mkdir(parents=True)
    csv_file(out / "matched.csv", pairs)
    csv_file(out / "horizons.csv", paired_scales(records))
    csv_file(
        out / "late_periods.csv", [row for r in records for row in late_periods(r)]
    )
    csv_file(out / "contrasts.csv", comparisons(records))
    csv_file(out / "quote_effects.csv", quote_effects(records))
    csv_file(
        out / "selloff_phases.csv",
        [
            row
            for r in records
            for row in events.by_phase(
                r, growth_calendar(r["ident"]["ticks"], r["ident"]["policy"])
            )
        ],
    )
    for key in TABLES:
        csv_file(
            out / (key + ".csv"),
            [
                tagged_row(r["ident"], key, row)
                for r in records
                for row in (
                    closing_roles(r["table"]) if key == "hiring" else r["table"][key]
                )
            ],
        )
    checksums = [
        {k: r[k] for k in ("ident", "files", "exe", "matching")} for r in records
    ]
    (out / "checksums.json").write_text(
        json.dumps(checksums, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    print(len(records), "markets,", len(pairs), "paired comparisons")
    return records


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--batches", type=Path, nargs="+")
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--completed-only",
        action="store_true",
        help="during collection, skip runs that have yet to write their final summary",
    )
    args = p.parse_args()
    if not (args.batches or args.out):
        p.error("choose --batches and/or --out")
    if args.batches:
        collect(args.batches, args.cache, args.completed_only)
    if args.out:
        summarize(args.cache, args.out)
        if args.batches:
            (args.out / "batches.json").write_text(
                json.dumps(batches_for_report(args.batches), indent=2) + "\n",
                encoding="utf8",
                newline="\n",
            )
