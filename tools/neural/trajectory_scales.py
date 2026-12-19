"""Open-to-close changes at all four clocks. Never stitch seeds or quote sessions."""

import numpy as np
from retrieval_book import CLOCKS, SPLIT


def projected(rows):
    """Plan anchors give every 10s close, including the non-trading intervals."""
    opens = [p[2] for r in rows for p in r["plans"]["starts"] if p[0] == 0]
    ticks = np.asarray([*opens, rows[-1]["bar"][3]], dtype="i8")
    bars = np.asarray([r["bar"] for r in rows])
    assert len(ticks) == 6 * len(rows) + 1
    assert np.array_equal(ticks[:-1:6], bars[:, 0])
    assert np.array_equal(ticks[6::6], bars[:, 3])
    assert all((len(ticks) - 1) % (h // 20) == 0 for h, _ in CLOCKS)
    return ticks


def changes(delta, consecutive):
    """Pair proportions use all adjacent pairs. A zero body has no direction."""
    d = np.asarray(delta, dtype="i8")
    mask = np.asarray(consecutive, dtype=bool)
    assert mask.shape == (len(d) - 1,) and mask.any()
    a, b = d[:-1][mask], d[1:][mask]
    kept = ((a > 0) & (b > 0)) | ((a < 0) & (b < 0))
    opposite = ((a > 0) & (b < 0)) | ((a < 0) & (b > 0))
    ax = a - a.mean()
    bx = b - b.mean()
    divisor = np.linalg.norm(ax) * np.linalg.norm(bx)
    return {
        "n": len(d),
        "pairs": len(a),
        "mean": float(abs(d).mean()),
        "p95": float(np.quantile(abs(d), 0.95)),
        "flat": float((d == 0).mean()),
        "same": float(kept.mean()),
        "opposite": float(opposite.mean()),
        "correlation": float(np.dot(ax, bx) / divisor) if divisor else None,
    }


def simulated(paths):
    ticks = np.stack(paths)
    result = []
    for h, _ in CLOCKS:
        move = np.diff(ticks[:, :: (h // 20)], axis=1)
        mask = np.ones(move.shape, dtype=bool)
        mask[:, -1] = False
        result.append(changes(move.ravel(), mask.ravel()[:-1]))
    return result


def observed(cache, code):
    result = []
    for h, _ in CLOCKS:
        with np.load(cache / f"{code}-{h}.npz") as table:
            rows = table["rows"]
        rows = rows[rows[:, 0] >= SPLIT]
        # Same sampled segment, same contract, no skipped half-second.
        mask = (np.diff(rows[:, 9]) == 0) & (np.diff(rows[:, 10]) == h)
        assert np.array_equal(rows[1:, :2][mask], rows[:-1, :2][mask])
        assert np.array_equal(rows[1:, 3][mask], rows[:-1, 6][mask])
        result.append(changes(rows[:, 6] - rows[:, 3], mask))
    return result


def summarize(by_code):
    total = []
    for rows in zip(*by_code.values(), strict=True):
        item = {}
        for key in rows[0]:
            values = [r[key] for r in rows]
            if key in ("n", "pairs"):
                item[key] = sum(values)
            else:
                item[key] = None if None in values else float(np.mean(values))
        total.append(item)
    return {"all": total, **by_code}
