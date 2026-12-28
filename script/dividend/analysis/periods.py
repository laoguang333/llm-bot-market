"""Completed five-stock candles for research and replay, in original tick time."""

from dataclasses import dataclass

import numpy as np

DEFAULT_PERIODS = (10, 60, 360)
MACD_PRESETS = ((24, 52, 9), (12, 26, 9))
# The same column order is used by the offline renderer. Prices are integer cents.
FLOWS = ("net_rotation", "net_fund_tide", "net_fund_north", "net_fund_south")
COLUMNS = ("end_tick", "open", "high", "low", "close", "volume", "trades", *FLOWS)


@dataclass(frozen=True)
class Calendar:
    """A zero period means continuous trading with no daily close."""

    period: int
    opened: int
    base: int = 5

    @classmethod
    def from_summary(cls, summary):
        settings = (summary.get("activity") or {}).get("settings") or {}
        # Rust omits the optional sessions object for continuous activity.
        if "sessions" not in settings and "mode" not in settings:
            raise ValueError("本局未记录交易日历，无法判定每日收线时刻")
        session = settings.get("sessions")
        period = session["period"] if session else 0
        opened = period - session["closed"] if session else 0
        base = summary.get("storage", {}).get("bar_ticks") or 5
        return cls(period, opened, base)

    def __post_init__(self):
        if (
            self.base <= 0
            or not (self.period == self.opened == 0 or 0 < self.opened <= self.period)
            or self.period % self.base
            or self.opened % self.base
        ):
            raise ValueError(f"交易日历与原局行情宽度不匹配 {self}")

    def last_open(self, tick):
        if self.period:
            start, t = divmod(tick, self.period)
            return start * self.period + min(t, self.opened - 1)
        return tick

    def shift(self, tick, steps):
        """Step in open time, skipping every scheduled break."""
        if not self.period:
            return tick + steps
        day, offset = divmod(tick, self.period)
        day, offset = divmod(day * self.opened + offset + steps, self.opened)
        return day * self.period + offset

    @property
    def widths(self):
        options = (*DEFAULT_PERIODS, self.base, self.opened)
        return tuple(dict.fromkeys(w for w in options if w and not w % self.base))


def candles(rows, calendar, width, through):
    """Group a tick-sorted COLUMNS array, keeping actual closes and net shares.

    Empty slots do not move interval boundaries. A scheduled short final
    interval closes at the bell. An unplanned run cutoff never closes a bar.
    """
    if width <= 0 or width % calendar.base:
        raise ValueError(f"{width} tick 无法由 {calendar.base} tick 的行情精确聚合")
    if not len(rows):
        return np.empty((0, len(COLUMNS)), dtype=np.int64)
    rows = np.asarray(rows, dtype=np.int64)
    t = rows[:, 0]
    phase = t % calendar.period if calendar.period else t
    end = (phase // width + 1) * width - 1
    valid = (rows[:, 5] > 0) & ((phase + 1) % calendar.base == 0)
    if calendar.period:
        end = np.minimum(end, calendar.opened - 1)
        valid &= phase < calendar.opened
    end += t - phase
    valid &= end <= through
    rows, end = rows[valid], end[valid]
    if not len(rows):
        return rows
    if width == calendar.base:
        return rows
    first = np.r_[0, np.flatnonzero(np.diff(end)) + 1]
    last = np.r_[first[1:], len(rows)] - 1
    result = np.empty((len(first), rows.shape[1]), dtype=np.int64)
    result[:, 0] = end[first]
    result[:, 1] = rows[first, 1]
    result[:, 2] = np.maximum.reduceat(rows[:, 2], first)
    result[:, 3] = np.minimum.reduceat(rows[:, 3], first)
    result[:, 4] = rows[last, 4]
    result[:, 5:] = np.add.reduceat(rows[:, 5:], first, axis=0)
    return result


def series(rows, calendar, through, widths=DEFAULT_PERIODS):
    """Shared defaults for new studies. The storage width is not a display preset."""
    return {w: candles(rows, calendar, w, through) for w in widths}


def macd(closes, fast=24, slow=52, signal=9):
    """All values are in the input price unit. Seed each EMA with its first close."""

    def ema(x, period):
        out = np.empty(len(x))
        if not len(x):
            return out
        out[0] = x[0]
        k = 2 / (period + 1)
        for i in range(1, len(x)):
            out[i] = out[i - 1] + k * (x[i] - out[i - 1])
        return out

    dif = ema(closes, fast) - ema(closes, slow)
    dea = ema(dif, signal)
    return dif, dea, 2 * (dif - dea)
