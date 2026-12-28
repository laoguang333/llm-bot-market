"""Completed higher-timeframe bars and the first breach of a V4 three-leg base."""

import argparse
import csv
from collections import Counter

import numpy as np

from script.dividend.analysis.episodes.bottoms import (
    AHEAD,
    END,
    PRICE,
    SESSION,
    SPLIT,
    VOLUME,
    auc,
    interval,
    load_events,
    outcome,
    predictions,
    sample,
)
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd import evidence, reverse_wave, signed_indicators
from script.dividend.analysis.macd_tape import NAMES, candles, read_tape, tick
from script.dividend.analysis.reentry import clock
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.experiment.sell.results import save_csv

WIDTHS = (30, 120)
CONTEXT = tuple(
    f"{name}{width}" for width in WIDTHS for name in ("dif", "move", "place")
)
BEFORE = tuple("pre_" + k for k in CONTEXT)
LOCAL = PRICE + VOLUME + ("target", "support")
RETEST = (
    "target",
    "support",
    "position",
    "bounce",
    "depth",
    "volume_ratio",
    "inside",
    "recovered",
)
MACD = ("ineligible", "columns", "lines", "both")
WAIT = 8


def scales(x):
    require(x.ndim == 2 and x.shape[1] == 8, "expected the eight-column V4 tape")
    out = {}
    for width in WIDTHS:
        bars, ends = candles(x, width)
        dif, _, _ = signed_indicators(bars)[1]
        out[width] = bars, ends, dif
    return out


def context(levels, t):
    result = {}
    for width, (bars, ends, dif) in levels.items():
        j = int(ends.searchsorted(t, side="right")) - 1
        require(j >= 6 and ends[j] <= t, "not enough closed higher bars")
        price = int(bars[j, 3])
        window = bars[j - 5 : j + 1]
        lo, hi = window[:, 2].min(), window[:, 1].max()
        move = price / bars[j - 6, 3] - 1
        result[f"end{width}"] = tick(ends[j])
        result[f"dif{width}"] = dif[j] / price
        result[f"move{width}"] = move
        result[f"place{width}"] = (price - lo) / max(1, hi - lo)
        result[f"state{width}"] = int(np.sign(move)) if move * dif[j] > 0 else 0
        highs = window[3:, 1].max() - window[:3, 1].max()
        lows = window[3:, 2].min() - window[:3, 2].min()
        result[f"structure{width}"] = int(np.sign(highs)) if highs * lows > 0 else 0
    return result


def first_breach(x, r):
    """The first price exit must be down. An ambiguous double exit is skipped."""
    t = r["t"]
    for k in range(t + 1, t + AHEAD + 1):
        if not x[k, 4] or x[k, 1] > r["r"]:
            return None
        if x[k, 2] < r["floor"]:
            return k
    return None


def diagnose(x, ind, r, hit, cut):
    # Last touch of the actual floor and lowest trade since the breach.
    a = r["a"] + np.flatnonzero(x[r["a"] : hit, 2] == r["floor"])[-1]
    b = hit + int(x[hit : cut + 1, 2].argmin())
    flags = {
        "old": tick(a),
        "low_at": tick(b),
        "low": int(x[b, 2]),
        "kind": -1,
        "wave": "invalid",
        "h1": "",
        "h2": "",
        "area1": "",
        "area2": "",
        "dif1": "",
        "dif2": "",
        "dea1": "",
        "dea2": "",
    }
    if b - a < 4 or b == cut or a <= r["a"]:
        return flags
    middle = a + 1 + int(x[a + 1 : b, 1].argmax())
    start = r["a"] + int(x[r["a"] : a, 1].argmax())
    if x[middle, 1] <= max(x[a, 1], x[b, 1]) or x[start, 1] <= x[a, 1]:
        return flags
    e = evidence(x, ind, (start, a, middle, b, cut, -1))
    if e["side_ok"]:
        for key in (
            "kind",
            "wave",
            "h1",
            "h2",
            "area1",
            "area2",
            "dif1",
            "dif2",
            "dea1",
            "dea2",
        ):
            flags[key] = e[key] if e[key] is not None else ""
        if flags["kind"] == 2:
            flags["kind"] = 0
        if flags["kind"] == 4 and flags["wave"] != "separate":
            flags["kind"] = 3
    else:
        flags["wave"] = "off_axis"
    return flags


def broken(x, levels, ind, r):
    hit = first_breach(x, r)
    if hit is None:
        return None
    cut = hit + WAIT
    end = cut + AHEAD
    if end >= END or r["t"] < SPLIT <= end or not x[hit : end + 1, 4].all():
        return None
    price = int(x[cut, 3])
    if price > r["r"]:
        return None
    future = outcome(r, x[cut + 1 : end + 1])
    closes = x[cut + 1 : end + 1, 3] > r["r"]
    future.update(
        close_over=int(closes.any()),
        steady=int(np.convolve(closes.astype(int), np.ones(4), "valid").max() == 4),
    )
    size = r["r"] - r["floor"]
    flags = diagnose(x, ind, r, hit, cut)
    low = clock(flags["low_at"]) // 5
    wave, vol = reverse_wave(x[: cut + 1], low, -1)
    later = cut + SESSION
    long_end = SPLIT if r["split"] == "train" else END
    late = {}
    if later < long_end:
        late = outcome(r, x[later - AHEAD + 1 : later + 1])
    return dict(
        stock=r["stock"],
        start=tick(r["a"]),
        split=r["split"],
        base=r["at"],
        at=tick(cut),
        day=cut // SESSION + 1,
        breach=tick(hit),
        floor=r["floor"],
        high=r["r"],
        close=price,
        inside=r["inside"],
        recovered=int(price >= r["floor"]),
        position=(price - r["floor"]) / size,
        depth=(r["floor"] - x[hit : cut + 1, 2].min()) / size,
        bounce=price / int(x[hit : cut + 1, 2].min()) - 1,
        volume_ratio=x[hit + 1 : cut + 1, 4].mean() / x[hit - 20 : hit, 4].mean(),
        push=int(wave is not None),
        loud=int(wave is not None and vol > 1),
        green_finished=int(
            ind[1][2][low] < 0 and (ind[1][2][low : cut + 1] >= 0).any()
        ),
        late=late.get("result", ""),
        late_median=late.get("median", ""),
        **{k: v for k, v in r.items() if k.startswith("pre_")},
        **context(levels, cut),
        **flags,
        **future,
    )


def collect(tape):
    rows = sample(tape)
    breaks = []
    for name, x in zip(NAMES, tape, strict=True):
        levels = scales(x)
        clean = x.copy()
        for j in np.flatnonzero(clean[:, 4] == 0):
            clean[j, 3] = clean[j - 1, 3]
        ind = signed_indicators(clean)
        for r in rows:
            if r["stock"] != name:
                continue
            r.update({"pre_" + k: v for k, v in context(levels, r["a"] - 1).items()})
            r.update(context(levels, r["t"]))
            r["strong_right"] = int(x[r["t"], 3] > x[r["d"] - 1, 1])
            if event := broken(x, levels, ind, r):
                breaks.append(event)
    return rows, breaks


def fit(rows, is_break):
    local = RETEST if is_break else LOCAL
    models = {"small": local, "before": local + BEFORE, "now": local + CONTEXT}
    if is_break:
        models["macd"] = local + CONTEXT + MACD
    for r in rows:
        r["target"] = r["high" if is_break else "r"] / r["close"] - 1
        r["support"] = 1 - r["floor"] / r["close"]
        if is_break:
            for k, value in zip(MACD, (-1, 1, 3, 4), strict=True):
                r[k] = int(r["kind"] == value)
    test = [r for r in rows if r["split"] == "test"]
    for target in ("up", "down"):
        train = [
            dict(r, result="up" if r["result"] == target else "range")
            for r in rows
            if r["split"] == "train"
        ]
        for model, keys in models.items():
            for r, p in zip(test, predictions(train, test, keys), strict=True):
                r[target + "_" + model] = float(p)
    return test


def combinations(rows):
    """Keep the full cross-tab so a promising subgroup is never the only one shown."""
    for split in ("train", "test"):
        subset = [r for r in rows if r["split"] == split and r["inside"] >= 0.5]
        for big in (-1, 0, 1):
            for mid in (-1, 0, 1):
                group = [
                    r
                    for r in subset
                    if r["pre_state120"] == big and r["state30"] == mid
                ]
                counts = Counter(r["result"] for r in group)
                right = Counter(r["result"] for r in group if r["strong_right"])
                yield {
                    "split": split,
                    "pre_state120": big,
                    "state30": mid,
                    "count": len(group),
                    "up": counts["up"],
                    "range": counts["range"],
                    "down": counts["down"],
                    "right_count": right.total(),
                    "right_up": right["up"],
                    "right_down": right["down"],
                }


def export():
    tape = read_tape(ROOT / "official")
    rows, breaks = collect(tape)
    base = fit(rows, False)
    later = fit(breaks, True)
    lookup = {(r["stock"], r["at"]): r for r in load_events()}
    require(
        len(base) == len(lookup)
        and all(lookup[r["stock"], r["at"]]["result"] == r["result"] for r in base),
        "base ledger",
    )
    for data, name in ((base, "context"), (later, "breach")):
        save_csv(DEST / f"bottom-{name}.csv", data)
    save_csv(DEST / "bottom-scales.csv", list(combinations(rows)))
    charts = []
    macro = []
    for stock, at in (("S3", 429344), ("S2", 415784)):
        x = tape[NAMES.index(stock)]
        r = next(r for r in later if r["stock"] == stock and r["at"] == at)
        require(r["kind"] == 4 and r["recovered"], "chart examples")
        cut = clock(at) // 5
        y, stops = candles(x, 120)
        j = int(stops.searchsorted(clock(r["pre_end120"]) // 5))
        require(tick(stops[j]) == r["pre_end120"], "macro alignment")
        for k in range(j - 23, j + 1):
            macro.append(
                {
                    "stock": stock,
                    "tick": tick(stops[k]),
                    "open": y[k, 0],
                    "high": y[k, 1],
                    "low": y[k, 2],
                    "close": y[k, 3],
                    "volume": y[k, 4],
                }
            )
        dif, dea, hist = signed_indicators(x)[1]
        for i in range(cut - 59, cut + 41):
            charts.append(
                {
                    "stock": stock,
                    "at": at,
                    "tick": tick(i),
                    "offset": (i - cut) * 5,
                    "open": x[i, 0],
                    "high": x[i, 1],
                    "low": x[i, 2],
                    "close": x[i, 3],
                    "volume": x[i, 4],
                    "dif": dif[i],
                    "dea": dea[i],
                    "hist": hist[i],
                }
            )
    save_csv(DEST / "bottom-context-bars.csv", charts)
    save_csv(DEST / "bottom-macro.csv", macro)


def load(name):
    with (DEST / f"bottom-{name}.csv").open(encoding="utf8") as stream:
        return [
            {
                k: v
                if k in ("stock", "split", "result", "late", "wave") or not v
                else float(v)
                if "." in v or "e" in v
                else int(v)
                for k, v in r.items()
            }
            for r in csv.DictReader(stream)
        ]


def rate_interval(rows, key, higher, lower, event):
    """Paired calendar block bootstrap, matching the AUC comparison."""
    weights = np.random.default_rng(569999045).multinomial(
        33, np.full(33, 1 / 33), size=1000
    )

    def rates(state):
        subset = [r for r in rows if r[key] == state]
        blocks = [(r["day"] - 331) // 5 for r in subset]
        yes = [r["result"] == event for r in subset]
        hits = np.bincount(blocks, yes, minlength=33)
        return (weights @ hits) / (weights @ np.bincount(blocks, minlength=33))

    return np.quantile(rates(higher) - rates(lower), [0.025, 0.975])


def report(rows, is_break):
    def table(key, data):
        for k in sorted({r[key] for r in data}):
            sub = [r for r in data if r[key] == k]
            print(key, k, len(sub), dict(Counter(r["result"] for r in sub)))

    dense = [r for r in rows if r["inside"] >= 0.5]
    if is_break:
        table("kind", rows)
        table("recovered", rows)
        both = [r for r in rows if r["kind"] == 4]
        table("recovered", both)
        table("pre_state120", both)
        table("green_finished", both)
        print("960 ticks", Counter(r["late"] for r in both))
        for k in (0, 4):
            z = [r for r in rows if r["kind"] == k]
            print(
                "breach",
                k,
                len(z),
                *(sum(r[v] for r in z) for v in ("over", "close_over", "steady")),
            )
    else:
        table("pre_state120", dense)
        table("pre_structure120", dense)
        table("state30", dense)
    for target in ("up", "down"):
        args = (rows, "recovered", 1, 0) if is_break else (dense, "pre_state120", 1, -1)
        print(target, "rate difference", rate_interval(*args, target).round(4))
        sub = [dict(r, result="up" if r["result"] == target else "range") for r in rows]
        for model in (
            ("small", "now", "macd") if is_break else ("small", "before", "now")
        ):
            key = target + "_" + model
            baseline = target + ("_now" if model == "macd" else "_small")
            print(key, round(auc(sub, key), 4), interval(sub, key, baseline).round(4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="rebuild from archived V4 prices"
    )
    if parser.parse_args().refresh:
        export()
    report(load("context"), False)
    report(load("breach"), True)


if __name__ == "__main__":
    main()
