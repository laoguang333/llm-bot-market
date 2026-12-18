"""Paired market diagnostics. No order labels or plan forecast errors enter this score."""

import argparse
import gzip
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from acceptance_report import natural, reference
from flow_train import ROOT, duckdb, quotes
from horizon_run import verify, windows_build_budget
from plan_data import grids
from plan_stats import inventory, waves
from shape_compare import KEYS, features, quant, real, score

try:
    from orjson import loads
except ImportError:
    from json import loads


def corr10(changes):
    """Mean lag-one correlation within nonoverlapping hours. A constant path contributes zero."""
    r = changes.astype(float).reshape(-1, 360)
    a, b = r[:, :-1], r[:, 1:]
    a = a - a.mean(1, keepdims=True)
    b = b - b.mean(1, keepdims=True)
    norm = np.sqrt((a * a).sum(1) * (b * b).sum(1))
    return float(
        np.divide((a * b).sum(1), norm, out=np.zeros_like(norm), where=norm > 0).mean()
    )


def real10(db, code):
    t, _ = quotes(db, code)
    pieces = []
    for ix in grids(t):
        changes = np.diff(t["px"][ix[::20]])
        n = len(changes) // 360
        if n:
            pieces.append(changes[: n * 360])
    return corr10(np.concatenate(pieces))


def stats(bars, ac10, tick=1):
    f = features(bars)
    return {
        **dict(zip(KEYS, f.mean(0).tolist(), strict=True)),
        "ac10": ac10,
        "atr": float((bars[:, :, 1] - bars[:, :, 2]).mean() / tick),
        "volume": float(np.median(bars[:, :, 4])),
    }


def average(rows):
    return {k: float(np.mean([r[k] for r in rows])) for k in rows[0]}


def chart_hours(hours, tick=1):
    """Keep every hour, in order. Store the opening tick and HLCV relative to it."""
    a = np.asarray(hours, dtype=float)
    assert a.shape[1:] == (60, 5)
    assert np.array_equal(a[:, 1:, 0], a[:, :-1, 3])
    values = a[:, :, 1:].copy()
    values[:, :, :3] = (values[:, :, :3] - a[:, :1, :1]) / tick
    packed = np.column_stack([a[:, 0, 0] / tick, values.reshape(len(a), -1)])
    assert np.allclose(packed, np.rint(packed), rtol=0, atol=1e-6)
    return np.rint(packed).astype("i8").tolist()


def activity(rows):
    """Hourwise CV of fills by aggressor and two shorter clocks' new budgets."""
    flow = np.array([r["flow"][:6] for r in rows], dtype=float).reshape(-1, 60, 6)
    total = flow.sum(2)
    assert np.array_equal(total.flatten(), [r["bar"][4] for r in rows])
    sd = flow.std(1)
    mean = total.mean(1)
    # At fixed marginal variances the triangle inequality bounds the
    # standard deviation of the sum, even with perfect co-movement.
    independent = np.sqrt(np.sum(sd**2, axis=1))
    aligned = sd.sum(1)
    assert np.all(total.std(1) <= aligned + 1e-8)

    def ratio(a, b):
        return float(np.divide(a, b, out=np.zeros_like(a), where=b > 0).mean())

    metrics = {
        "cv_uncorrelated": ratio(independent, mean),
        "cv_aligned_upper": ratio(aligned, mean),
    }
    for i, group in enumerate(("10s", "1m", "5m", "30m", "retail", "maker")):
        metrics[f"cv_filled_{group}"] = ratio(sd[:, i], flow[:, :, i].mean(1))
        if i < 2:
            # At 5m and 30m a fresh native budget is not a minute's due amount.
            amount = np.array(
                [
                    sum(s[3] + s[4] for s in r["plans"]["starts"] if s[0] == i)
                    for r in rows
                ],
                dtype=float,
            ).reshape(-1, 60)
            metrics[f"cv_budget_{group}"] = ratio(amount.std(1), amount.mean(1))
    return metrics


def extremes(rows):
    bars = np.array([r["bar"] for r in rows])
    return [
        int(bars[:, 1].max() - bars[:, 2].min()),
        int(np.max(bars[:, 1] - bars[:, 2])),
    ]


def load_path(arg):
    folder, code, arm, seed, sides = arg
    interventions = []
    spans = []
    quiet = None
    for side in sides:
        path = folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
        with gzip.open(path) as file:
            w = loads(file.read())
        verify(w)
        assert w["job"]["seed"] == seed and w["job"]["direction"] == side
        if quiet is not None:
            assert quiet == w["idle"]
        quiet = w["idle"]
        if w["job"]["idle_only"]:
            continue
        spans.append(extremes(w["live"]))
        pulses = waves(w)["waves"]
        # The last ten minutes of the pulse branch end mid-plan for the 30m
        # cohort. Compare like-for-like totals up to a common native boundary.
        live = w["live"][:300]
        interventions.append(
            {
                "impact": float(np.mean([p["effect"] for p in pulses])),
                "impact_after20": float(np.mean([p["effect_20"] for p in pulses])),
                "first_impact": pulses[0]["effect"],
                "fifth_impact": pulses[4]["effect"],
                "prior_effect": pulses[4]["previous_effect"],
                "trader_fill": sum(p["executed"] for p in pulses)
                / (5 * w["job"]["dose"]),
                "unfinished_exit": float(w["adaptive"]["desk"]["residual"] != 0),
                "intervention_fast_fill": sum(sum(r["flow"][:4]) for r in live)
                / max(1, sum(r["requested"] for r in live)),
            }
        )
    _, opened, filled, expired, left = inventory(quiet)
    assert not left[-1].any() and np.array_equal(
        opened.sum(0), filled.sum(0) + expired.sum(0)
    )
    a = np.asarray([r["bar"] for r in quiet]).reshape(-1, 60, 5)
    anchor = [s[2] for r in quiet for s in r["plans"]["starts"] if s[0] == 0]
    assert np.array_equal(np.array(anchor)[::6], a[:, :, 0].flatten())
    micro = corr10(np.diff([*anchor, quiet[-1]["bar"][3]]))
    q = sum(r["quotes"] for r in quiet)
    both = np.zeros((4, 3))
    for r in quiet:
        for start in r["plans"]["starts"]:
            i = start[0]
            both[i] += [1, min(start[3:5]) > 0, min(start[5:7]) > 0]
    launched = opened.sum(0)
    done = filled.sum(0)
    row = {
        **stats(a, micro),
        **activity(quiet),
        "spread": sum(r["spread"] for r in quiet) / max(1, q),
        "side_depth": sum(r["depth"] for r in quiet) / max(1, 2 * q),
        "two_sided": q / (120 * len(quiet)),
        "fast_fill": float(done[:, :2].sum() / max(1, launched[:, :2].sum())),
        "slow_fill": float(done[:, 2:].sum() / max(1, launched[:, 2:].sum())),
        **(average(interventions) if interventions else {}),
    }
    return row, a, launched, done, both, interventions, extremes(quiet), spans


def totals(paths):
    planned = np.sum([v[2] for v in paths], axis=0)
    done = np.sum([v[3] for v in paths], axis=0)
    both = np.sum([v[4] for v in paths], axis=0)
    return {
        "peak_idle": np.max([v[6] for v in paths], axis=0).tolist(),
        "peak_live": np.max([sp for v in paths for sp in v[7]], axis=0).tolist()
        if paths[0][7]
        else None,
        "planned": planned.tolist(),
        "filled": done.tolist(),
        "role_fills": (done / np.maximum(1, planned)).tolist(),
        "fill_by_clock": (
            done.reshape(4, 2, 2).sum(-1)
            / np.maximum(1, planned.reshape(4, 2, 2).sum(-1))
        ).tolist(),
        "simultaneous": (both[:, 1:] / both[:, :1]).tolist(),
    }


def summarize(paths, cal, test, october, sides):
    a = np.concatenate([p[1] for p in paths])
    standard = natural(a, cal, test, a)
    row = average([p[0] for p in paths])
    row["volume"] = float(np.median(a[:, :, 4]))
    return {
        "metrics": {
            **row,
            **{f"distance_{k}": v for k, v in standard["score"].items()},
            "distance_october": score(features(a), features(october))["all"],
        },
        "per_side": {
            str(s): average([p[5][i] for p in paths]) for i, s in enumerate(sides)
        }
        if paths[0][5]
        else {},
        "shape_pass": standard["pass"],
        "event_pass": standard["event_pass"],
        "limits": standard["limits"],
        "events": standard["sim_events"],
        "clocks": totals(paths),
    }


def paired(code_paths, test, indices):
    """Re-use each seed draw across products, direction pairs and compared policies."""
    scalars = [v[0] for v in code_paths]
    summary = {
        k: np.asarray([m[k] for m in scalars])[indices].mean(1)
        for k in (
            "body",
            "doji",
            "ac10",
            "volume_cv",
            "atr",
            "spread",
            "fast_fill",
            "slow_fill",
            "impact",
            "impact_after20",
            "prior_effect",
            "trader_fill",
        )
        if k in scalars[0]
    }
    ref = features(test)
    reference_quantiles = quant(ref)
    std = ref.std(0)
    f = np.stack([features(x[1]) for x in code_paths])
    # Same equal feature weights as shape_compare.score, reusing the reference.
    summary["distance_all"] = np.array(
        [
            np.mean(
                np.abs(quant(f[j].reshape(-1, f.shape[-1])) - reference_quantiles) / std
            )
            for j in indices
        ]
    )
    return summary


def report(args):
    manifests = [json.loads((p / "run.json").read_text("utf8")) for p in args.folders]
    base = manifests[0]
    for cfg in manifests:
        assert cfg["plans"] and not cfg["frontload"] and cfg["policy"]
        assert all(
            cfg[k] == base[k]
            for k in (
                "codes",
                "arms",
                "side",
                "warm",
                "dose",
                "funding",
                "seed",
                "count",
                "idle_only",
            )
        )
    n = base["count"]
    seeds = range(base["seed"], base["seed"] + n)
    sides = base["side"]
    cal = reference(20260701, 20260831)
    test = reference(20260901, 20261030)
    hours, labels, dates = real(20261001, 20261030)
    october = {}
    chart = {
        "firstSeed": base["seed"],
        "count": n,
        "warm": base["warm"],
        "real": {},
        "simulation": {},
    }
    ref = {}
    with duckdb.connect(config={"threads": 2}) as db:
        for code in base["codes"]:
            take = [i for i, s in enumerate(labels) if s.startswith(code.upper() + " ")]
            october[code] = hours[take]
            tick = json.loads(
                (ROOT / f"models/retail-ladder/{code}.fit.json").read_text("utf8")
            )["tick"]
            chart["real"][code] = {
                "tick": tick,
                "dates": dates[take].tolist(),
                "hours": chart_hours(october[code], tick),
            }
            ref[code] = stats(test[code], real10(db, code), tick)
    out = {
        "reference_periods": {
            "calibration": [20260701, 20260831],
            "comparison": [20260901, 20261030],
            "chart_and_october": [20261001, 20261030],
        },
        "bootstrap_seed": 71037,
        "real": average(list(ref.values())),
        "by_product": ref,
        "experiments": {},
        "differences": {},
    }
    draws = np.random.default_rng(out["bootstrap_seed"]).integers(
        n, size=(args.repeats, n)
    )
    boot = {}
    records = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for folder, cfg in zip(args.folders, manifests, strict=True):
            name = cfg["policy"]
            assert name not in out["experiments"]
            entry = out["experiments"][name] = {
                "run": {
                    k: v
                    for k, v in cfg.items()
                    if k not in ("binary", "dest", "models", "cases")
                }
            }
            boot[name] = {}
            chart["simulation"][name] = {}
            for arm in cfg["arms"]:
                series = chart["simulation"][name][arm] = {}
                products = {}
                combined = []
                estimates = []
                for code in cfg["codes"]:
                    tasks = [(folder, code, arm, seed, sides) for seed in seeds]
                    paths = list(pool.map(load_path, tasks))
                    series[code] = chart_hours(np.concatenate([p[1] for p in paths]))
                    for seed, (
                        row,
                        _,
                        opened,
                        filled,
                        _,
                        events,
                        idle_peak,
                        live_peak,
                    ) in zip(seeds, paths, strict=True):
                        records.append(
                            {
                                "policy": name,
                                "arm": arm,
                                "code": code,
                                "seed": seed,
                                "metrics": row,
                                "opened": opened.tolist(),
                                "filled": filled.tolist(),
                                "interventions": dict(zip(sides, events, strict=True))
                                if events
                                else {},
                                "peak_idle": idle_peak,
                                "peak_live": live_peak,
                            }
                        )
                    products[code] = summarize(
                        paths, cal[code], test[code], october[code], sides
                    )
                    estimates.append(paired(paths, test[code], draws))
                    combined.extend(paths)
                metrics = average([p["metrics"] for p in products.values()])
                boot[name][arm] = {
                    k: np.mean([a[k] for a in estimates], axis=0) for k in estimates[0]
                }
                entry[arm] = {
                    "products": products,
                    "metrics": metrics,
                    "shape_pass": sum(p["shape_pass"] for p in products.values()),
                    "event_pass": sum(
                        p["event_pass"] is True for p in products.values()
                    ),
                    "clocks": totals(combined),
                }
                print(
                    name,
                    arm,
                    {
                        k: round(metrics[k], 4)
                        for k in (
                            "distance_all",
                            "body",
                            "doji",
                            "volume_cv",
                            "atr",
                            "fast_fill",
                        )
                    },
                    flush=True,
                )
    assert "ladder" in boot
    for target in boot:
        if target == "ladder":
            continue
        section = out["differences"][target] = {}
        for arm in base["arms"]:
            compared = section[arm] = {}
            for k, v in boot["ladder"][arm].items():
                diff = (
                    out["experiments"]["ladder"][arm]["metrics"][k]
                    - out["experiments"][target][arm]["metrics"][k]
                )
                compared[k] = [
                    diff,
                    *np.quantile(v - boot[target][arm][k], [0.025, 0.975]).tolist(),
                ]
    out["bootstrap_repeats"] = args.repeats
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, allow_nan=False, indent=2) + "\n", "utf8")
    args.out.with_suffix(".js").write_text(
        "const marketHours="
        + json.dumps(chart, separators=(",", ":"), allow_nan=False)
        + ";\n",
        "utf8",
    )
    args.out.with_suffix(".paths.json.gz").write_bytes(
        gzip.compress(
            json.dumps(records, separators=(",", ":"), allow_nan=False).encode(),
            mtime=0,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument(
        "--out", type=Path, default=ROOT / "docs/retail-ladder/markets.json"
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--repeats", type=int, default=1000)
    args = parser.parse_args()
    if min(args.workers, args.repeats) < 1:
        parser.error("positive worker and bootstrap counts required")
    args.workers = min(
        args.workers, windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    )
    report(args)
