"""Summarize archived multi-horizon jobs, counting shared quiet paths only once."""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np
from acceptance_report import natural, reference
from horizon_run import SCALE, verify
from plan_stats import summarize, waves
from resilience_stats import measures


def summarize_idle(code, worlds, cal, test):
    rows = [r for w in worlds for r in w["idle"]]
    a = np.asarray([r["bar"] for r in rows]).reshape(-1, 60, 5)
    result = natural(a, cal, test, a)
    v = float(np.median(a[:, :, 4]))
    n = sum(r["quotes"] for r in rows)
    total = np.sum([r["flow"] for r in rows], axis=0)
    requested = sum(r["requested"] for r in rows)
    return {
        "passed": result["pass"],
        "event_pass": result["event_pass"],
        "scores": result["score"],
        "limits": result["limits"],
        "events": result["sim_events"],
        "average_distance": float(result["score"]["all"]),
        "volume": v,
        "reference_volume": SCALE[code]["reference_volume"],
        "volume_ratio": v / SCALE[code]["reference_volume"],
        "flows": total.tolist(),
        "spread": sum(r["spread"] for r in rows) / max(1, n),
        "side_depth": sum(r["depth"] for r in rows) / max(1, n) / 2,
        "two_sided": n / (120 * len(rows)),
        "background_fill": float(total[:4].sum() / max(1, requested)),
    }


def bars(rows):
    return np.asarray([r["bar"] for r in rows])


def exposure(w):
    """Direct counterparties vs additional signed inventory in matched worlds."""
    live, idle = w["live"], w["idle"]
    sign = w["job"]["direction"]

    def held(t):
        # Background active and quoting accounts can move in opposite directions.
        # The aggregate includes only inventory *additional* to the control.
        amount = sign * sum(r["whale"] for r in live[:t])
        a, ref = live[t - 1], idle[t - 1]
        scalp = sign * (ref["scalper_pos"] - a["scalper_pos"])
        background = sign * (sum(ref["background_pos"]) - sum(a["background_pos"]))
        retail = amount - scalp - background
        if w["job"]["retail"] == 0:
            assert retail == 0
        return [retail, scalp, background]

    def profit(rows):
        gross = rows[309]["scalper_mark"] - rows[59]["scalper_mark"]
        sides = sum(r["scalper_sides"] for r in rows[60:310])
        return [gross, sides, gross - 0.5 * sides]

    return {
        "direct": np.sum([r["counterpart"] for r in live], axis=0).tolist(),
        "after_first": held(110),
        "fifth_end": held(290),
        "after_five": held(310),
        "scalpers_live": profit(live),
        "scalpers_idle": profit(idle),
    }


def episode(code, arm, w):
    j = w["job"]
    direction = j["direction"]
    a = bars(w["idle"])
    b, m, c = [bars(w[key]) for key in ("frozen", "relative", "live")]
    # Reflect open/high/low/close for downward tests. A symmetric low is a high.
    oriented = c.copy()
    if direction < 0:
        oriented[:, :4] = -c[:, [0, 2, 1, 3]]
    start = 60 + np.arange(5) * 50
    end = start + 29
    x = measures(oriented[start[:, None] + np.arange(-20, 50)][None, :, :, :])
    x = {k: r[0] for k, r in x.items()}
    strong = x["strong"]
    deep = x["half_touch"] & x["two_unit_dip"]
    flow = {
        kind: np.array(
            [sum(abs(r["whale"]) for r in w[kind][i : i + 30]) for i in start]
        )
        for kind in ["live", "frozen", "relative"]
    }
    without = bars(w["without_fifth"])
    effect = direction * (c[end[-1], 3] - without[29, 3])
    gain = direction * (c[end[0], 3] - a[end[0], 3])
    r = {
        "code": code,
        "arm": arm,
        "side": direction,
        "seed": j["seed"],
        "dose": j["dose"],
        "filled": int((flow["live"] >= j["dose"] * 0.9).sum()),
        "frozen_filled": int((flow["frozen"] >= j["dose"] * 0.9).sum()),
        "first_ok": int(x["unit"][0] > 0 and x["rise"][0] >= x["unit"][0] * 2),
        "breaks": int(strong.sum()),
        "half": int((strong & x["half_touch"]).sum()),
        "deep": int((deep & strong).sum()),
        "all_deep": int(deep.sum()),
        "five": int(x["positive"].all()),
        "five_deep": int(x["positive"].all() and deep.any()),
        "late": int(x["positive"].all() and deep[3:].any()),
        "same_without": int(
            x["positive"].all() and direction * (without[29, 3] - without[0, 0]) > 0
        ),
        "first": int(gain),
        "fifth": int(effect),
        "paired": int(min(flow["live"][0], flow["live"][-1]) >= 0.9 * j["dose"]),
        "first_per_k": 1000 * gain / max(1, int(flow["live"][0])),
        "fifth_per_k": 1000 * effect / max(1, int(flow["live"][-1])),
        "below": int(effect * flow["live"][0] < gain * flow["live"][-1]),
        "first_fills": [int(flow[k][0]) for k in ["frozen", "relative", "live"]],
        "first_effect": (
            direction * (np.stack([b, m, c])[:, 89, 3] - a[89, 3])
        ).tolist(),
        "stop_effect": (
            direction * (np.stack([b, m, c])[:, 109, 3] - a[109, 3])
        ).tolist(),
        "strong_dips": (x["dip"][strong] / x["unit"][strong]).tolist(),
        "even": w["even"]["desk"],
        "adaptive": w["adaptive"]["desk"],
    }
    r["exposure"] = exposure(w)
    if "without_middle" in w:
        r["plans"] = waves(w)
        assert r["plans"]["waves"][0]["effect"] == r["first"]
        assert r["plans"]["waves"][4]["effect"] == r["fifth"]
        assert sum(e["breakout"] for e in r["plans"]["waves"]) == r["breaks"]
    return r


def median(x):
    return float(np.median(x)) if len(x) else None


def grouped_diff(rows, fn):
    # Both directions and all instruments in one seed are a single cluster.
    values = np.asarray([fn(r) for r in rows], float)
    seeds = np.asarray([r["seed"] for r in rows])
    groups = np.unique(seeds)
    parts = np.asarray(
        [
            [np.nansum(values[seeds == s]), np.isfinite(values[seeds == s]).sum()]
            for s in groups
        ]
    )
    if parts[:, 1].sum() == 0:
        return None
    ids = np.random.default_rng(1313).integers(len(groups), size=(5000, len(groups)))
    t = parts[ids].sum(1)
    t = t[t[:, 1] > 0]
    return [
        float(np.nanmean(values)),
        *np.quantile(t[:, 0] / t[:, 1], [0.025, 0.975]).tolist(),
    ]


def tally(rows):
    agg = {
        k: sum(r[k] for r in rows)
        for k in (
            "filled",
            "frozen_filled",
            "first_ok",
            "breaks",
            "half",
            "deep",
            "all_deep",
            "five",
            "five_deep",
            "late",
            "same_without",
            "paired",
        )
    }
    agg.update(
        paths=len(rows),
        first_impact=median([r["first_per_k"] for r in rows if r["paired"]]),
        fifth_impact=median([r["fifth_per_k"] for r in rows if r["paired"]]),
        fifth_smaller=sum(r["below"] * r["paired"] for r in rows),
        first_fills=np.mean([r["first_fills"] for r in rows], axis=0).tolist(),
        strong_dip=median([x for r in rows for x in r["strong_dips"]]),
    )
    for label in ("first_effect", "stop_effect"):
        agg[label] = np.mean([r[label] for r in rows], axis=0).tolist()
        agg[label + "_difference"] = grouped_diff(
            rows, lambda r, field=label: r[field][2] - r[field][1]
        )
    for name in ("even", "adaptive"):
        desks = [r[name] for r in rows]
        pnl = [d["net_flat"] for d in desks if d["net_flat"] is not None]
        agg[name] = {
            "flat": len(pnl),
            "win": sum(p > 0 for p in pnl),
            "median_net": median(pnl),
            "avg_entry_ratio": float(
                np.mean([r[name]["opened"] / (5 * r["dose"]) for r in rows])
            ),
            "margin": sum(d["margin_events"] > 0 for d in desks),
            "median_drawdown": median([d["max_drawdown"] for d in desks]),
        }

    def diff(r):
        a, b = r["adaptive"]["net_flat"], r["even"]["net_flat"]
        if a is None or b is None:
            return np.nan
        return (a - b) / r["adaptive"]["capital"] * 100

    agg["adaptive_pp"] = grouped_diff(rows, diff)
    agg["adaptive_wins"] = sum(diff(r) > 0 for r in rows)
    agg["exposure"] = {
        field: np.sum([r["exposure"][field] for r in rows], axis=0).tolist()
        for field in rows[0]["exposure"]
    }
    agg["scalpers_gross_wins"] = sum(
        r["exposure"]["scalpers_live"][0] > 0 for r in rows
    )
    agg["scalpers_net_wins"] = sum(r["exposure"]["scalpers_live"][2] > 0 for r in rows)
    agg["scalpers_net_diff"] = grouped_diff(
        rows,
        lambda r: r["exposure"]["scalpers_live"][2] - r["exposure"]["scalpers_idle"][2],
    )
    if "plans" in rows[0]:
        agg["plans"] = summarize(rows, grouped_diff)
    return agg


def report(folder, out):
    run = json.loads((folder / "run.json").read_text("utf8"))
    cal = reference(20260701, 20260831)
    test = reference(20260901, 20261030)
    seeds = range(run["seed"], run["seed"] + run["count"])
    summary = {
        "run": {k: v for k, v in run.items() if k not in ["models", "binary", "dest"]}
    }
    episodes = []
    chart = {}
    for arm in run["arms"]:
        quiet = {}
        rows = []
        for code in run["codes"]:
            unique = {}
            for seed in seeds:
                for side in run["side"]:
                    with gzip.open(
                        folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
                    ) as f:
                        w = json.load(f)
                    verify(w)
                    assert w["job"]["seed"] == seed and w["job"]["direction"] == side
                    if seed in unique:
                        assert unique[seed]["idle"] == w["idle"]
                    unique[seed] = w
                    if run["idle_only"]:
                        continue
                    rows.append(episode(code, arm, w))
                    # Preselected first seed. No best-path search.
                    if seed == run["seed"] and code == "p" and side == 1:
                        chart[arm] = {
                            k: bars(w[k]).tolist()
                            for k in (
                                "idle",
                                "live",
                                "frozen",
                                "relative",
                                "without_fifth",
                            )
                        }
            quiet[code] = summarize_idle(code, unique.values(), cal[code], test[code])
        result = summary[arm] = {
            "idle": quiet,
            "passed": sum(t["passed"] for t in quiet.values()),
            "distance": float(np.mean([t["average_distance"] for t in quiet.values()])),
        }
        if rows:
            episodes.extend(rows)
            result["all"] = tally(rows)
            result["sides"] = {
                str(k): tally([r for r in rows if r["side"] == k]) for k in run["side"]
            }
            result["products"] = {
                c: tally([r for r in rows if r["code"] == c]) for c in run["codes"]
            }
        print(
            arm,
            result["passed"],
            round(result["distance"], 3),
            {
                k: result.get("all", {}).get(k)
                for k in ["breaks", "half", "five", "five_deep", "same_without"]
            },
            flush=True,
        )
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n", "utf8"
    )
    for filename, data in [("episodes", episodes), ("chart", chart)]:
        raw = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
        (out / (filename + ".json.gz")).write_bytes(gzip.compress(raw, mtime=0))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    report(a.folder, a.out)
