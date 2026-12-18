"""Export all seven autonomous hours and paired simulation-seed uncertainty."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from historical import (
    AFTER,
    CODES,
    LOOK,
    OUT,
    ROOT,
    SPLIT,
    continuous,
    load_tape,
    windows_build_budget,
)
from historical_report import DOC, combine, path_score, unpack, write
from ladder_report import chart_hours
from shape_compare import features, quant


def provenance(tape, starts, raw, opening):
    """For every displayed block keep its trading day, contract, time and shift."""
    assert starts.shape == (len(opening), 420 // AFTER)
    assert (tape.day[starts - LOOK] >= 20260101).all()
    assert (tape.day[starts + AFTER - 1] < SPLIT).all()
    assert (tape.segment[starts - LOOK] == tape.segment[starts + AFTER - 1]).all()
    assert (np.diff(np.sort(tape.day[starts], axis=1), axis=1) > 0).all()
    prior = np.column_stack([opening, raw[:, AFTER - 1 : -1 : AFTER, 3]])
    offsets = prior - tape.raw[starts - 1, 3]
    expected = tape.raw[starts[..., None] + np.arange(AFTER)]
    expected[..., :4] += offsets[..., None, None]
    assert np.array_equal(raw, expected.reshape(raw.shape))
    fields = (tape.day[starts], tape.contract[starts], tape.minute[starts], offsets)
    groups = [v.reshape(-1, 60 // AFTER).tolist() for v in fields]
    return [list(zip(*rows, strict=True)) for rows in zip(*groups, strict=True)]


def resample(hours, reference, draws):
    # Seven hours share a starting prefix and a sequence of draws.
    x = features(hours).reshape(-1, 7, 12)
    r = features(reference)
    target, scale = quant(r), r.std(0)
    z = x[draws].reshape(len(draws), -1, x.shape[-1])
    q = np.quantile(z, np.arange(1, 100) / 100, axis=1)
    return (abs(q - target[:, None, :]) / scale).mean((0, 2))


def run(src, dest):
    original = json.loads(
        (ROOT / "docs/retail-ladder/markets.js")
        .read_text("utf8")
        .split("=", 1)[1]
        .strip()
        .rstrip(";")
    )
    matching = json.loads(
        (dest / "markets.js").read_text("utf8").split("=", 1)[1].strip().rstrip(";")
    )
    chart = {k: original[k] for k in ("real", "count", "warm", "firstSeed")}
    assert chart["real"] == matching["real"] and chart["count"] == 20
    chart["hours"] = 7
    chart["simulation"] = series = {
        "shape": {"anchor": {}, "recent": {}},
        "activity": {"anchor": {}, "recent": {}},
        "ladder": {"network": {}, "random": {}},
    }
    chart["sources"] = sources = {}
    draws = np.random.default_rng(105023).integers(0, 20, (1000, 20))
    sample = {}
    markets = []
    scores = []
    for code in CODES:
        tape = load_tape(code)
        ref = unpack(chart["real"][code]["hours"])
        metrics = {"real": path_score(ref, ref)}
        for name, arms in matching["simulation"].items():
            for group, bars in arms.items():
                metrics[f"{name}_{group}"] = path_score(unpack(bars[code]), ref)
        markets.append(metrics)
        old = unpack(original["simulation"]["ladder"]["private"][code]).reshape(
            -1, 480, 5
        )
        compared = {"network": old[:, 60:].reshape(-1, 60, 5)}
        series["ladder"]["network"][code] = chart_hours(compared["network"])
        for variant in ("anchor", "recent"):
            with np.load(src / variant / f"{code}-from_sim.npz") as data:
                assert np.array_equal(data["prefix"], old[:, 36:60])
                for method in ("shape", "activity", "random"):
                    raw = data[method + "5"]
                    z = continuous(raw, old[:, 59, 3]).reshape(-1, 60, 5)
                    if method == "random":
                        if variant == "recent":
                            assert np.array_equal(compared["random"], z)
                            continue
                        series["ladder"]["random"][code] = chart_hours(z)
                        compared["random"] = z
                    else:
                        series[method][variant][code] = chart_hours(z)
                        compared[method + "_" + variant] = z
                    name = "random" if method == "random" else method + "_" + variant
                    sources.setdefault(name, {})[code] = provenance(
                        tape, data[method + "5_sources"], raw, old[:, 59, 3]
                    )
        scores.append(
            {k: path_score(z, ref)["distance"]["all"] for k, z in compared.items()}
        )
        for k, z in compared.items():
            sample.setdefault(k, []).append(resample(z, ref, draws))
    (dest / "paths.js").write_text(
        "const marketHours="
        + json.dumps(chart, allow_nan=False, separators=(",", ":"))
        + ";\n",
        "utf8",
    )
    point = combine(scores)
    diffs = {}
    for candidate in ("shape_anchor", "activity_anchor"):
        for control in (
            "network",
            "random",
            "shape_recent",
            "activity_recent",
            "activity_anchor",
        ):
            if candidate == control:
                continue
            paired = np.mean(sample[candidate], 0) - np.mean(sample[control], 0)
            diffs[candidate + "_minus_" + control] = [
                point[candidate] - point[control],
                *np.quantile(paired, [0.025, 0.975]).tolist(),
            ]
    write(
        dest / "paths.json",
        {
            "seven_hours": point,
            "paired_95": diffs,
            "matched_full_8h": combine(markets),
            "by_code": dict(zip(CODES, scores, strict=True)),
        },
    )
    print(point, diffs, flush=True)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--src", type=Path, default=OUT / "stress")
    p.add_argument("--dest", type=Path, default=DOC)
    a = p.parse_args()
    run(a.src, a.dest)
