"""Market feedback diagnostics, independent of instruction and shape scoring."""

import argparse
import gzip
from pathlib import Path

import numpy as np
from historical_report import write
from horizon_run import loads
from plan_stats import STARTS, controls


def describe(values):
    a = np.asarray(values, dtype=float)
    assert len(a) and np.isfinite(a).all()
    return {
        "count": len(a),
        "mean": float(a.mean()),
        **dict(
            zip(
                ("min", "p05", "median", "p95", "max"),
                np.quantile(a, [0, 0.05, 0.5, 0.95, 1]).tolist(),
                strict=True,
            )
        ),
    }


def risk(path, direction):
    bars = np.asarray([row["bar"] for row in path])
    initial = bars[60, 0]
    post = bars[60:]
    return {
        "low": int(post[:, 2].min()),
        "high": int(post[:, 1].max()),
        "floor": int(post[:, 2].min() == 1),
        "excursion": float(
            max(post[:, 1].max() - initial, initial - post[:, 2].min()) / initial
        ),
        "last": int(direction * (post[-1, 3] - initial)),
        "worst_bar": int((post[:, 1] - post[:, 2]).max()),
    }


def events(run):
    path = run["live"]
    side = run["job"]["direction"]
    points = []
    for t, skipped in zip(STARTS, controls(run), strict=True):
        block = path[t : t + 30]
        start = block[0]["bar"][0]
        assert start == skipped[0][0]
        qty = sum(row["whale"] * side for row in block)
        volume = sum(row["bar"][4] for row in block)
        count = sum(row["quotes"] for row in block)
        price = block[-1]["bar"][3]
        points.append(
            {
                "fill": qty / run["job"]["dose"],
                "participation": qty / max(1, volume),
                "spread": sum(row["spread"] for row in block) / max(1, count),
                "depth": sum(row["depth"] for row in block) / max(1, 2 * count),
                "both_sides": count / (30 * 120),
                "effect": side * (price - skipped[29][3]),
                "effect20": side * (path[t + 49]["bar"][3] - skipped[49][3]),
                "rise": side * (price - start),
            }
        )
    return points


def summarize(rows):
    return {k: describe([x[k] for x in rows]) for k in rows[0]}


def feedback(run):
    """First wave from a common book. Keep the actual trader fills in each path."""
    direction = run["job"]["direction"]
    start = STARTS[0]
    assert start == 60
    result = {}
    for name in ("idle", "frozen", "relative", "live"):
        branch = run[name]
        assert branch[:start] == run["idle"][:start]
        block = branch[start : start + 50]
        assert len(block) == 50 and block[0]["bar"][0] == branch[start - 1]["bar"][3]
        assert not any(r["whale"] for r in block[30:])
        assert all(0 <= direction * r["whale"] <= r["bar"][4] for r in block)
        qty = sum(r["whale"] for r in block) * direction
        assert 0 <= qty <= (0 if name == "idle" else run["job"]["dose"])
        result[name] = {
            "close": [r["bar"][3] for r in block],
            "fills": qty,
        }
    return result


def feedback_contrasts(paths):
    """Changes in impact paired within each (product, seed, side) fork.

    Summarize the paired differences themselves. A positive average can hide
    frequent movement against the intervention when plans are reselected.
    """
    out = {}
    for a, b in (("frozen", "relative"), ("relative", "live")):
        pairs = []
        for side, p in paths:
            delta = [side * (p[b]["close"][j] - p[a]["close"][j]) for j in (29, 49)]
            pairs.append(
                {
                    "change": delta[0],
                    "after20": delta[1],
                    "absolute_change": abs(delta[0]),
                    "different_fills": p[b]["fills"] != p[a]["fills"],
                }
            )
        same_total = [x["change"] for x in pairs if not x["different_fills"]]
        out[a + "_to_" + b] = {
            **summarize(pairs),
            "amplified": sum(x["change"] > 0 for x in pairs),
            "damped": sum(x["change"] < 0 for x in pairs),
            "change_if_same_total": describe(same_total) if same_total else None,
        }
    return out


def round_trip(desk):
    """Only realized, fully closed round trips enter the per-lot distribution."""
    opened = desk["opened"]
    assert opened - desk["closed"] == abs(desk["residual"])
    assert desk["fees"] == 0.5 * (opened + desk["closed"])
    flat = desk["net_flat"]
    assert (flat is not None) == (opened > 0 and desk["residual"] == 0)
    if flat is not None:
        assert flat == desk["net_mark"]
    return {
        "per_lot": flat / opened if flat is not None else None,
        "margin_call": int(desk["margin_events"] > 0),
        "residual": abs(desk["residual"]),
        "marked_return": desk["net_mark"] / desk["capital"],
    }


def outcomes(cases):
    completed = [r["per_lot"] for r in cases if r["per_lot"] is not None]
    return {
        "n": len(cases),
        "closed": len(completed),
        "positive": sum(x > 0 for x in completed),
        "margin_calls": sum(r["margin_call"] for r in cases),
        "max_residual": max(r["residual"] for r in cases),
        "closed_per_lot": describe(completed) if completed else None,
        "marked_return": describe([r["marked_return"] for r in cases]),
    }


def analyze(folder):
    cfg = loads((folder / "run.json").read_bytes())
    assert not cfg["idle_only"] and cfg["arms"] == ["private"]
    paths = {
        name: [] for name in ("idle", "frozen", "relative", "live", "even", "adaptive")
    }
    records = []
    first = []
    paired = []
    sizes = {}
    desks = {"even": [], "adaptive": []}
    outliers = []
    for code in cfg["codes"]:
        for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
            for side in cfg["side"]:
                file = folder / f"{code}-private-{seed}-{side:+d}.json.gz"
                run = loads(gzip.decompress(file.read_bytes()))
                assert run["job"]["direction"] == side and run["job"]["seed"] == seed
                sizes[code] = run["job"]["dose"]
                p = feedback(run)
                paired.append((side, p))
                start = p["idle"]["close"][29]
                first.append(
                    {
                        k: side * (p[k]["close"][29] - start)
                        for k in ("frozen", "relative", "live")
                    }
                )
                for name, listing in paths.items():
                    if name == "idle" and side != cfg["side"][0]:
                        continue
                    path = (
                        run[name]
                        if name not in ("even", "adaptive")
                        else run[name]["bars"]
                    )
                    result = risk(path, side)
                    listing.append(result)
                    if result["excursion"] >= 0.25:
                        outliers.append(
                            {
                                "code": code,
                                "seed": seed,
                                "side": side,
                                "path": name,
                                **result,
                            }
                        )
                for name, results in desks.items():
                    results.append(round_trip(run[name]["desk"]))
                records.append(events(run))
                del run
    return {
        "doses": sizes,
        "first_wave": summarize(first),
        "first_contrasts": feedback_contrasts(paired),
        "waves": summarize([e for v in records for e in v]),
        "each_wave": [
            describe([v[i]["effect"] for v in records]) for i in range(len(STARTS))
        ],
        "by_branch": {name: summarize(items) for name, items in paths.items()},
        "round_trips": {name: outcomes(results) for name, results in desks.items()},
        "outliers": outliers,
    }


def print_digest(label, d):
    v = d["waves"]
    b = d["by_branch"]
    print(
        label,
        "impact mean, median, p95",
        *[round(v["effect"][k], 1) for k in ("mean", "median", "p95")],
        "last20",
        round(v["effect20"]["mean"], 1),
        "floor live/even/adaptive",
        *[
            int(b[k]["floor"]["mean"] * b[k]["floor"]["count"] + 0.5)
            for k in ("live", "even", "adaptive")
        ],
        "max excursion",
        *[round(b[k]["excursion"]["max"], 3) for k in ("live", "even", "adaptive")],
        "cases >=25%",
        len(d["outliers"]),
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders", nargs="+", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    results = {}
    for folder in a.folders:
        d = analyze(folder)
        print_digest(folder.name, d)
        results[folder.name] = d
    a.out.parent.mkdir(exist_ok=True, parents=True)
    write(a.out, results)
