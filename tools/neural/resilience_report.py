"""Reconcile order flows and compare later, equally sized pulses against matched stops."""

import argparse
import gzip
import json
import os
from pathlib import Path

import numpy as np
from acceptance_report import natural, reference
from resilience_run import ARMS, STAGES, check, spec, windows_build_budget
from resilience_stats import DEST, measures, median, save, sequence, summarize

START = np.arange(60, 310, 50)
PUSH = START[:, None] + np.arange(30)
REST = START[:, None] + 30 + np.arange(20)
WINDOW = START[:, None] - 20 + np.arange(70)


def read(folder, code, arm, seed, prefix):
    with gzip.open(folder / f"{code}-{arm}-{seed}.json.gz") as f:
        w = json.load(f)
    check(w)
    params = spec(code, arm, seed, prefix)
    for key, value in params.items():
        if key == "acceptance":
            for k, v in value["resilience"].items():
                assert w["job"][key]["resilience"][k] == v
        elif key == "shift":
            assert np.float32(w["job"][key]) == np.float32(value)
        else:
            assert w["job"][key] == value
    return w


def waves(worlds, start_case):
    paths = [w["cases"][start_case : start_case + 5] for w in worlds]
    full = [p[-1] for p in paths]
    bars = np.array([p["bars"] for p in full])
    x = measures(bars[:, WINDOW])
    stops = [[w["cases"][0], *p[:-1]] for w, p in zip(worlds, paths, strict=True)]
    stopped = np.array(
        [
            [c["bars"][i + 29][3] for c, i in zip(branches, START, strict=True)]
            for branches in stops
        ]
    )
    lots = bars[:, PUSH, 9].sum(2)
    q = np.array([p["dose"] for p in full])[:, None]
    end = bars[:, START + 29, 3]
    extra = end - stopped
    impact = np.divide(
        extra * 1000, lots, out=np.full(lots.shape, np.nan), where=lots > 0
    )
    episode = np.array([p["episode"] for p in full])
    exits = np.array([p["exits"] for p in full])
    assert np.array_equal(exits[:, 60:, 2], episode[:, :, 8])
    sizes = bars[:, PUSH, 4].sum(2)
    x.update(
        lots=lots,
        enough=lots >= q * 0.9,
        extra=extra,
        impact=impact,
        participation=lots / np.maximum(sizes, 1),
        first_active=episode[:, PUSH - 60, 0].sum(2),
        forced_buys=exits[:, PUSH, 2].sum(2),
        pause_forced_buys=exits[:, REST, 2].sum(2),
        pause_forced_sells=exits[:, REST, 3].sum(2),
        pause_harvest_sells=exits[:, REST, 5].sum(2),
        pause_harvest_buys=exits[:, REST, 4].sum(2),
        net_retail_buys=(
            bars[:, REST, 10]
            + exits[:, REST, 0]
            - bars[:, REST, 11]
            - exits[:, REST, 1]
        ).sum(2),
        pause60=np.array(
            [
                [c["bars"][i + 89][3] for c, i in zip(branches, START, strict=True)]
                for branches in paths
            ]
        )
        - end,
    )
    if "mid_close_twice" in full[0] and not worlds[0]["job"]["mixed"]:
        mid = np.array([p["mid_close_twice"] for p in full], dtype=float) / 2
        low_indices = np.argmin(bars[:, REST, 3], axis=2) + START + 30
        delta = mid[:, START + 29] - np.take_along_axis(mid, low_indices, axis=1)
        x.update(mid_known=np.isfinite(delta), mid_half=delta * 2 >= x["rise"])
    if full[0].get("no_response") or full[0].get("no_harvest"):
        alternate = np.array(
            [
                [c.get("no_response", c.get("no_harvest")) for c in branches]
                for branches in paths
            ]
        )
        assert alternate.shape == (len(worlds), 5, 20)
        x.update(
            disabled_rest=alternate[:, :, -1] - end,
            disabled_dip=np.maximum(0, end - alternate.min(2)),
            extra_dip=x["dip"] - np.maximum(0, end - alternate.min(2)),
        )
    if full[0].get("trimmed"):
        alt = np.array([[c["trimmed"] for c in branches] for branches in paths])
        x.update(
            trim_rest=alt[:, :, -1, 0] - end,
            trim_dip=np.maximum(0, end - alt[:, :, :, 0].min(2)),
            trim_buys=alt[:, :, :, 1].sum(2),
            trim_sells=alt[:, :, :, 2].sum(2),
        )
    return x


def wave_table(x):
    a = x["impact"]
    ok = (x["enough"][:, :1] & x["enough"]) & (a[:, :1] > 0)
    result = {
        **summarize(x),
        "five": sequence(x),
        "filled": x["enough"].sum(0).tolist(),
        "positive_extra": (x["extra"] > 0).sum(0).tolist(),
        "first_positive_and_filled": ok.sum(0).tolist(),
        "weaker_by_quarter": (ok & (a <= 0.75 * a[:, :1])).sum(0).tolist(),
        "breaks": x["strong"].sum(0).tolist(),
        "rise_two_units": ((x["unit"] > 0) & (x["rise"] >= 2 * x["unit"]))
        .sum(0)
        .tolist(),
        "half_on_break": (x["strong"] & x["half_touch"]).sum(0).tolist(),
        "medians": {
            k: [median(v[np.isfinite(v)]) for v in vals.T]
            for k, vals in x.items()
            if vals.dtype != bool
        },
    }
    strong = x["strong"]
    half = x["half_touch"] & strong
    if "mid_known" in x:
        result["mid_known_on_half"] = int(x["mid_known"][half].sum())
        result["mid_confirmed_half"] = int(x["mid_half"][half].sum())
    if "disabled_dip" in x:
        alternative = x["disabled_dip"] * 2 >= x["rise"]
        result["switch_off_after_break"] = {
            "half_touch": int(alternative[strong].sum()),
            "lost": int((half & ~alternative).sum()),
            "gained": int((alternative & strong & ~half).sum()),
            "down": int((strong & (x["disabled_rest"] <= -x["unit"])).sum()),
            "dip_units": median(x["disabled_dip"][strong] / x["unit"][strong]),
            "extra_dip_units": median(x["extra_dip"][strong] / x["unit"][strong]),
        }
    if "trim_dip" in x:
        alt = 2 * x["trim_dip"] >= x["rise"]
        result["trim_after_break"] = {
            "half_touch": int(alt[strong].sum()),
            "lost": int((half & ~alt).sum()),
            "gained": int((alt & strong & ~half).sum()),
            "down": int((strong & (x["trim_rest"] <= -x["unit"])).sum()),
            "dip_units": median(x["trim_dip"][strong] / x["unit"][strong]),
            "less": int((x["trim_rest"][strong] < x["rest"][strong]).sum()),
            "more": int((x["trim_rest"][strong] > x["rest"][strong]).sum()),
            "buy_total": int(x["pause_forced_buys"][strong].sum()),
            "sell_total": int(x["pause_forced_sells"][strong].sum()),
            "trim_buy_total": int(x["trim_buys"][strong].sum()),
            "trim_sell_total": int(x["trim_sells"][strong].sum()),
        }
    return result


def book(worlds):
    b = np.array([w["cases"][0]["bars"] for w in worlds])
    warm = [w["warm"]["close"][-1] for w in worlds]
    return {
        "worlds": len(worlds),
        "warm_close": [min(warm), max(warm)],
        "warm_floor": sum(w["warm"]["floor_minutes"] > 0 for w in worlds),
        "warm_doubled": sum(w["warm"]["max"] >= 20000 for w in worlds),
        "volume": median(b[:, :, 4]),
        "depth": float(b[:, :, 7].sum() / max(1, 2 * b[:, :, 5].sum())),
        "spread": float(b[:, :, 6].sum() / max(1, b[:, :, 5].sum())),
        "two_sided": float(b[:, :, 5].mean() / 30),
        "rules": {
            rule["rule"]: {
                "median": median([w["rules"][i]["net"] for w in worlds]),
                "wins": sum(w["rules"][i]["net"] > 0 for w in worlds),
                "open": sum(w["rules"][i]["residual"] != 0 for w in worlds),
            }
            for i, rule in enumerate(worlds[0]["rules"])
        },
    }


def verify_replay(world, baseline):
    # The optional, post-stop margin control cannot change any observed path.
    assert world["warm"] == baseline["warm"] and world["rules"] == baseline["rules"]
    for new, old in zip(world["cases"], baseline["cases"], strict=True):
        for key in ("bars", "episode", "exits", "mid_close_twice", "held"):
            assert new[key] == old[key], key


def combined_baseline():
    """Pool only the unmodified arm, keeping five products and waves together by seed."""
    data = []
    for stage in ["confirm", "follow"]:
        with gzip.open(DEST / f"{stage}-waves.json.gz") as f:
            data.extend(r for r in json.load(f) if r["arm"] == "lines")
    seeds = sorted({r["seed"] for r in data})
    rng = np.random.default_rng(95491)
    draw = rng.integers(0, len(seeds), (5000, len(seeds)))
    result = {"seeds": seeds}
    for size in ["low", "high"]:
        rows = sorted(
            (r for r in data if r["size"] == size),
            key=lambda r: (r["seed"], r["code"], r["wave"]),
        )
        assert len(rows) == len(seeds) * 25
        assert len({(r["code"], r["seed"], r["wave"]) for r in rows}) == len(rows)
        x = {
            k: np.array([r[k] for r in rows]).reshape(-1, 5)
            for k in (
                "extra",
                "enough",
                "impact",
                "unit",
                "rise",
                "rest",
                "dip",
                "positive",
                "strong",
                "half_touch",
                "half_end",
                "failed",
                "down",
                "up",
                "two_unit_dip",
                "neg_bars",
                "mid_half",
                "mid_known",
                "participation",
            )
        }
        out = result[size] = wave_table(x)
        pos = x["positive"].all(1)
        out["fifth_up_without_fifth_given_five"] = int(
            (x["rise"][pos, 4] > x["extra"][pos, 4]).sum()
        )

        def counts(mask):
            return mask.reshape(len(seeds), -1).sum(1)[draw].sum(1)

        def interval(num, den):
            valid = den > 0
            return np.quantile(num[valid] / den[valid], [0.025, 0.975]).tolist()

        out["bootstrap_half_on_break"] = interval(
            counts(x["strong"] & x["half_touch"]), counts(x["strong"])
        )
        out["late"] = []
        for j in (3, 4):
            ok = x["enough"][:, 0] & x["enough"][:, j]
            change = x["impact"][:, j] - x["impact"][:, 0]
            out["late"].append(
                {
                    "wave": j + 1,
                    "both_filled": int(ok.sum()),
                    "weaker": int((ok & (change < 0)).sum()),
                    "stronger": int((ok & (change > 0)).sum()),
                    "bootstrap_weaker": interval(counts(ok & (change < 0)), counts(ok)),
                }
            )
    save("baseline.json", result)


def archive(name, data):
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf8")
    (DEST / name).write_bytes(gzip.compress(payload, mtime=0))


def report(folder, stage, arms, original=None):
    codes, seeds = STAGES[stage]
    calibration = reference(20260701, 20260831)
    test = reference(20260901, 20261030)
    results = {"stage": stage, "seeds": list(seeds), "arms": {}}
    rows = []
    for arm in arms:
        grouped = {
            c: [read(folder, c, arm, s, k % 4 + 1) for k, s in enumerate(seeds)]
            for c in codes
        }
        products = results["arms"][arm] = {}
        for code, group in grouped.items():
            if stage == "screen":
                # The exploratory runs preceded the midpoint and switch-off probes.
                for world in group:
                    for case in world["cases"]:
                        case.pop("mid_close_twice", None)
                        case.pop("no_response", None)
            if original:
                for k, w in enumerate(group):
                    verify_replay(w, read(original, code, "lines", seeds[k], k % 4 + 1))
            b = np.array([w["cases"][0]["bars"] for w in group]).reshape(-1, 60, 13)
            n = natural(b, calibration[code], test[code], b)
            products[code] = {
                "idle": book(group),
                "natural": {k: n[k] for k in ("score", "limits", "pass", "sim_range")},
            }
        all_worlds = [w for group in grouped.values() for w in group]
        products["pooled"] = {"idle": book(all_worlds)}
        for label, index in [("low", 1), ("high", 6)]:
            arrays = []
            for code, group in grouped.items():
                x = waves(group, index)
                arrays.append(x)
                products[code][label] = wave_table(x)
                for i, seed in enumerate(seeds):
                    for j in range(5):
                        rows.append(
                            {
                                "arm": arm,
                                "code": code,
                                "seed": seed,
                                "size": label,
                                "wave": j + 1,
                                **{
                                    k: v[i, j].item() if np.isfinite(v[i, j]) else None
                                    for k, v in x.items()
                                },
                            }
                        )
            pooled = {k: np.concatenate([x[k] for x in arrays]) for k in arrays[0]}
            products["pooled"][label] = wave_table(pooled)
            print(arm, label, products["pooled"][label]["breakouts"], flush=True)
    name = "risk" if original else stage
    if stage in ("screen", "pilot"):
        # Keep all observations in the row archive. Only summarize the small pilots once.
        for arm in results["arms"].values():
            for code in codes:
                del arm[code]
    DEST.mkdir(exist_ok=True)
    archive(f"{name}.json.gz", results)
    archive(f"{name}-waves.json.gz", rows)
    if (
        stage == "follow"
        and "lines" in arms
        and (DEST / "confirm-waves.json.gz").exists()
    ):
        combined_baseline()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("arms", nargs="+", choices=ARMS)
    parser.add_argument(
        "--original", type=Path, help="baseline folder for the risk replay"
    )
    args = parser.parse_args()
    if ("risk" in args.arms or args.original) and not (
        args.original and args.arms == ["risk"] and args.stage == "confirm"
    ):
        parser.error(
            "use 'confirm risk --original BASELINE_DIR' for a paired margin replay"
        )
    if os.name == "nt":
        windows_build_budget()
    report(args.folder, args.stage, args.arms, args.original)
