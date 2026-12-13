"""Past-only close history shared by dense L1 labelling and event studies."""

import numpy as np
from macd_data import macd

LAGS = (6, 24, 52, 120)
WARM = 156


def context(close, step):
    """Interleave step phases. The last point used at row t is close[t]."""
    c = np.asarray(close, float)
    assert step > 0 and np.isfinite(c).all()
    dif, dea, hist = macd(c, step, np.zeros(len(c), dtype=int))
    result = np.zeros((len(c), 16))
    event = np.zeros(len(c), dtype=bool)
    for phase in range(min(step, len(c))):
        x = c[phase::step]
        z = result[phase::step]
        path = np.abs(np.diff(x, prepend=x[0])).cumsum()
        for j, n in enumerate(LAGS):
            z[n:, 2 * j] = x[n:] - x[:-n]
            z[n:, 2 * j + 1] = np.log1p(path[n:] - path[:-n])
        d, a, b = (v[phase::step] for v in (dif, dea, hist))
        z[:, 8], z[:, 10], z[:, 12] = d, a, b
        z[:, 11], z[:, 13] = abs(b), abs(d)
        age = 0
        side = 0
        peak = None
        run = since = 0
        for t, value in enumerate(d.tolist()):
            direction = int(value > 0) - int(value < 0)
            if direction != side or not direction:
                peak = None
                age = run = since = 0
                side = direction
            if not side:
                continue
            age += 1
            since += int(run != 0)
            # Last high of a plateau, confirmed two closes later. Reflect lows.
            # Only new swing records within one DIF sign spell count.
            if age >= 5:
                p = t - 2
                high = side * x[p]
                if (
                    high >= side * x[p - 2]
                    and high >= side * x[p - 1]
                    and high > side * x[p + 1]
                    and high > side * x[p + 2]
                    and (peak is None or high > peak[0])
                ):
                    strength = side * d[p]
                    if peak is not None:
                        run = run + 1 if strength < peak[1] else 0
                        event[phase + t * step] = True
                        since = 0
                    peak = (high, strength)
            z[t, 9] = age
            z[t, 14] = side * run
            z[t, 15] = since
    result[:, [9, 15]] = np.log1p(result[:, [9, 15]])
    return result, event
