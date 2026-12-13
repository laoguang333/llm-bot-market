"""Prepare 10s order-flow targets and a training-only library of relative L1 intents."""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from flow_train import CODES, ROOT, SPLIT, duckdb, np, quotes

DATA = ROOT / "runs/horizon-data"
WIDTHS = (1, 6, 30, 180)
DIM = 8
CLASSES = 60


def grid(t):
    """Half-second clock. Only use the last observation AT OR BEFORE a boundary."""
    ms = t["ms"].astype("i8")
    cuts = np.r_[0, 1 + np.flatnonzero(np.diff(t["seg"])), len(ms)]
    for left, end in pairwise(cuts):
        n = (ms[end - 1] - ms[left]) // 10000
        if n <= WIDTHS[-1]:
            continue
        clock = ms[left] + 500 * np.arange(20 * n + 1)
        idx = ms[left:end].searchsorted(clock, side="right") + left - 1
        assert (ms[idx] <= clock).all() and (clock - ms[idx]).max() <= 2000
        yield idx


def passive(old, new, after, consumed):
    # Quantity needed immediately before the proxy trade at the old price.
    # A negative tag resets the queue adjustment. The live spread and refill
    # table independently determine whether the order improves the quote.
    return np.where(new > old, -after, np.where(new == old, after + consumed, consumed))


def refill(t, tick):
    """Conditional first step into a spread wider than one tick. Train period only."""
    a, b = (t[k] / tick for k in ("a", "b"))
    i = np.flatnonzero((t["day"] < SPLIT) & (a - b > 1.5))
    i = i[(i > 0) & (i + 1 < len(a))]
    i = i[
        (t["seg"][i - 1] == t["seg"][i + 1])
        & (np.abs(t["ms"][i + 1] - t["ms"][i] - 500) <= 50)
    ]
    drift = np.sign((a[i] - a[i - 1]) + (b[i] - b[i - 1])).astype(int)
    skew = (t["bq"][i] > 2 * t["aq"][i]).astype(int) - (t["aq"][i] > 2 * t["bq"][i])
    wide = (a[i] - b[i] > 2.5).astype(int)
    bid, ask = (b[i + 1] > b[i]).astype(float), (a[i + 1] < a[i]).astype(float)
    den = np.maximum(1, bid + ask)
    counts = np.zeros((18, 3))
    for sign, x, y in [(1, bid, ask), (-1, ask, bid)]:
        key = wide * 9 + (1 + sign * drift) * 3 + (1 + sign * skew)
        np.add.at(counts, key, np.stack([x / den, y / den, (x + y == 0)], axis=-1))
    counts += 1
    return (counts[:, :2] / counts.sum(1)[:, None]).tolist()


def segment(t, ix, tick, rng):
    """Compute features at the START of each candidate 10-second generation."""
    a, b, p = (np.rint(t[k][ix] / tick).astype("i8") for k in ("a", "b", "px"))
    aq, bq = (t[k][ix].astype("i8") for k in ("aq", "bq"))
    mid = (a + b) * 0.5
    q = np.diff(t["vol"][ix]).astype("i8")
    side = np.sign(p[1:] - mid[:-1])
    side = np.where(side == 0, np.sign(np.diff(p)), side)
    unknown = (side == 0) & (q > 0)
    side[unknown] = rng.choice([-1, 1], int(unknown.sum()))
    signed = q * side.astype("i8")
    intent = np.column_stack(
        [
            signed,
            bq[:-1],
            passive(b[:-1], b[1:], bq[1:], np.maximum(-signed, 0)),
            aq[:-1],
            passive(-a[:-1], -a[1:], aq[1:], np.maximum(signed, 0)),
        ]
    ).reshape(-1, 20, 5)
    assert np.abs(intent).max() < 1_000_000
    depth = bq[1:] + aq[1:]
    # Sufficient statistics for 10 s, an additional 50 s, 4 min and 25 min.
    obs = (
        np.column_stack(
            [
                q,
                signed,
                np.abs(np.diff(mid)),
                np.diff(mid),
                (bq[1:] - aq[1:]) / depth,
                depth * 0.5,
                a[1:] - b[1:],
                q > 0,
            ]
        )
        .reshape(-1, 20, DIM)
        .sum(1)
    )
    starts = np.arange(WIDTHS[-1], len(obs))
    sums = np.vstack([np.zeros(DIM), obs.cumsum(0)])
    past = []
    for lo, hi in zip((0, *WIDTHS[:-1]), WIDTHS, strict=True):
        vol, net, path, drift, skew, size, spread, active = (
            sums[starts - lo] - sums[starts - hi]
        ).T
        n = hi - lo
        past.append(
            np.column_stack(
                [
                    np.log1p(vol / n),
                    net / np.maximum(vol, 1),
                    np.log1p(path / n),
                    drift / np.sqrt(n),
                    skew / (20 * n),
                    np.log1p(size / (20 * n)),
                    np.log1p(spread / (20 * n)),
                    active / (20 * n),
                ]
            )
        )
    spot = 20 * starts
    now = np.column_stack(
        [
            np.log1p(bq[spot]),
            np.log1p(aq[spot]),
            np.log(a[spot] - b[spot]),
            np.clip((p[spot] - mid[spot]) * 2 / (a[spot] - b[spot]), -1, 1),
        ]
    )
    return {
        "x": np.concatenate([now, *past], axis=1),
        "y": obs[starts],
        "tape": intent[starts].astype("<i4"),
        "day": t["day"][ix[spot]],
        "unknown": (q * unknown).reshape(-1, 20).sum(1)[starts],
    }


def labels(obs, vol_bins, depth_bins):
    vol = obs[:, 0]
    imbalance = obs[:, 1] / np.maximum(vol, 1)
    direction = np.sign(imbalance) * np.searchsorted([0.12, 0.45], np.abs(imbalance))
    depth = np.searchsorted(depth_bins, obs[:, 5] / 20)
    return ((np.searchsorted(vol_bins, vol) * 3 + depth) * 5 + 2 + direction).astype(
        "i8"
    )


def prepare(code, db, dest):
    t, sha = quotes(db, code)
    use = (t["day"] < SPLIT) & (t["a"] > t["b"]) & (t["b"] > 0)
    tick = float(np.min((t["a"] - t["b"])[use]))
    rng = np.random.default_rng(79423)
    chunks = [segment(t, ix, tick, rng) for ix in grid(t)]
    z = {k: np.concatenate([part[k] for part in chunks]) for k in chunks[0]}
    train = z["day"] < SPLIT
    y = z["y"][train]
    vol_bins = np.quantile(y[:, 0], [0.25, 0.50, 0.75])
    depth_bins = np.quantile(y[:, 5] / 20, [1 / 3, 2 / 3])
    lab = labels(z["y"], vol_bins, depth_bins)
    assert np.isfinite(z["x"]).all() and (lab < CLASSES).all()
    # Test targets are never passed to the template builder.
    np.savez(
        dest / f"{code}.npz",
        x=z["x"],
        day=z["day"],
        lab=lab,
        train_tape=z["tape"][train],
        y=z["y"],
    )
    meta = {
        "code": code,
        "tick": tick,
        "tick_hash": sha,
        "train": int(train.sum()),
        "test": int((~train).sum()),
        "train_days": np.unique(z["day"][train]).tolist(),
        "test_days": np.unique(z["day"][~train]).tolist(),
        "vol_bins": vol_bins.tolist(),
        "depth_bins": depth_bins.tolist(),
        "refill": refill(t, tick),
        "depth": max(1, round(float(np.median(y[:, 5] / 20)))),
        "unresolved": float(z["unknown"][train].sum() / y[:, 0].sum()),
    }
    (dest / f"{code}.json").write_text(json.dumps(meta, indent=2), "utf8")
    print(
        code,
        meta["train"],
        meta["test"],
        "tick",
        tick,
        "depth",
        meta["depth"],
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DATA)
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 3}) as connection:
        for product in CODES:
            prepare(product, connection, args.dest)
