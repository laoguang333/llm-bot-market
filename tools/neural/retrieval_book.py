"""Build the four native-clock historical instruction libraries from frozen L1 cases."""

import argparse
import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from flow_train import CODES, SPLIT, duckdb, quotes, read_quotes
from historical import OUT, K
from ladder_data import DATA, STRIDES, closed_blocks
from ladder_features import WARM
from memory_data import CLOCKS, History, early_archive
from plan_data import grids
from retail_data import PLAN, digest
from retail_run import windows_build_budget

BOOK = OUT / "book"
SIZE = 16384
D = 24
CAP = 384


def sources(db, code, meta, *, blocks=None):
    """Recover a source date, millisecond clock and unshifted quote for each training row.

    Mirrors ladder_data.prepare's start positions, without touching target labels.
    Keep only rows whose complete next bar was observed inside the same quote segment.
    """
    result = [[] for _ in CLOCKS]
    history = History()
    base = 0
    for period in range(2):
        if period == 0:
            path, sha = early_archive(code)
            assert sha == meta["early_sha256"]
            tape = read_quotes(db, path)
        else:
            tape, sha = quotes(db, code)
            assert sha == meta["sha256"]
        for ix in grids(tape):
            day = int(tape["day"][ix[0]])
            if day >= SPLIT and blocks is None:
                break
            start = int(tape["ms"][ix[0]])
            name = str(tape["contract"][ix[0]])
            assert name.startswith(code) and name[len(code) :].isdigit()
            px = np.rint(tape["px"][ix] / meta["tick"]).astype("i8")
            volume = tape["vol"][ix]
            if blocks is not None:
                first = history.append(px, name)
                assert first == base
                prev = blocks[-1][-1, 3] if blocks else None
                blocks.append(closed_blocks(px, volume, history.shift, prev))
            for parts, (h, n), stride in zip(result, CLOCKS, STRIDES, strict=True):
                pos = np.arange(n * h, len(ix) - h, 20)
                spot = base + pos // 20 - 1
                spacing = 20 * stride if day < SPLIT else h
                pos = pos[(pos % spacing == 0) & (spot >= WARM * (h // 20) - 1)]
                if len(pos):
                    clock = (start + pos * 500 + 18 * 3600000) % 86400000
                    windows = np.lib.stride_tricks.sliding_window_view(px, h + 1)[pos]
                    parts.append(
                        np.column_stack(
                            [
                                np.full(len(pos), day),
                                np.full(len(pos), int(name[len(code) :])),
                                clock,
                                px[pos],
                                windows.max(1),
                                windows.min(1),
                                px[pos + h],
                                volume[pos + h] - volume[pos],
                                *(
                                    []
                                    if blocks is None
                                    else [
                                        base + pos // 20 - 1,
                                        np.full(len(pos), len(blocks)),
                                        pos,
                                    ]
                                ),
                            ]
                        )
                    )
            base += (len(ix) - 1) // 20
        del tape
    return [np.concatenate(blocks).astype("i8") for blocks in result]


def project(x):
    """Projection of the shared completed-bar inputs. Mirrored in retrieval.rs."""
    z = np.asarray(x, dtype=float).T

    def level(i):
        return [z[i], sum(z[i:60:10]) / 6, sum(z[i + 60 : i + 100 : 10]) / 4]

    path = [z[i] for i in (0, 10, 20, 160, 162, 164, 166)]
    position = [z[2], z[12], z[22]]
    trend = [z[3] - z[13], z[13] - z[23], z[3] - z[53]]
    macd = [z[i] for i in (4, 8, 38, 88)]
    streak = np.sign(z[0]) + np.sign(z[10]) + np.sign(z[20])
    return np.column_stack(
        [*level(3), *level(1), *path, *position, *trend, *macd, streak]
    )


def keys(z, center, multiplier):
    return np.rint(np.clip((z - center) * multiplier, -CAP, CAP)).astype("i4")


def distance2(x, y):
    """Integer-valued; IEEE doubles represent all intermediate integers exactly."""
    a, b = x.astype(float), y.astype(float)
    return (
        np.einsum("ij,ij->i", a, a)[:, None]
        + np.einsum("ij,ij->i", b, b)
        - 2 * (a @ b.T)
    ).astype("i4")


def cluster(x, rng):
    """A small deterministic coarse index. Neither dates nor outcomes enter k-means."""
    count = max(2, min(128, len(x) // 128))
    centers = x[rng.choice(len(x), size=count, replace=False)].copy()
    for _ in range(12):
        label = distance2(x, centers).argmin(1)
        n = np.bincount(label, minlength=count)
        totals = np.column_stack(
            [np.bincount(label, weights=v, minlength=count) for v in x.T]
        )
        centers = np.rint(totals[n > 0] / n[n > 0, None]).astype("i4")
    return centers, distance2(x, centers).argmin(1)


def search(x, bank, days, centers, label, width=K):
    """Closest distinct dates in two clusters. Only fall back below K dates."""
    if width < K:
        raise ValueError("shortlist must contain at least K days")
    order = np.argsort(distance2(x, centers), axis=1, kind="stable")[:, :2]
    clusters = [np.flatnonzero(label == i) for i in range(len(centers))]
    indices = np.full((len(x), width), -1, dtype="i4")
    cost = np.full_like(indices, np.iinfo("i4").max)
    all_ids = np.arange(len(bank))
    for i, (n, m) in enumerate(order):
        candidates = np.concatenate([clusters[n], clusters[m]])
        for ix in (candidates, all_ids):
            delta = bank[ix] - x[i]
            d2 = np.einsum("ij,ij->i", delta, delta)
            found = set()
            for j in np.lexsort((ix, d2)):
                t = ix[j]
                if days[t] in found:
                    continue
                indices[i, len(found)] = t
                cost[i, len(found)] = d2[j]
                found.add(days[t])
                if len(found) == width:
                    break
            if len(found) >= K:
                break
        if len(found) < K:
            raise ValueError("need at least eight distinct trading days")
    return indices, cost


def make_head(code, h, data, rows, seed):
    n = len(rows)
    assert np.array_equal(rows[:, 0], data["day"][:n]) and (rows[:, 0] < SPLIT).all()
    assert (data["day"][n:] >= SPLIT).all()
    raw = data["p"][:n]
    assert np.array_equal(
        rows[:, 7], raw[:, :16].reshape(-1, 4, 4)[:, :, :2].sum((1, 2))
    )
    assert np.array_equal(rows[:, 4] - rows[:, 3] + 1, raw[:, 16])
    assert np.array_equal(rows[:, 3] - rows[:, 5] + 1, raw[:, 17])
    x = data["x"][:n]
    rng = np.random.default_rng(seed)
    chosen = np.sort(rng.choice(n, size=min(n, SIZE), replace=False))
    z = project(x[chosen])
    center = z.mean(0)
    multiplier = np.r_[[100] * 6, [64] * (D - 6)] / np.maximum(z.std(0), 1e-5)
    bank = keys(z, center, multiplier)
    centers, label = cluster(bank, rng)
    source = rows[chosen]
    # Cross-language checks use training observations only, not held-out queries.
    tests = np.arange(1, 5) * n // 5
    expected, distance = search(
        keys(project(x[tests]), center, multiplier), bank, source[:, 0], centers, label
    )
    return {
        "seconds": h // 2,
        "center": center.tolist(),
        "multiplier": multiplier.tolist(),
        "centers": centers.tolist(),
        "labels": label.tolist(),
        "keys": bank.tolist(),
        "checks": [
            {"x": x[i].tolist(), "indices": r.tolist(), "distance": d.tolist()}
            for i, r, d in zip(tests, expected, distance, strict=True)
        ],
        "cases": encode_cases(code, data, rows, raw, chosen),
    }


def encode_cases(code, data, rows, raw, chosen):
    source = rows[chosen, :8]
    layers = data["layers"][chosen].reshape(-1, 24)
    profile = data["profile"][chosen]
    atr20 = np.rint(data["atr"][chosen] * 20).astype("i8")
    return [
        {
            "row": int(t),
            "day": int(s[0]),
            "contract": f"{code}{s[1]:04d}",
            "ms": int(s[2]),
            "ohlcv": s[3:].tolist(),
            "plan": {
                "residual": [0, 0, 0, 0],
                "atr20": int(atr20[i]),
                "raw": raw[t].tolist(),
                "layers": layers[i].tolist(),
                "profile": profile[i].tolist(),
            },
        }
        for i, (t, s) in enumerate(zip(chosen, source, strict=True))
    ]


def build(db, code, dest, data):
    meta = json.loads((data / f"{code}.json").read_text("utf8"))
    assert meta["snapshot"] == PLAN["snapshot"] and meta["warm"] == WARM
    refs = sources(db, code, meta)
    model = {
        "code": code,
        "version": 1,
        "snapshot": meta["snapshot"],
        "split": SPLIT,
        "heads": [],
    }
    for i, ((h, _), rows) in enumerate(zip(CLOCKS, refs, strict=True)):
        assert len(rows) == meta["heads"][i]["train"]
        with np.load(data / f"{code}-{h}.npz") as table:
            model["heads"].append(
                make_head(code, h, table, rows, 105101 + i + CODES.index(code) * 4)
            )
        print(
            code, h // 2, len(rows), "->", len(model["heads"][-1]["cases"]), flush=True
        )
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"{code}.json"
    path.write_text(json.dumps(model, separators=(",", ":"), allow_nan=False), "utf8")
    print(path, digest(path), flush=True)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dest", type=Path, default=BOOK)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    a = p.parse_args()
    with duckdb.connect(config={"threads": 2}) as q:
        for symbol in a.codes:
            build(q, symbol, a.dest, a.data)
