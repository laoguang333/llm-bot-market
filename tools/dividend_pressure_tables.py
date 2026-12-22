"""Publish compact, independently readable tables. Raw runs stay out of git."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from dividend_lab import digest
from dividend_pressure import FORKS, main_arms
from dividend_pressure_charts import rows
from dividend_pressure_late import formation
from dividend_reversal_report import grouped, write_csv
from dividend_turn_metrics import require
from dividend_windows import read

ROLE = ("earn", "trend", "fade", "flow", "maker", "spread", "seat")
PUBLIC = (
    "frequency",
    "alignment",
    "retracements",
    "seed_differences",
    "effects",
    "pairs_mean",
    "groups_mean",
    "markets_mean",
    "phases_mean",
    "segments_mean",
    "segments",
    "long_summary",
    "long_effects",
    "long_patterns",
    "long_events",
    "timing",
    "diffusion",
    "diffusion_effects",
    "diffusion_mean",
    "depth",
    "depth_summary",
    "depth_effects",
    "bid_means",
    "bid_effects",
)
PAIR_KEYS = (
    "plan",
    "seed",
    "arm",
    "parent",
    "stock",
    "tick",
    "start_cents",
    "common_floor_cents",
    "basis_cents",
    "locked_shares",
)
VARIABLES = (
    "runup200",
    "ret200",
    "drop40",
    "reach_cost",
    "clear_cost",
    "high_a",
    "broad_a",
    "drop6_by60",
    "release_filled",
    "release_to_earners",
    "release_to_trend",
    "release_to_fade",
    "sprint_to_earners",
    "sprint_to_fade",
    "chase",
    "chase_passive",
    "sprint_filled",
    "income_net",
    "trend_net",
)


def merged(inspections, report, plans):
    pair = {(r["plan"], r["seed"], r["arm"]): r for r in rows(report / "pairs.csv")}
    traces = defaultdict(list)
    manifest = {}
    for plan in FORKS:
        if plan not in plans:
            continue
        folder = inspections / plan
        stamp = read(folder / "manifest.json")
        manifest[plan] = {
            "runs": len(stamp["runs"]),
            "binary": stamp["binary"],
            "hash": digest(folder / "manifest.json"),
        }
        for section in ("pools", "records", "tops"):
            if not (folder / f"{section}.csv").is_file():
                continue
            for r in rows(folder / f"{section}.csv"):
                key = plan, r["seed"], r["arm"]
                if section == "pools":
                    p = pair[key]
                    require(
                        r["stock"] == p["stock"]
                        and r["tick"] == p["tick"]
                        and r["held"] == p["locked_shares"]
                        and r["basis_cents"] == p["basis_cents"]
                        and r["all_sales"] == p["after_release_filled"],
                        "inspected shares differ from pair",
                    )
                if section == "records":
                    for side in ("buyer", "seller"):
                        require(
                            sum(int(r[g + "_" + side]) for g in ROLE)
                            == int(r["cents"]),
                            "record roles",
                        )
                traces[section].append({"plan": plan, **r})
    expected = {k for k in pair if k[2] in ("unlock", "premium")}
    require(
        expected == {(r["plan"], r["seed"], r["arm"]) for r in traces["pools"]},
        "missing inventory audits",
    )
    return traces, manifest


def cohort(items):
    scaled = [*items, *[{**r, "plan": "pooled"} for r in items]]
    for key, group in grouped(scaled, ["plan", "arm"]):

        def total(name, group=group):
            return sum(int(r[name]) for r in group)

        require(len(group) == len({r["seed"] for r in group}), "duplicate owner pool")
        n = len(group)
        held, sold, all_sales = total("held"), total("sold"), total("all_sales")
        yield {
            **key,
            "seeds": n,
            "accounts": total("accounts") / n,
            "held": held,
            "mean_held": held / n,
            "mean_cost": mean(float(r["basis_cents"]) for r in group),
            "age": total("age_qty") / held,
            "recovered": total("recovered"),
            "sold": sold,
            "mean_sold": sold / n,
            "all_sales": all_sales,
            "risk": total("risk"),
            "expired": total("expired"),
            "sold_pct": 100 * sold / held,
            "share_of_sales": 100 * sold / all_sales if all_sales else None,
            "early_pct": 100 * total("early") / sold if sold else None,
            "near_pct": 100 * total("near") / sold if sold else None,
            "delay": total("delay_qty") / sold if sold else None,
        }


def price_roles(items):
    for key, group in grouped(
        [*items, *[{**r, "plan": "pooled"} for r in items]], ["plan", "arm", "phase"]
    ):
        keep = next(iter(group))
        cols = list(keep)[list(keep).index("records") :]
        sums = {col: sum(int(r[col]) for r in group) for col in cols}
        yield {
            **key,
            "seeds": len(group),
            **sums,
            **{
                k + "_pct": 100 * v / sums["cents"] if sums["cents"] else None
                for k, v in sums.items()
                if k not in ("records", "cents")
            },
        }


def active_sellers(phases):
    """Classify actual aggressive sales. A resting chased bid is a buyer."""
    sample = [
        r
        for r in phases
        if r["plan"] in ("core", "repeat")
        or (r["plan"] == "diffusion" and int(r["stock"]) == 3)
    ]
    fields = ("release_filled", "profit", "sprint_filled")
    for key, group in grouped(sample, ["case", "arm", "phase"]):
        for r in group:
            require(
                sum(int(r[k]) for k in fields)
                <= int(r["seller_taker"])
                <= int(r["volume"]),
                "inconsistent seller attribution",
            )
        amounts = {
            k: sum(int(r[k]) for r in group)
            for k in ("volume", "seller_taker", *fields)
        }
        sales = amounts["seller_taker"]
        amounts["other_sales"] = sales - sum(amounts[k] for k in fields)
        yield {
            **key,
            "paths": len(group),
            "seeds": len({r["seed"] for r in group}),
            "with_release": sum(int(r["release_filled"]) > 0 for r in group),
            **amounts,
            **{
                k + "_pct": 100 * amounts[k] / sales if sales else None
                for k in (*fields, "other_sales")
            },
        }


def public_pairs(items):
    cols = [*PAIR_KEYS, *(p + "_" + k for k in VARIABLES for p in ("before", "after"))]
    for r in items:
        yield {k: r[k] for k in cols}


def publish(
    report,
    inspections,
    out,
    mix=None,
    release=None,
    existing=None,
    high=None,
    late=None,
):
    stamp = read(report / "summary.json")
    tables, details = merged(inspections, report, stamp["plans"])
    tables["pool_summary"] = list(cohort(tables["pools"]))
    tables["price_roles"] = list(price_roles(tables["records"]))
    tables["pairs"] = list(public_pairs(rows(report / "pairs.csv")))
    tables["events"] = [r for r in rows(report / "paths.csv") if r["high_a"] == "1"]
    tables["counts"] = rows(report / "counts.csv")
    tables["phases"] = [
        r
        for r in rows(report / "phases.csv")
        if r["plan"] in ("core", "repeat", "diffusion")
    ]
    tables["active_sellers"] = list(active_sellers(tables["phases"]))
    for name in PUBLIC:
        f = report / f"{name}.csv"
        if f.exists():
            tables[name] = rows(f)
    stamp["inspections"] = details
    for label, source in (("mix", mix), ("high", high)):
        if source:
            meta = read(source / "verified.json")
            require(
                digest(source / "manifest.json") == meta["manifest"],
                f"unverified {label}",
            )
            for name in (label, label + "_effects"):
                tables[name] = rows(source / f"{name}.csv")
            stamp[label] = meta
    if release:
        stamp["final_release"] = read(release / "summary.json")
        initial = stamp.get("replays", [])
        require(
            len(initial) == 4 and initial == stamp["final_release"]["replays"],
            "final release changed the study",
        )
        tables["timing_final"] = rows(release / "timing.csv")
    if existing:
        meta = read(existing / "verified.json")
        require(
            digest(existing / "manifest.json") == meta["manifest"],
            "unverified existing experiment",
        )
        for name in ("existing", "duration_effects", "durations"):
            tables[name] = rows(existing / f"{name}.csv")
        initial = {(r["arm"], r["seed"]): r for r in tables["pools"]}
        for r in tables["existing"]:
            other = initial[r["arm"], r["seed"]]
            require(
                all(
                    other[k] == r[k]
                    for k in (
                        "stock",
                        "tick",
                        "held",
                        "accounts",
                        "age_qty",
                        "basis_cents",
                    )
                ),
                "historical pool changed",
            )
        stamp["existing"] = meta
    if late:
        meta = read(late / "verified.json")
        require(
            digest(late / "manifest.json") == meta["manifest"],
            "unverified late experiment",
        )
        for name in (
            "late_segments",
            "late_choices",
            "late_events",
            "late_effects",
            "late_summary",
        ):
            tables[name] = rows(late / f"{name}.csv")
        tables["late_stages"] = list(formation(late, tables["late_segments"]))
        stamp["late"] = meta
    out.mkdir(parents=True, exist_ok=False)
    if "diffusion" in stamp["plans"]:
        scenario = main_arms(1961358464, "diffuse")["breakout"].source()
        (out / "s3.toml").write_text(scenario, encoding="utf8")
    for name, items in tables.items():
        if items:
            write_csv(out / f"{name}.csv", items)
    (out / "summary.json").write_text(
        json.dumps(stamp, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("report", "inspections", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--mix", type=Path)
    parser.add_argument("--high", type=Path)
    parser.add_argument("--late", type=Path)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--existing", type=Path)
    args = parser.parse_args()
    publish(
        args.report,
        args.inspections,
        args.out,
        args.mix,
        args.release,
        args.existing,
        args.high,
        args.late,
    )
