"""Read the sealed 5-tick OHLCV tape for the V4 divergence study.

This module runs only on completed matches. No changes to trading or audit paths.
"""

import hashlib
import mmap
import re

import numpy as np

if __package__:
    from .dividend_five_check import FUND_NAMES, read, require
else:
    from dividend_five_check import FUND_NAMES, read, require


DAY, OPEN, BAR = 1200, 960, 5
NAMES = tuple(f"S{i}" for i in range(1, 6))
# Each row is O, H, L, C in cents, volume, and net bought by the three desks.
ROW = re.compile(
    rb'\{"end":(\d+),"open":(null|\d+),"high":(null|\d+),"low":(null|\d+),'
    rb'"close":(null|\d+),"trades":(\d+),"volume":(\d+),[^{}]*\}'
)
NET = re.compile(rb'"net_funds":\[(-?\d+),(-?\d+),(-?\d+)\]')


def tick(i):
    """End tick of a five-tick candle indexed in open-market time."""
    day, j = divmod(int(i), OPEN // BAR)
    return day * DAY + (j + 1) * BAR - 1


def read_tape(folder):
    """Load the archived price stream and check the official day ledgers."""
    hashes = read(folder.parent / "verification.json")["fingerprints"]
    for name in ("summary", "sessions", "fund_days", "bars"):
        path = folder / f"{name}.json"
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        require(digest == hashes[f"runs/dividend-lab/intent/official/{path.name}"], name)
    return read_match(folder, 569999045)


def read_match(folder, seed):
    """Read a single V4 match and verify fills and day ledgers against its own seed."""
    summary = read(folder / "summary.json")
    daily = read(folder / "sessions.json")
    receipts = read(folder / "fund_days.json")
    require(summary["seed"] == seed and summary["ticks"] == 500 * DAY, "V4")
    require(tuple(summary["funds"]["flow_order"]) == FUND_NAMES, "desk order")
    require(summary["funds"]["exit_open_ticks"] == 5 * OPEN, "exit")
    require((daily["period"], daily["closed"]) == (DAY, DAY - OPEN), "clock")
    require(tuple(daily["stocks"]) == NAMES, "names")
    n = summary["ticks"] // BAR
    a = np.zeros((len(NAMES), n, 8), np.int64)
    count = trades = 0
    with (folder / "bars.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as mm:
        require(mm[:55].startswith(b'{"stocks":["S1","S2","S3","S4","S5"],"width":5,'), "tape")
        for m in ROW.finditer(mm):
            s, i = divmod(count, n)
            require(int(m[1]) == (i + 1) * BAR - 1, "bar order")
            if m[2] != b"null":
                a[s, i, :5] = m[2], m[3], m[4], m[5], m[7]
                trades += int(m[6])
            else:
                require(m[6] == m[7] == b"0", "empty bar")
            flow = NET.search(mm, m.start(), m.end())
            if flow:
                a[s, i, 5:] = flow.groups()
                require(a[s, i, 4] > 0, "missing fills")
            count += 1
    require(count == len(NAMES) * n and trades == summary["trades"], "coverage")
    a = a.reshape(len(NAMES), 500, DAY // BAR, 8)
    require(not a[:, :, OPEN // BAR:].any(), "pause")
    for i, name in enumerate(FUND_NAMES):
        net = [[r["buy_qty"] - r["sell_qty"] for r in day] for day in receipts[name]]
        require(np.array_equal(a[:, :, :, 5 + i].sum(2).T, net), name)
    for s, series in enumerate(daily["bars"]):
        for k, day in enumerate(series):
            x = a[s, k]
            x = x[x[:, 4] > 0]
            actual = x[0, 0], x[:, 1].max(), x[:, 2].min(), x[-1, 3], x[:, 4].sum()
            require(actual == tuple(day[f] for f in ("open", "high", "low", "close", "volume")), "OHLCV")
    return a[:, :, :OPEN // BAR].reshape(len(NAMES), -1, 8)


def candles(raw, width):
    """Group within the session. Skip empty groups, retaining real clock offsets."""
    require(width % BAR == 0 and OPEN % width == 0, "bar width")
    step = width // BAR
    a = raw[:len(raw) // step * step].reshape(-1, step, 8)
    end = np.arange(step - 1, len(raw), step)
    valid = a[:, :, 4] > 0
    rows = np.flatnonzero(valid.any(axis=1))
    x, valid = a[rows], valid[rows]
    ix = np.arange(len(rows))
    result = x.sum(axis=1)
    result[:, 0] = x[ix, valid.argmax(1), 0]
    result[:, 1] = x[:, :, 1].max(1)
    result[:, 2] = np.where(valid, x[:, :, 2], 2**30).min(1)
    result[:, 3] = x[ix, step - 1 - valid[:, ::-1].argmax(1), 3]
    return result, end[rows]
