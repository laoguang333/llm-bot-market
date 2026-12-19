"""Reduce the instrumented desk trials. Report an average impact per fork."""

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np

from tools.trading_world.scenario import CODES

try:
    from orjson import loads
except ImportError:
    from json import loads


def mid(t):
    return (t["bid"] + t["ask"]) / 2 if t["aq"] and t["bq"] else np.nan


def features(x, ctrl, net, volume, qty):
    t = x["start"]
    sign = x["side"]
    first = x["first"]
    visible = x["visible"]
    book = first["supply"]
    after = first["after"]
    before = first["before"]
    old = x["screen"]
    best = old["ask" if sign > 0 else "bid"]
    opposite = "aq" if sign > 0 else "bq"
    if t:
        assert all(old[k] == ctrl[k][t - 1] for k in old)
    r = {
        "start": t,
        "side": sign,
        "target": qty,
        "displayed": visible["band"],
        "total": visible["all"],
        "touch": old[opposite],
        "allowed": book["band"],
        "full": book["all"],
        "first": first["filled"],
        "immediate": sign * (after["last"] - before["last"]),
        "reach": sign * (after["last"] - best),
        "empty": float(not after[opposite]),
        "active_price": (
            sign * (first["value"] / first["filled"] - best)
            if first["filled"]
            else np.nan
        ),
        "cost": sign * (x["avg"] - mid(old)) if x["avg"] > 0 else np.nan,
        "orders": x["orders"],
        "delayed": x.get("delayed", 0),
        "next_group": (first.get("next") or [-2])[0],
        "next_pull": (
            sign * (after["last"] - first["next"][3]) if first.get("next") else np.nan
        ),
    }
    for i in range(3):
        r[f"source{i}"] = book["by"][i]
    for z in x["path"]:
        k = z["elapsed"]
        j = t + k - 1
        top = z["top"]
        r[f"last{k}"] = sign * (top["last"] - ctrl["last"][j])
        r[f"screen{k}"] = sign * (top["last"] - old["last"])
        r[f"pull{k}"] = sign * (after["last"] - top["last"])
        r[f"mid{k}"] = sign * (mid(top) - ctrl["mid"][j])
        r[f"q{k}"] = z["position"]
        r[f"empty{k}"] = int(not top[opposite])
        if k in (1, 2, 4, 10, 20, 60, 120, 240, 720):
            f = z["flow"]
            r[f"follow_vol{k}"] = (
                f["volume"] - z["position"] - (volume[t + k] - volume[t])
            )
            for i in range(3):
                r[f"aggr{k}_{i}"] = f["active"][i]
                r[f"rest{k}_{i}"] = f["passive"][i]
                r[f"net{k}_{i}"] = sign * (f["net"][i] - (net[i, t + k] - net[i, t]))
        if k == 120:
            r["mark"] = z["net"]
        if z["supply"] is not None:
            s = z["supply"]
            r[f"band{k}"] = s["band"]
            r[f"better{k}"] = s["at_or_better"]
            for i in range(3):
                r[f"fresh{k}_{i}"] = s["fresh"][i]
    if x["exit"]:
        e = x["exit"]
        r["exit_net"] = e["net"]
        r["exit_steps"] = e["steps"]
        for k, left in zip((1, 2, 4, 10, 20, 60, 120), e["left"], strict=True):
            r[f"left{k}"] = left
    return r


def reduce(db, folder, code):
    cfg = json.loads((folder / f"{code}.json").read_text("utf8"))
    arms = {a["name"]: a["qty"] for a in cfg["arms"]}
    collected = {k: [] for k in arms}
    for run in cfg["cases"]:
        seed = run["job"]["seed"]
        file = folder / f"{code}-{seed}"
        ctrl = db.execute(
            "from read_csv(?,header=true)", [str(file.with_suffix(".csv"))]
        ).fetchnumpy()
        assert len(ctrl["bid"]) == 57600
        ctrl["mid"] = np.where(
            (ctrl["bq"] > 0) & (ctrl["aq"] > 0), (ctrl["bid"] + ctrl["ask"]) / 2, np.nan
        )
        net = np.stack(
            [
                np.r_[0, np.cumsum(ctrl[c + "_net"])]
                for c in ("retail", "maker", "background")
            ]
        )
        volume = np.r_[0, np.cumsum(ctrl["volume"])]
        got = set()
        with file.with_suffix(".jsonl").open("rb") as fp:
            for line in fp:
                x = loads(line)
                key = x["arm"]
                if not x["start"]:
                    continue
                z = (x["start"], x["side"], key)
                assert z not in got
                got.add(z)
                row = features(x, ctrl, net, volume, arms[key])
                row["seed"] = seed
                collected[key].append(row)
        expected = {
            (t, side, k)
            for t in run["at"]
            if t
            for side in [1, -1]
            if ctrl["aq" if side == 1 else "bq"][t - 1]
            for k in arms
        }
        assert got == expected, file
    result = {}
    for k, rows in collected.items():
        record = np.rec.fromrecords(
            [tuple(r.values()) for r in rows], names=list(rows[0])
        )
        result[k] = record
    np.savez_compressed(folder / f"{code}-trials.npz", **result)
    return result


def ci(values, seeds):
    # Resample whole seed blocks including both directions and all times.
    valid = np.isfinite(values)
    groups, idx = np.unique(seeds[valid], return_inverse=True)
    qty = np.bincount(idx)
    sums = np.bincount(idx, weights=values[valid])
    draws = np.random.default_rng(1209).integers(len(groups), size=(4000, len(groups)))
    estimate = sums[draws].sum(1) / qty[draws].sum(1)
    return np.percentile(estimate, [2.5, 97.5]).tolist()


def mean(x):
    return float(np.nanmean(x))


def shares(r, prefix):
    values = np.array([r[f"{prefix}{i}"].sum() for i in range(3)], dtype=float)
    return (values / values.sum()).tolist() if values.sum() else None


def describe(r):
    good = r["q120"] > 0
    assert (r["q120"] <= r["target"]).all()
    out = {
        "n": len(r),
        "median_first": float(np.median(r["first"])),
        "mean_first": mean(r["first"]),
        "mean_filled": mean(r["q120"]),
        "target": int(r["target"][0]),
        "success": mean(r["q120"] == r["target"]),
        "no_fills": mean(~good),
        "empty": mean(r["empty"]),
        "empty_half": mean(r["empty1"]),
        "initial": mean(r["immediate"]),
        "price_change": mean(r["screen1"]),
        "hit_cost": mean(r["active_price"]),
        "cost": mean(r["cost"]) if np.isfinite(r["cost"]).any() else None,
        "sources": shares(r, "aggr120_"),
        "passive": shares(r, "rest120_"),
        "mark": mean(r["mark"]),
        "mark_gain": mean(r["mark"][good] > 0),
        "bought_passive": float(
            sum(r[f"rest120_{i}"].sum() for i in range(3)) / r["q120"].sum()
        ),
        "path": {},
    }
    for k in (1, 2, 4, 10, 20, 40, 60, 120, 121, 130, 140, 180, 240, 360, 600, 720):
        pt = {
            "last": mean(r[f"last{k}"]),
            "mid": mean(r[f"mid{k}"]),
            "two": mean(np.isfinite(r[f"mid{k}"])),
            "q": mean(r[f"q{k}"]),
            "positive": mean(r[f"last{k}"] > 0),
            "empty": mean(r[f"empty{k}"]),
        }
        if k in (1, 2, 20, 120, 240, 720):
            pt["ci"] = ci(r[f"last{k}"], r["seed"])
            pt["net"] = [mean(r[f"net{k}_{i}"]) for i in range(3)]
            pt["extra"] = mean(r[f"follow_vol{k}"])
        if k <= 20:
            pt["restored"] = mean(r[f"band{k}"])
            pt["new"] = shares(r, f"fresh{k}_")
            pt["better"] = mean(r[f"better{k}"] > 0)
        out["path"][k] = pt
    if "exit_net" in r.dtype.names:
        s = r[good]
        flat = s[s["left120"] == 0]
        out["exit"] = {
            "n": len(s),
            "flat": len(flat),
            "p_first": mean(s["left1"] == 0),
            "left_first": mean(s["left1"]),
            "left_end": mean(s["left120"]),
            "seconds": np.percentile(flat["exit_steps"] / 2, [50, 90]).tolist(),
            "mean": mean(flat["exit_net"]),
            "median": float(np.median(flat["exit_net"])),
            "win": mean(flat["exit_net"] > 0),
            "mark": mean(flat["mark"]),
            "cost": float((flat["mark"] - flat["exit_net"]).sum() / flat["q120"].sum()),
            "from_gain_to_loss": mean((flat["exit_net"] <= 0) & (flat["mark"] > 0)),
        }
    return out


def compare(arms):
    result = {}
    if "ioc500" in arms and "ioc5000" in arms:
        small, big = arms["ioc500"], arms["ioc5000"]
        same = small["first"] == big["first"]
        # Ensure numerical identity of all observed prices at the same fill.
        for k in ("last1", "last20", "last120", "last720", "mid720"):
            np.testing.assert_equal(small[k][same], big[k][same])
        result["same"] = mean(same)
        result["visible"] = np.percentile(big["displayed"], [10, 50, 90]).tolist()
        result["available"] = np.percentile(big["allowed"], [10, 50, 90]).tolist()
        result["changed"] = mean(big["allowed"] != big["displayed"])
        result["ratio"] = mean(big["allowed"] > big["displayed"] * 1.5)
        result["supply"] = shares(big, "source")
        for period in (20, 120):
            boundary = big["start"] % period == 0
            result[f"clock{period}"] = [
                {
                    "n": len(big[m]),
                    "before": mean(big["displayed"][m]),
                    "after": mean(big["allowed"][m]),
                }
                for m in (boundary, ~boundary)
                if m.any()
            ]
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--out", type=Path)
    p.add_argument("--reuse", action="store_true")
    args = p.parse_args()
    result = {}
    with duckdb.connect(config={"threads": 1, "preserve_insertion_order": True}) as db:
        for code in args.codes:
            arms = (
                dict(np.load(args.folder / f"{code}-trials.npz"))
                if args.reuse
                else reduce(db, args.folder, code)
            )
            result[code] = {
                "compare": compare(arms),
                "arms": {k: describe(r) for k, r in arms.items()},
            }
            print(code, result[code]["compare"], flush=True)
    (args.out or args.folder / "impact.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
