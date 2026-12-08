"""v5 closed-bar data only. No L1, quote, or trade-side labels."""

import json
import sys
from pathlib import Path

from retail_data import PLAN, ROOT, SOURCE, digest, duckdb, features, np


def macd(close, step, segment):
    """Interleaved EMA streams allow a trailing k-minute bar at every minute."""
    fast = [0.0] * step
    slow = [0.0] * step
    signal = [0.0] * step
    dif = np.empty(len(close))
    dea = np.empty(len(close))
    for i, (price, key) in enumerate(
        zip(close.tolist(), segment.tolist(), strict=True)
    ):
        j = i % step
        if i < step or key != segment[i - step]:
            fast[j] = slow[j] = price
            signal[j] = 0.0
        fast[j] += (price - fast[j]) * 2 / 25
        slow[j] += (price - slow[j]) * 2 / 53
        dif[i] = fast[j] - slow[j]
        signal[j] += (fast[j] - slow[j] - signal[j]) * 2 / 10
        dea[i] = signal[j]
    return dif, dea, 2 * (dif - dea)


def export(dest, code, *, extra_targets=None):
    path = SOURCE / f"{code}.parquet"
    expected = json.loads(
        (ROOT / f"models/retail-v2/{code}.fit.json").read_text("utf8")
    )["data"]
    assert (
        digest(path) == expected["sha256"] and expected["snapshot"] == PLAN["snapshot"]
    )
    with duckdb.connect(config={"threads": 3}) as q:
        d = q.execute(
            """select day,minute,decision_day,segment,contract,
            raw_open,raw_high,raw_low,raw_close,volume_source from read_parquet(?)
            where day between ? and ? order by day,minute""",
            [str(path), PLAN["first"], PLAN["last"]],
        ).fetchnumpy()
    day = d["day"]
    bars = np.column_stack(
        [
            d[name]
            for name in (
                "raw_open",
                "raw_high",
                "raw_low",
                "raw_close",
                "volume_source",
            )
        ]
    )
    assert (d["decision_day"] < day).all() and np.isfinite(bars).all()
    assert (bars[:, 2] > 0).all() and (bars[:, 4] > 0).all()
    changes = (d["contract"][1:] != d["contract"][:-1]) | (
        d["segment"][1:] != d["segment"][:-1]
    )
    segment = np.cumsum(np.r_[0, changes])
    sessions = np.cumsum(
        np.r_[0, changes | (np.diff(d["minute"]) != 1) | (np.diff(day) != 0)]
    )
    unit = float(np.median((bars[:, 1] - bars[:, 2])[day <= PLAN["train_end"]]))
    x = features(bars, unit, macd=lambda c, k: macd(c, k, segment))
    # Discard the first 104 slow bars after every contract change.
    warm = 104 * 30
    ix = np.arange(warm, len(day) - 30)
    ix = ix[(segment[ix] == segment[ix - warm]) & (sessions[ix] == sessions[ix + 30])]
    c = bars[:, 3]
    ret = np.column_stack([(c[ix + k] - c[ix]) / (unit * k**0.5) for k in (1, 5, 30)])
    future = np.lib.stride_tricks.sliding_window_view(bars[:, 1] - bars[:, 2], 5)[
        ix + 1
    ].mean(1)
    y = np.column_stack([ret.clip(-4, 4), np.log1p(future / unit)])
    history = np.column_stack([(c[ix] - c[ix - k]) / unit for k in (1, 5, 30)])
    assert x.shape[1:] == (3, 16)
    np.savez(
        dest / f"{code}.npz",
        day=day[ix],
        x=x[ix],
        y=y.astype("f"),
        history=history.astype("f"),
        **({"targets": extra_targets(bars,ix,unit)} if extra_targets else {}),
    )
    meta = {
        "code": code,
        "unit": unit,
        "rows": len(ix),
        "source": expected["sha256"],
        "snapshot": PLAN["snapshot"],
        "dates": [int(day[ix[0]]), int(day[ix[-1]])],
        "macd": [24, 52, 9],
    }
    (dest / f"{code}.json").write_text(json.dumps(meta, indent=2) + "\n", "utf8")
    print(code, len(ix), unit, flush=True)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(parents=True)
    for name in PLAN["products"]:
        export(root, name)
