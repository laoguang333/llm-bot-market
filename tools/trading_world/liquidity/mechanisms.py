"""Matched switches: reference, anchoring, activity and live quoting."""

import argparse
import json
from pathlib import Path

import numpy as np

from tools.trading_world.scenario import CODES

from .impact import ci, loads, mean, mid


def read(folder, code):
    cfg = json.loads((folder / f"{code}.json").read_text("utf8"))
    assert cfg["mechanisms"]
    rows = []
    for run in cfg["cases"]:
        seed = run["job"]["seed"]
        with (folder / f"{code}-{seed}.jsonl").open("rb") as f:
            for line in f:
                x = loads(line)
                side = x["side"]
                d = {
                    "seed": seed,
                    "side": side,
                    "start": x["start"],
                    "arm": x["arm"],
                    "mode": x["mode"],
                }
                for k, a, b in zip(x["slots"], x["actual"], x["idle"], strict=True):
                    d[f"price{k}"] = side * (a["top"]["last"] - b["top"]["last"])
                    d[f"mid{k}"] = side * (mid(a["top"]) - mid(b["top"]))
                    d[f"qty{k}"] = a["qty"]
                    d[f"activity{k}"] = a["decisions"] - b["decisions"]
                    d[f"volume{k}"] = (
                        a["flow"]["volume"] - a["qty"] - b["flow"]["volume"]
                    )
                    for i in range(3):
                        d[f"net{k}_{i}"] = side * (
                            a["flow"]["net"][i] - b["flow"]["net"][i]
                        )
                rows.append(d)
    return np.rec.fromrecords([tuple(r.values()) for r in rows], names=list(rows[0]))


def analyze(data):
    result = {}
    for name in np.unique(data["arm"]):
        g = data[data["arm"] == name]
        modes = {k: g[g["mode"] == k] for k in np.unique(g["mode"])}
        base = modes["base"]
        assert len(base)
        result[name] = {}
        for key, r in modes.items():
            for k in ["seed", "start", "side"]:
                np.testing.assert_array_equal(base[k], r[k])
            if key in ("history", "anchor", "flat"):
                # No new native plan, no rate update until the 10 s close.
                for q in ("qty20", "price20", "mid20"):
                    np.testing.assert_equal(base[q], r[q])
            out = {}
            for k in (1, 10, 20, 40, 60, 120, 240, 720):
                diff = r[f"price{k}"] - base[f"price{k}"]
                out[k] = {
                    "n": len(r),
                    "impact": mean(r[f"price{k}"]),
                    "mid": mean(r[f"mid{k}"]),
                    "qty": mean(r[f"qty{k}"]),
                    "decisions": mean(r[f"activity{k}"]),
                    "extra": mean(r[f"volume{k}"]),
                    "net": [mean(r[f"net{k}_{i}"]) for i in range(3)],
                    "change": mean(diff),
                    "diff_ci": ci(diff, r["seed"]),
                    "abs_change": mean(abs(diff)),
                }
            result[name][key] = out
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = p.parse_args()
    result = {}
    for code in args.codes:
        d = read(args.folder, code)
        np.savez_compressed(args.folder / f"{code}-mechanisms.npz", data=d)
        result[code] = analyze(d)
        for arm in result[code]:
            print(
                code,
                arm,
                {k: round(r[120]["impact"], 2) for k, r in result[code][arm].items()},
                flush=True,
            )
    (args.folder / "effects.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
