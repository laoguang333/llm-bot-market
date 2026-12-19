"""Build a training-only v3 archive with exact cross-clock links.

Same coarse search roots and checks as the v2 book. Rows are now addressed
by their original chronological ids, even when reachable only from a parent.
No reranking, turnover regression or MACD normalization is refitted here.
"""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from retrieval_book import (
    CLOCKS,
    CODES,
    DATA,
    PLAN,
    SPLIT,
    WARM,
    digest,
    keys,
    project,
    windows_build_budget,
)
from trajectory_book import CACHE, LIBRARY, signatures, successors
from trajectory_book import OUT as BASE

try:
    from orjson import loads
except ImportError:
    from json import loads


OUT = BASE.with_name("retail-cohorts")
BOOK = OUT / "book"
SLICES = (4, 12, 60, 180)
KEY = slice(11, 35)
RAW = slice(35, 59)
LAYERS = slice(59, 83)
PROFILE = 83
NEXT = 9
FIRST = 10


def children(rows, fine, step, child):
    """Verify the whole decomposition, not just adjacency by trading date."""
    n, rem = divmod(step, child)
    if rem or n not in (5, 6):
        raise ValueError("unexpected ratio")
    spot = rows[:, 8:9] + np.arange(n) * child
    ix = np.searchsorted(fine[:, 8], spot)
    if (ix >= len(fine)).any():
        raise ValueError("missing child at end of series")
    for col in (0, 1, 9):
        assert (fine[ix, col] == rows[:, col : col + 1]).all()
    assert np.array_equal(fine[ix, 8], spot)
    assert np.array_equal(fine[ix, 10], rows[:, 10:11] + np.arange(n) * 20 * child)
    assert np.array_equal(
        fine[ix, 2], (rows[:, 2:3] + np.arange(n) * 10000 * child) % 86400000
    )
    assert np.array_equal(fine[ix[:, 0], 3], rows[:, 3])
    assert np.array_equal(fine[ix, 4].max(1), rows[:, 4])
    assert np.array_equal(fine[ix, 5].min(1), rows[:, 5])
    assert np.array_equal(fine[ix[:, -1], 6], rows[:, 6])
    assert np.array_equal(fine[ix, 7].sum(1), rows[:, 7])
    return ix


def read_bank(folder, code, i, head):
    sec = CLOCKS[i][0] // 2
    prefix = folder / f"{code}-{sec}"
    table = np.memmap(prefix.with_suffix(".rows"), "<i4", mode="r").reshape(
        -1, PROFILE + 2 * SLICES[i]
    )
    bank = np.memmap(prefix.with_suffix(".curves"), "u1", mode="r").reshape(-1, 360)
    if len(table) != len(bank) or len(table) != head["count"]:
        raise ValueError("bad cohort archive")
    return table, bank


def convert(head, code, i, data, cache, meta, fine, src, dest):
    h = CLOCKS[i][0]
    step = h // 20
    n = meta["train"]
    with np.load(cache / f"{code}-{h}.npz") as cache_npz:
        source = cache_npz["rows"]
        rows = source[:n]
        assert len(source) == n + meta["test"]
        assert (rows[:, 0] < SPLIT).all() and (source[n:, 0] >= SPLIT).all()
        bank = signatures(cache_npz["lines"], rows[:, 8], step)
    assert head["seconds"] == h // 2
    old = np.array([e["row"] for e in head["cases"]])
    roots = old[: len(head["labels"])]
    assert (np.diff(roots) > 0).all() and old.max() < n
    prefix = f"{code}-{h // 2}"
    previous = np.memmap(src / f"{prefix}.curves", "u1", mode="r").reshape(-1, 360)
    assert np.array_equal(bank[old], previous)
    links = successors(rows, step)
    for a, b in zip(old, head["next"], strict=True):
        if b is not None:
            assert links[a] == old[b]
    first = np.full(n, -1)
    if i:
        nested = children(rows, fine, step, CLOCKS[i - 1][0] // 20)
        first = nested[:, 0]
        # Other children can be recovered by following native successors,
        # including across sampling strides that change with the clock.
        assert np.array_equal(
            successors(fine, CLOCKS[i - 1][0] // 20)[nested[:, :-1]], nested[:, 1:]
        )
    with np.load(data / f"{code}-{h}.npz") as d:
        assert np.array_equal(d["day"], source[:, 0])
        ids = keys(
            project(d["x"][:n]),
            np.asarray(head["center"]),
            np.asarray(head["multiplier"]),
        )
        assert np.array_equal(ids[old], head["keys"])
        mat = np.column_stack(
            [
                rows[:, :8],
                np.rint(d["atr"][:n] * 20),
                links,
                first,
                ids,
                d["p"][:n],
                d["layers"][:n].reshape(n, 24),
                d["profile"][:n].reshape(n, -1),
            ]
        )
    assert mat.shape == (n, PROFILE + 2 * SLICES[i])
    packed = mat.astype("<i4")
    assert np.array_equal(mat, packed)
    assert np.array_equal(packed[old, 3:8], [e["ohlcv"] for e in head["cases"]])
    assert np.array_equal(packed[old, RAW], [e["plan"]["raw"] for e in head["cases"]])
    packed.tofile(dest / f"{prefix}.rows")
    bank.tofile(dest / f"{prefix}.curves")
    for field in ("cases", "keys", "next"):
        del head[field]
    for check in head["checks"]:
        for field in ("indices", "ranked"):
            check[field] = roots[check[field]].tolist()
    head["root_ids"] = roots.tolist()
    head["count"] = n
    return rows


def build(code, src, dest, data, cache):
    if src.resolve() == dest.resolve():
        raise ValueError("the v2 archive must stay intact")
    dest.mkdir(exist_ok=True, parents=True)
    model = loads((src / f"{code}.json").read_bytes())
    meta = loads((data / f"{code}.json").read_bytes())
    assert model["version"] == 2 and model["code"] == code
    assert meta["snapshot"] == PLAN["snapshot"] == model["snapshot"]
    assert meta["warm"] == WARM and model["split"] == SPLIT
    model["version"] = 3
    hashes = {"original": digest(src / f"{code}.json")}
    fine = None
    for i, head in enumerate(model["heads"]):
        fine = convert(head, code, i, data, cache, meta["heads"][i], fine, src, dest)
        for suffix in ("rows", "curves"):
            name = f"{code}-{head['seconds']}.{suffix}"
            hashes[name] = digest(dest / name)
        print(code, head["seconds"], len(head["root_ids"]), len(fine), flush=True)
    name = f"{code}.json"
    (dest / name).write_text(
        json.dumps(model, separators=(",", ":"), allow_nan=False), "utf8"
    )
    hashes[name] = digest(dest / name)
    (dest / f"{code}.hashes.json").write_text(json.dumps(hashes, indent=2), "utf8")


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, default=LIBRARY)
    p.add_argument("--dest", type=Path, default=BOOK)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--cache", type=Path, default=CACHE)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = p.parse_args()
    for symbol in args.codes:
        build(symbol, args.base, args.dest, args.data, args.cache)
