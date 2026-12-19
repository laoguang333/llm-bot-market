"""Midprice, execution and paired timing contrasts."""

import json
from collections import defaultdict
from statistics import fmean

from ..scenario import CODES
from . import probe_slots
from .stats import REASONS, check_scene, interval, records

ORDINARY = ("normal", "live", "close")
OFFSET = ("aligned", "shifted", "staggered")


def grid(alignment, lots):
    if lots != 500:
        return (0, 20, 50)
    return range(0, 60, 10 if alignment else 5)


def read_effects(folder, *, alignment=False, lots=500):
    groups = defaultdict(list)
    seen = set()
    seeds = set()
    # Keep requests bounded. These disjoint grids share identical openings.
    modes = OFFSET if alignment else ORDINARY
    slots = set(probe_slots(12, grid(alignment, lots)))
    children = ("alignment",) if alignment else ("phase", "phase_mid")
    if lots != 500:
        children = (f"size_{lots}",)
    for rec in (r for child in children for r in records(folder / child)):
        c, s = check_scene(rec)
        if rec.get("probe_lots", 500) != lots:
            raise ValueError(f"wrong pressure size {c} {s}")
        seeds.add(s)
        if lots != 500:
            source = json.loads((folder / "phase" / f"{c}-{s}.json").read_bytes())

            def idle_paths(data):
                return {
                    (e["at"], e["crowd"], e["quote"], e["shock"]["side"]): (
                        e["start"],
                        e["mid"],
                        e["idle"],
                    )
                    for e in data["effects"]
                    if e["at"] in slots
                }

            if idle_paths(rec) != idle_paths(source):
                raise ValueError(f"different starting market {c} {s}")
        if alignment:
            # Recompute the reference from completed 10s bars. Require
            # identical pressure and idle paths on every overlapping fork.
            source = json.loads((folder / "phase" / f"{c}-{s}.json").read_bytes())
            baseline = [e for e in source["effects"] if e["quote"] == "normal"]
            new = [
                dict(e, quote="normal")
                for e in rec["effects"]
                if e["quote"] == "aligned"
            ]
            if new != baseline:
                raise ValueError(
                    f"aligned reference failed to reproduce the market {c} {s}"
                )
        for e in rec["effects"]:
            t = e["at"]
            k, q = e["crowd"], e["quote"]
            a, b = e["shock"], e["idle"]
            side = a["side"]
            key = (c, s, k, q, side, t)
            if (
                key in seen
                or side not in (-1, 1)
                or not 0 <= a["entered"] <= lots
                or (a["net_flat"] is not None)
                != (a["entered"] > 0 and not a["residual"])
                or t not in slots
                or q not in modes
                or type(k) is not bool
                or b["side"]
                or b["entered"]
                or b["residual"]
            ):
                raise ValueError(f"invalid probe {key}")
            seen.add(key)
            x = {
                "seed": s,
                "minute": t // 120,
                "side": side,
                "code": c,
                "qty": a["entered"],
                "cost": side * (a["value"] / a["entered"] - e["start"])
                if a["entered"]
                else None,
                "impact10": side * (a["price10"] - b["price10"]),
                "impact": side * (a["price60"] - b["price60"]),
                "mid": None
                if a["mid60"] is None or b["mid60"] is None
                else side * (a["mid60"] - b["mid60"]),
                "mark": a["marked"],
                "net": a["net_flat"],
                "residual": abs(a["residual"]),
            }
            for name, active, idle in zip(REASONS, a["flow"], b["flow"]):
                x[name] = side * (active[0] - active[1] - idle[0] + idle[1])
            for group in (c, "all"):
                groups[group, k, q, t % 120 // 2].append(x)
    if len(seen) != len(seeds) * len(CODES) * len(slots) * 2 * 3 * 2:
        raise ValueError("incomplete time grid")
    return groups, sorted(seeds)


def phase_stats(groups, code, crowd, *, alignment=False, lots=500):
    out = {}
    normal = {}
    modes = OFFSET if alignment else ORDINARY
    for mode in modes:
        points = []
        for sec in grid(alignment, lots):
            paths = groups[code, crowd, mode, sec]
            if not paths:
                raise ValueError(f"missing clock probe {code} {crowd} {mode} {sec}")
            means = {
                k: fmean(r[k] for r in paths if r[k] is not None)
                for k in (
                    "qty",
                    "cost",
                    "impact10",
                    "impact",
                    "mid",
                    "mark",
                    "net",
                    *REASONS,
                )
                if any(r[k] is not None for r in paths)
            }
            complete = [r["net"] for r in paths if r["net"] is not None]
            points.append(
                dict(
                    sec=sec,
                    n=len(paths),
                    flat=len(complete),
                    won=sum(v > 0 for v in complete),
                    left=sum(x["residual"] for x in paths),
                    residual=sum(x["residual"] > 0 for x in paths),
                    none=sum(x["qty"] == 0 for x in paths),
                    complete=sum(x["qty"] == lots for x in paths),
                    middle=sum(x["mid"] is not None for x in paths),
                    net_ci=interval((x["seed"], x["net"]) for x in paths),
                    **means,
                )
            )

        def keyed(second, mode=mode):
            return {
                (r["code"], r["seed"], r["minute"], r["side"]): r
                for r in groups[code, crowd, mode, second]
            }

        early = keyed(0)
        late = keyed(50)
        if early.keys() != late.keys():
            raise ValueError("unmatched early and late probes")
        raw = {k: late[k]["impact"] - r["impact"] for k, r in early.items()}
        if mode == modes[0]:
            normal = raw
        delta = [(k[1], d) for k, d in raw.items()]
        diff = [(k[1], d - normal[k]) for k, d in raw.items()]
        both = [
            (k[1], raw[k])
            for k, r in early.items()
            if late[k]["qty"] == r["qty"] == lots
        ]
        sides = {}
        for sign, name in ((1, "buy"), (-1, "sell")):
            orders = [r for r in late.values() if r["side"] == sign]
            realized = [(x["seed"], x["net"]) for x in orders if x["net"] is not None]
            sides[name] = {
                "n": len(orders),
                "impact": fmean(x["impact"] for x in orders),
                "flat": len(realized),
                "net": fmean(x for _, x in realized) if realized else None,
                "ci": interval(realized),
            }
        twenty = keyed(20)
        peak = [(k[1], late[k]["impact"] - r["impact"]) for k, r in twenty.items()]
        out[mode] = {
            "points": points,
            "late_sides": sides,
            "peak": fmean(v for _, v in peak),
            "peak_ci": interval(peak),
            "delta": fmean(d for _, d in delta),
            "ci": interval(delta),
            "relative": fmean(d for _, d in diff),
            "relative_ci": interval(diff),
            "full": len(both),
            "full_ci": interval(both),
            "full_delta": fmean(d for _, d in both) if both else None,
        }
    return out


def read_natural(directory):
    """Comparisons in the first two seconds after each 10s close."""
    sums = defaultdict(lambda: defaultdict(lambda: [[0] * 5 for _ in range(120)]))
    seen = set()
    for rec in records(directory):
        c, s = check_scene(rec)
        for arm in rec["natural"]:
            k, mode = arm["crowd"], arm["quote"]
            key = c, s, k, mode
            bins = arm["bins"]
            if key in seen or mode not in OFFSET or len(bins) != 120:
                raise ValueError(f"invalid natural run {key}")
            seen.add(key)
            for i, values in enumerate(bins):
                if (
                    values["slots"] != 456
                    or not 0 <= values["jumps_4"] <= values["valid"] <= 456
                ):
                    raise ValueError(f"incomplete no-player minutes {key}")
                for group in c, "all":
                    slot = sums[group, k][mode][i]
                    for j, name in enumerate(
                        ("slots", "valid", "absolute_mid2", "jumps_4", "lots")
                    ):
                        slot[j] += values[name]

    def stats(bins):
        slots, valid, change, jumps, lots = map(sum, zip(*bins))
        return {
            "n": slots,
            "missing": slots - valid,
            "abs": change / (2 * valid) if valid else None,
            "big_pct": 100 * jumps / valid if valid else None,
            "volume": lots / slots,
        }

    if len(seen) != len({s for _, s, _, _ in seen}) * len(CODES) * 2 * len(OFFSET):
        raise ValueError("incomplete no-player grid")
    return {
        key: {
            mode: {
                "after": [stats(bins[i : i + 4]) for i in range(0, 120, 20)],
                "other": stats([b for i, b in enumerate(bins) if i % 20 >= 4]),
                "all": stats(bins),
            }
            for mode, bins in arms.items()
        }
        for key, arms in sums.items()
    }
