"""Audit every splice, score conditional outcomes separately from generated charts."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from historical import (
    AFTER,
    CODES,
    LOOK,
    MODES,
    OUT,
    ROOT,
    SPLIT,
    WEIGHTS,
    K,
    Library,
    continuous,
    event_codes,
    events,
    load_tape,
    lookup,
    windows_build_budget,
)
from historical_run import VARIANTS, heldout, launches
from shape_compare import KEYS, features, score

DOC = ROOT / "docs/retail-retrieval"
SCALARS = ("log_volume", "log_range", "change", "direction_brier")


def outcomes(tape, starts, width):
    """Observed change in ticks, volume, true range (including the preceding close)."""
    z = tape.raw[starts[..., None] + np.arange(width)]
    c = tape.raw[starts - 1, 3]
    h = np.maximum(c, z[..., 1].max(-1))
    l = np.minimum(c, z[..., 2].min(-1))
    return np.stack(
        [np.log1p(z[..., 4].sum(-1)), np.log1p(h - l), z[..., -1, 3] - c], -1
    )


def loss(actual, draws):
    """Exact CRPS of the finite uniform predictive distribution. Lower is better."""
    k = draws.shape[1]
    a = np.abs(draws - actual[:, None]).mean(1)
    # Each sorted gap occurs once for each pair straddling the gap.
    j = np.arange(1, k)
    gaps = np.diff(np.sort(draws, axis=1), axis=1)
    b = np.einsum("nkd,k->nd", gaps, j * (k - j) / k**2)
    signs = np.arange(-1, 2)
    prob = (np.sign(draws[..., 2, None]) == signs).mean(1)
    truth = np.sign(actual[:, 2, None]) == signs
    return np.column_stack([a - b, ((prob - truth) ** 2).sum(1)])


def teacher(tape, data):
    ix = data["queries"]
    assert np.array_equal(ix, heldout(tape, AFTER))
    masks = events(tape.past(ix))
    dates = tape.day[ix]
    rows = {}
    for width in (1, AFTER):
        y = outcomes(tape, ix, width)
        for mode in MODES:
            ids = data["query_" + mode]
            assert np.isin(ids, data["support"]).all()
            assert (np.diff(np.sort(tape.day[ids], axis=1), axis=1) > 0).all()
            z = outcomes(tape, ids, width)
            rows[f"{mode}{width}"] = loss(y, z)
    return dates, masks, rows


def pattern_search(tape, data, examples):
    """Measure how often the eight histories carry the requested closed-bar events."""
    lib = Library(tape)
    assert np.array_equal(lib.ix, data["support"])
    ix = data["queries"]
    past = tape.past(ix)
    codes = event_codes(past)
    keep = codes != 0
    ix, codes = ix[keep], codes[keep]
    choices = {m: data["query_" + m][keep] for m in MODES}
    choices["strict"] = lib.find(past[keep], strict=True)[0]
    truth = outcomes(tape, ix, AFTER)
    rows = {}
    for method, ids in choices.items():
        assert np.isin(ids, lib.ix).all()
        assert (np.diff(np.sort(tape.day[ids], axis=1), axis=1) > 0).all()
        other = event_codes(tape.past(ids.ravel())).reshape(ids.shape)
        if method == "strict":
            assert ((other & codes[:, None]) == codes[:, None]).all()
        rows[method] = (other, loss(truth, outcomes(tape, ids, AFTER)))
    examples["strict"] = {}
    for label, mask in events(past[keep]).items():
        if label == "all" or not mask.any():
            continue
        j = int(np.argmax(mask))
        start = ix[j]
        origin = tape.describe(start - 1)
        assert origin == examples["events"][label]["origin"]
        case = lookup(
            lib,
            tape.past(ix[j : j + 1])[0],
            origin,
            "shape",
            AFTER,
            AFTER,
            0,
            nearest=True,
            strict=True,
        )
        assert [m["source"] for m in case["decisions"][0]["matches"]] == [
            tape.describe(i) for i in choices["strict"][j]
        ]
        case["actual"] = tape.raw[start : start + AFTER].tolist()
        examples["strict"][label] = case
    return codes, rows


def pattern_summary(products):
    codes = np.concatenate([t[0] for t in products])[:, None]
    result = {}
    for group, mask in {
        "run": 3,
        "up": 1,
        "down": 2,
        "surge": 4,
        "turn": 24,
        "combined": 31,
    }.items():
        need = codes & mask
        select = need[:, 0] != 0
        row = {"queries": int(select.sum())}
        for name in products[0][1]:
            other, scores = [
                np.concatenate([p[1][name][i] for p in products]) for i in (0, 1)
            ]
            hit = ((other & need) == need)[select]
            row[name] = {
                "nearest": float(hit[:, 0].mean()),
                "share": float(hit.mean()),
                "any": float(hit.any(1).mean()),
                "scores": dict(
                    zip(SCALARS, scores[select].mean(0).tolist(), strict=True)
                ),
            }
        result[group] = row
    return result


def summarise_teacher(products):
    days = np.unique(np.concatenate([t[0] for t in products]))
    rng = np.random.default_rng(105021)
    weights = rng.multinomial(len(days), np.ones(len(days)) / len(days), size=2000)
    summary = {}
    for group in products[0][1]:
        block = {}
        for name in products[0][2]:
            means, boot = [], []
            for dates, masks, rows in products:
                values = rows[name]
                ix = masks[group]
                means.append(values[ix].mean(0))
                if group == "all":
                    counts = np.vstack([((dates == d) & ix) for d in days]).astype(
                        float
                    )
                    boot.append(
                        (weights @ (counts @ values))
                        / (weights @ counts.sum(1))[:, None]
                    )
            block[name] = (
                np.mean(means, axis=0),
                np.mean(boot, axis=0) if boot else None,
            )
        part = {
            name: dict(zip(SCALARS, m.tolist(), strict=True))
            for name, (m, _) in block.items()
        }
        part["count"] = sum(int(m[group].sum()) for _, m, _ in products)
        if group == "all":
            for width in ("1", "5"):
                for other in ("activity", "random"):
                    a, b = block["shape" + width][1], block[other + width][1]
                    ci = np.quantile(a - b, [0.025, 0.975], axis=0).T
                    part["shape_minus_" + other + width + "_95"] = dict(
                        zip(SCALARS, ci.tolist(), strict=True)
                    )
        summary[group] = part
    return summary


def verify_copies(tape, data, key, initial_close):
    _, width, first = VARIANTS[key]
    ids, ranks, path = data[key + "_matches"], data[key + "_ranks"], data[key]
    n = len(initial_close)
    assert ids.shape == (n, path.shape[1] // width, K) and ranks.shape == ids.shape[:2]
    assert np.isin(ids, data["support"]).all()
    assert (np.diff(np.sort(tape.day[ids], axis=-1), axis=-1) > 0).all()
    assert ((0 <= ranks) & (ranks < K)).all() and (not first or (ranks == 0).all())
    sources = np.take_along_axis(ids, ranks[:, :, None], axis=-1)[:, :, 0]
    days = tape.day[sources]
    for i in range(1, days.shape[1]):
        assert not (tape.day[ids[:, i, :, None]] == days[:, None, :i]).any()
    prior = np.column_stack([initial_close, path[:, width - 1 : -1 : width, 3]])
    shifts = prior - tape.raw[sources - 1, 3]
    expected = tape.raw[sources[..., None] + np.arange(width)]
    expected[..., :4] += shifts[..., None, None]
    assert (
        np.array_equal(path, expected.reshape(path.shape)) and (path[:, :, 2] > 0).all()
    )
    return sources


def pattern_stats(z):
    """3-bar pattern rates; never bridge separate simulated hours."""
    o, h, l, c, v = z.transpose(2, 0, 1)
    d = c - o
    size = h - l

    def tri(a):
        return np.lib.stride_tricks.sliding_window_view(a, 3, axis=1)

    moves = tri(d)
    up = (moves > 0).all(2)
    down = (moves < 0).all(2)
    run = (up | down) & (2 * abs(moves).sum(2) >= tri(size).sum(2))
    increasing = (np.diff(tri(v), axis=2) > 0).all(2)
    doubled = increasing & (v[:, 2:] >= 2 * v[:, :-2])
    return {
        "strong_run": float(run.mean()),
        "rising_volume": float(increasing.mean()),
        "double_if_rising": float(doubled.sum() / max(1, increasing.sum())),
        "double_rising": float(doubled.mean()),
        "median_volume": float(np.median(v)),
        "range_ticks": float(size.mean()),
        "mean_abs_change": float(abs(d).mean()),
    }


def path_score(z, real):
    f = features(z)
    m = dict(zip(KEYS, f.mean(0).tolist(), strict=True))
    return {
        "hours": len(z),
        "distance": score(f, features(real)),
        **m,
        **pattern_stats(z),
    }


def unpack(packed):
    a = np.asarray(packed)
    hlcv = a[:, 1:].reshape(-1, 60, 4).copy()
    hlcv[:, :, :3] += a[:, None, :1]
    return np.concatenate(
        [np.column_stack([a[:, 0], hlcv[:, :-1, 2]])[:, :, None], hlcv], axis=2
    )


def seam(raw, last, width):
    """Evaluate ONLY transitions between different pieces, also at the first splice."""
    v = np.column_stack([last[:, 4], raw[:, :, 4]])
    c = np.column_stack([last[:, 3], raw[:, :, 3]])
    j = np.arange(0, 60, width)
    return {
        "abs_log_volume_jump": float(abs(np.diff(np.log1p(v), axis=1)[:, j]).mean()),
        "abs_gap_ticks": float(abs(raw[:, j, 0] - c[:, j]).mean()),
        "abs_change_ticks": float(abs(np.diff(c, axis=1)[:, j]).mean()),
    }


def measure_paths(tape, data, prior, repeats):
    ix = launches(tape)
    assert np.array_equal(data["launches"], np.tile(ix, repeats))
    support = data["support"]
    assert (tape.day[support + AFTER - 1] < SPLIT).all()
    assert (tape.segment[support - LOOK] == tape.segment[support + AFTER - 1]).all()
    raw = tape.raw[ix[:, None] + np.arange(60)]
    last = tape.raw[ix - 1]
    real = continuous(raw, last[:, 3])
    results = {
        "real": path_score(real, real),
        "ladder": path_score(
            unpack(prior["simulation"]["ladder"]["private"][tape.code]), real
        ),
    }
    seams = {f"real{w}": seam(raw, last, w) for w in (1, 5)}
    for key, (_, width, first) in VARIANTS.items():
        starts = ix if first else data["launches"]
        sources = verify_copies(tape, data, key, tape.raw[starts - 1, 3])
        z = data[key]
        prev = tape.raw[starts - 1]
        results[key] = path_score(continuous(z, prev[:, 3]), real)
        seams[key] = {
            **seam(z, prev, width),
            "dates": len(np.unique(tape.day[sources])),
            "different_starts": len(np.unique(sources)),
            "draws": int(sources.size),
        }
    return results, seams


def combine(rows):
    if isinstance(rows[0], dict):
        return {k: combine([r[k] for r in rows]) for k in rows[0]}
    return float(np.mean(rows))


def write(path, data):
    path.write_text(
        json.dumps(data, allow_nan=False, ensure_ascii=False, indent=2) + "\n", "utf8"
    )


def main():
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, default=OUT)
    p.add_argument("--dest", type=Path, default=DOC)
    a = p.parse_args()
    a.dest.mkdir(exist_ok=True, parents=True)
    cfg = json.loads((a.input / "direct.json").read_text())
    prior = json.loads(
        (ROOT / "docs/retail-ladder/markets.js")
        .read_text("utf8")
        .split("=", 1)[1]
        .strip()
        .rstrip(";")
    )
    cases, products, pairs, patterns = {}, {}, [], []
    for code in cfg["codes"]:
        if code not in CODES:
            raise ValueError(code)
        e = json.loads((a.input / f"{code}.json").read_text("utf8"))
        cases[code] = e
        tape = load_tape(code)
        assert tape.sha == e["sha256"]
        with np.load(a.input / f"{code}.npz") as data:
            tests = teacher(tape, data)
            pairs.append(tests)
            patterns.append(pattern_search(tape, data, e))
            results, seams = measure_paths(tape, data, prior, cfg["repeats"])
        products[code] = {
            k: e[k]
            for k in (
                "sha256",
                "rows",
                "training_rows",
                "candidates",
                "days",
                "queries",
                "origins",
            )
        }
        products[code].update(
            paths=results,
            seams=seams,
            teacher={
                name: dict(zip(SCALARS, v.mean(0).tolist(), strict=True))
                for name, v in tests[2].items()
            },
        )
    summary = summarise_teacher(pairs)
    paths = combine([s["paths"] for s in products.values()])
    seams = combine([s["seams"] for s in products.values()])
    write(
        a.dest / "direct.json",
        {
            "run": cfg,
            "weights": WEIGHTS,
            "by_code": products,
            "teacher": summary,
            "patterns": pattern_summary(patterns),
            "paths_average": paths,
            "seams_average": seams,
        },
    )
    script = json.dumps(cases, allow_nan=False, separators=(",", ":"))
    (a.dest / "cases.js").write_text("const historicalCases=" + script + ";\n", "utf8")
    print(summary["all"])
    for name, z in paths.items():
        print(
            name,
            round(z["distance"]["all"], 4),
            *(
                round(z[k], 4)
                for k in (
                    "body",
                    "doji",
                    "volume_cv",
                    "volume_ac",
                    "strong_run",
                    "double_if_rising",
                )
            ),
        )


if __name__ == "__main__":
    main()
