"""Add full native MACD curves and within-session successors to a frozen case book."""

import argparse
import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import ROOT
from ladder_features import SPANS
from macd_data import macd
from retrieval_book import (
    BOOK,
    CLOCKS,
    CODES,
    DATA,
    PLAN,
    SPLIT,
    WARM,
    K,
    digest,
    duckdb,
    encode_cases,
    keys,
    project,
    search,
    sources,
    windows_build_budget,
)

OUT = ROOT / "runs/retail-trajectory"
LIBRARY = OUT / "book"
CACHE = OUT / "cache"
HISTORY = 120
WIDTH = 24
MAX_CHAIN = 4


def signatures(lines, spot, step):
    """Chronological, not time-warped. Preserve signs, crossings and a one-tick floor."""
    lag = np.arange(1 - HISTORY, 1) * step
    if (spot + lag[0] < 0).any() or (spot >= len(lines)).any():
        raise ValueError("incomplete history")
    out = np.empty((len(spot), HISTORY * 3), "u1")
    for start in range(0, len(spot), 4096):
        chunk = slice(start, start + 4096)
        z = lines[spot[chunk, None] + lag].astype("f8")
        rms = np.maximum(1.0, np.sqrt((z * z).mean(1, keepdims=True)))
        out[chunk] = (np.rint(z * 24.0 / rms).clip(-120, 120) + 128).reshape(len(z), -1)
    return out


def rerank(query, bank, ids, compact):
    """Add long-curve distance only after coarse search, then take eight dates."""
    candidates = np.maximum(ids, 0)
    delta = bank[candidates].astype("i4") - query[:, None]
    curve = np.einsum("ijk,ijk->ij", delta, delta)
    score = compact.astype("i8") + curve // 8
    top = np.lexsort((ids, score), axis=1)[:, :K]
    final = np.take_along_axis(ids, top, axis=1)
    assert (final >= 0).all()
    return final, np.take_along_axis(score, top, axis=1), curve, top


def successors(rows, step):
    """Rows end in spot, contiguous segment id and half-second position."""
    spot, segment, pos = rows[:, 8:11].T
    assert (np.diff(spot) > 0).all()
    ix = np.searchsorted(spot, spot + step)
    allowed = ix < len(spot)
    ix[~allowed] = 0
    allowed &= (segment == segment[ix]) & (pos + 20 * step == pos[ix])
    assert (spot[allowed] + step == spot[ix[allowed]]).all()
    for a, b in ((0, 0), (1, 1), (6, 3)):
        assert (rows[allowed, a] == rows[ix[allowed], b]).all()
    assert (
        (rows[allowed, 2] + 10_000 * step) % 86_400_000 == rows[ix[allowed], 2]
    ).all()
    return np.where(allowed, ix, -1)


def extend(roots, links):
    """Keep the old coarse index intact. Extra labels are reachable only by following."""
    tail = roots
    all_rows = [roots]
    for _ in range(MAX_CHAIN - 1):
        tail = links[tail]
        tail = tail[tail >= 0]
        all_rows.append(tail)
    selected = np.r_[roots, np.setdiff1d(np.concatenate(all_rows), roots)]
    address = np.full(len(links) + 1, -1, "i4")
    address[selected] = np.arange(len(selected))
    return selected, address[links[selected]]


def turnover_coefficients(x, raw, multiplier):
    """A three-variable regression on the training portion of one clock only.

    Target the common level of the four proxy budgets, never their direction.
    Apply the coefficients to differences of *quantized* keys, so the
    intercept cancels. No labels are involved in ranking or live scaling.
    """
    volume = np.asarray(x[:, 3:100:10], dtype="f8")
    z = np.column_stack([volume[:, 0], volume[:, :6].mean(1), volume[:, 6:10].mean(1)])
    gross = raw[:, :16].reshape(-1, 4, 4).sum(1)
    y = np.log1p(gross).mean(1)
    slopes = np.linalg.lstsq(z - z.mean(0), y - y.mean(), rcond=None)[0]
    return (slopes / np.asarray(multiplier[:3])).tolist()


def augment(head, code, data, rows, lines, n):
    step = head["seconds"] // 10
    day, x, raw = (data[k] for k in ("day", "x", "p"))
    assert np.array_equal(day, rows[:, 0])
    assert (day[:n] < SPLIT).all() and (day[n:] >= SPLIT).all()
    spot = rows[:, 8]
    # Match all 16 native endpoints, including phase and warm-up, against the
    # independently generated ladder inputs, also on held-out observations.
    for j, lag in enumerate(np.cumsum((0, *SPANS[:-1]))):
        assert np.array_equal(
            lines[spot - lag * step], x[:, 10 * j + 4 : 10 * j + 9 : 2]
        )
    assert np.array_equal(
        rows[:, 7], raw[:, :16].reshape(-1, 4, 4)[:, :, :2].sum((1, 2))
    )
    assert np.array_equal(rows[:, 4] - rows[:, 3] + 1, raw[:, 16])
    assert np.array_equal(rows[:, 3] - rows[:, 5] + 1, raw[:, 17])
    roots = np.array([e["row"] for e in head["cases"]])
    assert np.array_equal(raw[roots], [e["plan"]["raw"] for e in head["cases"]])
    assert np.array_equal(rows[roots, 3:8], [e["ohlcv"] for e in head["cases"]])
    selected, follow = extend(roots, successors(rows[:n], step))
    assert (selected < n).all()
    root_count = len(roots)
    bank = signatures(lines, spot[selected], step)

    def key(ix):
        return keys(
            project(x[ix]), np.asarray(head["center"]), np.asarray(head["multiplier"])
        )

    codes = key(selected)
    assert np.array_equal(codes[:root_count], head["keys"])
    tests = np.arange(1, 5) * n // 5
    candidates, compact = search(
        key(tests),
        codes[:root_count],
        day[roots],
        np.asarray(head["centers"]),
        np.asarray(head["labels"]),
        WIDTH,
    )
    query = signatures(lines, spot[tests], step)
    best, cost, _, _ = rerank(query, bank, candidates, compact)
    for j, check in enumerate(head["checks"]):
        assert np.array_equal(candidates[j, :K], check["indices"])
        check["lines"] = lines[
            spot[tests[j]] + np.arange(1 - HISTORY, 1) * step
        ].tolist()
        check["ranked"] = best[j].tolist()
        check["cost"] = cost[j].tolist()
    head["turnover"] = turnover_coefficients(x[:n], raw[:n], head["multiplier"])
    head["next"] = [None if i < 0 else int(i) for i in follow]
    head["keys"].extend(codes[root_count:].tolist())
    head["cases"].extend(encode_cases(code, data, rows, raw, selected[root_count:]))
    return bank


def build(db, code, base, dest, data, cache):
    src = base / f"{code}.json"
    model = json.loads(src.read_bytes())
    meta = json.loads((data / f"{code}.json").read_text("utf8"))
    assert meta["snapshot"] == PLAN["snapshot"] == model["snapshot"]
    assert meta["warm"] == WARM and model["split"] == SPLIT
    assert model["version"] == 1 and model["code"] == code
    model["version"] = 2
    parts = []
    refs = sources(db, code, meta, blocks=parts)
    blocks = np.concatenate(parts)
    del parts
    # Inspection and scoring data stay outside the directory that Rust reads.
    cache.mkdir(exist_ok=True, parents=True)
    dest.mkdir(exist_ok=True, parents=True)
    np.save(cache / f"{code}-blocks.npy", blocks)
    hashes = {"original": digest(src)}
    for head, rows, field, (h, _) in zip(
        model["heads"], refs, meta["heads"], CLOCKS, strict=True
    ):
        assert head["seconds"] == h // 2 and len(rows) == field["train"] + field["test"]
        lines = np.column_stack(
            macd(blocks[:, 3], h // 20, np.zeros(len(blocks), "i4"))
        ).astype("f")
        with np.load(data / f"{code}-{h}.npz") as table:
            curves = augment(head, code, table, rows, lines, field["train"])
        file = dest / f"{code}-{h // 2}.curves"
        curves.tofile(file)
        hashes[file.name] = digest(file)
        np.savez(cache / f"{code}-{h}.npz", rows=rows, lines=lines)
        print(
            code, h // 2, "roots", len(head["labels"]), "total", len(curves), flush=True
        )
    file = dest / src.name
    with file.open("w", encoding="utf8") as f:
        f.write(json.dumps(model, separators=(",", ":"), allow_nan=False))
    hashes[file.name] = digest(file)
    (dest / f"{code}.hashes.json").write_text(json.dumps(hashes, indent=2), "utf8")
    print(code, hashes[file.name], flush=True)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, default=BOOK)
    p.add_argument("--dest", type=Path, default=LIBRARY)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--cache", type=Path, default=CACHE)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    a = p.parse_args()
    if a.base.resolve() == a.dest.resolve():
        p.error("use a separate destination for version 2")
    with duckdb.connect(config={"threads": 2}) as q:
        for symbol in a.codes:
            build(q, symbol, a.base, a.dest, a.data, a.cache)
