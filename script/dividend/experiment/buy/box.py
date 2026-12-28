"""Test price displacement, breakouts and retention of the locked box ceiling."""

import argparse
from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.inputs import amount_bars
from script.dividend.experiment.buy.range_data import csv_rows, data
from script.dividend.experiment.buy.range_stats import SAMPLE, audit, contrast, subsets, summary
from script.dividend.experiment.buy.ranges import EXTRA, JOBS, SESSION, STUDY, WIDTHS
from script.dividend.experiment.buy.runs import DEST, SEEDS
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import NAMES
from script.dividend.experiment.sell.results import save_csv

RETENTION = ("others_break", "held320", "held960")


def label(row, days):
    """Re-use a path across horizon sensitivities, always with its own frozen ceiling."""
    lo, hi, wide = row["box" + str(days)]
    p = row["start"]
    width = hi - lo
    require(lo <= p <= hi and lo < hi, "outside frozen range")
    q = dict(
        row,
        wide=wide,
        width_pct=200 * width / (lo + hi),
        dist=100 * (hi - p) / p,
        rank_pct=100 * (p - lo) / width,
        box_lo=lo,
        box_hi=hi,
        paid_yuan=row["paid"] / 100,
    )
    q["place"] = (
        "low" if 4 * (p - lo) <= width else ("high" if 4 * (hi - p) <= width else "mid")
    )
    for side in ("", "base_"):
        jumped = row[side + "max_floor"] > hi
        late = row[side + "late_price"] > hi
        stable = row[side + "stable"]
        flat = row[side + "stable_level"]
        q[side + "break80"] = 100 * int(jumped)
        q[side + "outside"] = 100 * int(late)
        q[side + "break_and_out"] = 100 * int(jumped and late)
        q[side + "flat_above"] = 100 * int(
            bool(stable) and flat * p > 100 * (hi - p) + 1e-8
        )
        if row["rim"]:
            q[side + "outside960"] = 100 * int(
                row[side + "long"] * p > 100 * (hi - p) + 1e-8
            )
            q[side + "still_out"] = 100 * int(
                jumped and late and q[side + "outside960"] > 0
            )
            if days == 3:
                cross, back = row[side + "cross_at"], row[side + "back_at"]
                require(
                    bool(cross) == jumped and (not back or back > cross > 0),
                    "return order",
                )
                for at, tag in ((320, "outside"), (960, "outside960")):
                    q[side + f"held{at}"] = 100 * int(
                        jumped and (not back or back > at) and q[side + tag] > 0
                    )
    for k in (
        "break80",
        "outside",
        "break_and_out",
        "flat_above",
        "outside960",
        "still_out",
        *RETENTION,
    ):
        if k in q:
            q["change_" + k] = q[k] - q["base_" + k]
    return q


def cuts(q, rim):
    result = defaultdict(list)
    for r in q:
        result["all"].append(r)
        result["S" + str(r["stock"] + 1)].append(r)
        result["trend" + str(r["state"])].append(r)
        result["peer_up" if r["peers"] > 0 else "peer_rest"].append(r)
        result["within_day" if r["same_day"] else "across_close"].append(r)
        result[
            "w8to10"
            if r["width_pct"] < 10
            else ("w10to15" if r["width_pct"] < 15 else "w15plus")
        ].append(r)
        if r["fill"] >= 0.98:
            result["paid98"].append(r)
        if rim:
            result["rise80" if r["r80"] > 0 else "rest80"].append(r)
            result["near_half" if r["dist"] <= 0.5 else "half_to_one"].append(r)
            if r["state"] == 1 and r["peers"] > 0:
                result["up_and_peers"].append(r)
        else:
            result[r["place"]].append(r)
            gap = r["dist"]
            result[
                "near"
                if gap <= 1
                else ("d1to2" if gap <= 2 else ("d2to4" if gap <= 4 else "d4plus"))
            ].append(r)
            if r["place"] == "high":
                result["high_trend" + str(r["state"])].append(r)
    return result


def transitions(q, rim):
    new = [r for r in q if r["break80"] > r["base_break80"]]
    counts = {
        "new": len(new),
        "prevented": sum(r["break80"] < r["base_break80"] for r in q),
        "both": sum(r["break80"] == r["base_break80"] == 100 for r in q),
        "neither": sum(r["break80"] == r["base_break80"] == 0 for r in q),
    }
    require(sum(counts.values()) == len(q), "break accounting")
    if rim:
        for k in RETENTION:
            counts["new_" + k] = sum(r[k] > 0 for r in new)
        for at in (80, 160, 320, 960):
            counts[f"new_back{at}"] = sum(0 < r["back_at"] <= at for r in new)
    for tag in ("outside", "outside960") if rim else ("outside",):
        counts[tag + "_only"] = sum(r[tag] > r["base_" + tag] for r in new)
        counts[tag + "_both"] = sum(r[tag] == r["base_" + tag] == 100 for r in new)
        counts[tag + "_lost"] = sum(r[tag] == 0 for r in new)
        require(
            sum(counts[tag + "_" + s] for s in ("only", "both", "lost")) == len(new),
            "new break accounting",
        )
    return counts


def later_paths(q):
    """Keep the four joint outcomes of the two arms, including reversals."""
    names = {
        (True, False): "bought_only",
        (True, True): "both",
        (False, True): "control_only",
        (False, False): "neither",
    }
    groups = defaultdict(list)
    for r in q:
        a, b = r["break80"] > 0, r["base_break80"] > 0
        groups["all"].append(r)
        groups["new" if a and not b else names[a, b]].append(r)
        if a and not b:
            groups["new_return" if r["back_at"] else "new_no_return"].append(r)
    for name, group in groups.items():
        for at, field in ((320, "outside"), (960, "outside960")):
            counts = {
                key: sum((r[field] > 0, r["base_" + field] > 0) == flags for r in group)
                for flags, key in names.items()
            }
            require(sum(counts.values()) == len(group), "joint outcomes")
            yield {
                "breaks": name,
                "at": at,
                "n": len(group),
                **counts,
                "net": counts["bought_only"] - counts["control_only"],
            }


def metrics(rim):
    base = (
        "paid_yuan",
        "width_pct",
        "dist",
        "rank_pct",
        "extra_end",
        "extra_late",
        "delta_continue",
        "change_break80",
        "change_outside",
        "change_break_and_out",
        "change_flat_above",
    )
    if not rim:
        return base
    return (
        base
        + ("extra_long", "change_outside960", "change_still_out")
        + tuple("change_" + k for k in RETENTION)
    )


def table(q, rim):
    fields = ["paid_yuan", "width_pct", "dist", "rank_pct", *SAMPLE]
    for k in (
        "break80",
        "outside",
        "break_and_out",
        "flat_above",
        *(("outside960", "still_out", *RETENTION) if rim else ()),
    ):
        if k in q[0]:
            fields.extend((k, "base_" + k, "change_" + k))
    if rim:
        fields.extend(("long", "base_long", "extra_long"))
    return {**summary(q, fields), **transitions(q, rim)}


def panel(q, days, rim=False, wide=True):
    g = cuts(q, rim)
    rows, intervals = [], []
    common = {"days": days, "width": "wide" if wide else "narrow"}
    for label, items in g.items():
        if days != 3 and label not in ("all", "low", "mid", "high", "near"):
            continue
        if not wide and label.startswith("w") and label != "within_day":
            continue
        meta = {**common, "group": label}
        for sample, v in subsets(items):
            if sample != "pool" and label not in (
                "all",
                "low",
                "mid",
                "high",
                "trend1",
                "trend0",
                "trend-1",
            ):
                continue
            rows.append({"sample": sample, **meta, **table(v, rim)})
        if label in (
            "all",
            "low",
            "mid",
            "high",
            "near",
            "trend1",
            "trend0",
            "trend-1",
            "up_and_peers",
            "paid98",
        ):
            intervals.extend({**meta, **r} for r in contrast(items, [], metrics(rim)))
    return rows, intervals


def add_gap(out, a, b, tag):
    if a and b:
        raw = (
            "extra_end",
            "end",
            "continued",
            "base_continued",
            "delta_continue",
            "extra_late",
            "late",
            "break80",
            "base_break80",
            "change_break80",
            "outside",
            "base_outside",
            "change_outside",
        )
        out.extend({"contrast": tag, "subset": "all", **r} for r in contrast(a, b, raw))
        x, y = ([r for r in z if r["stable"]] for z in (a, b))
        out.extend(
            {"contrast": tag, "subset": "settled", **r}
            for r in contrast(
                x, y, ("stable_level", "unassisted_at_stable", "extra_at_stable")
            )
        )


def distance_match(wide, narrow):
    """Compare upper-edge opportunities in the same seed at similar distance and price."""
    combinations = []
    for i, a in enumerate(wide):
        for j, b in enumerate(narrow):
            if (
                a["seed"] != b["seed"]
                or a["state"] != b["state"]
                or (a["stock"] == 4) != (b["stock"] == 4)
            ):
                continue
            distance = abs(a["dist"] - b["dist"])
            logp = abs(np.log(a["start"] / b["start"]))
            if distance > 0.25 or logp > np.log(1.25):
                continue
            combinations.append(
                ((distance / 0.25) ** 2 + (logp / np.log(1.25)) ** 2, i, j)
            )
    a, b = {}, {}
    for _, i, j in sorted(combinations):
        if i not in a and j not in b:
            a[i] = wide[i]
            b[j] = narrow[j]
    return list(a.values()), list(b.values())


def compare(q):
    groups = [cuts([r for r in q if r["wide"] == w], False) for w in (True, False)]
    a, b = groups
    output = []
    add_gap(output, a["low"], a["high"], "low_minus_high")
    add_gap(output, a["all"], b["all"], "wide_minus_narrow")
    add_gap(output, a["high"], b["high"], "upper_wide_minus_narrow")
    add_gap(output, a["trend1"], a["trend-1"], "up_minus_down")
    # The same <=2% distance from resistance can fall in different quartiles.
    first, rest = distance_match(
        *[[r for r in v["all"] if r["dist"] <= 2] for v in groups]
    )
    add_gap(output, first, rest, "matched_wide_minus_narrow")
    matched = [
        {"width": label, **table(v, False)}
        for label, v in (("wide", first), ("narrow", rest))
        if v
    ]
    return output, matched


def same_box_examples(rows):
    """Illustrations only. The later approach is not known at the earlier entry."""
    found = defaultdict(list)
    for r in sorted(rows, key=lambda x: (x["seed"], x["t"], x["stock"])):
        box = r["box3"]
        if box and box[2]:
            found[r["seed"], r["stock"], box[0], box[1]].append(label(r, 3))
    output = []
    for group in found.values():
        for low in group:
            if not low["clock"] or low["place"] != "low":
                continue
            for near in group:
                if not near["rim"] or not 0 < near["t"] - low["t"] < 2 * SESSION:
                    continue
                for name, r in (("low", low), ("near", near)):
                    p = r["start"]
                    output.append(
                        {
                            "seed": r["seed"],
                            "stock": "S" + str(r["stock"] + 1),
                            "low_at": low["at"],
                            "near_at": near["at"],
                            "moment": name,
                            "tick": r["at"],
                            "day": r["day"],
                            "bottom": r["box_lo"] / 100,
                            "ceiling": r["box_hi"] / 100,
                            "start": p / 100,
                            "rank_pct": round(r["rank_pct"], 4),
                            "dist": round(r["dist"], 4),
                            "position240_pct": round(r["position240"] * 100, 4),
                            "paid": r["paid_yuan"],
                            "end": round(p * (1 + r["end"] / 100) / 100, 3),
                            "base_end": round(p * (1 + r["base_end"] / 100) / 100, 3),
                            "late": r["late_price"] / 100,
                            "base_late": r["base_late_price"] / 100,
                            "flat_at": int(r["stable_at"]),
                            "flat": round(p * (1 + r["stable_level"] / 100) / 100, 3)
                            if r["stable"]
                            else None,
                            "fund_after": int(r["fund_after"]),
                            "base_fund_after": int(r["base_fund_after"]),
                            "jumped": int(r["break80"] > 0),
                            "base_jumped": int(r["base_break80"] > 0),
                            "outside": int(r["outside"] > 0),
                            "base_outside": int(r["base_outside"] > 0),
                            "cross_at": int(r["cross_at"]) if r["rim"] else None,
                            "back_at": int(r["back_at"]) if r["rim"] else None,
                            "long": round(p * (1 + r["long"] / 100) / 100, 3)
                            if r["rim"]
                            else None,
                            "base_long": round(p * (1 + r["base_long"] / 100) / 100, 3)
                            if r["rim"]
                            else None,
                        }
                    )
    return sorted(
        output,
        key=lambda v: (v["seed"], v["low_at"], v["near_at"], v["stock"], v["tick"]),
    )


def short_vs_wide(q):
    """Put 240-tick and 3-session location on the same quarter boundaries."""
    g = defaultdict(list)
    for row in q:
        if not row["wide"]:
            continue
        p = row["position240"]
        short = "low" if p <= 0.25 else ("high" if p >= 0.75 else "mid")
        g[row["place"], short].append(row)
    out = [{"box": a, "short": b, **table(v, False)} for (a, b), v in sorted(g.items())]
    # The two opposite corners are sparse. Compare only the middle half of the wide range.
    gap = []
    add_gap(gap, g["mid", "low"], g["mid", "high"], "short_low_minus_high_in_middle")
    return out, gap


def split_turnover(records, cutoff):
    """Use the old development threshold without fitting to the new worlds."""
    short = (
        "turnover",
        "paid_yuan",
        "dist",
        "extra_end",
        "extra_late",
        "stable_level",
        "extra_at_stable",
        "continued",
        "base_continued",
        "break80",
        "base_break80",
        "change_break80",
        "outside",
        "base_outside",
        "change_outside",
    )
    long = (
        "extra_long",
        "held960",
        "base_held960",
        "outside960",
        "base_outside960",
        "change_outside960",
    )
    diff = (
        "extra_end",
        "extra_late",
        "delta_continue",
        "change_break80",
        "change_outside",
    )
    result, gaps = [], []
    for name in ("wide", "narrow", "rim"):
        rim = name == "rim"
        items = [
            r
            for r in records
            if (r["rim"] if rim else r["clock"] and r["wide"] == (name == "wide"))
        ]
        features = short + long if rim else short
        metrics = (
            diff + ("extra_long", "change_held960", "change_outside960")
            if rim
            else diff
        )
        for tag, group in cuts(items, rim).items():
            if tag not in ("all", "low", "mid", "high", "up_and_peers"):
                continue
            parts = [
                [r for r in group if (r["turnover"] <= cutoff) == flag]
                for flag in (True, False)
            ]
            header = {"panel": name, "group": tag, "threshold": cutoff}
            for side, v in zip(("low", "high"), parts, strict=True):
                if v:
                    stats = summary(v, features)
                    if not rim:
                        stats.update(dict.fromkeys(long))
                    result.append({**header, "turnover_group": side, **stats})
            if all(parts):
                gaps.extend({**header, **r} for r in contrast(*parts, metrics))
    return result, gaps


def turnover_review(q):
    cutoff = float(next(csv_rows(DEST / "thresholds.csv"))["turnover"])
    by_stock = defaultdict(list)
    for r in q:
        if r["box3"]:
            by_stock[r["seed"], r["stock"]].append(r)
    records = []
    for (seed, stock), items in by_stock.items():
        amounts = amount_bars(seed, NAMES[stock])
        for r in items:
            t = r["t"]
            value = int(amounts[t - 15 : t + 1].sum()) / 100
            require(value > 0, "missing pre-order turnover")
            records.append(label(dict(r, turnover=value), 3))
    result, gaps = split_turnover(records, cutoff)
    save_csv(STUDY / "turnover.csv", result)
    save_csv(STUDY / "turnover-diff.csv", gaps)


def report(rim=False, original=False):
    seeds = SEEDS[1:] if original else EXTRA
    jobs = ("rim",) if rim else JOBS
    all_rows = [r for seed in seeds for r in data(seed, jobs)]
    q = [r for r in all_rows if r["rim" if rim else "clock"]]
    tables, intervals = [], []
    prefix = "rim" if rim else ("old-boxes" if original else "boxes")
    for d in (3,) if rim else WIDTHS:
        labels = [label(r, d) for r in q if r["box" + str(d)] is not None]
        if rim:
            require(
                len(labels) == len(q)
                and all(r["wide"] and r["dist"] <= 1 for r in labels),
                "near-ceiling sample",
            )
            save_csv(STUDY / "rim-outcomes.csv", list(later_paths(labels)))
        for width in (True,) if rim or d != 3 else (True, False):
            part = [r for r in labels if r["wide"] == width]
            rows, ci = panel(part, d, rim, width)
            tables.extend(rows)
            intervals.extend(ci)
        if d == 3 and not rim:
            gaps, matched = compare(labels)
            if not original:
                cross, within = short_vs_wide(labels)
                save_csv(STUDY / "locations.csv", cross)
                gaps.extend(within)
            save_csv(STUDY / (prefix + "-diff.csv"), gaps)
            save_csv(STUDY / (prefix + "-matched.csv"), matched)
    save_csv(STUDY / (prefix + ".csv"), tables)
    save_csv(STUDY / (prefix + "-intervals.csv"), intervals)
    if not rim and not original:
        save_csv(STUDY / "audit.csv", [audit(s, j) for s in EXTRA for j in JOBS])
        save_csv(STUDY / "same-box.csv", same_box_examples(all_rows))
        turnover_review(all_rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rim", action="store_true")
    mode.add_argument("--original", action="store_true")
    args = parser.parse_args()
    report(args.rim, args.original)
