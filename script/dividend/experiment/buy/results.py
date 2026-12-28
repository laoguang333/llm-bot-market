"""Summaries of individual, cash-matched simulation branches.

Group names never affect execution. Counterfactuals always use the same stock,
tick and incumbent state. Clock samples and enriched event samples stay separate.
"""

import csv
from collections import defaultdict
from functools import lru_cache

import numpy as np

from script.dividend.experiment.buy.inputs import book_features
from script.dividend.experiment.buy.plan import LARGE, MAIN, SMALL, START, STOP
from script.dividend.experiment.buy.runs import DEST, ORIGINAL, SEEDS, folder
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.experiment.sell.results import digest, read, save_csv

JOBS = ("part1", "part2", "part3", "long")
BINS = (
    "turnover",
    "range80",
    "start",
    "ask_value",
    "book_gap",
    "price_move80",
    "price_location80",
    "price_location240",
    "price_market80",
    "book_imbalance",
    "price_relative",
    "price_move20",
    "price_average80",
    "tape_active20",
    "role_funds20",
    "role_rotation20",
)
INTEREST = (
    "extra_end",
    "continued",
    "late",
    "extra_late",
    "extra_peak",
    "extra_incumbent",
    "over",
    "follow",
    "extra_follow",
    "advantage",
    "all_three",
    "high_flat",
    "helped_flat",
    "accelerated",
)
BINARY = {
    "continued",
    "over",
    "advantage",
    "lifted",
    "retained",
    "stable",
    "all_three",
    "base_continued",
    "base_over",
    "base_stable",
    "high_flat",
    "base_high_flat",
    "helped_flat",
    "accelerated",
    "strong",
    "base_lifted",
    "step_up",
    "base_step_up",
    "continued4",
    "base_continued4",
}


def key(r):
    return int(r["stock"]), int(r["at"])


def paired_effects(z):
    z["advantage"] = int(z["extra_late"] > 0)
    z["all_three"] = int(z["extra_end"] > 0 and z["continued"] and z["extra_late"] > 0)
    z["accelerated"] = int(z["continued"] and z["extra_follow"] > 0)
    for prefix in ("", "base_"):
        end, early, late = (z[prefix + k] for k in ("end", "early", "late"))
        z[prefix + "step_up"] = int(end > 0 and early >= end and late > early)
        final = z["move320"] - (z["impact320"] if prefix else 0)
        z[prefix + "continued4"] = int(end > 0 and final - end > 1e-9)
    z["delta_flat"] = 100 * (z["high_flat"] - z["base_high_flat"])
    z["delta_continue"] = 100 * (z["continued"] - z["base_continued"])
    z["delta_lifted"] = 100 * (z["lifted"] - z["base_lifted"])
    z["fund_change"] = z["fund_after"] - z["base_fund_after"]
    z["fund_now"] = z["fund_during"] - z["base_fund_during"]
    z["incumbent_change"] = z["active_after"] - z["base_active_after"]


def load_rows(seed):
    src = folder(seed)
    with (src / "features.csv").open(encoding="utf8") as f:
        features = {
            key(row): {k: (v if k == "region" else float(v)) for k, v in row.items()}
            for row in csv.DictReader(f)
        }
    events = {(r["stock"], r["at"]): r for r in read(src / "events.json")}
    require(features.keys() == events.keys(), "feature times")
    out = []
    seen = set()
    for job in JOBS:
        data = src / (job + "-measures.csv")
        with data.open(encoding="utf8") as f:
            for row in csv.DictReader(f):
                k = key(row)
                event = events[k]
                z = {name: float(v) if v != "" else None for name, v in row.items()}
                z.update(features[k])
                z.update(book_features(z))
                z.update(
                    seed=seed,
                    day=int(z["price_day"]),
                    stock=k[0],
                    at=k[1],
                    event=event,
                    clock=bool(event.get("clock")),
                )
                paired_effects(z)
                z["same_day"] = int(k[1] % 1200 + 320 < 960)
                require(
                    (k, z["budget"]) not in seen and z["start"] == event["price"],
                    "duplicate or wrong anchor",
                )
                seen.add((k, z["budget"]))
                out.append(z)
    require(sum(r["budget"] == MAIN for r in out) == len(events), "missing anchors")
    q = ordinary(out)
    require(
        len(q) == 5 * (STOP - START)
        and {(r["stock"], r["day"]) for r in q}
        == {(s, d) for d in range(START + 1, STOP + 1) for s in range(5)},
        "unbalanced clock",
    )
    for r in out:
        require(
            r["day"] == r["at"] // 1200 + 1
            and abs(r["impact80"] - r["extra_end"]) < 1e-8
            and abs(r["late"] - r["base_late"] - r["extra_late"]) < 1e-8
            and (r["terminal"] == 960) == (r["long"] is not None),
            "misaligned measures",
        )
    return out


def values(rows, k):
    return np.array([r[k] for r in rows], float) * (100 if k in BINARY else 1)


def avg(rows, k):
    a = values(rows, k)
    return float(np.nanmean(a)) if np.isfinite(a).any() else None


def summarize(rows):
    d = {"n": len(rows)}
    for k in (
        "paid",
        "fill",
        "shares",
        "start",
        "turnover",
        "range80",
        "ask_value",
        "peak",
        "extra_peak",
        "end",
        "base_end",
        "extra_end",
        "extra_incumbent",
        "end_cents",
        "early",
        "base_early",
        "extra_early",
        "lifted",
        "continued",
        "base_continued",
        "delta_continue",
        "step_up",
        "base_step_up",
        "continued4",
        "base_continued4",
        "follow",
        "extra_follow",
        "over",
        "base_over",
        "late",
        "base_late",
        "extra_late",
        "late_cents",
        "advantage",
        "retained",
        "all_three",
        "stable",
        "base_stable",
        "stable_level",
        "base_stable_level",
        "extra_stable",
        "extra_at_stable",
        "high_flat",
        "base_high_flat",
        "delta_flat",
        "helped_flat",
        "accelerated",
        "long",
        "extra_long",
        "fund_now",
        "fund_change",
        "incumbent_change",
        "direct_funds",
    ):
        d[k] = avg(rows, k)
    for k in (
        "fill",
        "extra_end",
        "end",
        "late",
        "extra_late",
        "extra_stable",
        "extra_long",
    ):
        z = values(rows, k)
        d["median_" + k] = float(np.nanmedian(z)) if np.isfinite(z).any() else None
    for k in ("lifted", "continued", "base_continued", "stable", "all_three"):
        d["n_" + k] = sum(int(r[k]) for r in rows)
    d["n_continued_both"] = sum(
        bool(r["continued"] and r["base_continued"]) for r in rows
    )
    d["n_continued_buy_only"] = d["n_continued"] - d["n_continued_both"]
    d["n_continued_base_only"] = d["n_base_continued"] - d["n_continued_both"]
    d["n_stable_pair"] = sum(r["extra_stable"] is not None for r in rows)
    d["n_long"] = sum(r["long"] is not None for r in rows)
    d["n_full"] = sum(r["fill"] >= 0.98 for r in rows)
    d["if_lifted"] = 100 * d["n_continued"] / d["n_lifted"] if d["n_lifted"] else None
    return {k: round(v, 6) if isinstance(v, float) else v for k, v in d.items()}


def ordinary(rows):
    return [r for r in rows if r["clock"] and r["budget"] == MAIN]


def splits(all_rows):
    for seed in SEEDS:
        yield str(seed), [r for r in all_rows if r["seed"] == seed]
    yield "test", [r for r in all_rows if r["seed"] != ORIGINAL]


def cutoffs(dev):
    return {k: np.quantile(values(dev, k), [0.25, 0.5, 0.75]) for k in BINS}


def groups(rows, cuts):
    parts = defaultdict(list)
    for r in rows:
        event = r["event"]
        if r["clock"]:
            if r["terminal"] == 960:
                parts["long", "all"].append(r)
            if r["budget"] in (SMALL, LARGE):
                parts["dose", str(int(r["budget"] // 100))].append(r)
        if r["budget"] != MAIN:
            continue
        if r["clock"]:
            parts["clock", "all"].append(r)
            era = str(1 + int(r["day"] > 170) + int(r["day"] > 330))
            parts["period", era].append(r)
            parts[
                "period" + era,
                "low" if r["turnover"] <= cuts["turnover"][1] else "high",
            ].append(r)
            parts["stock", "S" + str(r["stock"] + 1)].append(r)
            parts["region", r["region"]].append(r)
            parts["state", str(int(r["state"]))].append(r)
            parts["timing", "intraday" if r["same_day"] else "overnight"].append(r)
            if r["fill"] >= 0.98:
                parts["full", "all"].append(r)
                parts["full_region", r["region"]].append(r)
            for k, threshold in cuts.items():
                rank = str(1 + int(np.searchsorted(threshold, r[k])))
                parts[k, rank].append(r)
                if k in ("turnover", "price_move80"):
                    parts[
                        k + "_half", "low" if r[k] <= threshold[1] else "high"
                    ].append(r)
            if r["region"] != "old":
                parts["center", "recent"].append(r)
            else:
                parts["center", "old"].append(r)
        if event.get("new_center"):
            parts["confirmed", "all"].append(r)
            parts["confirmed", r["region"]].append(r)
        if event.get("macd"):
            sig = event["macd"]
            parts["macd_" + str(sig["side"]), str(sig["kind"])].append(r)
        tags = [
            k for k in ("one5", "direct5", "held5", "held20", "held80") if k in event
        ]
        held = False
        for label in tags:
            sig = event[label]
            k = str(sig["side"])
            parts[label + "_" + k, str(sig["weak"])].append(r)
            if label.startswith("held") and not held:
                parts["held_" + k, str(sig["weak"])].append(r)
                held = True
    large = {(r["seed"], r["stock"], r["at"]) for r in parts["dose", str(LARGE // 100)]}
    parts["dose", "10000"] = [
        r for r in parts["clock", "all"] if (r["seed"], r["stock"], r["at"]) in large
    ]
    return {k: v for k, v in parts.items() if v}


@lru_cache(maxsize=6)
def weights(worlds, blocks):
    rng = np.random.default_rng(569999045)
    return np.column_stack(
        [
            rng.multinomial(blocks, np.full(blocks, 1 / blocks), size=2000)
            for _ in worlds
        ]
    )


def diff(rows, others, metrics=INTEREST, *, block_days=5):
    """Fixed-score, same resample for all stocks, arms, groups and metrics."""
    worlds = tuple(sorted({r["seed"] for r in rows + others}))
    blocks = (STOP - START + block_days - 1) // block_days
    w = weights(worlds, blocks)

    def estimate(q):
        ids = np.array(
            [
                worlds.index(r["seed"]) * blocks + (r["day"] - START - 1) // block_days
                for r in q
            ]
        )
        vals = np.column_stack([values(q, k) for k in metrics])
        require(np.isfinite(vals).all(), "incomplete block inputs")
        by = np.zeros((w.shape[1], len(metrics) + 1))
        np.add.at(by, ids, np.column_stack((vals, np.ones(len(q)))))
        b = w @ by
        return vals.mean(axis=0), b[:, :-1] / np.where(
            b[:, [-1]] == 0, np.nan, b[:, [-1]]
        )

    value, boot = estimate(rows)
    if others:
        v, b = estimate(others)
        value -= v
        boot -= b
    lo, hi = np.nanquantile(boot, [0.025, 0.975], axis=0)
    return {
        k: tuple(round(float(a), 5) for a in (y, l, h))
        for k, y, l, h in zip(metrics, value, lo, hi, strict=True)
    }


def contrasts(parts):
    for k in ("clock", "full", "long"):
        if (k, "all") in parts:
            yield k, "all", "zero", parts[k, "all"], []
    for k in BINS:
        yield k, "1", "4", parts.get((k, "1"), []), parts.get((k, "4"), [])
    for k, a, b in (
        ("center", "recent", "old"),
        ("region", "core", "old"),
        ("region", "below", "above"),
        ("region", "lower", "upper"),
        ("state", "1", "-1"),
        ("state", "1", "0"),
        ("state", "-1", "0"),
        ("macd_-1", "4", "0"),
        ("macd_1", "4", "0"),
        ("held_-1", "1", "0"),
        ("held_1", "1", "0"),
        ("one5_-1", "1", "0"),
        ("one5_1", "1", "0"),
        ("held5_-1", "1", "0"),
        ("held5_1", "1", "0"),
    ):
        yield k, a, b, parts.get((k, a), []), parts.get((k, b), [])


def intervals(split, parts):
    for tag, a, b, q, r in contrasts(parts):
        if not q or (not r and b != "zero"):
            continue
        keys = INTEREST + (
            "delta_continue",
            "delta_lifted",
            "delta_flat",
            "fund_now",
            "fund_change",
        )
        if tag == "long":
            keys += ("extra_long", "long")
        for k, (gap, low, high) in diff(q, r, keys).items():
            yield {
                "split": split,
                "group": tag,
                "a": a,
                "b": b,
                "n_a": len(q),
                "n_b": len(r),
                "metric": k,
                "gap": gap,
                "low": low,
                "high": high,
            }


def publish(rows, destination):
    dev = ordinary([r for r in rows if r["seed"] == ORIGINAL])
    cuts = cutoffs(dev)
    tables = []
    tests = []
    for split, subset in splits(rows):
        if not subset:
            continue
        parts = groups(subset, cuts)
        for (k, g), q in sorted(parts.items()):
            tables.append({"split": split, "group": k, "label": g, **summarize(q)})
        tests.extend(intervals(split, parts))
    save_csv(destination / "conditions.csv", tables)
    save_csv(destination / "differences.csv", tests)
    save_csv(
        destination / "cutoffs.csv",
        [
            {"field": k, "q25": float(v[0]), "q50": float(v[1]), "q75": float(v[2])}
            for k, v in cuts.items()
        ],
    )


def audit_totals(seed, rows):
    base = folder(seed)
    source = ROOT / "official" if seed == ORIGINAL else base / "source"
    motives = ROOT / "center-study" if seed == ORIGINAL else base
    info = read(motives / "intent.json")
    market = read(source / "summary.json")
    meta = [read(base / job / "verified.json") for job in JOBS]
    plans = [read(base / (job + ".manifest.json")) for job in JOBS]
    n = sum(r["budget"] == MAIN for r in rows)
    arms = sum(m["trials"] for m in meta)
    controls = sum(m["controls"] for m in meta)
    require(
        arms == len(rows) + controls
        and controls >= n
        and len({p["binary"] for p in plans}) == 1,
        "trial totals",
    )
    return {
        "seed": seed,
        "source_trades": market["trades"],
        "source_accounts": market["accounts"],
        "clock": len(ordinary(rows)),
        "cases": n,
        "trials": arms,
        "buys": len(rows),
        "controls": controls,
        "repeat_controls": controls - n,
        "audits": sum(m["audits"] for m in meta),
        "intent_observations": info["observations"],
        "bars_sha256": digest(source / "bars.json"),
        "frozen_events_sha256": digest(base / "events.json"),
        "trial_binary": plans[0]["binary"],
        **{j + "_plan": p["plan"] for j, p in zip(JOBS, plans, strict=True)},
    }


def report(destination=DEST):
    import script.dividend.experiment.buy.diagnostics as dividend_buy_diagnostics
    import script.dividend.experiment.buy.match as dividend_buy_match
    import script.dividend.experiment.buy.models as dividend_buy_models

    destination.mkdir(parents=True, exist_ok=True)
    full = []
    audit = []
    for seed in SEEDS:
        rows = load_rows(seed)
        audit.append(audit_totals(seed, rows))
        full.extend(rows)
    save_csv(destination / "audit.csv", audit)
    publish(full, destination)
    dividend_buy_diagnostics.publish(full, destination)
    dividend_buy_models.publish(full, destination)
    dividend_buy_match.publish(full, destination)


if __name__ == "__main__":
    report()
