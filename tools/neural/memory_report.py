"""Matched fifth-wave and pre-wave signals, computed from the archived experiments."""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np
from horizon_report import grouped_diff
from plan_stats import STARTS

MODES = ("local", "history", "macd", "timing", "limits", "execution")


def fifth(rows):
    if not rows:
        return {"count": 0}
    return {
        "count": len(rows),
        "rise": sum(r["last"]["rise"] > 0 for r in rows),
        "deep": sum(r["last"]["deep"] for r in rows),
        **{
            key: grouped_diff(rows, lambda r, k=key: r["last"][k])
            for key in ("effect", "solo", "previous_effect")
        },
    }


def at_start(rows, t):
    # The 30m plan may have begun 10 or 20 minutes ago.
    result = []
    for i, n in enumerate((1, 1, 5, 30)):
        trace = rows[t - t % n]["plans"]
        start = trace["starts"][i]
        assert start[0] == i and start[1] == 0
        result.append(trace["signals"][i])
    return result


def signals(folder, episodes):
    records = []
    activity = np.zeros((4, 3), int)
    for r in episodes:
        with gzip.open(
            folder / f"{r['code']}-private-{r['seed']}-{r['side']:+d}.json.gz"
        ) as f:
            w = json.load(f)
        sign = r["side"]
        live = w["live"]
        for row in live:
            trace = row["plans"]
            for start, signal in zip(trace["starts"], trace["signals"], strict=True):
                activity[start[0], int(signal[3]) // 5] += 1
        for t, q in zip(STARTS, r["plans"]["waves"], strict=True):
            state = np.array(at_start(live, t))
            records.append(
                {
                    "seed": r["seed"],
                    "impact": q["effect"],
                    "rise": int(q["rise"] > 0),
                    "deep": int(q["deep"]),
                    "run": sign * state[:, 2],
                }
            )

    def summary(rows):
        if not rows:
            return {"count": 0}
        return {
            "count": len(rows),
            "positive": sum(r["rise"] for r in rows),
            "deep": sum(r["deep"] for r in rows),
            "impact": grouped_diff(rows, lambda r: r["impact"]),
        }

    return {
        "volume_classes": activity.tolist(),
        "same_direction_repeated": [
            summary([r for r in records if r["run"][i] >= 2]) for i in range(4)
        ],
        "any_repeated": summary([r for r in records if r["run"].max() >= 2]),
        "others": summary([r for r in records if r["run"].max() < 2]),
    }


def analyze(root, runs, hold=False):
    result = {}
    all_modes = {}
    prefix = "hold-" if hold else ""
    sides = (1,) if hold else (1, -1, 0)
    for mode in ("history", "macd") if hold else MODES:
        with gzip.open(root / (prefix + mode) / "episodes.json.gz") as fp:
            rows = [r for r in json.load(fp) if r["arm"] == "private"]
        for r in rows:
            waves = r["plans"]["waves"]
            r["last"] = waves[-1]
            r["first_four"] = all(q["rise"] > 0 for q in waves[:4])
        all_modes[mode] = {(r["code"], r["seed"], r["side"]): r for r in rows}
        out = result[mode] = {}
        for side in sides:
            group = [r for r in rows if not side or r["side"] == side]
            out[str(side)] = {
                "all": fifth(group),
                "after_four": fifth([r for r in group if r["first_four"]]),
                "by_wave": [
                    grouped_diff(
                        group, lambda r, i=i: r["plans"]["waves"][i]["previous_effect"]
                    )
                    for i in range(5)
                ],
            }
        if runs:
            out["signals"] = signals(runs / ((prefix or "memory-") + mode), rows)
        print(mode, out["1"]["after_four"], flush=True)
    pairs = result["pairs"] = {}
    for new, old in [
        ("history", "local"),
        ("macd", "history"),
        ("timing", "macd"),
        ("limits", "macd"),
        ("execution", "macd"),
        ("execution", "local"),
    ]:
        if new not in all_modes or old not in all_modes:
            continue
        p, q = all_modes[new], all_modes[old]
        assert p.keys() == q.keys()
        delta = []
        for key, r in p.items():
            s = q[key]
            assert r["dose"] == s["dose"]
            delta.append(
                {
                    "seed": r["seed"],
                    "side": r["side"],
                    "five": r["five"] - s["five"],
                    "previous_effect": r["last"]["previous_effect"]
                    - s["last"]["previous_effect"],
                }
            )
        pairs[new + "-" + old] = {
            str(sign): {
                k: grouped_diff(
                    [d for d in delta if d["side"] == sign or sign == 0],
                    lambda r, k=k: r[k],
                )
                for k in ("five", "previous_effect")
            }
            for sign in sides
        }
    (root / (prefix + "comparison.json")).write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("docs/retail-memory"))
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--hold", action="store_true")
    args = parser.parse_args()
    analyze(args.root, args.runs, args.hold)
