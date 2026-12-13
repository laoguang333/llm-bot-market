"""Reconcile actual maker inventory and measure downstream selling in paired forks."""

import gzip
import json

import numpy as np
from acceptance_report import natural, reference
from flow_run import STAGES, arguments, settings
from flow_train import DOC
from resilience_report import PUSH, REST, START, book, wave_table, waves
from resilience_run import check


def read(folder, stage, code, arm, seed, k):
    with gzip.open(folder / f"{code}-{arm}-{seed}.json.gz") as f:
        w = json.load(f)
    check(w)
    job = settings(code, arm, seed, k % 4 + 1, stage)
    for field, value in job.items():
        if field != "acceptance":
            assert w["job"][field] == value
    actual = w["job"]["acceptance"]["resilience"]
    config = job["acceptance"]["resilience"]
    assert actual["doses"] == config["doses"]
    if "flow" not in config:
        assert "flow" not in actual
        return w
    expected = {
        "makers_per_4000": 0,
        "constant_risk": False,
        "budget_pct": 0,
        "exit": "off",
        "stagger": False,
    }
    expected.update(config["flow"])
    assert {"stagger": False, **actual["flow"]} == expected
    count = expected["makers_per_4000"] * job["population"] // 4000
    for idx, path in enumerate(w["cases"]):
        d = np.array(path["desk"])
        assert d.shape == (480, 16) or (stage == "probe" and d.shape == (480, 14))
        assert ((d[:, 6] <= 3 * count) & (np.abs(d[:, 5]) <= d[:, 6])).all()
        assert (d[:, 4] <= np.array(path["bars"])[:, 9]).all()
        assert (d[:, 4] <= d[:, 1]).all()
        assert np.array_equal(
            np.diff(d[:, 5]), d[1:, 0] + d[1:, 2] - d[1:, 1] - d[1:, 3]
        )
        if d.shape[1] == 16:
            assert (d[:, 14:] <= d[:, 12:14]).all()
        if idx:
            rounds = path["rounds"]
            prev = w["cases"][0 if rounds == 1 else idx - 1]
            at = START[rounds - 1]
            assert prev["desk"][:at] == path["desk"][:at]
            assert len(path["no_loss"]) == 20 * int(expected["exit"] != "off")
            assert len(path["fixed_risk"]) == 20 * int(
                count > 0 and not expected["constant_risk"]
            )
            assert len(path.get("no_entries", [])) == 20 * int(expected["stagger"])
    return w


def enrich(group, case):
    x = waves(group, case)
    paths = [w["cases"][case : case + 5] for w in group]
    full = [p[-1] for p in paths]
    bars = np.array([p["bars"] for p in full])
    x["push_end"] = bars[:, START + 29, 3]
    x["below_start"] = x["rest"] + x["rise"] < 0
    if "desk" not in full[0]:
        return x
    d = np.array([p["desk"] for p in full])
    x.update(
        to_whale=d[:, PUSH, 4].sum(2),
        maker_net_sold=d[:, START - 1, 5] - d[:, START + 29, 5],
        maker_abs_stock=d[:, START + 29, 6],
        maker_net_bought_after=d[:, START + 49, 5] - d[:, START + 29, 5],
        maker_taker_cover=d[:, REST, 2].sum(2),
        clipped=d[:, PUSH, 8].sum(2),
        held_back=d[:, REST, 9].sum(2),
        state_sells=d[:, REST, 11].sum(2),
        loss_sell=d[:, REST, 13].sum(2),
        loss_buy=d[:, REST, 12].sum(2),
    )
    for key in ("no_loss", "fixed_risk", "no_entries"):
        if not full[0].get(key):
            continue
        alt = np.array([[f[key] for f in path] for path in paths])
        close = alt if alt.ndim == 3 else alt[..., 0]
        assert close.shape == (*x["rise"].shape, 20)
        x[key + "_dip"] = np.maximum(0, x["push_end"] - close.min(2))
        if key == "no_loss":
            x["no_loss_sell"] = alt[..., 2].sum(2)
        if key == "no_entries":
            # Only independent ordinary traders' active loss exits, excluding
            # both margin calls and scalp activity, after entries have resumed.
            x["late_sell"] = d[:, REST[:, 5:], 15].sum(2)
            x["late_buy"] = d[:, REST[:, 5:], 14].sum(2)
            x["late_sell_off"] = alt[:, :, 5:, 2].sum(2)
            x["late_buy_off"] = alt[:, :, 5:, 1].sum(2)
            x["early_sell"] = d[:, REST[:, :5], 15].sum(2)
            x["early_sell_off"] = alt[:, :, :5, 2].sum(2)
            x["late_change"] = bars[:, START + 49, 3] - bars[:, START + 34, 3]
            x["late_change_off"] = close[:, :, -1] - close[:, :, 4]
            mid = np.array([p["mid_close_twice"] for p in full], float)
            orig = mid[:, START + 49] - mid[:, START + 34]
            off = alt[:, :, -1, 3] - alt[:, :, 4, 3]
            valid = (alt[:, :, -1, 3] > 0) & (alt[:, :, 4, 3] > 0)
            x["late_mid_delta"] = np.where(valid, (orig - off) / 2, np.nan)
    return x


def paired_interval(delta, mask, seeds):
    """Group all products, sizes (when pooled) and waves by world seed."""
    valid = mask & np.isfinite(delta)
    sums = np.where(valid, delta, 0).reshape(-1, seeds, 5).sum((0, 2))
    counts = valid.reshape(-1, seeds, 5).sum((0, 2))
    if not valid.any():
        return None
    rng = np.random.default_rng(95688)
    draw = rng.integers(0, seeds, (5000, seeds))
    n = counts[draw].sum(1)
    samples = sums[draw].sum(1)[n > 0] / n[n > 0]
    return {
        "n": int(valid.sum()),
        "clusters": int((counts > 0).sum()),
        "mean": float(delta[valid].mean()),
        "ci": np.quantile(samples, [0.025, 0.975]).tolist(),
        "above": int((delta[valid] > 0).sum()),
        "below": int((delta[valid] < 0).sum()),
    }


def impact(x, seeds):
    strong = x["strong"]
    result = {}
    if "to_whale" not in x:
        return result
    for key in (
        "lots",
        "to_whale",
        "maker_net_sold",
        "maker_abs_stock",
        "maker_net_bought_after",
        "maker_taker_cover",
        "clipped",
        "held_back",
        "state_sells",
        "loss_sell",
        "loss_buy",
        "no_loss_sell",
        "late_sell",
        "late_sell_off",
        "late_buy",
        "late_buy_off",
        "early_sell",
        "early_sell_off",
    ):
        if key in x:
            result[key] = [int(x[key].sum()), int(x[key][strong].sum())]
    for key in ("no_loss", "fixed_risk", "no_entries"):
        if key + "_dip" not in x:
            continue
        alt = 2 * x[key + "_dip"] >= x["rise"]
        result[key] = {
            "half": int((alt & strong).sum()),
            "only_on": int((~alt & strong & x["half_touch"]).sum()),
            "only_off": int((alt & strong & ~x["half_touch"]).sum()),
        }
    if "late_sell" in x:
        for label, select in (("all", np.ones_like(strong)), ("breaks", strong)):
            result[label] = {
                name: paired_interval(delta, select, seeds)
                for name, delta in (
                    ("extra_sell", x["late_sell"] - x["late_sell_off"]),
                    ("extra_buy", x["late_buy"] - x["late_buy_off"]),
                    ("extra_points", x["late_change"] - x["late_change_off"]),
                    ("extra_mid", x["late_mid_delta"]),
                )
            }
    return result


def archive(name, result):
    DOC.mkdir(exist_ok=True, parents=True)
    raw = json.dumps(result, allow_nan=False, separators=(",", ":")).encode("utf8")
    (DOC / name).write_bytes(gzip.compress(raw, mtime=0))


def report(folder, stage, arms):
    if "split" in arms:
        raise ValueError("use flow_split.py with the private-arm reference")
    codes, seeds = STAGES[stage]
    calibration = reference(20260701, 20260831)
    test = reference(20260901, 20261030)
    results = {"stage": stage, "seeds": list(seeds), "arms": {}}
    rows = []
    for arm in arms:
        combined = {"low": [], "high": []}
        products = results["arms"][arm] = {}
        idle = []
        for code in codes:
            group = [
                read(folder, stage, code, arm, seed, k) for k, seed in enumerate(seeds)
            ]
            data = np.array([w["cases"][0]["bars"] for w in group]).reshape(-1, 60, 13)
            ref = natural(data, calibration[code], test[code], data)
            products[code] = {
                "idle": book(group),
                "natural": {
                    k: ref[k] for k in ("score", "limits", "pass", "event_pass")
                },
            }
            for w in group:
                idle.append({**w, "cases": [w["cases"][0]]})
            for size, case in [("low", 1), ("high", 6)]:
                x = enrich(group, case)
                combined[size].append(x)
                products[code][size] = wave_table(x)
                for i, seed in enumerate(seeds):
                    for j in range(5):
                        rows.append(
                            {
                                "code": code,
                                "seed": seed,
                                "arm": arm,
                                "wave": j + 1,
                                "size": size,
                                **{
                                    k: v[i, j].item() if np.isfinite(v[i, j]) else None
                                    for k, v in x.items()
                                },
                            }
                        )
        pooled = products["pooled"] = {"idle": book(idle)}
        if "desk" in idle[0]["cases"][0]:
            d = np.array([w["cases"][0]["desk"] for w in idle])
            # Exclude the first minute, whose opening inventory is not exported.
            gross = d[:, -1, 7] - d[:, 0, 7]
            turnover = d[:, 1:, :4].sum((1, 2))
            pooled["desk"] = {
                "gross": int(gross.sum()),
                "turnover": int(turnover.sum()),
                "positive_after_half": int((2 * gross > turnover).sum()),
            }
        both = []
        for size, arrays in combined.items():
            x = {k: np.concatenate([a[k] for a in arrays]) for k in arrays[0]}
            both.append(x)
            pooled[size] = {**wave_table(x), "flow": impact(x, len(seeds))}
            r = pooled[size]["breakouts"]
            print(arm, size, r["n"], r["half_touch"], r["dip_units"], flush=True)
        pooled["both"] = impact(
            {k: np.vstack([a[k] for a in both]) for k in both[0]}, len(seeds)
        )
    archive(stage + ".json.gz", results)
    archive(stage + "-waves.json.gz", rows)


if __name__ == "__main__":
    args = arguments()
    report(args.folder, args.stage, args.arms)
