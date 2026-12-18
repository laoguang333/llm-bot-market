"""Four-role order budgets. Pure numpy counterparts to the simulation decoder."""

import numpy as np

FLIP = np.array([1, -1, 1, -1], dtype="f")
MODES = ("recent", "ohlcv", "no_volume", "full")
BUCKETS, POOL = 4, 128


def mask(mode):
    enabled = np.ones(176, dtype=bool)
    if mode == "recent":
        enabled[60:] = False
    if mode == "ohlcv":
        enabled[:160].reshape(-1, 10)[:, [4, 6, 7, 8, 9]] = False
        enabled[-8:] = False
    if mode == "no_volume":
        enabled[3:160:10] = False
    return enabled


def budgets(p):
    return p[:, :16].reshape(-1, 4, 4).sum(1)


def encode(amount):
    pairs = amount.reshape(-1, 2, 2)
    total = pairs.sum(2)
    skew = (pairs[:, :, 0] - pairs[:, :, 1]) / np.maximum(1, total)
    return np.stack([np.log1p(total), skew], 2).reshape(-1, 4)


def decode(y, cap):
    """Nearest lot. Buy and sell sum to the rounded gross, even for one-lot plans."""
    n = np.floor(np.expm1(np.clip(y[..., ::2], 0, np.log1p(cap))) + 0.5).astype("i8")
    b = np.floor(n * (1 + np.clip(y[..., 1::2], -1, 1)) * 0.5 + 0.5).astype("i8")
    return np.stack([b, n - b], -1).reshape(y.shape)
