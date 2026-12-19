"""Build frozen training labels and long price/volume/MACD histories from the L1 archives."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from flow_train import CODES, ROOT, SPLIT, duckdb, quotes, read_quotes
from ladder_features import SPANS, WARM, distances, inputs
from memory_data import CLOCKS, History, early_archive
from plan_data import grids, measured, samples
from retail_data import PLAN
from retail_run import windows_build_budget

DATA = ROOT / "runs/ladder-data"
# Dense starts for short clocks. Subsample correlated long-clock training labels
# only. All four trading clocks and evaluation targets use their native closes.
STRIDES = (1, 1, 3, 9)


def activity_profile(sums, start, h):
    """Volumes in 2.5, 5 or 10 second slices. No trade prices or tick sequence."""
    size = {20: 5, 120: 10, 600: 10, 3600: 20}[h]
    ix = start[:, None] + np.arange(0, h + 1, size)
    return np.diff(sums[ix, :2], axis=1).astype("i4")


def visible_layers(book, at, anchor, atr, h):
    """Allocate observed additions to the closest of three fixed prices.

    book[t] is bid, ask, both queues and two *newly visible* volumes at t.
    The queue present at the decision is counted once. Quarters retain their
    own sizes. Seeing a quote later does not tell us when it originally arrived.
    """
    middle, far = distances(atr)
    out = np.empty((len(at), 4, 3, 2), dtype=np.int64)
    for side, sign in enumerate((1, -1)):
        for lo in range(0, len(at), max(1, 800_000 // h)):
            r = slice(lo, lo + max(1, 800_000 // h))
            ix = at[r, None] + np.arange(h + 1)
            d2 = 2 * sign * (anchor[r, None] - book[ix, side])
            size = book[ix, 4 + side]
            size[:, 0] = book[at[r], 2 + side]
            for level, mask in enumerate(
                (
                    d2 < middle[r, None],
                    (d2 >= middle[r, None]) & (d2 < (middle[r] + far[r])[:, None]),
                    d2 >= (middle[r] + far[r])[:, None],
                )
            ):
                q = size * mask
                totals = q[:, 1:].reshape(len(q), 4, h // 4).sum(2)
                totals[:, 0] += q[:, 0]
                out[r, :, level, side] = totals
    return out


def capture(raw, shift, previous):
    px, b, a, bq, aq, sums = raw
    book = np.column_stack([b, a, bq, aq, np.diff(sums[:, 2:4], axis=0, prepend=0)])
    assert np.abs(book).max() < 2**31
    blocks = closed_blocks(px, sums[:, :2].sum(1), shift, previous)
    return blocks, book.astype("i4")


def closed_blocks(px, volume, shift, previous):
    ends = np.arange(20, len(px), 20)
    price = px[ends[:, None] + np.arange(-20, 1)] + shift
    # A gap belongs to the first true range after it. Never add gap volume.
    first = price[0, 0] if previous is None else previous
    op = np.r_[first, price[:-1, -1]]
    vol = np.diff(volume[::20])
    blocks = np.column_stack(
        [
            op,
            np.maximum(price.max(1), op),
            np.minimum(price.min(1), op),
            price[:, -1],
            vol,
        ]
    )
    return blocks


def prepare(db, code, dest):
    early, sha = early_archive(code)
    tick = json.loads((ROOT / "models/retail-memory/fit.json").read_text("utf8"))[code][
        "tick"
    ]
    rng = np.random.default_rng(883111)
    parts = [[] for _ in CLOCKS]
    history = History()
    blocks, books = [], []
    offset = 0
    for period in range(2):
        if period == 0:
            t = read_quotes(db, early)
            assert 20260101 <= t["day"].min() <= 20260110 and t["day"].max() == 20260831
        else:
            t, latest = quotes(db, code)
            assert t["day"].min() == 20260901 and t["day"].max() == 20261030
        for ix in grids(t):
            raw = measured(t, ix, tick, rng)
            day = int(t["day"][ix[0]])
            base = history.append(raw[0], t["contract"][ix[0]])
            bars, book = capture(
                raw, history.shift, blocks[-1][-1, 3] if blocks else None
            )
            assert np.array_equal(bars[:, 3], history.closes[-1])
            blocks.append(bars)
            books.append(book)
            for out, (h, n), stride in zip(parts, CLOCKS, STRIDES, strict=True):
                rows = samples(raw, h, n)
                if rows is None:
                    continue
                recent, p, aligned = rows
                pos = np.arange(len(p)) * 20 + n * h
                spot = base + pos // 20 - 1
                keep = (pos % (20 * stride) == 0) if day < SPLIT else aligned.copy()
                keep &= spot >= WARM * (h // 20) - 1
                if keep.any():
                    out.append(
                        (
                            p[keep],
                            spot[keep],
                            offset + pos[keep],
                            raw[0][pos[keep]],
                            aligned[keep],
                            np.full(keep.sum(), day),
                            activity_profile(raw[-1], pos[keep], h),
                            recent[keep].astype("f")
                            if day >= SPLIT
                            else recent[:0].astype("f"),
                        )
                    )
            offset += len(book)
        del t
    block = np.concatenate(blocks)
    book = np.concatenate(books)
    del history, blocks, books
    info = []
    for group, (h, _), stride in zip(parts, CLOCKS, STRIDES, strict=True):
        p, spot, at, anchor, aligned, day, profile, recent = (
            np.concatenate(col) for col in zip(*group, strict=True)
        )
        group.clear()
        x, atr = inputs(block, h // 20, spot)
        layers = visible_layers(book, at, anchor, atr, h)
        assert np.array_equal(layers.sum(2), p[:, :16].reshape(-1, 4, 4)[:, :, 2:])
        fit = day < SPLIT
        assert np.array_equal(
            profile.reshape(len(p), 4, -1, 2).sum(2),
            p[:, :16].reshape(-1, 4, 4)[:, :, :2],
        )
        # Feed the old model the same native short windows used by memory_data,
        # including the exchange open on a session's first candle.
        legacy = np.column_stack(
            [np.pad(recent, ((0, 0), (0, 24 - recent.shape[1]))), x[~fit, -16:]]
        )
        assert np.isfinite(x).all() and np.isfinite(atr).all() and (atr >= 1).all()
        assert aligned[~fit].all() and fit.any() and (~fit).any()
        assert np.diff(day).min() >= 0 and np.abs(p).max() < 10_000_000
        np.savez(
            dest / f"{code}-{h}.npz",
            x=x,
            atr=atr,
            p=p.astype("i4"),
            layers=layers.astype("i4"),
            profile=profile,
            legacy=legacy,
            day=day,
            aligned=aligned,
        )
        info.append(
            {
                "seconds": h // 2,
                "stride_10s": stride,
                "train": int(fit.sum()),
                "aligned_train": int((fit & aligned).sum()),
                "test": int((~fit).sum()),
            }
        )
        print(code, info[-1], flush=True)
    meta = {
        "code": code,
        "snapshot": PLAN["snapshot"],
        "tick": tick,
        "early_sha256": sha,
        "sha256": latest,
        "warm": WARM,
        "spans": SPANS,
        "heads": info,
    }
    (dest / f"{code}.json").write_text(json.dumps(meta, indent=2), "utf8")


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DATA)
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 3}) as conn:
        for symbol in args.codes:
            prepare(conn, symbol, args.dest)
