"""Examine intrabar extremes and two-sided book availability in native-plan runs."""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np
from plan_stats import STARTS, controls


def path_stats(w):
    sign = w["job"]["direction"]
    pulse = w["live"]
    stats = []
    for start, ref in zip(STARTS, controls(w), strict=True):
        rows = pulse[start : start + 30]
        a = np.array([r["bar"] for r in rows])
        b = np.array(ref[:30])
        z = sign * (a - b)
        high, low = (1, 2) if sign > 0 else (2, 1)
        stats.append(
            {
                "toward_extreme": float(z[:, high].mean()),
                "opposite_extreme": float(z[:, low].mean()),
                "close": float(z[:, 3].mean()),
                "end": int(z[-1, 3]),
                "both": sum(r["quotes"] for r in rows) / 3600,
                "execution": sum(abs(r["whale"]) for r in rows) / w["job"]["dose"],
                "range": float((a[:, 1] - a[:, 2]).mean()),
                "control_range": float((b[:, 1] - b[:, 2]).mean()),
            }
        )
    return stats


def mean(rows):
    return {k: float(np.mean([s[k] for s in rows])) for k in rows[0]}


def report(folder, out):
    cfg = json.loads((folder / "run.json").read_text("utf8"))
    result = {}
    for arm in cfg["arms"]:
        all_rows = []
        products = {}
        residual = []
        for code in cfg["codes"]:
            rows = []
            for seed in range(cfg["seed"], cfg["seed"] + cfg["count"]):
                for side in cfg["side"]:
                    with gzip.open(
                        folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
                    ) as fp:
                        w = json.load(fp)
                    rows.extend(path_stats(w))
                    for key in ("even", "adaptive"):
                        desk = w[key]["desk"]
                        if desk["residual"]:
                            residual.append([code, seed, side, key, desk["residual"]])
            products[code] = mean(rows)
            all_rows.extend(rows)
        result[arm] = {
            "n": len(all_rows),
            "mean": mean(all_rows),
            "products": products,
            "residual": residual,
        }
    out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    report(a.folder, a.out)
