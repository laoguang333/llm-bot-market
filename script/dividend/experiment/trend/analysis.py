"""Paired comparisons and pre-action strata. Changes are signed towards the desk."""

from statistics import mean, median, stdev

from ..wave.summary import groups
from .plan import KINDS

# 95% two-sided t critical points. The clusters are distinct seed runs, never trades.
T95 = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776, 6: 2.571, 7: 2.447, 8: 2.365}
PRIMARY = ("large", "pause")
POINT = ["seed", "at", "stock"]
PLAN = ["size", "pace"]
KEY = ["n", "horizon", "kind", "direction", *PLAN]
PATH = [
    "qty",
    "executed",
    "smooth",
    "base_smooth",
    "native_smooth",
    "new_smooth",
    "lost_smooth",
    "strict",
    "steps",
    "stop",
    "base_stop",
    "delta_stop",
    "early",
    "base_early",
    "delta_early",
    "level240",
    "delta_level240",
    "level360",
    "delta_level360",
    "late",
    "base_late",
    "delta_late",
    "delta_late_vwap",
    "half",
    "both",
    "continuous600",
    "carry",
    "smooth_carry",
    "reverse1",
    "late1",
    "late2",
    "smooth2",
    "impact_half",
    "turn",
    "natural_half",
    "cross",
    "rescue",
    "earlyflow",
    "base_earlyflow",
    "delta_earlyflow",
    "delta_ordinary_flow",
    "delta_research_flow",
    "delta_tide_flow",
    "delta_north_flow",
    "delta_south_flow",
    "delta_funds",
    "net",
    "abs_net",
    "value",
    "fees",
    "cash",
    "absolute",
    "excess",
    "exit_drag",
    "flat",
    "positive",
    "miss5",
]
COMPARE = [
    "qty",
    "smooth",
    "stop",
    "base_stop",
    "delta_stop",
    "half",
    "both",
    "continuous600",
    "carry",
    "late",
    "base_late",
    "delta_late",
    "late1",
    "late2",
    "smooth2",
    "impact_half",
    "turn",
    "cross",
    "positive",
    "excess",
    "flat",
    "miss5",
    "native_smooth",
    "delta_late_vwap",
    "delta_earlyflow",
]


def phase(along):
    if along >= 2 - 1e-10:
        return "burst"
    if along >= 1 - 1e-10:
        return "steady"
    return "quiet" if along >= 0 else "retracing"


def enriched(r):
    """Convert both stored and freshly measured rows to one sign convention."""
    kind = r["kind"]
    if kind not in KINDS:
        raise ValueError("A trend is required")
    trend = 1 if kind.endswith("Up") else -1
    n = int(r["accounts"]) - 7
    cap, slope, side = int(r["cap"]), int(r["slope"]), int(r["side"])
    if (
        n not in (800, 4000)
        or side not in (-1, 1)
        or cap not in (n * 9 // 4, n * 9 // 2)
        or slope not in (0, 500)
    ):
        raise ValueError("Unexpected study arm")
    f = {
        k: float(r[k])
        for k in (
            "stop",
            "late",
            "delta_stop",
            "delta_late",
            "base_late",
            "recent",
            "net",
            "excess",
            "flow",
            "base_flow",
            "delta_flow",
            "ret",
            "volume",
        )
    }
    along = 100 * trend * f["recent"]
    late = f["late"]
    stop = f["stop"]
    smooth = int(r["smooth"])
    below = f["base_late"] <= 0
    if not all(
        abs(f[k] - float(r["base_" + k]) - f["delta_" + k]) < 2e-5
        for k in ("late", "stop")
    ):
        raise ValueError("Unexpected impact sign")
    # Older published tables do not include the midpoint ledger.
    effort = None
    if "qty60" in r:
        q = int(r["qty60"])
        if not (0 <= q <= cap // 2 and q <= int(r["qty"]) <= cap):
            raise ValueError("Midpoint fill exceeds the released quantity")
        effort = "low" if 4 * q <= cap else "high"
    return dict(
        r,
        n=n,
        horizon="long" if kind.startswith("long") else "short",
        direction="with" if side == trend else "against",
        trend=trend,
        size="large" if cap == n * 9 // 2 else "small",
        pace="pause" if slope else "fixed",
        tail="fast" if along >= 1 - 1e-10 else "slowed",
        phase=phase(along),
        pressure="opposed" if trend * float(r["recent_flow"]) <= -0.15 else "other",
        along120=along,
        effort=effort,
        vol_per_person=f["volume"] / n,
        earlyflow=f["flow"],
        base_earlyflow=f["base_flow"],
        delta_earlyflow=f["delta_flow"],
        abs_net=abs(f["net"]),
        positive=int(f["excess"] > 0),
        late2=int(late >= 2),
        smooth2=int(smooth and late >= 2),
        miss5=abs(stop - 5),
        impact_half=int(
            f["delta_stop"] >= 2 and f["delta_late"] >= f["delta_stop"] / 2
        ),
        turn=int(smooth and late >= 2 and below),
        cross=int(late > 0 and below),
        rescue=int(int(r["both"]) and f["base_late"] < stop / 2),
        natural_half=int(int(r["both"]) and f["base_late"] >= stop / 2),
    )


def primary(r):
    return (r["size"], r["pace"]) == PRIMARY


def aligned(rows, expected):
    """Require the same prefix and identical idle outcome across all arms."""
    for point, trial in groups(rows, POINT).items():
        ids = {(r["direction"], r["size"], r["pace"]) for r in trial}
        if len(trial) != len(expected) or ids != expected:
            raise ValueError(f"Missing or duplicate arm at {point}")
        if (
            len(
                {
                    (r["kind"], r["price"], r["recent"], r["ret"], r["volume"])
                    for r in trial
                }
            )
            != 1
        ):
            raise ValueError(f"Different prefixes at {point}")
        keys = ["base_stop", "base_late", "base_flow", "base_early"]
        if any("base_mid60" in r for r in trial):
            keys.append("base_mid60")
        for key in keys:
            physical = [int(r["side"]) * float(r[key]) for r in trial]
            if max(physical) - min(physical) > 1e-5:
                raise ValueError(f"Different reference {key} at {point}")


def average(rows, key):
    return mean(float(r[key]) for r in rows)


def describe(rows, by):
    for key, sub in sorted(groups(rows, by).items()):
        costs = [float(r["slippage"]) for r in sub if float(r["qty"]) > 0]
        yield dict(
            zip(by, key),
            count=len(sub),
            seeds=len({r["seed"] for r in sub}),
            **{k: average(sub, k) for k in PATH},
            med_late=median(float(r["late"]) for r in sub),
            med_delta=median(float(r["delta_late"]) for r in sub),
            med_excess=median(float(r["excess"]) for r in sub),
            slippage=mean(costs) if costs else None,
        )


def estimate(values):
    center = mean(values)
    if len(values) < 2:
        return center, None, None
    half = T95[len(values)] * stdev(values) / (len(values) ** 0.5)
    return center, center - half, center + half


def strata(rows):
    for kind in ("long", "short", *KINDS, "all"):
        yield kind, [r for r in rows if kind in ("all", r["kind"], r["horizon"])]


def joint(rows):
    """Retain ties. Marginal success rates alone hide the two opposing outcomes."""
    for (n, size, pace), batch in sorted(groups(rows, ["n", "size", "pace"]).items()):
        for tag, sub in strata(batch):
            pairs = []
            for point, here in groups(sub, POINT).items():
                by = {r["direction"]: r for r in here}
                if len(here) != 2 or set(by) != {"with", "against"}:
                    raise ValueError(f"Unpaired direction {point}")
                pairs.append((by["with"], by["against"]))
            if not pairs:
                continue
            for name in (
                "smooth",
                "both",
                "smooth2",
                "continuous600",
                "turn",
                "carry",
                "positive",
            ):
                matched = [(int(x[name]), int(y[name])) for x, y in pairs]
                yield {
                    "n": n,
                    "stratum": tag,
                    "size": size,
                    "pace": pace,
                    "metric": name,
                    "count": len(matched),
                    "with_only": matched.count((1, 0)),
                    "against_only": matched.count((0, 1)),
                    "both": matched.count((1, 1)),
                    "neither": matched.count((0, 0)),
                }


def contrast(rows, tag, label, factor, left, right, *, matched=True, metrics=COMPARE):
    """Compare within seed, preserving the paired opportunity whenever designs match."""
    runs = []
    for (seed,), sub in sorted(groups(rows, ["seed"]).items()):
        a = [r for r in sub if r[factor] == left]
        b = [r for r in sub if r[factor] == right]
        if not a or not b:
            if matched:
                raise ValueError(f"Contrast missing for seed {seed}")
            continue
        if matched:
            points = lambda xs: sorted((r["at"], r["stock"]) for r in xs)
            if len(a) != len(b) or points(a) != points(b):
                raise ValueError(f"Unpaired opportunity for seed {seed}")
        runs.append((seed, a, b))
    if not runs:
        return
    for key in metrics:
        a = [average(x, key) for _, x, _ in runs]
        b = [average(x, key) for _, _, x in runs]
        differences = [i - j for i, j in zip(a, b, strict=True)]
        diff, lo, hi = estimate(differences)
        yield {
            "n": rows[0]["n"],
            "stratum": tag,
            "comparison": label,
            "metric": key,
            "a": left,
            "b": right,
            "mean_a": mean(a),
            "mean_b": mean(b),
            "diff": diff,
            "lo": lo,
            "hi": hi,
            "seeds": len(runs),
            "above": sum(d > 1e-10 for d in differences),
            "below": sum(d < -1e-10 for d in differences),
            "count_a": sum(len(x) for _, x, _ in runs),
            "count_b": sum(len(x) for _, _, x in runs),
            "seed_diffs": " ".join(
                f"{s}:{d:+.6f}" for (s, _, _), d in zip(runs, differences, strict=True)
            ),
        }


def direction_gaps(rows, metrics=COMPARE):
    """One countertrend minus trend difference for every shared start."""
    for point, here in groups(rows, POINT).items():
        arms = {r["direction"]: r for r in here}
        if len(here) != 2 or set(arms) != {"with", "against"}:
            raise ValueError(f"Unpaired direction {point}")
        a, b = arms["against"], arms["with"]
        yield {
            **{k: a[k] for k in ("n", *POINT, "horizon")},
            **{k: float(a[k]) - float(b[k]) for k in metrics},
        }


def contrasts(rows):
    for (_,), sample in sorted(groups(rows, ["n"]).items()):
        for tag, sub in strata(sample):
            main = [r for r in sub if primary(r)]
            yield from contrast(main, tag, "direction", "direction", "against", "with")
            if tag in ("long", "short"):
                for (size, pace), arm in sorted(groups(sub, PLAN).items()):
                    if (size, pace) != PRIMARY:
                        yield from contrast(
                            arm,
                            tag,
                            f"direction_{size}_{pace}",
                            "direction",
                            "against",
                            "with",
                        )
            if tag == "all":
                yield from contrast(
                    list(direction_gaps(main)),
                    tag,
                    "direction_gap",
                    "horizon",
                    "short",
                    "long",
                    matched=False,
                )
            for (d,), part in sorted(groups(sub, ["direction"]).items()):
                for (size,), arm in sorted(groups(part, ["size"]).items()):
                    yield from contrast(
                        arm, tag, f"pace_{d}_{size}", "pace", "pause", "fixed"
                    )
                for (pace,), arm in sorted(groups(part, ["pace"]).items()):
                    yield from contrast(
                        arm, tag, f"size_{d}_{pace}", "size", "large", "small"
                    )
                m = [r for r in part if primary(r)]
                if tag in ("long", "short", "all"):
                    yield from contrast(
                        m, tag, "midpoint_" + d, "effort", "low", "high", matched=False
                    )
                if tag in ("long", "longDown", "longUp"):
                    yield from contrast(
                        m, tag, "tail_" + d, "tail", "slowed", "fast", matched=False
                    )
                if tag in ("short", "shortDown", "shortUp"):
                    yield from contrast(
                        m,
                        tag,
                        "pressure_" + d,
                        "pressure",
                        "opposed",
                        "other",
                        matched=False,
                    )
                if tag == "all":
                    yield from contrast(
                        m,
                        tag,
                        "horizon_" + d,
                        "horizon",
                        "short",
                        "long",
                        matched=False,
                    )
