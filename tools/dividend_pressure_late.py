"""Independent 6,000-tick verification of the late fixed- and variable-payout contrast."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from dividend_lab import SCENARIO, digest
from dividend_pressure import LATE_SEEDS, jobs, validate_run
from dividend_pressure_metrics import (
    MAIN,
    OPEN,
    UNIVERSE,
    accelerating,
    confirm,
    locked,
    prices,
    sustained,
)
from dividend_pressure_report import raw, segments
from dividend_reversal_report import grouped, seed_interval, summarize, write_csv
from dividend_reversals import check_files
from dividend_turn_metrics import require, same, verify_pairs
from dividend_windows import read

COUNT_FIELDS = (
    "high_a",
    "lead300_retraced",
    "three_grids",
    "severe",
    "retraced40",
    "below_start",
)
VOLUME_FIELDS = ("volume", "trades")
CONTRASTS = (
    ("protect", "breakout"),
    ("switch", "protect"),
    ("switch", "joint"),
    ("joint", "breakout"),
    ("joint", "protect"),
)


def estimate(group, draws=10000):
    """Keep matched seeds attached to all their stocks and their original cash."""
    arms = defaultdict(dict)
    for row in group:
        seed = row["seed"]
        arm = row["arm"]
        require(seed not in arms[arm], "duplicate arm")
        arms[arm][seed] = row
    for active, base in CONTRASTS:
        require(
            arms[active] and arms[active].keys() == arms[base].keys(),
            "unpaired holdout",
        )
        seeds = sorted(arms[active])
        for field in (*COUNT_FIELDS, *VOLUME_FIELDS, "absolute_move20"):
            before = [arms[base][s][field] for s in seeds]
            after = [arms[active][s][field] for s in seeds]
            pairs = list(zip(before, after, strict=True))
            details = {}
            if field in COUNT_FIELDS:
                values = [(100 * (y - x), len(UNIVERSE)) for x, y in pairs]
                details = {
                    "paths": len(seeds) * len(UNIVERSE),
                    "markets_before": sum(q > 0 for q in before),
                    "markets_after": sum(q > 0 for q in after),
                }
            elif field in VOLUME_FIELDS:
                values = [(100 * (y - x), x) for x, y in pairs]
            else:
                values = [(y - x, 1) for x, y in pairs]
            combine = sum if field in COUNT_FIELDS else mean
            yield {
                "arm": active,
                "control": base,
                "measure": field,
                "before": combine(before),
                "after": combine(after),
                "higher": sum(v > 0 for v, _ in values),
                "lower": sum(v < 0 for v, _ in values),
                **details,
                **seed_interval(values, draws),
            }


def compare(data):
    for info, group in grouped(data, ["case", "block"]):
        require(len(group) == len(LATE_SEEDS) * 4, "incomplete validation markets")
        for row in estimate(group):
            if (
                info["block"] < 3
                and row["arm"] == "switch"
                and row["control"] == "protect"
            ):
                require(
                    row["higher"] == row["lower"] == 0,
                    "early release affected a control window",
                )
            yield {**info, **row}


def common(pairs, m, histories):
    # Compare all ten books, actions, tagged trade flows and private payment
    # summaries before any account is allowed to actively sell at break-even.
    if m.arm in ("protect", "switch"):
        for label, columns in zip(
            ("bars", "flows", "pressure"), histories, strict=True
        ):
            require(
                len(columns) == 10 and all(len(c) == 1200 for c in columns), "bad size"
            )
            same(
                pairs,
                ("pre4000", m.case, m.seed, label),
                [col[:800] for col in columns],
            )


def stages(p):
    """Use the same possible crests at every step. No splicing different rises."""
    require(len(p) == 100 and all(p), "need one full block")
    trend = [i for i in range(18, len(p) - MAIN.horizon) if sustained(p, i)]
    high = [
        i
        for i in trend
        if p[i - 3] >= OPEN and 100 * min(p[i - 12 : i - 2]) >= 97 * OPEN
    ]
    ready = [
        i
        for i in high
        if 100 * p[i - 3] >= (100 + MAIN.prior) * p[i - 12]
        and sum(p[j + 1] > p[j] for j in range(i - 12, i - 3)) >= 5
    ]
    surge = [i for i in ready if accelerating(p, i)]
    peaks = [i for i in surge if confirm(p, i) is not None]
    erased = [i for i in peaks if min(p[i + 1 : i + 3]) <= p[i - 3]]
    return {
        "trend": int(bool(trend)),
        "high_level": int(bool(high)),
        "ready": int(bool(ready)),
        "surge": int(bool(surge)),
        "lead300": int(bool(peaks)),
        "lead300_retraced": int(bool(erased)),
    }


def formation(folder, segments):
    """Additional descriptive breakdown of the last block, checked against the main counts."""
    market = {
        (r["case"], r["arm"], int(r["seed"])): r
        for r in segments
        if int(r["block"]) == 3
    }
    manifest = read(folder / "manifest.json")
    for m in jobs("late"):
        tape = folder / m.name / "bars.json"
        require(
            digest(tape) == manifest["runs"][m.name]["hashes"]["bars.json"],
            "late tape changed",
        )
        bars = read(tape)["bars"]
        group = [
            {
                "case": m.case,
                "arm": m.arm,
                "seed": m.seed,
                "stock": s + 1,
                **stages(prices(bars[s][800:])),
            }
            for s in UNIVERSE
        ]
        row = market[m.case, m.arm, m.seed]
        for k in ("lead300", "lead300_retraced"):
            require(sum(x[k] for x in group) == int(row[k]), "late stages do not match")
        yield from group


def select_stock(log):
    """Choose the largest unrecovered pool strictly before the rule change."""
    known = [(locked(log[s][:800])[-1][0], s) for s in UNIVERSE]
    quantity, stock = max(known, key=lambda x: (x[0], -x[1]))
    return {"stock": stock + 1, "held": quantity, "tick": 3999}


def collect(folder):
    manifest = read(folder / "manifest.json")
    markets = list(jobs("late"))
    require(
        manifest["jobs"] == list(manifest["runs"]) == [m.name for m in markets]
        and manifest["plan"] == "late"
        and manifest["original"] == digest(SCENARIO),
        "incomplete late study",
    )
    checks, rows, events, choices = {}, [], [], []
    totals = dict.fromkeys(("trades", "skipped", "rejects", "over_budget"), 0)
    for j, m in enumerate(markets):
        check_files(folder, manifest, m)
        work = folder / m.name
        u = validate_run(work, m)
        totals["trades"] += u["trades"]
        for k in ("skipped", "rejects", "over_budget"):
            totals[k] += sum(g[k] for g in u["groups"].values())
        b, f, p = raw(work)
        verify_pairs(work, m, u, b, f, checks)
        common(checks, m, (b, f, p))
        require(
            u["cohorts"]["chasers"] == 600 and u["cohorts"]["fast"] == 600,
            "unexpected pursuit group",
        )
        if m.arm != "breakout":
            same(checks, ("holders", m.seed), u["cohorts"]["holders"])
        info = {"case": m.case, "seed": m.seed, "arm": m.arm}
        if m.arm == "protect":
            choices.append({**info, **select_stock(p)})
        episodes = []
        for row in segments(b, p, episodes):
            if m.arm in ("breakout", "protect") or (
                m.arm == "switch" and row["block"] < 3
            ):
                require(
                    row["release_filled"] == row["release_offered"] == 0,
                    "out-of-period release",
                )
            rows.append({**info, **row})
        events.extend({**info, **row} for row in episodes)
        if (j + 1) % 16 == 0:
            print(j + 1, "worlds verified", flush=True)
    require(totals["skipped"] == totals["rejects"] == 0, "late execution error")
    meta = dict(
        totals,
        worlds=len(markets),
        binary=manifest["binary"],
        matched_prefixes=len(LATE_SEEDS) * 2,
        manifest=digest(folder / "manifest.json"),
    )
    return meta, rows, events, choices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    folder = parser.parse_args().runs / "late"
    meta, rows, events, choices = collect(folder)
    tests = list(compare(rows))
    write_csv(folder / "late_segments.csv", rows)
    write_csv(folder / "late_choices.csv", choices)
    write_csv(folder / "late_events.csv", events)
    write_csv(
        folder / "late_summary.csv", list(summarize(rows, ["case", "arm", "block"]))
    )
    write_csv(folder / "late_effects.csv", tests)
    (folder / "verified.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8"
    )
    print(meta)


if __name__ == "__main__":
    main()
