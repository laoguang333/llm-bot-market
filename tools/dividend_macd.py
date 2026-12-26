"""Offline V4 study of two comparable price attacks and MACD (24, 52, 9).

Time and price are distinct. The second extreme is not known until a later
fractal. Classification stops at that snapshot. Outcomes start afterwards.
A three-bar overlap is a local support/resistance test, not a recursive
labelling of all Chan trends or a trading rule.
"""

import argparse
import csv
import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

if __package__:
    from .dividend_macd_tape import BAR, DAY, NAMES, OPEN, candles, read_tape, tick
else:
    from dividend_macd_tape import BAR, DAY, NAMES, OPEN, candles, read_tape, tick


def macd(closes, fast=24, slow=52):
    def ema(x, period):
        out = np.empty(len(x))
        out[0] = x[0]
        k = 2 / (period + 1)
        for i in range(1, len(x)):
            out[i] = out[i - 1] + k * (x[i] - out[i - 1])
        return out

    dif = ema(closes, fast) - ema(closes, slow)
    dea = ema(dif, 9)
    return dif, dea, 2 * (dif - dea)


@dataclass(frozen=True)
class Point:
    no: int      # index after inclusion
    row: int     # traded extreme
    at: int      # first observation of its right neighbour
    side: int    # high +1, low -1
    high: int
    low: int


def snapshots(x):
    """Same old-pen approximation as the price study, processed online."""
    bars = deque(maxlen=3)
    points = deque(maxlen=4)
    trend = n = count = 0
    for i, (op, h, l, close) in enumerate(x[:, :4].tolist()):
        if bars:
            high, low, ih, il = bars[-1]
            if (h - high) * (l - low) <= 0:
                if not trend:
                    trend = 1 if close >= x[0, 0] else -1
                if trend * (h - high) >= 0:
                    high, ih = h, i
                if trend * (l - low) >= 0:
                    low, il = l, i
                bars[-1] = high, low, ih, il
                continue
            trend = 1 if h > high else -1
        bars.append((h, l, i, i))
        n += 1
        if n < 3:
            continue
        left = bars[0][0]
        high, low, ih, il = bars[1]
        if (high - left) * (high - h) <= 0:
            continue
        d = 1 if high > h else -1
        p = Point(n - 2, ih if d == 1 else il, i, d, high, low)
        if not points:
            points.append(p)
            count += 1
            continue
        prev = points[-1]
        if d == prev.side:
            if (d == 1 and high < prev.high) or (d == -1 and low > prev.low):
                continue
            points[-1] = p
        else:
            if p.no - prev.no < 4 or min(d * (high - prev.high), d * (low - prev.low)) <= 0:
                continue
            points.append(p)
            count += 1
        if len(points) == 4:
            yield count, tuple(points)


def pairs(x):
    """Price first. At most one comparable new extreme per terminal stroke."""
    last = None
    for number, (start, first, _, second) in snapshots(x):
        i, a, b, at = start.row, first.row, second.row, second.at
        if number == last or i < 156 or at - b > 8:
            continue
        d = second.side
        peak, low = (1, 2) if d == 1 else (2, 1)
        old, new = int(x[a, peak]), int(x[b, peak])
        if d * (new - old) <= 0:
            continue
        # Actual intervening pullback, even if inclusion moved its fractal.
        r = a + 1 + int(np.argmin(d * x[a + 1:b, low]))
        pull = d * (old - int(x[r, low]))
        if d * (new - old) > pull:
            continue
        if (d * x[a:at + 1, peak]).max() > d * new:
            continue
        last = number
        yield i, a, r, b, at, d


def colour_waves(hist, a, b, at):
    """Full colour runs containing both price anchors, truncated at observation."""
    if hist[a] <= 0 or hist[b] <= 0:
        return None

    def span(k):
        left = right = k
        while left and hist[left - 1] > 0:
            left -= 1
        while right < at and hist[right + 1] > 0:
            right += 1
        return left, right

    x, y = span(a)
    u, v = span(b)
    return x, y, u, v


def prior_drop(x, start, b):
    """Pre-leg historical reference. Compare with 40 disjoint earlier spans."""
    span = b - start + 1
    if start < 40 * span:
        return None, None
    history = x[start - 40 * span:start].reshape(40, span, -1)
    # A new high must precede a low, so no within-candle ordering is assumed.
    peak = np.maximum.accumulate(history[:, :-1, 1], axis=1)
    drops = np.max(1 - history[:, 1:, 2] / peak, axis=1)
    now = 1 - x[b, 2] / x[start:b, 1].max()
    return float(now), float(np.quantile(drops, .9))


def histogram(x, h, anchors):
    """Do not split an ordinary colour tail into two supposed waves."""
    i, a, r, b, at, d = anchors
    out = dict(wave="unpaired", h1=None, h2=None, area1=None, area2=None,
               drop=None, q90=None, column=False)
    spans = colour_waves(h, a, b, at)
    if not spans:
        return out
    left, end, start, last = spans
    if left == start:
        out["wave"] = "same"
        # Condition 2 in the note concerns large sell-offs only. A red
        # plateau after an advance is never labelled as this bottom setup.
        if d > 0:
            return out
        first = left + int(np.argmax(h[left:r]))
        second = r + 1 + int(np.argmax(h[r + 1:last + 1]))
        if first < i or second <= first + 1:
            return out
        trough = first + int(np.argmin(h[first:second + 1]))
        if min(h[first], h[second]) - h[trough] < .2 * h[first]:
            return out
        out["drop"], out["q90"] = prior_drop(x, i, b)
        out["wave"] = "same_unqualified"
        if out["drop"] is None or out["drop"] <= out["q90"]:
            return out
        end, start = trough, trough + 1
        out["wave"] = "large_decline"
    else:
        if not np.any(h[end + 1:start] < 0):
            return out
        out["wave"] = "separate"
    if end <= left or last <= start:
        return out
    old = h[left:end + 1]
    new = h[start:last + 1]
    h1, h2 = float(old.max()), float(new.max())
    a1, a2 = float(old.sum()), float(new.sum())
    out.update(h1=h1, h2=h2, area1=a1, area2=a2, column=h2 <= .8 * h1 or a2 <= .8 * a1)
    return out


def line_peaks(y, i, r, at):
    """Measure DIF and DEA separately. Never use a future peak to confirm one."""
    p = i + 1 + int(np.argmax(y[i + 1:r + 1]))
    old = float(y[p])
    # Only a renewed push counts. A pair of samples on a monotone tail
    # cannot be the two peaks even if they are far apart in price time.
    z = y[p:at + 1]
    bounce = z - np.minimum.accumulate(z)
    hits = np.flatnonzero(bounce[r + 1 - p:] >= .03 * abs(old))
    if old <= 0 or not len(hits):
        return old, None
    k = r + 1 + int(hits[0])
    q = k + int(np.argmax(y[k:at + 1]))
    if y[q] <= 0 or y[p:q].min() > old * .95:
        return old, None
    return old, float(y[q])


def evidence(x, aligned, anchors):
    """Only read prices/indicators through 'at'. Positive means original direction."""
    i, a, r, b, at, d = anchors
    dif, dea, h = aligned[d]
    side_ok = min(dif[a], dif[b], dea[a], dea[b]) > 0
    result = histogram(x, h, anchors)
    f1, f2 = line_peaks(dif, i, r, at)
    e1, e2 = line_peaks(dea, i, r, at)
    lines = f2 is not None and e2 is not None and f2 <= .95 * f1 and e2 <= .95 * e1
    column = result["column"] and side_ok
    lines = lines and side_ok
    if column and lines:
        kind = 4
    elif lines:
        kind = 3
    elif column:
        kind = 2 if result["wave"] == "large_decline" else 1
    else:
        kind = 0
    result.update(side_ok=bool(side_ok), column=bool(column), dif1=f1, dif2=f2,
                  dea1=e1, dea2=e2, lines=bool(lines), kind=kind)
    return result


def signed_indicators(x):
    ind = macd(x[:, 3])
    return {1: ind, -1: tuple(-v for v in ind)}


def local_edge(x, r, b, d):
    """Last 3-candle overlap completed on the approach, before the extreme."""
    for end in range(b - 1, max(r + 1, b - 13), -1):
        z = x[end - 2:end + 1]
        lower, upper = int(z[:, 2].max()), int(z[:, 1].min())
        if lower < upper:
            edge = upper if d == 1 else lower
            if d * (int(x[b, 3]) - edge) > 0:
                return lower, upper, edge
            break
    return None


def reverse_wave(x, b, d):
    """First opposite push visible in bars 3 through 8 after the new extreme."""
    prior = x[b - 20:b]
    unit = (prior[:, 1] - prior[:, 2]).mean()
    volume = prior[:, 4].mean()
    col = 1 if d == 1 else 2
    c = x[b:b + 9, 3]
    for k in range(1, len(c)):
        if d * (x[b + k, col] - x[b, col]) > 0:
            break
        if k < 3 or d * (c[0] - c[k]) < 2 * unit:
            continue
        if 3 * np.count_nonzero(d * np.diff(c[:k + 1]) < 0) >= 2 * k:
            return b + k, float(x[b + 1:b + k + 1, 4].mean() / volume)
    return None, None


def observations(raw, name, width):
    """Observe for 8 bars. Count the next 24 from that same fixed timestamp."""
    x, times = candles(raw, width)
    signals = signed_indicators(x)
    for anchors in pairs(x):
        i, a, r, b, seen, d = anchors
        cut, end = b + 8, b + 32
        if end >= len(x) or (times[end] - times[b]) * BAR != 32 * width:
            continue
        flags = evidence(x, signals, anchors)
        if not flags["side_ok"]:
            continue
        col, opposite = (1, 2) if d == 1 else (2, 1)
        window = x[b + 1:cut + 1]
        floor = int(window[:, opposite].min() if d == 1 else window[:, opposite].max())
        zone = local_edge(x, r, b, d)
        held = None if zone is None else bool(d * (floor - zone[2]) >= 0)
        wave, volume = reverse_wave(x, b, d)
        net = int(window[:, 5:].sum())
        # A wave can start before the right-hand fractal closes. Never
        # backdate either the classification or the volume information.
        reread = {}
        if wave is not None:
            reread = evidence(x, signals, (i, a, r, b, max(wave, seen), d))
        price = int(x[cut, 3])
        after = int(x[end, 3])
        yield dict(stock=name, width=width, direction=d, prior=tick(times[a]),
                   pull=tick(times[r]), extreme=tick(times[b]), observed=tick(times[seen]),
                   checkpoint=tick(times[cut]), outcome=tick(times[end]),
                   first_price=int(x[a, col]), pull_price=int(x[r, opposite]),
                   second_price=int(x[b, col]), **flags,
                   lower=zone[0] if zone else None, upper=zone[1] if zone else None,
                   retest=floor, held=held, net_funds=net,
                   reaction=tick(times[max(wave, seen)]) if wave is not None else None,
                   wave_kind=reread.get("kind"), wave_area1=reread.get("area1"),
                   wave_area2=reread.get("area2"), volume_ratio=volume,
                   start_close=price, end_close=after,
                   continued=d * (after - price) > 0,
                   signed_bp=d * (after / price - 1) * 10000)


def describe(rows):
    if not rows:
        return {"n": 0}
    moves = [x["signed_bp"] for x in rows]
    n = len(rows)
    forward = sum(x["continued"] for x in rows)
    return dict(n=n, continued=forward, reversed=sum(y < 0 for y in moves),
                flat=sum(y == 0 for y in moves),
                fraction=forward / n, mean_bp=float(np.mean(moves)),
                median_bp=float(np.median(moves)))


def market_context(tape, rows):
    """For each test, compare the other four stocks over exactly the same clock."""
    close = tape[:, :, 3].copy()
    for s, i in zip(*np.nonzero(close == 0)):
        if i:
            close[s, i] = close[s, i - 1]

    def offset(t):
        day, phase = divmod(t, DAY)
        return (day * OPEN + phase) // BAR

    for m in rows:
        i, j, k = [offset(m[name]) for name in ("extreme", "checkpoint", "outcome")]
        s = NAMES.index(m["stock"])
        d = m["direction"]
        prior = (close[:, j] / close[:, i] - 1) * 10000
        after = (close[:, k] / close[:, j] - 1) * 10000
        m["initial_bp"] = float(prior[s])
        m["others_initial_bp"] = float(np.delete(prior, s).mean())
        m["others_bp"] = float(np.delete(after, s).mean())
        m["relative_bp"] = m["signed_bp"] * d - m["others_bp"]


def flow_check(main):
    """Separate a common move from stock-specific relative strength."""
    rows = [m for m in main if m["direction"] == 1 and m["held"]]
    result = {}
    for name, sign in (("buy", 1), ("sell", -1), ("flat", 0)):
        a = [m for m in rows if np.sign(m["net_funds"]) == sign]
        if not a:
            continue
        result[name] = dict(**describe(a),
                            beat_others=sum(m["relative_bp"] > 0 for m in a),
                            relative_mean_bp=float(np.mean([m["relative_bp"] for m in a])))
    # Balance the two flow groups within stock, first/second part of the game
    # and signs of the move in this stock and its peers during observation.
    strata = {}
    for m in rows:
        if not m["net_funds"]:
            continue
        key = (m["stock"], m["extreme"] >= 250 * DAY,
               m["initial_bp"] >= 0, m["others_initial_bp"] >= 0)
        strata.setdefault(key, [[], []])[int(m["net_funds"] < 0)].append(m)
    common = [g for g in strata.values() if all(g)]
    weights = [min(map(len, g)) for g in common]
    if weights:
        for field in ("signed_bp", "relative_bp"):
            result[f"standardized_{field}_positive"] = {
                side: float(np.average(
                    [np.mean([m[field] > 0 for m in g[i]]) for g in common], weights=weights
                ))
                for i, side in enumerate(("buy", "sell"))
            }
        result.update(strata=len(common), sum_weights=sum(weights))
    return result


def study(data):
    out = []
    # All observation windows AND subsequent outcomes end before mandatory exit.
    live = data[:, :495 * OPEN // BAR]
    for w in (5, 20, 80):
        for name, raw in zip(NAMES, live, strict=True):
            out.extend(observations(raw, name, w))
    market_context(live, out)
    return out


def report(rows):
    def types(group):
        return {i: describe([r for r in group if r["kind"] == i]) for i in range(5)}

    main = [m for m in rows if m["width"] == BAR]
    tops = [m for m in main if m["direction"] == 1]
    revisited = [m for m in main if m["kind"] == 4 and m["wave_kind"] is not None]
    return {
        "type4_at_first_reverse_wave": {
            k: sum(m["wave_kind"] == k for m in revisited) for k in range(5)
        },
        "by_period": {w: types([m for m in rows if m["width"] == w]) for w in (5, 20, 80)},
        "by_stock_5": {s: types([m for m in main if m["stock"] == s]) for s in NAMES},
        "flow_after_hold": flow_check(main),
        "tops_5": types(tops),
        "bottoms_5": types([m for m in main if m["direction"] == -1]),
        "local_zone": {
            name: describe([m for m in tops if m["held"] is flag])
            for name, flag in (("held", True), ("lost", False), ("absent", None))
        },
        "examples": [
            m for m in main if (m["stock"], m["extreme"]) in {("S1", 433964), ("S5", 511224)}
        ],
    }


def s1_extension(raw):
    """Audit the historical 47.7% snapshot. These are fixed case annotations,
    never inputs to the market-wide scan or to a trading strategy.
    """
    x, times = candles(raw, BAR)
    ticks = np.array([tick(j) for j in times])
    start, stop, leave, top, next_top = np.searchsorted(
        ticks, [432924, 433389, 433764, 433964, 434629]
    )
    result = {}
    for fast, slow in ((12, 26), (24, 52)):
        h = macd(x[:, 3], fast, slow)[2].clip(0)
        prior = float(h[start + 1:stop + 1].sum())
        area = h[leave + 1:next_top + 1].cumsum()
        crossed = int(np.flatnonzero(area >= prior)[0])
        j = leave + 1 + crossed
        result[f"{fast}_{slow}_9"] = dict(
            prior=prior, at_tip=float(area[top - leave - 1]), crossed=int(ticks[j]),
            area_at_cross=float(area[crossed]), close_at_cross=int(x[j, 3]),
            at_next_top=float(area[-1]),
        )
    outer = int(x[stop:leave + 1, 1].max())
    revisit = top + 1 + int(np.flatnonzero(x[top + 1:, 2] <= outer)[0])
    peak = top + int(np.argmax(x[top:revisit, 1]))
    result.update(prior_outer=outer, first_touch=int(ticks[revisit]),
                  highest_before_touch=int(x[peak, 1]), peak_tick=int(ticks[peak]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path("runs/dividend-lab/intent")
    parser.add_argument("--folder", type=Path, default=root / "official")
    parser.add_argument("--out", type=Path, default=root / "divergence")
    args = parser.parse_args()
    data = read_tape(args.folder)
    rows = study(data)
    summary = report(rows)
    summary["s1"] = s1_extension(data[0])
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "pairs.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print("Reviewed", len(rows), "same-period pairs.", args.out / "summary.json")


if __name__ == "__main__":
    main()
