"""Reconcile all accounts and estimate paired effects in the pressure study."""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean, median

from dividend_lab import SCENARIO, digest
from dividend_pressure import (
    BIDS,
    BRANCHES,
    FORKS,
    forks,
    jobs,
    main_arms,
    validate_run,
    verify_checks,
)
from dividend_pressure_metrics import (
    BORDER,
    BROAD,
    MAIN,
    SEVERE,
    UNIVERSE,
    accelerating,
    alignment,
    by_stock,
    classify,
    confirm,
    fork_effect,
    locked,
    pressure_sums,
    price_change,
    prices,
    time_at,
)
from dividend_reversal_report import grouped, seed_interval, summarize, write_csv
from dividend_reversals import ECONOMIC, check_files
from dividend_turn_metrics import SIGNALS, market_summary, require, same, verify_pairs
from dividend_windows import read

PLANS = (
    "checks",
    "core",
    "forks",
    "repeat",
    "repeat-forks",
    "bids",
    "repeat-bids",
    "sensitivity",
    "transfer",
    "diffusion",
    "depth",
    "long",
    "participation",
    "persistence",
    "timing",
)
PARENTS = {
    "unlock": "hold",
    "premium": "hold",
    "join": "original",
    "take": "original",
    "fast": "rotate",
    "slow": "original",
    "slowtake": "original",
    "penny": "original",
    "modest": "original",
}
COUNTS = (
    "accelerating",
    "high_a",
    "broad_a",
    "severe",
    "relaxed",
    "slower",
    "empty",
    "full_windows",
)
PAIR_MEASURES = {
    "hold": (
        "ret20",
        "ret40",
        "runup100",
        "runup200",
        "ret100",
        "ret200",
        "reach_cost",
        "clear_cost",
        "release_filled",
        "early_release_filled",
        "income_net",
        "trend_net",
    ),
    "original": (
        "runup100",
        "runup200",
        "ret100",
        "ret200",
        "peak_delay",
        "drop6_by100",
        "drop40",
        "high_a",
        "broad_a",
        "chase",
        "chase_passive",
        "sprint_filled",
    ),
    "rotate": (
        "runup100",
        "runup200",
        "ret40",
        "ret100",
        "ret200",
        "peak_delay",
        "drop40",
        "drop6_by60",
        "drop6_by100",
        "drop6_by200",
        "high_a",
        "broad_a",
        "early_sprint_filled",
        "sprint_filled",
    ),
}
BINARY = {
    "reach_cost",
    "clear_cost",
    "high_a",
    "broad_a",
    "drop6_by60",
    "drop6_by100",
    "drop6_by200",
}


def raw(folder):
    return (
        read(folder / "bars.json")["bars"],
        read(folder / "flows.json"),
        read(folder / "pressure.json"),
    )


def case_rows(rows, log):
    for row in rows:
        s = row["stock"] - 1
        counts = locked(log[s])
        r = pressure_sums(log[s])
        yield {
            **row,
            "locked_max": max(q for q, _ in counts),
            "locked_end": counts[-1][0],
            **{
                k: r[k]
                for k in (
                    "release_filled",
                    "within_1pct",
                    "recovered",
                    "chase",
                    "sprint_filled",
                )
            },
        }


def segments(bars, log, events=None):
    pools = [locked(log[s]) for s in UNIVERSE]
    for block in range(3):
        i = block * 100
        end = i + 100
        records = pressure_sums([r for s in UNIVERSE for r in log[s][4 * i : 4 * end]])
        counts = defaultdict(int)
        moves = []
        for s in UNIVERSE:
            p = prices(bars[s])
            tape = bars[s][4 * i : 4 * end]
            counts["volume"] += sum(b["volume"] for b in tape)
            counts["trades"] += sum(b["trades"] for b in tape)
            moves.extend(
                abs(100 * (b / a - 1))
                for a, b in zip(p[i : end - 1], p[i + 1 : end], strict=True)
                if a and b
            )
            counts["missing"] += sum(x is None for x in p[i:end])
            # Same 2000-tick opportunity window, including its own lead-in.
            grid = alignment(tape)
            if events is not None and grid["shift0"]:
                event = dict(grid, block=block + 1, stock=s + 1)
                for stamp in ("peak_tick", "lead300_retraced_tick"):
                    if stamp in event:
                        event[stamp] += block * 2000
                events.append(event)
            counts["high_a"] += grid["shift0"]
            counts["three_grids"] += grid["matches"] >= 3
            for k in ("lead300", "lead300_retraced", "retraced40", "below_start"):
                counts[k] += grid.get(k, 0)
            sub = p[i:end]
            for rule, label in ((BROAD, "broad_a"), (SEVERE, "severe")):
                counts[label] += any(
                    confirm(sub, j, rule) is not None for j in range(12, 95)
                )
        yield {
            "block": block + 1,
            **counts,
            "mean_size": counts["volume"] / counts["trades"]
            if counts["trades"]
            else None,
            "absolute_move20": mean(moves) if moves else None,
            "mean_locked": mean(sum(row[t][0] for row in pools) for t in range(i, end)),
            **{
                k: records[k]
                for k in (
                    "chase",
                    "sprint_filled",
                    "release_filled",
                    "release_offered",
                    "deferred_sells",
                    "recovered",
                    "expired",
                    "mean_bid",
                    "mean_ask",
                    "two_sides",
                    "spread",
                )
            },
        }


def check_diffusion(m, u, bars, flows, log, paired):
    """All improvement happens to S3. At most 90% receive the improvement."""
    require(
        m.variant == "chart-only"
        and u["groups"]["chart"]["count"] == 4
        and "oracle" not in u["groups"],
        "information leak",
    )
    same(
        paired,
        ("spring", m.seed, m.arm),
        [[col[:100] for col in a] for a in (bars, flows, log)],
    )
    for s, col in enumerate(bars):
        center = col[0]["mean_center"]
        require(center > 0, "unexpected initial loss")
        if s != 2:
            same(
                paired,
                ("other", m.seed, s),
                [tuple(row[k] for k in SIGNALS) for row in col],
            )
        for r in col:
            # The end tick of each 5-tick block reflects the actual payout then.
            t = r["end"]
            bump = 0
            if s == 2 and m.case != "neutral" and t >= 500:
                ramp = (
                    35 if m.case == "jump" else min(35, max(0, t - 560 + 1) * 35 // 550)
                )
                bump = 10.5 + 0.6 * ramp
            require(
                abs(r["mean_center"] - center - bump) < 1e-8
                and r["mean_sample"] == r["mean_center"],
                "incorrect personal payout ramp",
            )


def response(col):
    """Require the crest on or after t500. The stricter subset also starts after t500."""
    p = prices(col)
    require(len(p) == 100 and all(p), "incomplete S3 series")
    # Identical clock range in all arms. A 40-tick window ending at
    # 599..1099 always spans a strict increase of the diffuse payout.
    worst = max(0, max(-price_change(p[i], p[i + 2]) for i in range(27, 53)))
    result = {}
    for key, rule in (
        ("high", MAIN),
        ("broad", BROAD),
        ("severe", SEVERE),
        ("relaxed", BORDER),
    ):
        hits = [
            i
            for i in range(25, len(p) - rule.horizon)
            if confirm(p, i, rule) is not None
        ]
        result[key] = int(bool(hits))
        if key == "high":
            result.update(
                after_start=int(any(i >= 37 for i in hits)),
                peak_tick=time_at(hits[0]) if hits else None,
                during=int(any(time_at(i) < 1109 for i in hits)),
                later=int(any(time_at(i) >= 1109 for i in hits)),
                entire_ramp=int(any(i >= 37 and time_at(i + 5) < 1109 for i in hits)),
            )
    return {
        **result,
        "ramp_drop40": worst,
        "ramp_fall6": int(worst >= 6),
        "surge": int(any(accelerating(p, i) for i in range(25, len(p) - 5))),
        "base": p[24],
        "peak": max(p[25:]),
        "close": p[-1],
        "peak_change": price_change(p[24], max(p[25:])),
        "close_change": price_change(p[24], p[-1]),
        "peak_drawdown": max(
            -price_change(max(p[24 : i + 1]), p[i]) for i in range(25, len(p))
        ),
    }


def diffusion_changes(rows):
    world = {(r["case"], r["arm"], r["seed"]): r for r in rows}
    seeds = sorted({r["seed"] for r in rows})
    if not seeds:
        return
    for arm, case0, arm0 in (
        ("breakout", "diffuse", "original"),
        ("breakout", "diffuse", "ioc"),
        ("breakout", "diffuse", "rotate"),
        ("breakout", "diffuse", "noprofit"),
        ("joint", "diffuse", "breakout"),
        ("breakout", "neutral", "breakout"),
        ("breakout", "jump", "breakout"),
        ("original", "neutral", "original"),
        ("original", "jump", "original"),
    ):
        for measure in (
            "high",
            "broad",
            "after_start",
            "ramp_fall6",
            "ramp_drop40",
            "retraced40",
            "retraced100",
            "below_start",
            "three_grids",
            "lead300",
            "lead300_retraced",
            "entire_ramp",
            "severe",
            "surge",
            "peak_change",
            "close_change",
            "peak_drawdown",
        ):
            scale = (
                1
                if measure
                in ("peak_change", "close_change", "peak_drawdown", "ramp_drop40")
                else 100
            )
            a = [world["diffuse", arm, s][measure] * scale for s in seeds]
            b = [world[case0, arm0, s][measure] * scale for s in seeds]
            diff = [x - y for x, y in zip(a, b, strict=True)]
            yield {
                "arm": arm,
                "case0": case0,
                "arm0": arm0,
                "measure": measure,
                "before": mean(b),
                "after": mean(a),
                "more": sum(d > 0 for d in diff),
                "less": sum(d < 0 for d in diff),
                **seed_interval([(d, 1) for d in diff]),
            }


def book_windows(log, peak_tick):
    """Only on matched S3, use the same active-observation samples in all
    four phases. Never compare these two levels to a full 2% book snapshot."""
    if peak_tick is None:
        return {}
    require((peak_tick + 1) % 20 == 0, "unaligned peak")
    end = (peak_tick + 1) // 5
    require(end >= 48 and end + 8 <= len(log), "missing depth window")
    result = {}
    for phase, left, right in (
        ("prior", -48, -12),
        ("surge", -12, 0),
        ("crest", -4, 0),
        ("fall", 0, 8),
    ):
        rows = log[end + left : end + right]
        samples = sum(x["samples"] for x in rows)
        result[phase + "_samples"] = samples
        for field in ("bid_depth", "ask_depth", "two_sided"):
            result[phase + "_" + field] = (
                sum(x[field] for x in rows) / samples if samples else None
            )
    return result


def collect(root, plans, baseline=None, paired=None):
    tables = defaultdict(list)
    if paired is None:
        paired = {}
    loaded = {}
    binary = None
    for plan in plans:
        folder = root / plan
        manifest = read(folder / "manifest.json")
        binary = binary or manifest["binary"]
        batch = list(
            forks(root, binary, plan)
            if plan in BRANCHES
            else jobs(plan, audit=manifest.get("audit_controls", True))
        )
        require(
            manifest["plan"] == plan
            and manifest["jobs"] == list(manifest["runs"]) == [m.name for m in batch]
            and manifest["binary"] == binary
            and manifest["original"] == digest(SCENARIO),
            "inputs differ",
        )
        loaded[plan] = digest(folder / "manifest.json")
        if plan == "checks":
            verify_checks(folder, manifest["runs"])
            # Exclude the parallel audit which legitimately interleaves orders
            # differently. Keep the keys needed to check the later binary.
            for m in batch:
                if m.threads == 1:
                    hashes = manifest["runs"][m.name]["hashes"]
                    tables["replays"].append(
                        {
                            "name": m.name,
                            **{
                                k: hashes[k]
                                for k in (*ECONOMIC, "flows.json", "pressure.json")
                                if k in hashes
                            },
                        }
                    )
            if baseline:
                ref = manifest["runs"]["fixed-original-85201"]["hashes"]
                for key in (*ECONOMIC, "flows.json"):
                    require(
                        digest(baseline / key) == ref[key], "previous study changed"
                    )
        for index, m in enumerate(batch):
            check_files(folder, manifest, m)
            work = folder / m.name
            u = validate_run(work, m)
            if m.flows:
                bars, flows, log = raw(work)
            else:
                bars, flows, log = read(work / "bars.json")["bars"], [], []
            portfolio = verify_pairs(work, m, u, bars, flows, paired)
            info = {"plan": plan, "case": m.case, "arm": m.arm, "seed": m.seed}
            if plan in ("diffusion", "depth"):
                check_diffusion(m, u, bars, flows, log, paired)
                s3 = response(bars[2])
                check = alignment(bars[2], 500)
                require(check["shift0"] == s3["high"], "different target A")
                # Joint endpoints over all 48 seeds. Do not condition the
                # comparison on the treated group already showing a peak.
                for k in (
                    "retraced40",
                    "retraced100",
                    "below_start",
                    "lead300",
                    "lead300_retraced",
                ):
                    s3[k] = check.get(k, 0)
                s3["three_grids"] = int(check["matches"] >= 3)
                if plan == "diffusion":
                    tables["diffusion"].append({**info, **s3})
                if m.case == "diffuse" and (
                    plan == "depth" or m.arm in ("breakout", "ioc")
                ):
                    book = u["stocks"][2]
                    require(book["book_samples"] > 0, "missing S3 book")
                    orders = pressure_sums(log[2])
                    tables["depth"].append(
                        {
                            **info,
                            **s3,
                            "makers_pct": m.makers,
                            "makers": u["groups"].get("maker", {}).get("count", 0),
                            "standing": int(not m.ioc),
                            "book_pct": 100 * book["two_sided"] / book["book_samples"],
                            "thin_depth": book["mean_thinner_depth"],
                            "spread": book["mean_spread_cents"],
                            "chase": orders["chase"],
                            "passive": orders["chase_passive"],
                            "volume": sum(r["volume"] for r in bars[2]),
                            **book_windows(log[2], s3["peak_tick"]),
                        }
                    )
                tables["grids"].append({**info, "stock": 3, **check})
            metrics = market_summary(bars, flows, u)
            market = {
                **info,
                **metrics,
                "audited": u["audited_account_ticks"],
                "seconds": manifest["runs"][m.name]["seconds"],
                "engine": u["engine_seconds"],
                "end_tick": min(x["last_trade_tick"] for x in u["stocks"]),
            }
            for name, row in portfolio.items():
                tables["groups"].append({**info, "role": name, **row})
            tables["markets"].append(market)
            if not log or plan == "checks":
                continue
            if plan in BRANCHES:
                base = PARENTS[m.arm]
                stem = main_arms(m.seed)[base]
                source = root / BRANCHES[plan] / stem.name
                start = max(m.release_from, m.rush_from, m.exit_from)
                require(
                    start > 0 and start % 20 == 0 and m.selected in UNIVERSE,
                    "invalid pair",
                )
                detail = fork_effect(
                    raw(source), (bars, flows, log), start // 20 - 1, m.selected, base
                )
                tables["pairs"].append({**info, "parent": base, **detail})
                continue
            stocks = list(case_rows(by_stock(bars), log))
            for row in stocks:
                s = row["stock"] - 1
                key = {**info, "stock": s + 1}
                tables["paths"].append({**info, **row})
                if plan in ("core", "repeat", "sensitivity"):
                    check = alignment(bars[s])
                    require(check["shift0"] == row["high_a"], "different fixed A")
                    tables["grids"].append({**key, **check})
                start = 25 if plan in ("diffusion", "depth") and s == 2 else 0
                for phase in classify(bars[s], flows[s], log[s], start):
                    if start:
                        require(
                            phase["peak_tick"] == s3["peak_tick"], "misaligned S3 peak"
                        )
                    tables["phases"].append({**key, **phase})
            totals = pressure_sums([r for s in UNIVERSE for r in log[s]])
            # market_summary's "spread" is the signed position change of
            # one style, not the bid/ask spread sampled on the nine stocks.
            extra = {**u["cohorts"], **{"nine_" + k: v for k, v in totals.items()}}
            require(market.keys().isdisjoint(extra), "duplicate market measurement")
            market.update(extra)
            tables["counts"].append(
                {
                    **info,
                    **{k: sum(r[k] for r in stocks) for k in COUNTS},
                    "min_avg": mean(r["minimum"] for r in stocks if r["minimum"]),
                    "max_avg": mean(r["maximum"] for r in stocks if r["maximum"]),
                    "max_locked": max(r["locked_max"] for r in stocks),
                    "max_ending_locked": max(r["locked_end"] for r in stocks),
                    "s3_high_a": stocks[2]["high_a"],
                    "s3_broad_a": stocks[2]["broad_a"],
                    "s3_peak": stocks[2]["maximum"],
                    "s3_last": stocks[2]["close"],
                    "s3_ending_center": bars[2][-1]["mean_center"],
                }
            )
            if plan in ("long", "participation", "persistence"):
                event_rows = []
                for row in segments(bars, log, event_rows):
                    tables["segments"].append({**info, **row})
                tables["long_events"].extend({**info, **event} for event in event_rows)
            if (index + 1) % 50 == 0:
                print(plan, index + 1, flush=True)
        print(plan, len(batch), "verified", flush=True)
    return tables, {
        "plans": loaded,
        "binary": binary,
        "scenario": digest(SCENARIO),
        "baseline": bool(baseline and "checks" in plans),
    }


def combined(rows, plans, label):
    yield from rows
    if set(plans).issubset({r["plan"] for r in rows}):
        for row in rows:
            if row["plan"] in plans:
                yield {**row, "plan": label}


def frequency(rows):
    for key, group in grouped(rows, ["plan", "case", "arm"]):
        n = len(group)
        require(len({r["seed"] for r in group}) == n, "duplicate seed")
        yield {
            **key,
            "seeds": n,
            "paths": 9 * n,
            "worlds_with_high_a": sum(r["high_a"] > 0 for r in group),
            "worlds_with_broad_a": sum(r["broad_a"] > 0 for r in group),
            **{
                k: sum(r[k] for r in group)
                for k in (*COUNTS, "s3_high_a", "s3_broad_a")
            },
            **{
                k: mean(r[k] for r in group if r[k] is not None)
                for k in (
                    "min_avg",
                    "max_avg",
                    "max_locked",
                    "max_ending_locked",
                    "s3_peak",
                    "s3_last",
                    "s3_ending_center",
                )
            },
        }


def seed_changes(rows):
    by_name = {(r["plan"], r["case"], r["arm"], r["seed"]): r for r in rows}
    for key, series in grouped(rows, ["plan", "case", "arm"]):
        plan, case, arm = key["plan"], key["case"], key["arm"]
        if plan == "sensitivity":
            controls = {
                "noprofit": ["breakout", "noexit"],
                "noexit": ["original"],
                "breakout": [
                    "original",
                    "later",
                    "tight",
                    "wide",
                    "short",
                    "small",
                    "half",
                ],
            }
        elif plan in ("core", "repeat", "pooled"):
            controls = {
                "breakout": ["original", "ioc", "rotate"],
                "joint": ["breakout"],
                "release": ["hold"],
            }
        else:
            continue
        for baseline in controls.get(arm, ()):
            for k in ("high_a", "broad_a", "accelerating"):
                delta = [
                    (r[k] - by_name[plan, case, baseline, r["seed"]][k]) * 100 / 9
                    for r in series
                ]
                yield {
                    **key,
                    "control": baseline,
                    "measure": k,
                    "more": sum(d > 0 for d in delta),
                    "less": sum(d < 0 for d in delta),
                    **seed_interval([(d, 1) for d in delta]),
                }


def effects(rows, draws=10000, contrasts=None):
    """Each pair has exactly the same time, instrument and history. Resample seeds."""
    indexed = {(r["plan"], r["arm"], r["seed"]): r for r in rows}
    for key, group in grouped(rows, ["plan", "case", "parent", "arm"]):
        plan = key["plan"]
        require(
            len({r["seed"] for r in group}) == len(group), "more than one pair per seed"
        )
        target = key["arm"]
        bases = [key["parent"]]
        if target == "join":
            bases.append("take")
        if target == "unlock":
            bases.append("premium")
        if contrasts is not None:
            bases = contrasts.get(target, [])
        for base in bases:
            for metric in PAIR_MEASURES[key["parent"]]:
                before = []
                after = []
                for r in group:
                    b = r["before_" + metric]
                    if base != r["parent"]:
                        other = indexed[plan, base, r["seed"]]
                        require(
                            (other["stock"], other["tick"], other["before_" + metric])
                            == (r["stock"], r["tick"], b),
                            "nonidentical intervention origins",
                        )
                        b = other["after_" + metric]
                    factor = 100 if metric in BINARY else 1
                    before.append(factor * b)
                    after.append(factor * r["after_" + metric])
                diff = [a - b for a, b in zip(after, before, strict=True)]
                yield {
                    **key,
                    "control": base,
                    "measure": metric,
                    "before": mean(before),
                    "after": mean(after),
                    "median_before": median(before),
                    "median_after": median(after),
                    "median_diff": median(diff),
                    "more": sum(x > 0 for x in diff),
                    "less": sum(x < 0 for x in diff),
                    "new": sum(
                        a > 0 and b == 0 for a, b in zip(after, before, strict=True)
                    ),
                    "lost": sum(
                        b > 0 and a == 0 for a, b in zip(after, before, strict=True)
                    ),
                    **seed_interval([(x, 1) for x in diff], draws=draws),
                }


def timings(markets):
    for key, rows in grouped(
        [dict(r, policy=r["arm"][:-1]) for r in markets if r["plan"] == "timing"],
        ["policy", "threads"],
    ):
        yield {
            **key,
            "repeats": len(rows),
            **{
                k: median(r[k] for r in rows)
                for k in (
                    "seconds",
                    "engine",
                    "trades",
                    "orders",
                    "active",
                    "two_sided_pct",
                )
            },
            "rejections": sum(r["rejects"] for r in rows),
            "skips": sum(r["skipped"] for r in rows),
        }


def grid_summary(data):
    for key, group in grouped(data, ["plan", "case", "arm"]):
        peaks = [r for r in group if r["shift0"]]
        yield {
            **key,
            "paths": len(group),
            **{f"shift{i}": sum(r[f"shift{i}"] for r in group) for i in (0, 5, 10, 15)},
            "three_grids": sum(r["matches"] >= 3 for r in peaks),
            "all_grids": sum(r["matches"] == 4 for r in peaks),
            "lead300": sum(r["lead300"] for r in peaks),
            "lead300_retraced": sum(r["lead300_retraced"] for r in peaks),
            **{
                k: sum(r[k] for r in peaks)
                for k in ("retraced40", "retraced100", "below_start")
            },
            **{
                k + "_median": median(r[k] for r in peaks) if peaks else None
                for k in ("advance_pct", "surge_pct", "fall40", "fall100")
            },
        }


def long_effects(data, draws=10000):
    # The first cohort is split across two batches. The third is a replication.
    paths = [
        {**r, "plan": "long" if r["plan"] == "participation" else r["plan"]}
        for r in data
    ]
    for key, group in grouped(
        combined(paths, ("long", "persistence"), "long_pooled"), ["plan", "block"]
    ):
        by_arm = defaultdict(dict)
        for row in group:
            arm, seed = row["arm"], row["seed"]
            require(seed not in by_arm[arm], "duplicate segment")
            by_arm[arm][seed] = row
        for off, protected, quarter, half in [
            ("original", "hold", "few", "release"),
            ("breakout", "protect", "quarter", "joint"),
        ]:
            for arm, base in [
                (protected, off),
                (quarter, off),
                (half, off),
                (half, protected),
                (quarter, half),
            ]:
                if arm not in by_arm or base not in by_arm:
                    continue
                target, control = by_arm[arm], by_arm[base]
                require(target.keys() == control.keys(), "unpaired long run")
                pairs = [
                    (control[k]["volume"], target[k]["volume"]) for k in sorted(control)
                ]
                yield {
                    **key,
                    "arm": arm,
                    "control": base,
                    "volume": mean(y for x, y in pairs),
                    "control_volume": mean(x for x, y in pairs),
                    "higher": sum(y > x for x, y in pairs),
                    "lower": sum(y < x for x, y in pairs),
                    **seed_interval(
                        [(100 * (y - x), x) for x, y in pairs], draws=draws
                    ),
                }


def long_patterns(rows, draws=10000):
    """Each seed is a nine-stock market. Never resample its stocks independently."""
    sample = [
        {**r, "plan": "long" if r["plan"] == "participation" else r["plan"]}
        for r in rows
    ]
    for key, group in grouped(
        combined(sample, ("long", "persistence"), "long_pooled"), ["plan", "block"]
    ):
        arms = defaultdict(dict)
        for r in group:
            require(r["seed"] not in arms[r["arm"]], "duplicate market")
            arms[r["arm"]][r["seed"]] = r
        for variant, base in (
            ("protect", "breakout"),
            ("joint", "breakout"),
            ("joint", "protect"),
            ("quarter", "joint"),
        ):
            if variant not in arms or base not in arms:
                continue
            control, treatment = arms[base], arms[variant]
            require(control.keys() == treatment.keys(), "unpaired late patterns")
            for field in (
                "high_a",
                "severe",
                "three_grids",
                "retraced40",
                "lead300_retraced",
            ):
                before = [control[k][field] for k in sorted(control)]
                after = [treatment[k][field] for k in sorted(control)]
                differences = [
                    (100 * (y - x), len(UNIVERSE))
                    for x, y in zip(before, after, strict=True)
                ]
                yield {
                    **key,
                    "arm": variant,
                    "control": base,
                    "measure": field,
                    "paths": len(before) * len(UNIVERSE),
                    "before": sum(before),
                    "after": sum(after),
                    "before_markets": sum(bool(n) for n in before),
                    "after_markets": sum(bool(n) for n in after),
                    "higher": sum(v > 0 for v, _ in differences),
                    "lower": sum(v < 0 for v, _ in differences),
                    **seed_interval(differences, draws),
                }


def depth_effects(rows, draws=10000):
    arms = defaultdict(dict)
    for r in rows:
        key = r["makers_pct"], r["standing"]
        require(r["seed"] not in arms[key], "duplicate depth observation")
        arms[key][r["seed"]] = r
    for main, base in [
        ((0, 1), (25, 1)),
        ((100, 1), (25, 1)),
        ((100, 1), (0, 1)),
        ((0, 1), (0, 0)),
        ((25, 1), (25, 0)),
        ((100, 1), (100, 0)),
    ]:
        if main not in arms or base not in arms:
            continue
        before, after = arms[base], arms[main]
        require(before.keys() == after.keys(), "unpaired spread accounts")
        for k in (
            "high",
            "retraced40",
            "lead300_retraced",
            "three_grids",
            "peak_change",
            "close_change",
            "book_pct",
            "volume",
        ):
            scale = (
                100
                if k in ("high", "retraced40", "lead300_retraced", "three_grids")
                else 1
            )
            values = [(scale * (after[s][k] - before[s][k]), 1) for s in sorted(after)]
            yield {
                "maker_pct": main[0],
                "standing": main[1],
                "base_pct": base[0],
                "base_standing": base[1],
                "measure": k,
                "higher": sum(x > 0 for x, _ in values),
                "lower": sum(x < 0 for x, _ in values),
                **seed_interval(values, draws),
            }


def aggregate(tables):
    params = ["plan", "case", "arm"]

    def pool(k):
        return list(combined(tables[k], ("core", "repeat"), "pooled"))

    counts = pool("counts")
    tables["alignment"] = list(grid_summary(pool("grids")))
    tables["retracements"] = [r for r in tables["grids"] if r["shift0"]]
    tables["frequency"] = list(frequency(counts))
    tables["seed_differences"] = list(seed_changes(counts))
    for k, suffix in [
        ("groups", ["role"]),
        ("markets", []),
        ("phases", ["phase"]),
        ("segments", ["block"]),
        ("diffusion", []),
    ]:
        rows = [r for r in pool(k) if r["plan"] not in (*BRANCHES, "checks", "timing")]
        tables[k + "_mean"] = list(summarize(rows, params + suffix))
    tables["timing"] = list(timings(tables["markets"]))
    tables["long_effects"] = list(long_effects(tables["segments"]))
    tables["long_patterns"] = list(long_patterns(tables["segments"]))
    tables["long_summary"] = list(
        summarize(tables["segments"], ["case", "arm", "block"])
    )
    tables["diffusion_effects"] = list(diffusion_changes(tables["diffusion"]))
    tables["depth_summary"] = list(
        summarize(tables["depth"], ["makers_pct", "standing"])
    )
    tables["depth_effects"] = list(depth_effects(tables["depth"]))
    primary = [r for r in tables["pairs"] if r["plan"] in FORKS]
    pairs = list(combined(primary, ("forks", "repeat-forks"), "pooled"))
    tables["effects"] = list(effects(pairs))
    tables["pairs_mean"] = list(summarize(pairs, params))
    secondary = [r for r in tables["pairs"] if r["plan"] in BIDS]
    if secondary:
        bid_rows = list(combined(secondary, ("bids", "repeat-bids"), "pooled"))
        tables["bid_means"] = list(summarize(bid_rows, params))
        selected = {BRANCHES[r["plan"]] for r in secondary}
        controls = [
            {**r, "plan": r["plan"].replace("forks", "bids")}
            for r in primary
            if BRANCHES[r["plan"]] in selected and r["arm"] in ("join", "take")
        ]
        if controls:
            extra = list(combined(controls, ("bids", "repeat-bids"), "pooled"))
            tables["bid_effects"] = list(
                effects(
                    bid_rows + extra,
                    contrasts={
                        "join": ["penny", "modest", "slow"],
                        "slow": ["slowtake"],
                        "take": ["slowtake"],
                    },
                )
            )


def one_plan(args):
    root, plan, baseline = args
    pairs = {}
    tables, summary = collect(root, [plan], baseline, pairs)
    return tables, summary, pairs


def calculate(root, plans, baseline, workers):
    """Validate each plan once. Retain paired-input checks across processes."""
    if workers == 1:
        return collect(root, plans, baseline)
    tables = defaultdict(list)
    keys = {}
    metadata = {"plans": {}, "baseline": False}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for block, summary, checks in pool.map(
            one_plan, ((root, p, baseline) for p in plans)
        ):
            for k, v in checks.items():
                require(
                    keys.setdefault(k, v) == v,
                    f"paired inputs differ between batches: {k}",
                )
            for k in ("binary", "scenario"):
                require(
                    metadata.setdefault(k, summary[k]) == summary[k],
                    "version changed between batches",
                )
            metadata["plans"].update(summary["plans"])
            metadata["baseline"] |= summary["baseline"]
            for k, v in block.items():
                tables[k].extend(v)
    return tables, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--plans", choices=PLANS, nargs="+", default=PLANS)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a fresh directory")
    cores = os.cpu_count() or 1
    limit = max(1, cores // 2) if os.name == "nt" else cores
    if not 1 <= args.workers <= limit or len(set(args.plans)) != len(args.plans):
        parser.error("respect CPU budget and avoid duplicate plans")
    tables, summary = calculate(args.runs, args.plans, args.baseline, args.workers)
    aggregate(tables)
    args.out.mkdir(parents=True, exist_ok=False)
    for name, rows in tables.items():
        if rows:
            write_csv(args.out / (name + ".csv"), rows)
    summary.update(
        {
            "runs": len(tables["markets"]),
            "pairs": len(tables["pairs"]),
            "replays": tables["replays"],
            **{
                k: sum(r[k] for r in tables["markets"])
                for k in ("trades", "skipped", "rejects", "audited", "over_budget")
            },
        }
    )
    print(summary)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
