"""Longer-horizon supervision on trading time. No future value is a model input."""

import numpy as np

HORIZONS = (3, 6, 12)
EPS = 1e-7


class Tape:
    def __init__(self):
        self.blocks = []
        self.previous = None
        self.group = 0

    def capture(self, raw, contract, day):
        # Never difference volume or displayed queues over a break. Each
        # increment is local to an uninterrupted, valid ten-second block.
        sums = raw[-1][::20, :4]
        q = np.diff(sums, axis=0)
        if contract != self.previous:
            self.group += 1
            self.previous = contract
        self.blocks.append(
            np.column_stack([q, np.full(len(q), self.group), np.full(len(q), day)])
        )

    def arrays(self):
        return np.concatenate(self.blocks)


def stationary(close, dif, dea, step, spot):
    """Counterfactual indicator changes if all subsequent closes equal today's."""
    slow = np.empty(len(close))
    for i, price in enumerate(close.tolist()):
        prev = price if i < step else slow[i - step]
        slow[i] = prev + (price - prev) * 2 / 53
    s = slow[spot] - close[spot]
    f = s + dif[spot]
    a = dea[spot]
    out = []
    for i in range(1, max(HORIZONS) + 1):
        f = f * (23 / 25)
        s = s * (51 / 53)
        d = f - s
        a = a + (d - a) * 0.2
        if i in HORIZONS:
            out.append(np.column_stack([d - dif[spot], a - dea[spot]]))
    return np.stack(out, axis=1)


def supervision(blocks, close, extra, step, spot, split):
    """All labels start at t+1. Mask each horizon at contract and train boundaries."""
    assert len(close) == len(blocks) == len(extra)
    vol = np.cumsum(blocks[:, :4], axis=0)
    series = extra[:, [8, 10]]
    flat = stationary(close, series[:, 0], series[:, 1], step, spot)
    slope = series[spot] - series[spot - step]
    change = np.zeros((len(spot), len(HORIZONS), 8), dtype="f")
    valid = np.zeros(change.shape[:2], dtype=bool)
    cross_break = np.zeros_like(valid)
    up = np.zeros(len(spot))
    down = up.copy()
    for k in range(1, max(HORIZONS) + 1):
        end = spot + k * step
        t = np.minimum(end, len(close) - 1)
        move = close[t] - close[spot]
        up = np.maximum(up, move)
        down = np.maximum(down, -move)
        if k not in HORIZONS:
            continue
        j = HORIZONS.index(k)
        ok = (
            (end < len(close))
            & (blocks[spot, 4] == blocks[t, 4])
            & ((blocks[spot, 5] < split) == (blocks[t, 5] < split))
        )
        valid[:, j] = ok
        cross_break[:, j] = ok & (blocks[spot, 5] != blocks[t, 5])
        buy, sell, bid, ask = (vol[t] - vol[spot]).T
        delta = series[t] - series[spot]
        z = np.column_stack(
            [
                (buy - sell) / np.maximum(1, buy + sell),
                (bid - ask) / np.maximum(1, bid + ask),
                up,
                down,
                delta,
                delta - flat[:, j],
            ]
        )
        z[np.abs(z) < EPS] = 0.0
        change[ok, j] = z[ok]
    # 'flat' and 'slope' are evaluation controls only.
    return {
        "future": change,
        "valid": valid,
        "flat": flat.astype("f"),
        "slope": slope.astype("f"),
        "next_day": cross_break,
    }
