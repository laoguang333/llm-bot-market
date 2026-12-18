"""Features on the tape of completed ten-second blocks, with separate native phases."""

import numpy as np
from memory_features import WARM, context

# Newest to oldest. Six individual candles, then progressively longer blocks.
SPANS = (1,) * 6 + (2, 2, 4, 4, 8, 8, 15, 15, 28, 28)
ATR_N = 20
WIDTH = 10 * len(SPANS) + 16


def bars(blocks, step):
    """At t the native candle ends at t. Never difference volume over a break."""
    x = np.asarray(blocks, dtype=np.float64)
    if step < 1 or x.ndim != 2 or x.shape[1] != 5 or len(x) < step:
        raise ValueError("expected a full candle of OHLCV blocks")
    o, h, l, _, v = x.T
    native = x.copy()
    r = native[step - 1 :]
    r[:, 0] = o[: len(r)]
    r[:, 1] = np.lib.stride_tricks.sliding_window_view(h, step).max(1)
    r[:, 2] = np.lib.stride_tricks.sliding_window_view(l, step).min(1)
    cum = np.r_[0.0, v.cumsum()]
    r[:, 4] = cum[step:] - cum[:-step]
    return native


def inputs(blocks, step, spot):
    """One row per last observed close. MACD and OHLCV have the same phase."""
    t = np.asarray(spot, dtype=np.int64)
    if (t < WARM * step - 1).any() or (t >= len(blocks)).any():
        raise ValueError("not enough completed native bars")
    o, h, l, c, v = bars(blocks, step).T
    extra, _ = context(c, step)
    width = h - l
    body = c - o
    location = (2 * c - h - l) / np.maximum(1, width)
    # Prefix sums for each phase, so a 30-minute sequence has no overlapping bars.
    values = np.column_stack([width, location, v, np.abs(body)])
    tail = (-len(values)) % step
    cum = np.pad(values, ((step, tail), (0, 0)))
    cum = cum.reshape(-1, step, 4).cumsum(0).reshape(-1, 4)
    atr = np.maximum(1, (cum[t + step, 0] - cum[t + step - ATR_N * step, 0]) / ATR_N)
    out = np.empty((len(t), WIDTH), np.float32)
    right = t
    for j, n in enumerate(SPANS):
        left = right - n * step
        means = (cum[right + step] - cum[left + step]) / n
        out[:, 10 * j : 10 * j + 10 : 2] = np.column_stack(
            [
                c[right] - c[left],
                means[:, 1],
                extra[right, 8],
                extra[right, 10],
                extra[right, 12],
            ]
        )
        out[:, 10 * j + 1 : 10 * j + 10 : 2] = np.column_stack(
            [
                np.log1p(means[:, 0]),
                np.log1p(means[:, 2]),
                np.log1p(means[:, 3]),
                extra[right, 13],
                extra[right, 11],
            ]
        )
        right = left
    out[:, -16:] = extra[t]
    return out, atr


def distances(atr):
    """Ticks behind the anchor. Match the positive half-up rounding in Rust."""
    total = np.rint(np.asarray(atr) * ATR_N).astype("i8")
    middle = np.maximum(1, (7 * total + 200) // 400)
    far = np.maximum(middle + 1, (total + 10) // 20)
    return middle, far
