"""Separate a stock's own range, peer agreement, and induced changes in bystanders."""

import argparse
from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.range_data import csv_rows, data, stocks
from script.dividend.experiment.buy.range_stats import (
    PRIMARY,
    contrast,
    location_cutoffs,
    pretty,
    subsets,
    summary,
    world_stats,
)
from script.dividend.experiment.buy.ranges import EXTRA, JOBS, STUDY
from script.dividend.experiment.buy.results import key, values
from script.dividend.experiment.buy.runs import SEEDS, folder
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.sell.results import save_csv


def position(q):
    cuts = location_cutoffs()
    rows = []
    differences = []
    for sample, qs in subsets(q):
        groups = defaultdict(list)
        for r in qs:
            groups[1 + int(np.searchsorted(cuts, r["position240"]))].append(r)
        for rank, v in sorted(groups.items()):
            rows.append({"sample": sample, "quartile": rank, **summary(v)})
        if sample == "pool":
            for scope, fields in [
                ("all", PRIMARY),
                (
                    "settled",
                    ("stable_level", "unassisted_at_stable", "extra_at_stable"),
                ),
            ]:
                a, b = (
                    [r for r in groups[k] if scope == "all" or r["stable"]]
                    for k in (1, 4)
                )
                differences.extend(
                    {"scope": scope, **d} for d in contrast(a, b, fields)
                )
    save_csv(STUDY / "position.csv", rows)
    save_csv(STUDY / "position-diff.csv", differences)


def groups(q):
    names = {"all": range(5), "paired": range(4), "S12": (0, 1), "S34": (2, 3)}
    names.update({f"S{s + 1}": (s,) for s in range(5)})
    for label, ids in names.items():
        v = [r for r in q if r["stock"] in ids]
        for signal in ("peers",) if label == "all" else stocks(ids[0]):
            yield label, signal, v


def indicators(q):
    """Do not treat a positive average as four advancing stocks."""
    for i in range(5):
        yield "advancing", str(i), [r for r in q if r["count_positive"] == i]
    for same in (0, 1):
        for other in (0, 1):
            for k in ("outside", "other"):
                yield (
                    "mate_" + k,
                    str(same) + str(other),
                    [
                        r
                        for r in q
                        if r["stock"] < 4
                        and (r["mate"] > 0) == same
                        and (r[k] > 0) == other
                    ],
                )
    for tag, eligible in [
        ("window_wakes", lambda z: z["slot"] < 16),
        ("within_day", lambda z: z["slot"] >= 16 and z["same_day"]),
        ("across_close", lambda z: not z["same_day"]),
        ("r80_up", lambda z: z["r80"] > 0),
        ("r80_flat_down", lambda z: z["r80"] <= 0),
    ]:
        for high in (0, 1):
            yield (
                tag,
                str(high),
                [r for r in q if eligible(r) and (r["peers"] > 0) == high],
            )


def summaries(q):
    rows = []
    differences = []
    table = []
    for sample, v in subsets(q):
        for label, signal, w in groups(v):
            if sample != "pool" and label not in ("paired", "all", "S5"):
                continue
            a, b = ([r for r in w if (r[signal] > 0) == high] for high in (1, 0))
            for flag, f in [("up", a), ("flat_down", b)]:
                rows.append(
                    {
                        "sample": sample,
                        "focus": label,
                        "signal": signal,
                        "side": flag,
                        **summary(f),
                    }
                )
            if sample == "pool" and label in ("all", "paired", "S5", "S12", "S34"):
                differences.extend(
                    {"focus": label, "signal": signal, **d} for d in contrast(a, b)
                )
        for tag, band, g in indicators(v):
            if g:
                table.append(
                    {"sample": sample, "test": tag, "group": band, **summary(g)}
                )
    return rows, differences, table


def within_centered(v, ids):
    """Subtract the group mean from every column without reordering rows."""
    unique, index = np.unique(ids, axis=0, return_inverse=True)
    sums = np.zeros((len(unique), v.shape[1]))
    np.add.at(sums, index, v)
    return v - sums[index] / np.bincount(index)[index, None]


ADJUST = (
    "continued",
    "base_continued",
    "delta_continue",
    "extra_end",
    "late",
    "base_late",
    "extra_late",
    "step_diff",
    "post_net_share",
)


def fitted(q, signals, extra=False):
    """Descriptive within-stock slopes. All columns except outcomes precede entry."""
    flags = np.column_stack([values(q, k) > 0 for k in signals])
    controls = [
        values(q, k)
        for k in (
            "start",
            "r20",
            "r80",
            "r240",
            "r720",
            "position80",
            "position240",
            "amplitude80",
            "amplitude240",
            "amplitude720",
        )
    ]
    controls.extend([np.log1p(values(q, k)) for k in ("volume80", "volume240")])
    if extra:
        controls.append(values(q, "prior_funds") / np.maximum(values(q, "volume80"), 1))
    x = np.column_stack(controls)
    x = np.clip((x - x.mean(0)) / np.maximum(x.std(0), 1e-6), -5, 5)
    tod = np.eye(11)[values(q, "slot").astype(int) // 16]
    y = np.column_stack([values(q, m) for m in ADJUST])
    design = np.column_stack((flags, x, x * x, tod[:, 1:]))
    ids = np.array([(r["seed"], r["stock"], (r["day"] - 11) // 30) for r in q])
    z = within_centered(np.column_stack((design, y)), ids)
    a, b = z[:, : design.shape[1]], z[:, design.shape[1] :]
    beta, _, rank, _ = np.linalg.lstsq(a, b, rcond=1e-9)
    require(rank == a.shape[1], "rank deficient design")
    return beta[: len(signals)]


def adjusted(q):
    other = [r for r in q if r["stock"] < 4]
    for v, signals in [
        (q, ("peers",)),
        (other, ("mate", "outside")),
        (other, ("mate", "other", "s5")),
    ]:
        for extra in (False, True):
            estimates = [fitted(rows, signals, extra) for _, rows in subsets(v)]
            for i, sig in enumerate(signals):
                for j, k in enumerate(ADJUST):
                    yield {
                        "n": len(v),
                        "joint": "+".join(signals),
                        "signal": sig,
                        "control_fund_flow": int(extra),
                        "metric": k,
                        "effect": pretty(estimates[0][i, j]),
                        **world_stats([z[i, j] for z in estimates[1:]]),
                    }


SIDE_FIELDS = (
    "extra_end",
    "extra_next80",
    "change_next80",
    "extra_late",
    "change_up",
    "change_cont",
    "active_during",
    "active_after",
    "funds_during",
    "funds_after",
    "volume_during",
    "volume_after",
)


def bystanders(q):
    """One weight per treated origin per group regardless of its number of peers."""
    rows = defaultdict(dict)
    for seed in sorted({r["seed"] for r in q}):
        for name in JOBS:
            for r in csv_rows(folder(seed) / (name + "-peers.csv")):
                record = rows[seed, *key(r)]
                require(int(r["peer"]) not in record, "duplicate bystander")
                record[int(r["peer"])] = r
    for r in q:
        group = rows[r["seed"], *key(r)]
        direct = r["stock"]
        require(set(group) == set(range(5)) - {direct}, "incomplete group")
        for g, ids in stocks(direct).items():
            for restrict in (False, True):
                kept = [
                    s for s in ids if not restrict or int(group[s]["peer_state"]) == 1
                ]
                if not kept:
                    continue
                effect = {
                    k: sum(float(group[s][k]) for s in kept) / len(kept)
                    for k in SIDE_FIELDS
                }
                yield {
                    "seed": r["seed"],
                    "day": r["day"],
                    "focus": "S5" if direct == 4 else "paired",
                    "group": g,
                    "up_only": int(restrict),
                    "members": len(kept),
                    **effect,
                }


def spillovers(q):
    table = defaultdict(list)
    for row in bystanders(q):
        for focal in (
            ("all", row["focus"]) if row["group"] == "peers" else (row["focus"],)
        ):
            table[focal, row["group"], row["up_only"]].append(row)
    for (focus, group, up), v in sorted(table.items()):
        for item in contrast(v, [], SIDE_FIELDS):
            yield {
                "focus": focus,
                "group": group,
                "up_only": up,
                "observations": sum(r["members"] for r in v),
                **item,
            }


def publish(original):
    q = [
        r
        for seed in (SEEDS[1:] if original else EXTRA)
        for r in data(seed)
        if r["clock"]
    ]
    if original:
        require(len(q) == 4840, "original clock size")
        position(q)
    up = [r for r in q if r["state"] == 1]
    if original:
        picks = [r for r in up if r["peers"] > 0]
        require(
            len(up) == 1179
            and len(picks) == 685
            and sum(r["continued"] for r in picks) == 233,
            "legacy disagreement",
        )
    else:
        require(len(up) == 4694, "missing up clocks")
        save_csv(STUDY / "spillovers.csv", list(spillovers(up)))
    prefix = "old-" if original else ""
    for name, table in zip(
        ("signals", "signal-diff", "breadth"), summaries(up), strict=True
    ):
        save_csv(STUDY / (prefix + name + ".csv"), table)
    save_csv(STUDY / (prefix + "adjusted.csv"), list(adjusted(up)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--original", action="store_true")
    publish(p.parse_args().original)
