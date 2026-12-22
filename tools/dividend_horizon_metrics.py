"""Time ordering and attribution in long dividend-lab markets.

Classifications describe completed paths. Only the 20-tick VWAP (cents)
enters the pattern definitions, never the MACD display or a strategy.
"""

from __future__ import annotations

import numpy as np
from dividend_pressure_metrics import (
    MAIN,
    accelerating,
    confirm,
    prices,
    sustained,
    time_at,
)

STAGE = 250  # 5,000 ticks
WINDOW = 50  # 1,000 ticks
KINDS = ("box", "up", "down", "crest", "trough", "other")
DRAWS = 256


def classify(series, percent=6):
    """One 1,000-tick path, including its initial price. Vectorized on leading axes."""
    if series.shape[-1] != WINDOW + 1 or not np.all(series > 0):
        raise ValueError("positive VWAP required for all 50 moves")
    start, end = series[..., 0], series[..., -1]
    high, low = series.max(axis=-1), series.min(axis=-1)
    # Each side of a reversal must independently clear the same threshold.
    crest = np.minimum(high / start - 1, 1 - end / high)
    trough = np.minimum(1 - low / start, end / low - 1)
    pieces = series[..., ::10]
    legs = pieces[..., 1:] / pieces[..., :-1] - 1
    up = (end / start >= 1 + percent / 100) & ((legs >= 0.005).sum(axis=-1) >= 3)
    down = (end / start <= 1 - percent / 100) & ((legs <= -0.005).sum(axis=-1) >= 3)
    return np.select(
        [
            high / low <= 1.04,
            (crest >= percent / 100) & (crest >= trough),
            trough >= percent / 100,
            up,
            down,
        ],
        [0, 3, 4, 1, 2],
        default=5,
    )


def blocks(path):
    """Split along the last axis. Share only the boundary price."""
    if path.shape[-1] != STAGE + 1:
        raise ValueError("each stage needs 250 moves")
    return np.stack(
        [path[..., i : i + WINDOW + 1] for i in range(0, STAGE, WINDOW)], axis=-2
    )


def reordered(path, size, seed, draws=DRAWS):
    """Preserve synchronous returns, the endpoints and each intact short block.

    One permutation per draw applies to *all* stocks of the same market.
    """
    if size <= 0 or STAGE % size:
        raise ValueError("block must divide stage")
    rng = np.random.default_rng(seed)
    logs = np.diff(np.log(path), axis=-1)
    starts = np.argsort(rng.random((draws, STAGE // size)), axis=1) * size
    order = (starts[..., None] + np.arange(size)).reshape(draws, STAGE)
    changes = np.take(logs, order, axis=-1).transpose(1, 0, 2)
    init = np.broadcast_to(path[None, :, :1], (draws, len(path), 1))
    out = np.concatenate((init, init * np.exp(changes.cumsum(axis=-1))), axis=-1)
    np.testing.assert_allclose(
        out[:, :, -1], np.broadcast_to(path[:, -1], (draws, len(path))), rtol=1e-10
    )
    return out


def overview(paths, percent):
    """(replicates, stocks, 251 prices) -> one row per replicate."""
    x = blocks(paths)
    kinds = classify(x, percent)
    absolute = np.abs(np.log(x[..., -1] / x[..., 0]))
    result = {name: (kinds == i).sum(axis=(1, 2)) for i, name in enumerate(KINDS)}
    result["abs_log_move"] = absolute.mean(axis=(1, 2)) * 100
    result["turn"] = result["crest"] + result["trough"]
    result["trend"] = result["up"] + result["down"]
    result["wide"] = (100 * (x.max(axis=-1) / x.min(axis=-1) - 1) >= 10).sum(
        axis=(1, 2)
    )
    result["typical_range"] = np.median(
        100 * (x.max(axis=-1) / x.min(axis=-1) - 1), axis=(1, 2)
    )
    return result


def compare_order(paths, seed, stage, draws=DRAWS):
    """Return sums over 45 windows per market. The S5 outlier stays separate."""
    for size in (0, 1, 5):
        values = (
            paths[None]
            if not size
            else reordered(paths, size, [seed, stage, size], draws)
        )
        for threshold in (4, 6, 8):
            obs = overview(values, threshold)
            yield dict(
                seed=seed,
                stage=stage,
                chunk=20 * size,
                threshold=threshold,
                **{key: float(arr.mean()) for key, arr in obs.items()},
            )


def safe_corr(a, b):
    a, b = np.asarray(a), np.asarray(b)
    if len(a) < 2 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def phase_stats(prices, centers):
    """Endpoint changes over non-overlapping 100 and 500 tick intervals."""
    out = {}
    for width in (5, 25):
        p = prices[::width]
        moves = 100 * (p[1:] / p[:-1] - 1)
        delta = np.diff(centers[::width])
        # Indices are shared by the two arrays. Never compare price to payout levels.
        key = str(20 * width)
        large = np.abs(moves) >= 5
        out["corr" + key] = safe_corr(moves, delta)
        out["move" + key] = int(large.sum())
        out["opposite" + key] = int(((moves * delta < 0) & large).sum())
        out["flat_center" + key] = int(((delta == 0) & large).sum())
    return out


def label_a(bars, pressure, seed, stock):
    """Use the previous study's high-A rule. De-duplicate peaks within 240 ticks."""
    p = prices(bars)
    shifted = []
    for offset in (1, 2, 3):
        q = prices(bars[offset:])
        shifted.append(
            [
                time_at(k) + offset * 5
                for k in range(12, len(q) - MAIN.horizon)
                if confirm(q, k) is not None
            ]
        )
    found = []
    for i in range(12, len(p) - MAIN.horizon):
        j = confirm(p, i)
        if j is None or found and i - found[-1]["index"] < 12:
            continue
        tick = time_at(i)
        pre = pressure[(i - 2) * 4 : (i + 1) * 4]
        post = pressure[(i + 1) * 4 : (i + 3) * 4]
        vpre = sum(r["volume"] for r in bars[(i - 2) * 4 : (i + 1) * 4])
        vpost = sum(r["volume"] for r in bars[(i + 1) * 4 : (i + 3) * 4])
        end = i + 1 + int(np.argmin(p[i + 1 : i + 6]))
        matches = 1 + sum(any(abs(tick - t) <= 20 for t in group) for group in shifted)
        found.append(
            {
                "seed": seed,
                "stock": stock,
                "stage": i // STAGE + 1,
                "index": i,
                "peak": tick,
                "confirm": time_at(j),
                "low_tick": time_at(end),
                "grids": matches,
                "lead": int(sustained(p, i)),
                "strict": int(sustained(p, i) and min(p[i + 1 : i + 3]) <= p[i - 3]),
                "price_pre": p[i - 3] / 100,
                "price_peak": p[i] / 100,
                "price_low": p[end] / 100,
                "advance": 100 * (p[i - 3] / p[i - 12] - 1),
                "surge": 100 * (p[i] / p[i - 3] - 1),
                "fall40": 100 * (p[i + 2] / p[i] - 1),
                "fall100": 100 * (p[end] / p[i] - 1),
                "before_volume": vpre,
                "after_volume": vpost,
                "bought": sum(r["chase_filled"] + r["chase_passive"] for r in pre),
                "sold": sum(r["sprint_filled"] for r in post),
                "sold_active": sum(r["volume"] for r in bars[(i + 1) * 4 : (i + 3) * 4])
                - sum(r["buy_taker"] for r in post),
                "income_net": sum(
                    sum(r["net_slots"][:4]) for r in bars[(i + 1) * 4 : (i + 3) * 4]
                ),
                "center_change": bars[(i + 3) * 4 - 1]["mean_center"]
                - bars[(i - 2) * 4 - 1]["mean_center"],
            }
        )
    return found


def prospective(bars, pressure, seed, stock):
    """First observable acceleration after a cooldown, including failed reversals.

    No future data in the trigger. The high-A label has an ex-post condition and
    therefore cannot be used alone to judge what usually follows a surge.
    """
    p = prices(bars)
    last = -1000
    out = []
    for i in range(12, len(p) - 5):
        if i - last < 12 or not accelerating(p, i):
            continue
        last = i
        pre = pressure[(i - 2) * 4 : (i + 1) * 4]
        post = pressure[(i + 1) * 4 : (i + 3) * 4]
        future = p[i + 1 : i + 6]
        out.append(
            {
                "seed": seed,
                "stock": stock,
                "stage": i // STAGE + 1,
                "tick": time_at(i),
                "surge": 100 * (p[i] / p[i - 3] - 1),
                "ret40": 100 * (p[i + 2] / p[i] - 1),
                "ret100": 100 * (future[-1] / p[i] - 1),
                "min100": 100 * (min(future) / p[i] - 1),
                "max100": 100 * (max(future) / p[i] - 1),
                "roundtrip": int(min(future) <= p[i - 3]),
                "continued": int(max(future) >= 1.04 * p[i]),
                "bought": sum(r["chase_filled"] + r["chase_passive"] for r in pre),
                "before_volume": sum(
                    r["volume"] for r in bars[(i - 2) * 4 : (i + 1) * 4]
                ),
                "sold": sum(r["sprint_filled"] for r in post),
            }
        )
    return out
