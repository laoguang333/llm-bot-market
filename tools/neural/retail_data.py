"""Freeze raw main-contract trading bars and build causal rolling features."""

import hashlib
import json
import sys
import tomllib
from pathlib import Path

from prepare import duckdb, np

ROOT = Path(__file__).resolve().parents[2]
PLAN = tomllib.loads((ROOT / "docs/retail-v2-plan.toml").read_text("utf8"))
TICK = ROOT / "runs/neural-futures-v1"
SOURCE = Path("Z:/期货数据下载/snapshots") / PLAN["snapshot"] / "parquet/by_product/1m"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def features(bars, unit, *, macd=None):
    """t is the last completed minute. Each scale rolls forward by one minute."""
    out = []
    for k in (1, 5, 30):
        o, h, l, c, v = bars.T

        def agg(a, fn, k=k):
            return np.r_[
                np.zeros(k - 1),
                fn(np.lib.stride_tricks.sliding_window_view(a, k), axis=-1),
            ]

        high, low, vol = agg(h, np.max), agg(l, np.min), agg(v, np.sum)

        # Lagged values prior to warmup are never used for fitting or scoring.
        def past(a, n, k=k):
            return np.stack([np.roll(a, i * k) for i in range(n)], axis=0)

        close = past(c, 21)
        prev = close[1:]
        hi, lo = past(high, 20), past(low, 20)
        d = unit * k**0.5
        delta = close[:-1] - prev
        avgvol = past(vol, 20).mean(0)
        raw = [
            (c - np.roll(o, k - 1)) / d,
            (high - c) / d,
            (c - low) / d,
            delta[1] / d,
            delta[2] / d,
            np.log((vol + 1) / (avgvol + 1)),
        ]
        ma = close[:20].mean(0)
        sigma = close[:20].std(0)
        sigma0 = prev.std(0)
        boll = [
            (c - ma) / (2 * sigma + 0.1 * d),
            4 * sigma / d,
            (ma - prev.mean(0)) / d,
            4 * (sigma - sigma0) / d,
        ]
        if macd is None:
            tr = np.maximum(hi, prev) - np.minimum(lo, prev)
            rsi = delta[:14].sum(0) / (np.abs(delta[:14]).sum(0) + 0.01 * d)
            extra = [tr[:14].mean(0) / d, rsi]
        else:
            extra = [field / d for field in macd(c, k)]
        full = [
            *extra,
            (close[:5].mean(0) - ma) / d,
            (c - hi[1:].max(0)) / d,
            (c - lo[1:].min(0)) / d,
        ]
        out.append(np.stack(raw + boll + full, axis=1))
    return np.stack(out, axis=1).clip(-10, 10).astype("f")


def export(root, code):
    path = SOURCE / f"{code}.parquet"
    tick = TICK / f"{code}.parquet"
    ref = json.loads((ROOT / "docs/neural-futures/summary.json").read_text())[
        "products"
    ][code]["fit"]["source"]
    assert digest(tick) == ref["sha256"] and ref["snapshot"] == PLAN["snapshot"]
    with duckdb.connect(config={"threads": 3}) as q:
        d = q.execute(
            """select day,minute,contract,decision_day,segment,
            raw_open,raw_high,raw_low,raw_close,volume_source from read_parquet(?)
            where day between ? and ? order by day,minute""",
            [str(path), PLAN["first"], PLAN["last"]],
        ).fetchnumpy()
        # Use only the September training portion of the previous Tick export.
        a = q.execute(
            """select day,contract,sequence,((epoch(cast(time as time))::bigint+21600)%86400)*1000+millisecond ms,
          BidPrice1 b,AskPrice1 a,BidVolume1 bq,AskVolume1 aq,LastPrice px,Volume vol
          from read_parquet(?) where day<20261001 order by day,sequence""",
            [str(tick)],
        ).fetchnumpy()
    day = d["day"]
    assert (d["decision_day"] < day).all()
    bars = np.stack(
        [d["raw_" + key] for key in ["open", "high", "low", "close"]]
        + [d["volume_source"]],
        axis=1,
    )
    assert np.isfinite(bars).all() and (bars[:, 2] > 0).all() and (bars[:, 4] > 0).all()
    ins = day <= PLAN["train_end"]
    unit = float(np.median((bars[:, 1] - bars[:, 2])[ins]))
    x = features(bars, unit)
    breaks = (d["contract"][1:] != d["contract"][:-1]) | (
        d["segment"][1:] != d["segment"][:-1]
    )
    segment = np.cumsum(np.r_[0, breaks])
    gap = np.diff(d["minute"])
    sessions = np.cumsum(np.r_[0, (gap != 1) | (day[1:] != day[:-1]) | breaks])
    i = np.arange(630, len(day) - 30)
    i = i[(segment[i] == segment[i - 630]) & (sessions[i] == sessions[i + 30])]
    close = bars[:, 3]
    ret = np.stack(
        [(close[i + k] - close[i]) / (unit * k**0.5) for k in (1, 5, 30)], axis=1
    )
    future_range = np.lib.stride_tricks.sliding_window_view(bars[:, 1] - bars[:, 2], 5)[
        i + 1
    ].mean(1)
    y = np.column_stack([ret.clip(-4, 4), np.log1p(future_range / unit)])
    history = np.stack([(close[i] - close[i - k]) / unit for k in (1, 5, 30)], axis=1)
    np.savez(
        root / f"{code}.bars.npz",
        x=x[i],
        y=y.astype("f"),
        day=day[i],
        history=history.astype("f"),
    )
    b, s, bq, aq, px, vol = (
        a[k].astype(float) for k in ["b", "a", "bq", "aq", "px", "vol"]
    )
    dt = np.diff(a["ms"])
    good = (b > 0) & (s > b) & (s - b <= 10) & (bq > 0) & (aq > 0) & (px > 0)
    mask = (
        (a["day"][1:] == a["day"][:-1])
        & good[1:]
        & good[:-1]
        & (dt > 0)
        & (dt <= 2000)
        & (np.diff(vol) >= 0)
    )
    tx = np.stack(
        [
            (bq - aq) / (bq + aq).clip(1),
            np.clip(s - b, 1, 6) - 1,
            np.clip(2 * px - b - s, -1, 1),
        ],
        axis=1,
    )
    # Midpoint prints have no observable side. Labelling all as buys creates
    # drift when even spreads are common in the synthetic book.
    mask &= (np.diff(vol) == 0) | (2 * px[1:] != b[:-1] + s[:-1])
    ty = np.where(np.diff(vol) == 0, 1, np.where(2 * px[1:] > b[:-1] + s[:-1], 2, 0))
    np.savez(
        root / f"{code}.tick.npz",
        x=tx[:-1][mask].astype("f"),
        y=ty[mask],
        day=a["day"][:-1][mask],
    )
    meta = {
        "product": code,
        "snapshot": PLAN["snapshot"],
        "sha256": digest(path),
        "tick_sha256": ref["sha256"],
        "tick_rows": int(mask.sum()),
        "rows": len(day),
        "samples": len(i),
        "unit": unit,
        "first": int(day[0]),
        "last": int(day[-1]),
    }
    (root / f"{code}.source.json").write_text(json.dumps(meta, indent=2) + "\n", "utf8")
    print(meta, flush=True)


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir(exist_ok=True, parents=True)
    for c in PLAN["products"]:
        export(dest, c)
