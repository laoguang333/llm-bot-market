"""Native-bar inputs and four finite execution budgets from the frozen L1 snapshot."""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from flow_train import CODES, ROOT, SPLIT, duckdb, np, quotes

DATA = ROOT / "runs/plan-data"
# Length in half seconds, number of completed native candles.
CLOCKS = ((20, 6), (120, 5), (600, 3), (3600, 1))


def grids(t):
    ms = t["ms"].astype("i8")
    cuts = np.r_[0, 1 + np.flatnonzero(np.diff(t["seg"])), len(ms)]
    for lo, hi in pairwise(cuts):
        n = (ms[hi - 1] - ms[lo]) // 500
        if n < 140:
            continue
        clock = ms[lo] + 500 * np.arange(n + 1)
        ix = ms[lo:hi].searchsorted(clock, side="right") + lo - 1
        assert (ms[ix] <= clock).all() and (clock - ms[ix]).max() <= 2000
        yield ix


def measured(t, ix, tick, rng):
    bid, ask, price = (np.rint(t[k][ix] / tick).astype("i8") for k in ("b", "a", "px"))
    bq, aq = (t[k][ix].astype("i8") for k in ("bq", "aq"))
    vol = np.diff(t["vol"][ix]).astype("i8")
    side = np.sign(2 * price[1:] - bid[:-1] - ask[:-1])
    side = np.where(side == 0, np.sign(np.diff(price)), side)
    unknown = (side == 0) & (vol > 0)
    side[unknown] = rng.choice([-1, 1], int(unknown.sum()))
    buy, sell = vol * (side > 0), vol * (side < 0)

    def additions(px, depth, taken):
        # New visible orders at an improved price or replenishment at the
        # same price. A worse quote can just reveal an already resting queue.
        move = np.diff(px)
        at_same = np.maximum(0, depth[1:] - np.maximum(0, depth[:-1] - taken))
        return np.where(move > 0, depth[1:], np.where(move == 0, at_same, 0))

    slow_bid, slow_ask = additions(bid, bq, sell), additions(-ask, aq, buy)
    quality = np.column_stack(
        [
            buy,
            sell,
            slow_bid,
            slow_ask,
            slow_bid * bid[1:],
            slow_ask * ask[1:],
            bq[1:],
            aq[1:],
            buy > 0,
            sell > 0,
        ]
    )
    return (
        price,
        bid,
        ask,
        bq,
        aq,
        np.vstack([np.zeros(10, dtype="i8"), quality.cumsum(0)]),
    )


def samples(raw, h, n):
    px, b, a, bq, aq, sums = raw
    # Every start has n full bars of history and one complete target.
    # The dense rolling windows are training examples, never execution clocks.
    t = np.arange(h * n, len(px) - h, 20)
    if not len(t):
        return None
    starts = t[:, None] + np.arange(-n, 1) * h
    windows = np.lib.stride_tricks.sliding_window_view(px, h + 1)[starts]
    hi, lo = windows.max(2), windows.min(2)
    op, close = px[starts], px[starts + h]
    volume = (sums[starts + h, :2] - sums[starts, :2]).sum(2)
    history = np.stack(
        [
            close - op,
            np.log1p(hi - lo),
            (2 * close - hi - lo) / np.maximum(1, hi - lo),
            np.log1p(volume),
        ],
        axis=-1,
    )
    x = history[:, :-1].reshape(len(t), 4 * n)
    # The label contains quantities and relative limit offsets only. No future
    # candle, absolute trade prices, sequence of returns or order identities.
    quarters = t[:, None] + np.arange(5) * (h // 4)
    qty = np.diff(sums[quarters, :4], axis=1)
    qty[:, 0, 2] += bq[t]
    qty[:, 0, 3] += aq[t]
    u = sums[t + h] - sums[t]
    passive = qty[:, :, 2:].sum(1)
    buy_px = (u[:, 4] + bq[t] * b[t]) / passive[:, 0]
    sell_px = (u[:, 5] + aq[t] * a[t]) / passive[:, 1]
    limits = np.column_stack(
        [
            hi[:, -1] - px[t] + 1,
            px[t] - lo[:, -1] + 1,
            np.rint(buy_px - px[t]),
            np.rint(px[t] - sell_px),
        ]
    ).astype("i8")
    depth = np.maximum(1, np.rint(u[:, 6:8] / h)).astype("i8")
    # Count the half-second slots with an observed aggressive print per side.
    plans = np.column_stack([qty.reshape(len(t), 16), limits, depth, u[:, 8:10]])
    return x, plans, (t % h == 0)


def targets(p, fit):
    fast_b, fast_s, slow_b, slow_s = p[:, :16].reshape(-1, 4, 4).sum(1).T
    vol = fast_b + fast_s
    pressure = (fast_b - fast_s) / np.maximum(1, vol)
    pressure += 0.25 * (slow_b - slow_s) / (slow_b + slow_s)
    pressure += 0.30 * (p[:, 16] - p[:, 17]) / (p[:, 16] + p[:, 17])
    volume_bins = np.quantile(vol[fit], [1 / 3, 2 / 3])
    side_bins = np.quantile(np.abs(pressure[fit]), [0.2, 0.6])
    direction = np.sign(pressure) * np.searchsorted(side_bins, abs(pressure))
    y = (5 * np.searchsorted(volume_bins, vol) + 2 + direction).astype("i8")
    return y, volume_bins.tolist(), side_bins.tolist()


def prepare(db, code, dest):
    t, sha = quotes(db, code)
    spread = t["a"] - t["b"]
    tick = float(spread[(spread > 0) & (t["b"] > 0) & (t["day"] < SPLIT)].min())
    rng = np.random.default_rng(883111)
    parts = [[] for _ in CLOCKS]
    for ix in grids(t):
        raw = measured(t, ix, tick, rng)
        for out, (h, n) in zip(parts, CLOCKS, strict=True):
            rows = samples(raw, h, n)
            if rows is not None:
                x, p, sparse = rows
                out.append((x, p, sparse, np.full(len(x), t["day"][ix[0]])))
    info = []
    for group, (h, n) in zip(parts, CLOCKS, strict=True):
        x, p, sparse, day = (np.concatenate(c) for c in zip(*group, strict=True))
        fit = day < SPLIT
        y, vol_bins, side_bins = targets(p, fit)
        assert np.isfinite(x).all() and np.abs(p).max() < 10_000_000
        assert fit.any() and (sparse & ~fit).any()
        np.savez(
            dest / f"{code}-{h}.npz",
            x=x,
            y=y,
            day=day,
            sparse=sparse,
            train_plans=p[fit],
        )
        info.append(
            {
                "seconds": h // 2,
                "history": n,
                "train": int(fit.sum()),
                "test": int((~fit).sum()),
                "aligned_train": int((sparse & fit).sum()),
                "aligned_test": int((sparse & ~fit).sum()),
                "volume_bins": vol_bins,
                "pressure_bins": side_bins,
            }
        )
    meta = {"code": code, "tick": tick, "sha256": sha, "heads": info}
    (dest / f"{code}.json").write_text(json.dumps(meta, indent=2), "utf8")
    print(code, [(x["train"], x["test"], x["aligned_test"]) for x in info], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DATA)
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 3}) as connection:
        for product in CODES:
            prepare(connection, product, args.dest)
