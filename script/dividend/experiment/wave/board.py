"""Adapt matched trial tapes to the replay workbench without replaying the market."""

import numpy as np

from script.dividend.analysis.periods import DEFAULT_PERIODS, Calendar, candles
from script.dividend.replay.workbench import encode_chunk, pack_series

CLOCK = Calendar(1200, 1080, 10)


def from_prints(tape, at=None):
    """Ten-tick OHLCV. A trial's ages count only open ticks, starting at one."""
    if not len(tape):
        raise ValueError("empty trade tape")
    t, px, qty = tape[:, :3].T
    if at is not None:
        if at % 10 != 9 or at % 1200 >= 1080 or t[0] <= 0:
            raise ValueError("misaligned branch")
        n = at // 1200 * 1080 + at % 1200 + t
        t = n // 1080 * 1200 + n % 1080
    if np.any(np.diff(t) < 0) or np.any(t % 1200 >= 1080):
        raise ValueError("unordered or closed tape")
    ends = t // 10 * 10 + 9
    i = np.r_[0, np.flatnonzero(np.diff(ends)) + 1]
    j = np.r_[i[1:], len(t)] - 1
    rows = np.zeros((len(i), 11), dtype=np.int64)
    rows[:, 0] = ends[i]
    rows[:, 1] = px[i]
    rows[:, 2] = np.maximum.reduceat(px, i)
    rows[:, 3] = np.minimum.reduceat(px, i)
    rows[:, 4] = px[j]
    rows[:, 5] = np.add.reduceat(abs(qty), i)
    rows[:, 6] = j - i + 1
    # No strategy labels on this tape. Omit flow columns on export.
    return rows


def packed(rows, first):
    # Both presets and MA are warmed on the entire prefix before clipping.
    # Column-oriented payload, at the precision shown by the workbench.
    visible = pack_series(rows, first)["rows"]
    if not visible:
        return []
    cols = list(zip(*visible, strict=True))
    return cols[:7] + [
        [None if v is None else round(v * 100) for v in col] for col in cols[11:]
    ]


class Board:
    def __init__(self):
        self.refs = {}
        self.chunks = {}

    def add(self, seed, a, source, tape, wait):
        at, stock, price = a["case"]
        key = f"{seed}-{stock}"
        if key not in self.refs:
            base = from_prints(source)
            self.refs[key] = base
            self.chunks[key] = encode_chunk(
                {
                    w: packed(candles(base, CLOCK, w, int(base[-1, 0])), 0)
                    for w in DEFAULT_PERIODS
                },
                level=3,
            )
        base = self.refs[key]
        idx = int(np.searchsorted(base[:, 0], at, side="right"))
        if not idx or base[idx - 1, 4] != price or base[idx - 1, 0] != at:
            raise ValueError("reference close")
        length = wait + 300
        end = CLOCK.shift(at, length)
        branch = from_prints(tape, at)
        ref = base[idx : np.searchsorted(base[:, 0], end, side="right")]
        if not np.array_equal(branch[:, 0], ref[:, 0]):
            raise ValueError(f"unequal traded intervals: {key} {at}")
        if a["arm"][0] == 0:
            if not np.array_equal(branch, ref):
                raise ValueError("control candle mismatch")
            return
        combined = np.concatenate((base[:idx], branch))
        self.chunks[f"{key}-{at}-{a['arm'][0]}-{a['arm'][1]}"] = encode_chunk(
            {
                w: packed(candles(combined, CLOCK, w, end), at + 1)
                for w in DEFAULT_PERIODS
            },
            level=3,
        )
