"""Price volatility at several time scales over the matched S5 ramp.

Every admissible 5-tick close may be a starting point. Separate summaries
use non-overlapping intervals at each possible offset. None of the intervals
or offsets within a market are treated as independent market replications.
"""

import base64
import gzip
import json
from collections import defaultdict

import numpy as np
from dividend_cycle_dynamics import association
from dividend_cycle_effects import cohort
from dividend_cycle_prices import FIELDS
from dividend_five_check import require

WIDTHS = (5, 10, 30, 50, 100, 200, 250, 300, 400, 500, 1000, 2000, 4000)


def volatility(r):
    v = r[np.isfinite(r)]
    return float(np.std(v, ddof=1)) if len(v) >= 2 else None


def horizon(prices, size):
    """Input includes the close just before the ramp. Size is in bars."""
    require(size > 0 and len(prices) > size, "bad volatility interval")
    logs = 100 * np.log(np.where(prices > 0, prices, np.nan))
    returns = logs[size:] - logs[:-size]
    valid = np.isfinite(returns)
    r = returns[valid]
    if len(r) < 2:
        return None
    # Compare the same partition origin between 1x and 10x. A missing
    # endpoint removes that change but never shifts subsequent boundaries.
    offset = np.flatnonzero(valid) % size
    count = np.bincount(offset, minlength=size)
    groups = count >= 2
    s = np.bincount(offset, weights=r, minlength=size)
    mean = s / np.maximum(count, 1)
    sq = np.bincount(offset, weights=(r - mean[offset]) ** 2, minlength=size)
    deviations = np.full(size, np.nan)
    deviations[groups] = np.sqrt(sq[groups] / (count[groups] - 1))
    # Consecutive changes share just one endpoint. Sampling pairs at every
    # origin avoids choosing a particular initial close.
    prev, following = returns[:-size], returns[size:]
    both = np.isfinite(prev) & np.isfinite(following)
    return {
        "intervals": len(returns),
        "usable": int(valid.sum()),
        "vol_pct": volatility(r),
        "mean_abs_pct": float(np.mean(np.abs(r))),
        "min_return_pct": float(100 * np.expm1(np.min(r) / 100)),
        "max_return_pct": float(100 * np.expm1(np.max(r) / 100)),
        "down10_pct": float(
            100 * np.mean(prices[size:][valid] * 10 <= prices[:-size][valid] * 9)
        ),
        "origin_vol_pct": volatility(returns[::size]),
        "min_offset_vol_pct": float(np.min(deviations[groups]))
        if groups.any()
        else None,
        "max_offset_vol_pct": float(np.max(deviations[groups]))
        if groups.any()
        else None,
        "adjacent_pairs": int(both.sum()),
        "adjacent_corr": association(prev, following),
    }, deviations


def aligned_prices(record):
    j = record["ident"]
    view = record["view"]
    n = j["ticks"]
    begin, end = n // 10, 9 * n // 10
    a = np.asarray(
        json.loads(gzip.decompress(base64.b64decode(view["candles"]))), dtype=float
    )
    timestamps = a[:, FIELDS.index("end")]
    mask = (timestamps >= begin - 1) & (timestamps < end)
    left = int(timestamps[mask][0])
    require(
        view["width"] == 5
        and np.array_equal(timestamps[mask], np.arange(left, end, 5)),
        "ramp candle gap",
    )
    return left, a[mask, FIELDS.index("close")]


def paired_scales(records):
    pairs = defaultdict(dict)
    for r in records:
        j = r["ident"]
        if (
            j["policy"] == "baseline"
            and j["multiple"] in (1, 10)
            and r["view"]["width"] == 5
        ):
            pairs[j["learners"], j["ticks"], j["seed"]][j["multiple"]] = r
    out = []
    for (population, n, seed), pair in sorted(pairs.items()):
        if set(pair) != {1, 10} or n < 100:
            continue
        start, base = aligned_prices(pair[1])
        start_b, lifted = aligned_prices(pair[10])
        require(
            start == start_b and len(base) == len(lifted),
            "mismatched volatility windows",
        )
        for w in WIDTHS:
            size = w // 5
            if 3 * size >= len(base):
                continue
            a = horizon(base, size)
            b = horizon(lifted, size)
            if a is None or b is None:
                continue
            low, first = a
            high, second = b
            valid = np.isfinite(first) & np.isfinite(second)
            if w == 500 and n % 5000 == 0:
                for m, series in ((1, low), (10, high)):
                    old = next(
                        (
                            v["vol_500_pct"]
                            for v in pair[m]["table"]["dynamics"]
                            if v["phase"] == "ramp"
                        ),
                        None,
                    )
                    if old is not None:
                        require(
                            abs(series["origin_vol_pct"] - old) < 1e-9,
                            "500 tick volatility mismatch",
                        )
            out.append(
                {
                    "learners": population,
                    "ticks": n,
                    "seed": seed,
                    "cohort": cohort(n, seed),
                    "start_close": start,
                    "last_close": start + 5 * (len(base) - 1),
                    "width": w,
                    **{"base_" + k: v for k, v in low.items()},
                    **{"growth_" + k: v for k, v in high.items()},
                    "vol_ratio": high["vol_pct"] / low["vol_pct"]
                    if low["vol_pct"]
                    else None,
                    "matched_offsets": int(valid.sum()),
                    "offsets_higher": int(np.sum(second[valid] > first[valid])),
                    "offsets_lower": int(np.sum(second[valid] < first[valid])),
                }
            )
    return out
