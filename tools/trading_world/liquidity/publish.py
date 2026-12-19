"""Condense the four experiment batches for the offline report."""

import argparse
import json
from pathlib import Path

import numpy as np

from tools.trading_world.scenario import CODES, ROOT

from .impact import ci, mean, shares


def decode(path):
    return json.loads(path.read_text("utf8"))


def rounded(x):
    if isinstance(x, dict):
        return {str(k): rounded(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [rounded(v) for v in x]
    if isinstance(x, float):
        return round(x, 5)
    return x


def curve(g):
    # Sampled paths stay independent of the branch which exits at 60s.
    path = []
    for k, z in g["path"].items():
        path.append([int(k) / 2, z["last"], z["mid"], z["q"], z["two"]])
    return {
        "n": g["n"],
        "path": path,
        "ci": {k: g["path"][k]["ci"] for k in ("20", "120", "720")},
        "first": g["mean_first"],
        "final": g["mean_filled"],
        "mark": g["mark"],
        "paid": g["cost"],
        "positive": g["mark_gain"],
        "no_quote": g["empty"],
        "gap": g["empty_half"],
        "complete": g["success"],
        "exit": g.get("exit"),
        "net": g["path"]["120"]["net"],
        "extra": g["path"]["120"]["extra"],
    }


def contrasts(arms):
    output = {}
    for name in ("ioc500", "wide5000", "pace500"):
        a = arms[name]
        for k in (4, 10):
            key = f"{name}_wait{k}"
            b = arms[key]
            for f in ("start", "side", "seed", "first", "last1"):
                np.testing.assert_equal(a[f], b[f])
            stats = {"applied": mean(b["delayed"] > 0)}
            for x in ("last4", "last10", "last20", "last120", "q20"):
                dx = b[x] - a[x]
                stats[x] = [mean(dx), *ci(dx, b["seed"])]
            output[key] = stats
    return output


def detail(arms):
    large = arms["ioc5000"]
    wide = arms["wide5000"]
    shocked = large["first"] > 0
    r = large[shocked]
    return {
        "identical": int(np.sum(arms["ioc500"]["first"] == large["first"])),
        "identical_wide": int(np.sum(arms["wide500"]["first"] == wide["first"])),
        "n": len(large),
        "filled_n": len(r),
        "wide_pull": mean(wide["pull1"] >= 10),
        "changed": mean(large["displayed"] != large["allowed"]),
        "delta": np.percentile(
            abs(large["displayed"] - large["allowed"]), [50, 90, 99]
        ).tolist(),
        "refill": {
            k: {
                "again": mean(r[f"band{k}"] > 0),
                "prior": mean(r[f"better{k}"] > 0),
                "half": mean(2 * r[f"band{k}"] >= r["allowed"]),
                "lots": mean(r[f"band{k}"]),
                "by": shares(r, f"fresh{k}_"),
            }
            for k in [1, 2, 4, 10, 20]
        },
        "near": mean(r["allowed"]),
        "by": shares(r, "source"),
        "median": float(np.median(r["first"])),
        "cost_pct": [float(np.percentile(large["first"], q)) for q in (10, 50, 90)],
    }


def build(args):
    natural = decode(args.main / "natural.json")
    basic = decode(args.main / "impact.json")
    probes = decode(args.probe / "impact.json")
    mech = decode(args.effects / "effects.json")
    phase = decode(args.phase / "phase.json")
    index = {}
    for code in CODES:
        base = dict(np.load(args.main / f"{code}-trials.npz"))
        extra = dict(np.load(args.probe / f"{code}-trials.npz"))
        r = extra["wide5000"]
        matched = r["pull1"] >= 10
        n = natural[code]
        comp = {
            k: {a: v for a, v in n[k].items() if a != "events"} for k in ("real", "sim")
        }
        comp["matched"] = n["adjusted"]
        comp["events"] = {
            key: {k: n[key]["events"][k] for k in ("windows", "one", "loss", "large")}
            for key in ("real", "sim")
        }
        # The full trace is kept under runs/. These aggregates are sufficient
        # for the comparisons, including uncertainty on paired differences.
        effects = {}
        for arm, variants in mech[code].items():
            effects[arm] = {}
            for name, data in variants.items():
                effects[arm][name] = {
                    "sample": data["120"]["n"],
                    "path": [
                        [int(k) / 2, z["impact"], z["mid"], z["qty"]]
                        for k, z in data.items()
                    ],
                    "one_min": data["120"],
                    "six_min": data["720"],
                }
        index[code] = {
            "main": {k: curve(g) for k, g in basic[code]["arms"].items()},
            "probe": {k: curve(g) for k, g in probes[code]["arms"].items()},
            "compare": detail(base),
            "natural": comp,
            "delays": contrasts(extra),
            "mechanisms": effects,
            "phase": phase[code],
            "small": {k: mean(abs(extra["ioc1"][f"last{k}"])) for k in [20, 120, 720]},
            "pull": {
                "n": len(r),
                "large": int(matched.sum()),
                "ordinary": int(((r["next_group"] == 0) & matched).sum()),
            },
        }
    return rounded(index)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("main", "probe", "effects", "phase"):
        p.add_argument(k, type=Path)
    p.add_argument(
        "--output", type=Path, default=ROOT / "docs/retail-liquidity/evidence.js"
    )
    args = p.parse_args()
    data = build(args)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(
        "// Generated by tools.trading_world.liquidity.publish\nconst EVIDENCE = "
        + json.dumps(data, allow_nan=False, separators=(",", ":"))
        + ";\n",
        "utf8",
    )


if __name__ == "__main__":
    main()
