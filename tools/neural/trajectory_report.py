"""Compare matched executions, independent searches and the resulting markets."""

import argparse
import gzip
import json
import os
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical import ROOT, windows_build_budget
from historical_report import path_score, unpack, write
from horizon_run import verify
from ladder_report import activity, average, corr10, loads
from plan_stats import inventory, taker_fills, waves
from shape_compare import features, quant

HOME = ROOT / "docs/retail-trajectory"
OUT = ROOT / "runs/retail-trajectory"
TIMES = ("10s", "1m", "5m", "30m")
PAIRED = ("reference", "matched", "idle")


def directions(o, c):
    runs = np.lib.stride_tricks.sliding_window_view(c - o, 3, axis=1)
    return ((runs > 0).all(2) | (runs < 0).all(2)).mean()


def execution(opened, filled):
    """A directional instruction is counted once, even on a thirty-minute clock."""
    b, s = opened[:, :2].T
    x, y = filled[:, :2].T
    directed = abs(b - s) * 5 > b + s
    flip = (b - s) * (x - y) < 0
    major, minor = np.maximum(b, s), np.minimum(b, s)
    more, less = np.where(b > s, x, y), np.where(b > s, y, x)
    return np.array(
        [
            len(b),
            (b + s).sum(),
            (x + y).sum(),
            opened[:, 2:].sum(),
            filled[:, 2:].sum(),
            directed.sum(),
            (directed & flip).sum(),
            (directed & (x == y)).sum(),
            major[directed].sum(),
            more[directed].sum(),
            minor[directed].sum(),
            less[directed].sum(),
            (b != s).sum(),
            flip.sum(),
        ]
    )


def ratios(a):
    def fraction(p, q):
        return float(a[p] / max(1, a[q]))

    return {
        "plans": int(a[0]),
        "fast_fill": fraction(2, 1),
        "slow_fill": fraction(4, 3),
        "strong": int(a[5]),
        "flips": int(a[6]),
        "flat": int(a[7]),
        "reversed": fraction(6, 5),
        "dominant_fill": fraction(9, 8),
        "minor_fill": fraction(11, 10),
        "all_unequal": int(a[12]),
        "all_reversed": fraction(13, 12),
    }


def summarize(rows):
    o, h, l, c, volume = bars = np.array([r["bar"] for r in rows]).T
    assert np.array_equal(c[:-1], o[1:])
    _, opened, filled, _, left = inventory(rows)
    assert not left[-1].any()
    anchors = [s[2] for r in rows for s in r["plans"]["starts"] if s[0] == 0]
    assert np.array_equal(anchors[::6], o)
    counts = [
        sum(r["quotes"] for r in rows),
        sum(r["spread"] for r in rows),
        sum(r["depth"] for r in rows),
    ]
    clocks = []
    for i, n in enumerate((1, 1, 5, 30)):
        if i == 0 and "ladder" in rows[0]["plans"]:
            launches = np.array(
                [s[3:7] for row in rows for s in row["plans"]["starts"] if s[0] == 0]
            )
            f = np.array(
                [slot[0] for r in rows for slot in r["plans"]["ladder"]["by_slot"]]
            )
            fills = np.column_stack([f[:, :2], f[:, 2::2].sum(1), f[:, 3::2].sum(1)])
        else:
            launches = opened[:, i].reshape(-1, n, 4).sum(1)
            fills = filled[:, i].reshape(-1, n, 4).sum(1)
        assert (launches >= fills).all()
        clocks.append(execution(launches, fills))
    inside = filled[:, :, :2].sum()
    aggressive = taker_fills(rows, filled)
    pressure = aggressive[:, :, 0].sum(1) - aggressive[:, :, 1].sum(1)
    signed = np.sign(pressure) * (c - o)
    total = np.sum(clocks, axis=0)
    desired = opened[:, 1, 0] - opened[:, 1, 1]
    executed = filled[:, 1, 0] - filled[:, 1, 1]
    selected = 5 * abs(desired) > opened[:, 1, :2].sum(1)
    # Diagnostics only. A correctly filled buy can coincide with a falling
    # market. A candle's direction is not a score of the chosen instruction.
    intent = np.sign(desired[selected])
    strong_count = max(1, int(selected.sum()))
    out = {
        "one_minute_net_fraction": float(
            (intent * executed[selected]).sum() / max(1, abs(desired[selected]).sum())
        ),
        "one_minute_return_match": float(
            ((intent * (c - o)[selected]) > 0).sum() / strong_count
        ),
        **activity(rows),
        "fast_fill": float(inside / opened[:, :, :2].sum()),
        "aggressive_fill": float(aggressive.sum() / opened[:, :, :2].sum()),
        "deadline_resting": float((inside - aggressive.sum()) / opened[:, :, :2].sum()),
        "slow_fill": float(total[4] / total[3]),
        "ac10": corr10(np.diff([*anchors, c[-1]])),
        "spread": counts[1] / max(1, counts[0]),
        "depth": counts[2] / max(1, 2 * counts[0]),
        "both_sides": counts[0] / (len(rows) * 120),
        "signed_change": float(signed.mean()),
        "aligned_minute": float((signed > 0).mean()),
        "max_minute": int((h - l).max()),
        "one_minute_flip": ratios(clocks[1])["reversed"],
    }
    # Allocation weights apply before per-clock turnover adjustment.
    # Attribute market turnover to precisely one side (the taker).
    issued = opened[:, :, :2].sum(axis=(0, 2))
    takers = aggressive.sum(axis=(0, 2))
    market_lots = int(volume.sum())
    assert int(takers.sum()) <= market_lots
    for i, label in enumerate(TIMES):
        out[f"deadline_share_{label}"] = float(issued[i] / max(1, issued.sum()))
        out[f"taker_share_{label}"] = float(takers[i] / max(1, market_lots))
    out["taker_share_others"] = float(
        (market_lots - takers.sum()) / max(1, market_lots)
    )
    if "retail_decisions" in rows[0]:
        decisions = np.array([r["retail_decisions"] for r in rows])
        out["retail_decisions"] = float(decisions.mean())
        out["retail_cv"] = float(decisions.std() / decisions.mean())
    return bars.T.reshape(-1, 60, 5), out, np.asarray(clocks)


def process(job):
    directory, code, arm, seed, sides = job
    paired = None
    pulse = []
    for side in sides:
        file = directory / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
        w = loads(gzip.decompress(file.read_bytes()))
        j = w["job"]
        assert j["direction"] == side and j["seed"] == seed
        verify(w)
        if paired is not None:
            assert paired == w["idle"]
        else:
            paired = w["idle"]
        if not j["idle_only"]:
            events = waves(w)["waves"]
            pulse.append(
                {
                    "impact": float(np.mean([e["effect"] for e in events])),
                    "after20": float(np.mean([e["effect_20"] for e in events])),
                    "taker_fill": sum(e["executed"] for e in events) / (5 * j["dose"]),
                    "unfinished": float(w["adaptive"]["desk"]["residual"] != 0),
                }
            )
    results = {}
    for branch in PAIRED if j.get("paired") else ("idle",):
        z, stats, clocks = summarize(w[branch])
        if pulse:
            stats.update(average(pulse))
        results[branch] = (z, stats, clocks)
    return code, arm, seed, results


def reference():
    path = ROOT / "docs/retail-retrieval/markets.js"
    return {
        c: unpack(q["hours"])
        for c, q in json.loads(
            path.read_text("utf8").split("=", 1)[1].strip().rstrip(";")
        )["real"].items()
    }


def volume_spikes(v):
    """Expansion relative to the preceding 15 minutes in the same hour."""
    frames = np.lib.stride_tricks.sliding_window_view(v, 16, axis=1)
    median = np.median(frames[:, :, :15], axis=2)
    return frames[:, :, 15] >= 3 * np.maximum(1, median)


def unique_summary(z, ref):
    m = path_score(z, ref)
    o, h, l, c, v = z.transpose(2, 0, 1)
    m["same_direction"] = float(directions(o, c))
    m["range_p95"] = float(np.quantile(h - l, 0.95))
    m["move_p95"] = float(np.quantile(abs(c - o), 0.95))
    m["mean_volume"] = float(v.mean())
    m["volume_p95"] = float(np.quantile(v, 0.95))
    m["volume_p99"] = float(np.quantile(v, 0.99))
    m["above_real_p99"] = float(np.mean(v >= np.quantile(ref[:, :, 4], 0.99)))
    m["spikes"] = float(volume_spikes(v).mean())
    m["no_trades"] = float((v == 0).mean())
    m.update({f"distance_{k}": v for k, v in m.pop("distance").items()})
    return m


def bootstrap(z, ref, individual, draws):
    n = len(individual)
    f = features(z)
    sample = f.reshape(n, 8, -1)[draws].reshape(len(draws), 8 * n, -1)
    goal = features(ref)
    err = np.abs(
        np.quantile(sample, np.arange(1, 100) / 100, axis=1) - quant(goal)[:, None, :]
    )
    o, h, l, c, _ = z.transpose(2, 0, 1)

    def tri(a):
        return np.lib.stride_tricks.sliding_window_view(a, 3, axis=1)

    moves = tri(c - o)
    same = (moves > 0).all(2) | (moves < 0).all(2)
    strong = same & (abs(moves).sum(2) * 2 >= tri(h - l).sum(2))

    def means(x):
        return x.reshape(n, -1).mean(1)[draws].mean(1)

    out = {
        "distance_all": (err / goal.std(0)).mean((0, 2)),
        "body": means(f[:, 0]),
        "return_ac": means(f[:, 3]),
        "mean_volume": means(z[:, :, 4]),
        "volume_cv": means(f[:, 9]),
        "volume_ac": means(f[:, 10]),
        "volume_range": means(f[:, 11]),
        "above_real_p99": means(z[:, :, 4] >= np.quantile(ref[:, :, 4], 0.99)),
        "spikes": means(volume_spikes(z[:, :, 4])),
        "double_rising": means(
            (np.diff(tri(z[:, :, 4]), axis=2) > 0).all(2)
            & (z[:, 2:, 4] >= 2 * z[:, :-2, 4])
        ),
        "range_ticks": means(h - l),
        "strong_run": means(strong),
        "same_direction": means(same),
    }
    for k in [
        "fast_fill",
        "aggressive_fill",
        "deadline_resting",
        "one_minute_flip",
        "one_minute_net_fraction",
        "one_minute_return_match",
        "retail_decisions",
        "spread",
        "ac10",
        "impact",
        "after20",
        "taker_fill",
    ]:
        if k in individual[0]:
            out[k] = means(np.array([r[k] for r in individual]))
    return out


def report(args):
    refs = reference()
    cfgs = [json.loads((f / "run.json").read_text("utf8")) for f in args.folders]
    cfg = cfgs[0]
    products = cfg["codes"]
    n = cfg["count"]
    draws = np.random.default_rng(106111).integers(0, n, (args.repeats, n))
    assert len({d.name for d in args.folders}) == len(args.folders)
    assert all(
        len({json.dumps(x.get(k, False)) for x in cfgs}) == 1
        for k in (
            "codes",
            "seed",
            "count",
            "arms",
            "warm",
            "dose",
            "side",
            "funding",
            "idle_only",
            "audit",
            "plan_detail",
            "paired",
        )
    )
    records = {}
    baselines = {}
    for folder, data in zip(args.folders, cfgs, strict=True):
        label = folder.name
        if data.get("paired") and label == "reference":
            raise ValueError("paired arm name collides with the reference")
        jobs = [
            (folder, c, a, s, data["side"])
            for c in products
            for a in data["arms"]
            for s in range(data["seed"], data["seed"] + n)
        ]
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for c, a, s, outputs in pool.map(process, jobs):
                for branch, values in outputs.items():
                    key = (
                        label
                        if branch == "idle"
                        else label + "-matched"
                        if branch == "matched"
                        else "reference"
                    )
                    if key == "reference":
                        ident = c, a, s
                        if ident in baselines:
                            z, m, amounts = baselines[ident]
                            assert (
                                np.array_equal(z, values[0])
                                and m == values[1]
                                and np.array_equal(amounts, values[2])
                            )
                            continue
                        baselines[ident] = values
                    records.setdefault(key, defaultdict(list))[a, c].append(values)
    summary = {
        "runs": {
            f.name: {
                k: v
                for k, v in data.items()
                if k not in ("binary", "models", "dest", "cases")
            }
            for f, data in zip(args.folders, cfgs, strict=True)
        },
        "real": average([unique_summary(refs[c], refs[c]) for c in products]),
        "arms": {},
        "repeats": args.repeats,
    }
    for arm in cfg["arms"]:
        listing = {}
        intervals = {}
        for key, results in records.items():
            metrics = {}
            pooled = []
            boot = []
            for c in products:
                paths, items, clocks = zip(*results[arm, c], strict=True)
                z = np.concatenate(paths)
                assert len(paths) == n
                row = {**unique_summary(z, refs[c]), **average(items)}
                metrics[c] = row
                pooled.extend(clocks)
                if args.repeats:
                    boot.append(bootstrap(z, refs[c], items, draws))
            if boot:
                intervals[key] = {
                    k: np.mean([part[k] for part in boot], 0) for k in boot[0]
                }
            totals = np.sum(pooled, axis=0)
            names = list(TIMES)
            if not cfg["plan_detail"]:
                names[0] = "10s_aggregated_per_minute"
            top = average(list(metrics.values()))
            clocks = {clock: ratios(t) for clock, t in zip(names, totals, strict=True)}
            listing[key] = {"metrics": top, "by_code": metrics, "clocks": clocks}
            print(
                arm,
                key,
                *(
                    round(top[k], 4)
                    for k in (
                        "distance_all",
                        "body",
                        "same_direction",
                        "strong_run",
                        "range_ticks",
                        "volume_cv",
                        "spread",
                        "fast_fill",
                    )
                ),
                "flip",
                round(clocks["1m"]["reversed"], 4),
                flush=True,
            )
        if intervals:
            compare = next(iter(intervals.values()))
            for k, sample in intervals.items():
                if sample is not compare:
                    listing[k]["minus_first_95"] = {
                        name: np.quantile(
                            values - compare[name], [0.025, 0.975]
                        ).tolist()
                        for name, values in sample.items()
                    }
        summary["arms"][arm] = listing
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write(args.out, summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, default=OUT / "scores.json")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=0)
    args = parser.parse_args()
    args.workers = min(
        windows_build_budget() if os.name == "nt" else os.cpu_count() or 1, args.workers
    )
    report(args)
