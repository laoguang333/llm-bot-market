"""Reproduce the offline four-clock supply and demand experiment.

The main comparison includes endogenous feedback. The components run instead
uses identical starting books and a common tape of historical decisions.
"""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np

from tools.neural.cohort_ledger import curve_capacity
from tools.trading_world.scenario import CODES, ROOT

from .impact import ci, loads, mean
from .publish import curve, decode, detail, rounded

LENGTHS = (20, 120, 600, 3600)
LEGS = (0, 1, 2, 3, 4, 5, 8, 9)
ARMS = (
    "ioc50",
    "ioc500",
    "ioc5000",
    "wide5000",
    "rest500",
    "pace500",
    "pace2000",
    "pace5000",
)


def pair_indices(a, b, skip):
    """Pair on the decision, never the resulting fill. Missing quotes stay missing."""

    def index(r):
        keys = list(zip(r["seed"], r["start"], r["side"], strict=True))
        assert len(set(keys)) == len(keys)
        return {k: i for i, k in enumerate(keys)}

    x, y = index(a), index(b)
    drop = set(sorted(set(a["seed"]) | set(b["seed"]))[:skip])
    shared = sorted(k for k in x.keys() & y.keys() if k[0] not in drop)
    if not shared:
        raise ValueError("no paired starts left after dropping pilot seeds")
    return [x[k] for k in shared], [y[k] for k in shared]


def held_out(base, changed, skip):
    ia, ib = pair_indices(base, changed, skip)
    a, b = base[ia], changed[ib]
    result = {"n": len(a), "seeds": len(set(a["seed"]))}
    for key in ("q120", "last20", "last120", "last720", "empty", "band2"):
        # The refill estimate is conditional on both sweeps trading. Other
        # effects are intention to trade, including attempts with zero fills.
        mask = np.ones(len(a), dtype=bool)
        if key == "band2":
            mask = (a["first"] > 0) & (b["first"] > 0)
        if not mask.any():
            result[key] = {"n": 0}
            continue
        x, y = a[key][mask], b[key][mask]
        result[key] = {
            "n": len(x),
            "old": mean(x),
            "new": mean(y),
            "change": mean(y - x),
            "ci": ci(y - x, a["seed"][mask]),
        }
    return result


def queues(summary):
    return {
        **{
            k: summary[k]
            for k in (
                "n",
                "sessions",
                "depth",
                "half_volume",
                "blank",
                "both",
                "mean_half_lots",
                "mid_two_ticks",
                "quote_change",
                "all",
                "band",
                "levels",
                "minute",
            )
            if k in summary
        },
        "return": summary["events"]["one"]["ret2"],
        "restock": summary["events"]["loss"]["fill2"],
    }


def markets(old, new, parts, skip):
    source = [decode(p / "natural.json") for p in (old, new)]
    impact = [decode(p / "impact.json") for p in (old, new)]
    effects = decode(parts / "effects.json")
    results = {}
    for code in CODES:
        assert source[0][code]["real"] == source[1][code]["real"]
        configs = [decode(p / f"{code}.json") for p in (old, new)]
        assert configs[0]["arms"] == configs[1]["arms"]
        assert all(not cfg.get("elastic_refill") for cfg in configs)
        for a, b in zip(configs[0]["cases"], configs[1]["cases"], strict=True):
            assert a["job"]["execution"] == "tasks"
            assert b["job"] == {**a["job"], "execution": "curve"} and a["at"] == b["at"]
        batches = [dict(np.load(p / f"{code}-trials.npz")) for p in (old, new)]
        result = {"real": queues(source[0][code]["real"])}
        for i, key in enumerate(("tasks", "curve")):
            result[key] = {
                "quotes": queues(source[i][code]["sim"]),
                "orders": {k: curve(impact[i][code]["arms"][k]) for k in ARMS},
                "sweep": detail(batches[i]),
            }
        result["holdout"] = {
            k: held_out(batches[0][k], batches[1][k], skip)
            for k in ("ioc5000", "pace500", "pace2000")
        }
        result["parts"] = {
            arm: {
                mode: {
                    t: {k: series[t][k] for k in ("n", "qty", "impact", "diff_ci")}
                    for t in ("20", "120", "720")
                }
                for mode, series in rows.items()
            }
            for arm, rows in effects[code].items()
        }
        results[code] = result
    return results


def paired_scores(folder):
    """Fixed-draw counterfactual and the separately searched live market."""
    out = {}
    for code in CODES:
        files = sorted(folder.glob(f"{code}-private-*-+1.json.gz"))
        assert files
        sums = {}
        seeds = []
        for path in files:
            w = loads(gzip.decompress(path.read_bytes()))
            job = w["job"]
            assert job["execution"] == "curve" and job["paired"]
            seeds.append(job["seed"])
            for key in ("reference", "matched", "idle"):
                data = np.array([row["plans"]["outcomes"] for row in w[key]])
                assert data.shape == (480, 4, 5, 5)
                sums[key] = sums.get(key, 0) + data.sum(axis=0)
        np.testing.assert_equal(sums["reference"][:, :, 0], sums["matched"][:, :, 0])
        assert len(set(seeds)) == len(seeds)
        entry = {"seeds": sorted(seeds)}
        for key, data in sums.items():
            entry[key] = {}
            for group, section in (
                ("deadline", data[:, :2]),
                ("optional", data[:, 2:]),
            ):
                m = section.sum(axis=1)
                # Four clocks and their lot-weighted aggregate. Never use the
                # value score as a substitute for price impact or profitability.
                entry[key][group] = []
                for lots, taken, made, better, missed in [*m, m.sum(axis=0)]:
                    entry[key][group].append(
                        {
                            "assigned": int(lots),
                            "done": int(taken + made),
                            "rate": float((taken + made) / lots),
                            "improvement": int(better),
                            "missed": int(missed),
                        }
                    )
        out[code] = entry
    return out


def snapshot(spec, length, path, t, px):
    """Available at a single hypothetical price after half-step t."""
    spent = [0] * 10
    for at, leg, qty in path:
        if at > t:
            break
        spent[leg] += qty
    result = [0, 0]
    for leg in LEGS:
        j = leg % 8
        due = sum(
            qty[j]
            for times, qty in zip(spec["release"], spec["slow"], strict=True)
            if times[j] <= t
        )
        cap = curve_capacity(spec, length, t, leg, due, px)
        result[leg % 2] += max(0, cap - spent[leg])
    return result


def sample(path, minute=60):
    """Retain only the common four schedules and realized passive fills."""
    w = loads(gzip.decompress(path.read_bytes()))
    assert w["job"]["audit"] and w["job"]["plan_detail"]
    assert w["job"]["execution"] == "curve" and w["job"]["shock"] > 0
    example = {
        "seed": w["job"]["seed"],
        "code": path.name.split("-")[0],
        "minute": minute,
        "shock": w["shock"][minute]["whale"],
        "clocks": [],
    }
    for i, length in enumerate(LENGTHS):
        clock = {"length": length}
        for branch in ("idle", "shock"):
            rows = w[branch][minute : minute + (length + 119) // 120]
            first = rows[0]["plans"]
            j = next(j for j, x in enumerate(first["starts"]) if x[:2] == [i, 0])
            plan = first["ladder"]["schedules"][j]
            spec = {
                k: plan[k]
                for k in (
                    "total",
                    "slow",
                    "release",
                    "prices",
                    "terms",
                    "radius20",
                    "curve",
                )
            }
            if branch == "idle":
                clock["spec"] = spec
            else:
                assert clock["spec"] == spec
            amounts = {}
            for m, row in enumerate(rows):
                detail = row["plans"]["ladder"]
                reserve = set(detail.get("reserve_fills", []))
                for idx, (half, owner, task, side, signed, _px) in enumerate(
                    detail.get("task_fills", [])
                ):
                    at = 120 * m + half
                    if owner != i or at >= length or task < 2:
                        continue
                    assert signed < 0 and (idx not in reserve or task == 2)
                    leg = (8 if idx in reserve else 2 * (task - 2)) + side
                    amounts[at, leg] = amounts.get((at, leg), 0) - signed
            path_data = [[t, leg, q] for (t, leg), q in sorted(amounts.items())]
            clock[branch] = path_data
            # Offline JS replays arbitrary times. Check it against the Python
            # audit at the opening, all quarter boundaries and last half-step.
            checks = []
            anchor = plan["terms"]["anchor"]
            d = plan["curve"]["distance"]
            for t in (0, length // 4, length // 2, 3 * length // 4, length - 1):
                for offset in (-3 * d, -d, -1, 0, 1, d, 3 * d):
                    checks.append(
                        [
                            t,
                            anchor + offset,
                            *snapshot(plan, length, path_data, t, anchor + offset),
                        ]
                    )
            clock[branch + "_check"] = checks
        example["clocks"].append(clock)
    return example


def timing(dirs):
    """All twelve starts must be quotable within a market for that market's mean."""
    result = {code: {} for code in CODES}
    for key, root in zip(("tasks", "curve", "elastic"), dirs, strict=True):
        phase = decode(root / "phase.json")
        for code in CODES:
            source = decode(root / f"{code}.json")
            assert source.get("elastic_refill", False) == (key == "elastic")
            ref = decode(dirs[0] / f"{code}.json")
            for a, b in zip(ref["cases"], source["cases"], strict=True):
                execution = "tasks" if key == "tasks" else "curve"
                assert b["job"] == {**a["job"], "execution": execution}
                assert a["at"] == b["at"]
            result[code][key] = {}
            for arm in ("pace500", "pace2000"):
                rows = phase[code][arm]
                result[code][key][arm] = [
                    {
                        "second": int(step) / 2,
                        "n": row["n"],
                        "qty": row["mean"]["q120"],
                        "impact": row["mean"]["last120"],
                        "mid": row["mean"]["mid120"],
                        "diff": row["diff"],
                        "ci": row["ci"],
                    }
                    for step, row in sorted(rows.items(), key=lambda item: int(item[0]))
                ]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "curve", "components", "paired", "sample"):
        parser.add_argument(key, type=Path)
    parser.add_argument(
        "--skip", type=int, default=4, help="first seeds used in development"
    )
    parser.add_argument(
        "--out", type=Path, default=ROOT / "docs/retail-curves/evidence.js"
    )
    parser.add_argument(
        "--timing",
        nargs=3,
        type=Path,
        required=True,
        metavar=("BASE", "CURVE", "ELASTIC"),
    )
    a = parser.parse_args()
    if a.skip < 0:
        parser.error("--skip must be nonnegative")
    data = {
        "skip": a.skip,
        "markets": markets(a.base, a.curve, a.components, a.skip),
        "plans": paired_scores(a.paired),
        "example": sample(a.sample),
        "timing": timing(a.timing),
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(
        "const CURVES = "
        + json.dumps(
            rounded(data), ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        + ";\n",
        "utf8",
    )
    for code, m in data["markets"].items():
        print(code, m["holdout"]["ioc5000"]["q120"], m["holdout"]["pace500"]["last20"])


if __name__ == "__main__":
    main()
