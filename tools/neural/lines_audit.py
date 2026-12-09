"""Check same-chart disagreement and unfamiliar paths using frozen personal weights."""

import argparse
import json
from pathlib import Path

from lines_train import HEADS, HIDDEN, HORIZONS, PERIODS, SPAN, WIDTHS, lines, np


def all_heads(weights, x):
    w, b, heads = weights
    z = np.tanh(x @ w.T + b)
    logits = np.einsum("th,ach->tac", z, heads[:, :, :-1]) + heads[:, :, -1]
    p = np.exp(logits - logits.max(2, keepdims=True))
    return p / p.sum(2, keepdims=True)


def audit(data, folder, code):
    d = np.load(data / f"{code}.npz")
    close, day, seg, session = (d[k] for k in ("close", "day", "segment", "session"))
    needed = SPAN + max(PERIODS) - 1
    ix = np.arange(needed - 1, len(day) - max(HORIZONS))
    ix = ix[
        (day[ix] >= 20260701)
        & (seg[ix] == seg[ix - needed + 1])
        & (session[ix] == session[ix + max(HORIZONS)])
    ]
    sample = np.random.default_rng(94501).choice(ix, 512, replace=False)
    n = len(WIDTHS) * 2
    weights = np.fromfile(folder / f"{code}.bin", dtype="<f4").reshape(len(PERIODS), -1)
    peak = 0.0
    same_time, switching = [], []
    for group, period in zip(weights, PERIODS, strict=True):
        w, b, heads = np.split(group, [HIDDEN * n, HIDDEN * (n + 1)])
        params = w.reshape(HIDDEN, n), b, heads.reshape(HEADS, 3, HIDDEN + 1)
        x, sign = lines(close, sample, period)
        p = all_heads(params, x[sign != 0])
        difference = p[:, :, 2] - p[:, :, 0]
        away, back = difference > 0.02, difference < -0.02
        same_time.extend(((away.mean(1) >= 0.2) & (back.mean(1) >= 0.2)).tolist())
        switching.extend(((away.mean(0) >= 0.1) & (back.mean(0) >= 0.1)).tolist())
        t = np.arange(needed + 180)
        for displacement in (
            0 * t,
            (t >= needed) * 5000,
            np.maximum(t - needed, 0) * 100,
            (t >= needed) * ((t % 2) * 2 - 1) * 2000,
        ):
            at = t[needed - 1 :]
            x, sign = lines(10000 + displacement, at, period)
            p = all_heads(params, x)
            mirrored, mirror_sign = lines(100000 - 2 * displacement, at, period)
            np.testing.assert_allclose(x[sign != 0], mirrored[sign != 0], atol=1e-6)
            assert np.array_equal(-sign, mirror_sign) and np.isfinite(p).all()
            peak = max(peak, float(p.max()))
    return {
        "same_time_split": float(np.mean(same_time)),
        "switching_heads": float(np.mean(switching)),
        "non_tie_period_times": len(same_time),
        "heads": len(switching),
        "stress_peak": peak,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    result = {
        code: audit(args.data, args.models, code)
        for code in ("v", "l", "pp", "p", "bu")
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2) + "\n", "utf8")
