"""V4 price-only centre-to-centre comparison, before any intervention.

Keep the archived Chan study's pivot, centre and ranking conventions.
Only confirmed fractals and indicators through the endpoint are observed.
"""

from collections import deque

import numpy as np

from script.dividend.analysis.macd import macd, snapshots
from script.dividend.analysis.macd_tape import candles


def zone(z):
    low, high = max(z[1], z[3]), min(z[0], z[2])
    if high <= low or any(z[j] < low or z[j + 1] > high for j in range(4, len(z), 2)):
        return None
    return min(z), low, high, max(z)


def structures(x):
    # Orient the last attack upwards, preferred lengths from the previous study.
    if x[-1] <= x[-3]:
        return {}
    out = {}
    for exit_len in (1, 3, 5, 7):
        c = len(x) - 1 - exit_len
        if c < 4 or x[-1] <= max(x[c:-1]):
            continue
        for link in (1, 3):
            if link > exit_len:
                continue
            for width in (7, 5, 3):
                b = c - width
                a = b - link
                if a < 0:
                    continue
                second = zone(x[b : c + 1])
                if not second or x[-1] <= second[3] or x[a] >= second[1]:
                    continue
                if exit_len > 1 and min(x[c + 1 :]) <= second[2]:
                    continue
                if link > 1 and x[b] <= max(x[a:b]):
                    continue
                if link == 1:
                    out.setdefault("one", (a, b, c, None, second, None))
                kind = "held" if exit_len > 1 else "direct"
                if kind in out:
                    continue
                for first_len in (7, 5, 3):
                    i = a - first_len
                    if i < 1:
                        continue
                    first = zone(x[i : a + 1])
                    if not first or first[3] >= second[0] or x[i - 1] >= first[1]:
                        continue
                    if link > 1 and min(x[a + 1 : b]) <= first[2]:
                        continue
                    out[kind] = (a, b, c, i, second, first)
                    break
    return out


def chan(raw, width):
    x, ends = candles(raw, width)
    _, _, hist = macd(x[:, 3], 12, 26)
    power = {d: np.r_[0.0, np.cumsum(np.maximum(d * hist, 0))] for d in (-1, 1)}
    high = {1: x[:, 1], -1: -x[:, 2]}
    low = {1: x[:, 2], -1: -x[:, 1]}
    points = deque(maxlen=26)
    last = 0
    used = set()
    seen = set()
    for n, pts in snapshots(x):
        if not points:
            points.extend(pts)
        elif last == n:
            points[-1] = pts[-1]
        else:
            points.append(pts[-1])
        last = n
        tip = points[-1]
        d = tip.side
        px = [p.high if p.side == 1 else p.low for p in points]
        for k, (a, b, c, i, B, A) in structures([v * d for v in px]).items():
            if (n, k) in seen:
                continue
            start, entry, exit_, end = (points[h].row for h in (a, b, c, -1))
            if start < 35 or high[d][start:end].max() > px[-1] * d:
                continue
            outer = high[d][entry : exit_ + 1].max()
            if outer >= px[-1] * d:
                continue
            if A:
                top = high[d][points[i].row : start + 1].max()
                if top >= low[d][entry : exit_ + 1].min():
                    continue
                if k == "held" and low[d][points[c + 1].row : end + 1].min() <= B[2]:
                    continue
            seen.add((n, k))
            group = (d, k, entry)
            if group in used:
                continue
            used.add(group)
            series = power[d]
            before = series[entry + 1] - series[start + 1]
            after = series[end + 1] - series[exit_ + 1]
            weak = -1 if min(before, after) <= 1e-8 else int(after < before - 1e-8)
            yield {
                "at_index": int(ends[tip.at]),
                "width": width,
                "kind": k,
                "side": int(d),
                "weak": weak,
                "enter_area": float(before),
                "exit_area": float(after),
                "edge": int(outer * d),
                "peak": int(px[-1]),
            }
