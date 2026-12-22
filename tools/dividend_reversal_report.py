"""Verify matched inputs and aggregate studies on the private dividend market."""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from dividend_lab import SCENARIO, digest
from dividend_reversals import (
    ECONOMIC,
    PAIR_FROM,
    check_files,
    forks,
    jobs,
    triggers,
    verify,
    verify_checks,
)
from dividend_turn_metrics import (
    event_rows,
    interval,
    market_summary,
    outcome,
    percent,
    phases,
    pricing,
    recovery_phases,
    require,
    rolling_recovery,
    stock_rows,
    swing_phases,
    verify_pairs,
    verify_prefix,
)
from dividend_windows import read

PLANS = (
    "checks",
    "feedback",
    "execution",
    "pricing",
    "forks",
    "long",
    "robustness",
    "holdout",
    "holdout-forks",
    "replication",
    "replication-forks",
    "timing",
)


def write_csv(path, rows):
    keys = dict.fromkeys(k for row in rows for k in row)
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        w = csv.DictWriter(out, list(keys))
        w.writeheader()
        for r in rows:
            w.writerow(
                {k: round(v, 7) if isinstance(v, float) else v for k, v in r.items()}
            )


def grouped(rows, keys):
    bags = defaultdict(list)
    for r in rows:
        bags[tuple(r[k] for k in keys)].append(r)
    for values, group in sorted(bags.items()):
        yield dict(zip(keys, values, strict=True)), group


def summarize(rows, keys):
    for ident, group in grouped(rows, keys):
        columns = defaultdict(list)
        for r in group:
            for k, v in r.items():
                if k not in keys and k != "seed" and isinstance(v, (float, int)):
                    columns[k].append(v)
        yield {**ident, "n": len(group), **{k: mean(v) for k, v in columns.items()}}


def raw(folder):
    return read(folder / "bars.json")["bars"], read(folder / "flows.json")


def canonical(plan, m):
    if plan == "execution" and m.case == "quiet" and m.arm in ("execution", "main"):
        return "feedback", "40t50" + ("on" if m.profit else "off")
    return plan, m.arm


def fork_rows(root, m, bars, flows, source_plan="feedback"):
    stem = m.arm.removesuffix("fork") + "off"
    before = raw(root / source_plan / f"{m.case}-{stem}-{m.seed}")
    i, s = verify_prefix(m, before, (bars, flows))
    off = outcome(before[0][s], before[1][s], i, s)
    on = outcome(bars[s], flows[s], i, s)
    row = {
        "stock": s + 1,
        "tick": m.start - 1,
        "rise_pct": on["rise_pct"],
        "at_cents": on["at_cents"],
    }
    for key in (
        "more_up_pct",
        "return100",
        "return200",
        "return400",
        "reverse200",
        "reverse400",
        "half_retraced",
        "income_net",
        "trend",
        "fade",
        "maker_net",
        "trend_buy",
        "trend_sell",
        "trend_to_earner",
        "earner_to_trend",
    ):
        row["on_" + key] = on[key]
        row["off_" + key] = off[key]
        row["diff_" + key] = on[key] - off[key]
    return {
        **row,
        "profit_filled": on["profit_filled"],
        "profit_to_earner": on["profit_to_earner"],
    }


def collect(root, plans, baseline=None):
    tables = defaultdict(list)
    pairs = {}
    binary = None
    for plan in plans:
        work = root / plan
        manifest = read(work / "manifest.json")
        binary = binary or manifest["binary"]
        batch = list(
            forks(root, binary, PAIR_FROM[plan])
            if plan in PAIR_FROM
            else jobs(plan, audit=manifest.get("audit_controls", True))
        )
        names = [m.name for m in batch]
        require(
            manifest["plan"] == plan
            and manifest["jobs"] == names == list(manifest["runs"])
            and manifest["original"] == digest(SCENARIO)
            and manifest["binary"] == binary,
            "incompatible study inputs",
        )
        if plan == "checks":
            verify_checks(work, manifest["runs"])
            if baseline:
                old = manifest["runs"]["base-previous-83101"]["hashes"]
                require(
                    all(digest(baseline / f) == old[f] for f in ECONOMIC),
                    "archived mixed market changed",
                )
        for index, m in enumerate(batch):
            folder = work / m.name
            check_files(work, manifest, m)
            if plan == "timing" and m.threads == 1 and "execution" in plans:
                reference = read(root / "execution" / "manifest.json")["runs"]
                key = f"base-{'previous' if m.old else 'main'}-{m.seed}"
                require(
                    all(
                        reference[key]["hashes"][f]
                        == manifest["runs"][m.name]["hashes"][f]
                        for f in ECONOMIC
                    ),
                    f"timing/attribution differs in {key}",
                )
            u = verify(folder, m)
            bars = read(folder / "bars.json")["bars"]
            flows = read(folder / "flows.json") if m.flows else []
            accounts = verify_pairs(folder, m, u, bars, flows, pairs)
            label = {
                "plan": plan,
                "case": m.case,
                "arm": m.arm,
                "seed": m.seed,
                "pct": m.pct,
                "trend_share": m.trend,
                "maker_pct": m.makers,
                "target": m.profit,
                "drawdown": int(m.drawdown),
                "start": m.start,
            }
            for style, data in accounts.items():
                tables["groups"].append({**label, "style": style, **data})
            r = market_summary(bars, flows, u)
            r.update(
                {
                    "engine_s": u["engine_seconds"],
                    "wall_s": manifest["runs"][m.name]["seconds"],
                    "audited_ticks": u["audited_account_ticks"],
                }
            )
            tables["markets"].append({**label, **r})
            if not flows or plan == "checks":
                continue
            for row in stock_rows(bars, flows):
                tables["stocks"].append({**label, **row})
            key, arm = canonical(plan, m)
            if key in ("feedback", "robustness", "holdout", "replication"):
                keyrow = {**label, "plan": key, "arm": arm}
                events = list(event_rows(bars, flows))
                count = Counter()
                for b in events:
                    tables["events"].append({**keyrow, **b})
                    i, s = b["tick"] // 5, b["stock"] - 1
                    attr = {
                        **keyrow,
                        "tick": b["tick"],
                        "stock": b["stock"],
                        "reverse400": b["reverse400"],
                    }
                    for phase in phases(bars[s], flows[s], i):
                        tables["phases"].append({**attr, **phase})
                    for phase in swing_phases(bars[s], flows[s], i):
                        tables["swings"].append({**attr, **phase})
                    follow = rolling_recovery(bars[s], i)
                    tables["follow"].append({**attr, **follow})
                    if follow["complete"]:
                        for phase in recovery_phases(bars[s], flows[s], follow):
                            tables["recovery_phases"].append({**attr, **phase})
                    for k in (
                        "reverse200",
                        "reverse400",
                        "reverse_ever",
                        "half_retraced",
                        "below_open",
                    ):
                        count[k] += b[k]
                # Report unconditional counts as well. A strategy that prevents
                # most rallies should not be evaluated only on survivors.
                tables["risks"].append(
                    {
                        **keyrow,
                        "exposed": 9,
                        "events": len(events),
                        "quick_rallies": len(triggers(bars, level=-1)),
                        "reverse200": count["reverse200"],
                        "reverse400": count["reverse400"],
                        "reverse_ever": count["reverse_ever"],
                        "below_open": count["below_open"],
                        "half_retraced": count["half_retraced"],
                        "tp_qty": r["profit_filled"],
                        "tp_to_income": r["profit_to_earner"],
                    }
                )
            if plan in PAIR_FROM:
                tables["forks"].append(
                    {**label, **fork_rows(root, m, bars, flows, PAIR_FROM[plan])}
                )
            if plan == "pricing":
                flat = work / f"flat-{m.arm}-{m.seed}"
                ref = read(flat / "bars.json")["bars"][2]
                tables["pricing"].append({**label, **pricing(bars[2], ref)})
                for t0, t1 in (
                    (500, 560),
                    (560, 800),
                    (800, 1000),
                    (1000, 1200),
                    (1200, 1600),
                    (1600, 2000),
                ):
                    tables["pricing_flow"].append(
                        {**label, **interval(bars[2], flows[2], t0 // 5, t1 // 5)}
                    )
            if (index + 1) % 40 == 0:
                print(f"{plan} checked {index + 1}/{len(batch)}", flush=True)
        print(f"{plan} verified {len(batch)} markets", flush=True)
    return tables, binary


def risks(rows, keys):
    for label, batch in grouped(rows, keys):
        n = sum(r["events"] for r in batch)
        population = sum(r["exposed"] for r in batch)
        tp = sum(r["tp_qty"] for r in batch)
        buyers = sum(r["tp_to_income"] for r in batch)
        yield {
            **label,
            "markets": len(batch),
            "studied": population,
            "fired": n,
            "pct_fired": percent(n, population),
            "seeds_fired": sum(r["events"] > 0 for r in batch),
            "quick_rallies": sum(r["quick_rallies"] for r in batch),
            "profit_shares_all_ten": tp,
            "profit_to_earner_pct_all_ten": percent(buyers, tp),
            **{
                k: sum(r[k] for r in batch)
                for k in (
                    "reverse200",
                    "reverse400",
                    "reverse_ever",
                    "half_retraced",
                    "below_open",
                )
            },
            **{
                "pct_" + k: percent(sum(r[k] for r in batch), n)
                for k in ("reverse200", "reverse400", "half_retraced")
            },
        }


def counterfactual(rows, keys):
    for label, group in grouped(rows, keys):
        yield {
            **label,
            "runs": len(group),
            "seeds": len({r["seed"] for r in group}),
            "with_tp": sum(r["profit_filled"] > 0 for r in group),
            **{
                f"{side}_{measure}": mean(r[f"{side}_{measure}"] for r in group)
                for side in ("on", "off", "diff")
                for measure in (
                    "more_up_pct",
                    "return200",
                    "return400",
                    "reverse200",
                    "reverse400",
                    "half_retraced",
                )
            },
            "less_runup": sum(r["diff_more_up_pct"] < 0 for r in group),
            "median_runup_delta": median(r["diff_more_up_pct"] for r in group),
            "new_reverse": sum(r["diff_reverse400"] == 1 for r in group),
            "lost_reverse": sum(r["diff_reverse400"] == -1 for r in group),
        }


def seed_interval(values, draws=10000):
    """Bootstrap whole markets. Each row holds a numerator and denominator.

    Callers pass at most one row per seed, preserving all nine dependent
    stocks or both members of a matched experiment in each resampled row.
    """

    def ratio(rows):
        n = sum(b for _, b in rows)
        return sum(a for a, _ in rows) / n if n else None

    rng = random.Random(20261222)
    estimates = [ratio(rng.choices(values, k=len(values))) for _ in range(draws)]
    valid = sorted(x for x in estimates if x is not None)
    return {
        "seeds": len(values),
        "estimate": ratio(values),
        "draws": draws,
        "valid": len(valid),
        "p025": valid[int(0.025 * (len(valid) - 1))] if valid else None,
        "p975": valid[int(0.975 * (len(valid) - 1))] if valid else None,
    }


def replication_intervals(tables):
    rows = [r for r in tables.get("risks", []) if r["plan"] == "replication"]
    if rows:
        arms = [
            {r["seed"]: r for r in rows if r["target"] == target} for target in (0, 150)
        ]
        off, on = arms
        require(
            off.keys() == on.keys() and len(rows) == 2 * len(on), "unpaired replication"
        )
        for arm, batch in zip(("off", "on"), arms, strict=True):
            for outcome, denominator in (
                ("events", "exposed"),
                ("reverse400", "events"),
                ("reverse400", "exposed"),
            ):
                values = [(100 * r[outcome], r[denominator]) for r in batch.values()]
                yield {
                    "arm": arm,
                    "measure": outcome + "_per_" + denominator,
                    **seed_interval(values),
                }
        for k in ("events", "reverse400"):
            values = [(100 * (on[s][k] - off[s][k]), on[s]["exposed"]) for s in on]
            yield {
                "arm": "on_minus_off",
                "measure": k + "_per_exposed",
                **seed_interval(values),
            }
    forks = [r for r in tables.get("forks", []) if r["plan"] == "replication-forks"]
    if forks:
        require(len({r["seed"] for r in forks}) == len(forks), "repeated paired seed")
        for k in ("more_up_pct", "reverse200", "reverse400"):
            scale = 1 if k == "more_up_pct" else 100
            yield {
                "arm": "fork_minus_off",
                "measure": k,
                **seed_interval([(scale * r["diff_" + k], 1) for r in forks]),
            }


def aggregate(tables):
    estimates = list(replication_intervals(tables))
    if estimates:
        tables["replication_intervals"] = estimates
    keys = ("plan", "case", "arm")
    for name, extra in (
        ("markets", ()),
        ("groups", ("style",)),
        ("pricing", ()),
        ("pricing_flow", ("from", "to")),
    ):
        if name in tables:
            tables[name + "_mean"] = list(summarize(tables[name], keys + extra))
    if "risks" in tables:
        tables["frequency"] = list(
            risks(
                tables["risks"],
                ("plan", "case", "drawdown", "pct", "trend_share", "target"),
            )
        )
    if "forks" in tables:
        tables["effect"] = list(counterfactual(tables["forks"], ("plan", "case")))
        tables["effect_by_seed"] = list(
            counterfactual(tables["forks"], ("plan", "seed"))
        )
        tables["effect_by_arm"] = list(
            counterfactual(tables["forks"], ("plan", "case", "pct", "trend_share"))
        )
        tables["effect_overall"] = list(counterfactual(tables["forks"], ("plan",)))
    if "follow" in tables:
        follow = []
        for ident, group in grouped(
            tables["follow"],
            ("plan", "case", "drawdown", "pct", "trend_share", "target"),
        ):
            complete = [g for g in group if g["complete"]]
            confirmed = [g for g in complete if g["confirmed"]]
            follow.append(
                {
                    **ident,
                    "events": len(group),
                    "eligible": len(complete),
                    "fell": sum(g["fell"] for g in complete),
                    "confirmed": len(confirmed),
                    "watch_too_short": len(group) - len(complete),
                    "median_ticks": median(g["duration"] for g in confirmed)
                    if confirmed
                    else None,
                }
            )
        tables["recoveries"] = follow
    for source, out in (("swings", "buyers"), ("recovery_phases", "confirmed_buyers")):
        if source not in tables:
            continue
        result = []
        for label, rows in grouped(
            tables[source],
            ("plan", "case", "drawdown", "target", "pct", "trend_share", "phase"),
        ):
            income = sum(r["income_net"] for r in rows)
            result.append(
                {
                    **label,
                    "events": len(rows),
                    "income_net": income,
                    **{
                        name + "_net": sum(r[name] for r in rows)
                        for name in ("carry", "rotation", "discount", "shield")
                    },
                    **{
                        name + "_largest": sum(r["top_strategy"] == name for r in rows)
                        for name in (
                            "carry",
                            "rotation",
                            "discount",
                            "shield",
                            "fade",
                            "trend",
                        )
                    },
                    "income_adds": sum(r["income_net"] > 0 for r in rows),
                    "income_above_open": sum(
                        r["earner_change_since_open"] > 0 for r in rows
                    ),
                    "income_terminal_above_open": sum(
                        r["earner_terminal_change"] > 0 for r in rows
                    ),
                    "income_terminal_net": sum(
                        r["earner_terminal_change"] for r in rows
                    ),
                    "trend_to_earner": sum(r["trend_to_earner"] for r in rows),
                    "earner_to_trend": sum(r["earner_to_trend"] for r in rows),
                    "fade_largest_buyer": sum(
                        r["top_net_buyer"] == "fade" for r in rows
                    ),
                    "income_largest_buyer": sum(
                        r["top_net_buyer"] == "income_net" for r in rows
                    ),
                    "trend_net": sum(r["trend"] for r in rows),
                    "fade_net": sum(r["fade"] for r in rows),
                    "maker_net": sum(r["maker_net"] for r in rows),
                    "profit_filled": sum(r["profit_filled"] for r in rows),
                    "profit_to_earner": sum(r["profit_to_earner"] for r in rows),
                }
            )
        tables[out] = result
    if any(r["plan"] == "timing" for r in tables["markets"]):
        rows = [r for r in tables["markets"] if r["plan"] == "timing"]
        tables["timing"] = [
            {
                **label,
                "n": len(group),
                **{
                    k: median(r[k] for r in group)
                    for k in (
                        "wall_s",
                        "engine_s",
                        "trades",
                        "orders",
                        "over_budget",
                        "skipped",
                        "rejects",
                    )
                },
            }
            for label, group in grouped(rows, ("arm", "threads"))
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plans", nargs="+", choices=PLANS, default=PLANS)
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Optional original mixed market, 83101, 40 percent traders, one thread",
    )
    args = parser.parse_args()
    if len(set(args.plans)) != len(args.plans):
        parser.error("choose each plan once")
    if args.baseline and "checks" not in args.plans:
        parser.error("archive comparison requires the checks plan")
    data, binary = collect(args.runs, args.plans, args.baseline)
    aggregate(data)
    args.out.mkdir(parents=True, exist_ok=False)
    for key, items in data.items():
        write_csv(args.out / (key + ".csv"), items)
    info = {
        "binary": binary,
        "source": digest(SCENARIO),
        "plans": args.plans,
        "markets": len(data["markets"]),
        "baseline_checked": bool(args.baseline),
        "timing_economic_matches": sum(
            r["plan"] == "timing" and r["threads"] == 1 for r in data["markets"]
        )
        if "execution" in args.plans
        else None,
        "seeds": sorted({r["seed"] for r in data["markets"]}),
        "tables": {k: len(v) for k, v in data.items()},
    }
    (args.out / "summary.json").write_text(json.dumps(info, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
