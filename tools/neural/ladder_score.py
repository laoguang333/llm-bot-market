"""October distribution scores for next-bar instructions. Never reads a simulation."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from ladder_budget import FLIP, POOL, budgets, decode
from retail_run import windows_build_budget

ROOT = Path(__file__).resolve().parents[2]
CODES = ["v", "l", "pp", "p", "bu"]
POLICIES = ("unconditional", "macd", "ladder")
METRICS = ("budget", "quarters", "tolerance")


def linear(layer, x):
    b = np.array(layer["bias"], dtype="f")
    w = np.array(layer["weight"], dtype="f").reshape(len(b), -1)
    return x @ w.T + b


def predict(h, x, legacy=False):
    x = np.array(x, dtype="f")
    center, scale = [np.array(h[k], dtype="f") for k in ("center", "scale")]
    net = h["nets"][2] if legacy else h

    def run(direction):
        z = x.copy()
        z[:, ::2] *= direction
        z = np.clip((z - center) / scale, -5, 5)
        return linear(net["output"], np.tanh(linear(net["input"], z)))

    a, b = run(1), run(-1)
    if legacy:
        flip = np.arange(15).reshape(3, 5)[:, ::-1].flatten()
        return np.array(h["bias"], dtype="f") + 0.5 * (a + b[:, flip])
    return 0.5 * (a[:, :4] + b[:, :4] * FLIP), np.clip(
        0.5 * (a[:, 4:] + b[:, 4:]), -2, 1
    )


def quarters(raw, amount):
    """Cumulative half-up apportionment, identical at the end of each quarter
    whether or not the passive legs are split into price levels.
    """
    q = raw[..., :16].reshape(*amount.shape[:-1], 4, 4)
    q = np.where(q.sum(-2, keepdims=True) == 0, 1, q)
    weight = q.sum(-2, keepdims=True)
    due = (q.cumsum(-2) * amount[..., None, :] + weight // 2) // weight
    return np.diff(due, prepend=0, axis=-2)


def sample_maker(h, old, x, old_x, training):
    mu, logsd = predict(h, x)
    group = np.searchsorted(np.asarray(h["cuts"], dtype="f"), mu[:, 0])
    pool = [e for bucket in h["library"] for e in bucket]
    raw = np.array([e["raw"] for e in pool], dtype="i8")
    residual = np.array([e["residual"] for e in pool], dtype="f")
    cy, sy = [np.array(h[k], dtype="f") for k in ("y_center", "y_scale")]
    logits = predict(old, old_x, True)
    prob = np.exp(logits - logits.max(1, keepdims=True))
    cdf = prob.cumsum(1) / prob.sum(1, keepdims=True)
    prior = np.array(old["plans"], dtype="i8")
    assert prior.shape[:2] == (15, 64)

    def draw(policy, ix, rng, repeat):
        shape = (len(group[ix]), repeat)
        if policy == "unconditional":
            return training[rng.integers(len(training), size=shape)][..., :18]
        if policy == "macd":
            k = (rng.random((*shape, 1)) > cdf[ix, None, :-1]).sum(-1)
            return prior[k, rng.integers(64, size=shape), :18]

        pick = group[ix, None] * POOL + rng.integers(POOL, size=shape)
        flip = rng.integers(2, size=shape)[..., None]
        e = residual[pick] * np.where(flip, FLIP, np.float32(1))
        target = cy + sy * (mu[ix, None] + np.exp(logsd[ix, None]) * e)
        amount = decode(target.astype(float), np.asarray(h["cap"]))
        plan = raw[pick[..., None], np.arange(18) ^ flip]
        q = quarters(plan, amount)
        assert np.array_equal(q.sum(-2), amount)
        return np.concatenate([q.reshape(*shape, 16), plan[..., 16:18]], axis=-1)

    return draw


def variables(plan):
    gross = plan[..., :16].reshape(*plan.shape[:-1], 4, 4).sum(-2)
    return [gross, plan[..., :16], plan[..., 16:18]]


def energy(actual, forecasts, scale):
    """Independent pairs give an unbiased estimate of the energy score."""
    z = np.log1p(forecasts) / scale
    y = np.log1p(actual[:, None]) / scale
    a, b = np.split(z, 2, axis=1)

    def dist(x):
        return np.sqrt(np.mean(x * x, axis=-1))

    return 0.5 * (dist(a - y) + dist(b - y) - dist(a - b)).mean(1)


def evaluate(args, code, h, old, stats):
    seconds = h["seconds"]
    name = f"{code}-{seconds * 2}.npz"
    n = stats["train"]
    with np.load(args.data / name) as data:
        training = data["p"][:n].astype("i8")
        target = data["p"][n:].astype("i8")
        x = data["x"][n:]
        day = data["day"][n:]
        assert (day >= 20261001).all() and data["aligned"][n:].all()
        old_x = data["legacy"]
        assert old_x.shape == (len(day), 40)
    for check in h["checks"]:
        mean, sd = predict(h, [check["x"]])
        assert np.allclose(mean[0], check["mean"], atol=1e-4)
        assert np.allclose(sd[0], check["log_sd"], atol=1e-4)
    for check in old["checks"]:
        got = predict(old, [check["x"]], True)
        assert np.allclose(got[0], check["logits"][2], atol=1e-4)
    make = sample_maker(h, old, x, old_x, training)
    scales = [np.maximum(np.log1p(arr).std(0), 1e-5) for arr in variables(training)]
    references = variables(target)
    results = {}
    daily = {}
    # Long clocks have few October observations. Reduce Monte Carlo noise
    # without treating repeated draws as extra observations or new days.
    pairs = max(args.pairs, (131072 + len(day) - 1) // len(day))
    batch = max(1, min(1024, 32768 // pairs))
    for policy in POLICIES:
        rng = np.random.default_rng(stats["seed"] + 81100)
        data = []
        cover = []
        means = []
        for lo in range(0, len(x), batch):
            ix = slice(lo, lo + batch)
            samples = variables(make(policy, ix, rng, 2 * pairs))
            data.append(
                np.stack(
                    [
                        energy(y[ix], z, s)
                        for y, z, s in zip(references, samples, scales, strict=True)
                    ],
                    axis=1,
                )
            )
            low, high = np.quantile(samples[0], [0.1, 0.9], axis=1, method="nearest")
            cover.append((references[0][ix] >= low) & (references[0][ix] <= high))
            means.append(samples[0].mean(1))
        scores = np.vstack(data)
        results[policy] = dict(zip(METRICS, scores.mean(0).tolist(), strict=True))
        results[policy]["cover80"] = np.vstack(cover).mean(0).tolist()
        results[policy]["mean"] = np.vstack(means).mean(0).tolist()
        daily[policy] = {
            str(d): [int((day == d).sum()), *scores[day == d].sum(0).tolist()]
            for d in np.unique(day)
        }
    return {
        "code": code,
        "seconds": seconds,
        "n": len(day),
        "days": len(np.unique(day)),
        "pairs_per_row": pairs,
        "observed": budgets(target).mean(0).tolist(),
        "scores": results,
        "daily": daily,
    }


def summarize(rows):
    out = {}
    for pol in POLICIES:
        out[pol] = {
            k: float(np.mean([r["scores"][pol][k] for r in rows])) for k in METRICS
        }
    return out


def paired_days(rows, baseline="macd", policy="ladder", metrics=METRICS):
    """Draw one common block of trading days across products and clocks."""
    days = sorted({d for row in rows for d in row["daily"][baseline]})
    draws = np.random.default_rng(96101).integers(len(days), size=(4000, len(days)))
    changes = []
    valid = np.ones(len(draws), dtype=bool)
    for row in rows:
        old, new = [
            np.array(
                [row["daily"][key].get(d, [0.0] * (len(metrics) + 1)) for d in days]
            )[draws].sum(1)
            for key in (baseline, policy)
        ]
        valid &= old[:, 0] > 0
        changes.append((new[:, 1:] - old[:, 1:]) / np.maximum(1, old[:, :1]))
    sample = np.mean(changes, axis=0)[valid]
    return {
        name: np.quantile(col, [0.025, 0.975]).tolist()
        for name, col in zip(metrics, sample.T, strict=True)
    }


def run(args):
    rows = []
    ablation = []
    for code in args.codes:
        meta = json.loads((args.models / f"{code}.fit.json").read_text("utf8"))
        model = json.loads((args.models / f"{code}.json").read_text("utf8"))
        legacy = json.loads((args.legacy_models / f"{code}.json").read_text("utf8"))
        for h, old, stats in zip(
            model["heads"], legacy["heads"], meta["heads"], strict=True
        ):
            row = evaluate(args, code, h, old, stats)
            rows.append(row)
            ablation.append(stats["metrics"])
            print(
                code,
                h["seconds"],
                [round(v["budget"], 4) for v in row["scores"].values()],
                flush=True,
            )
    out = {
        "min_pairs": args.pairs,
        "summary": summarize(rows),
        "difference_ci": paired_days(rows),
        "fit_mean": {
            mode: {
                key: np.mean([m[mode][key] for m in ablation], axis=0).tolist()
                for key in ("mse", "nll")
            }
            for mode in ablation[0]
        },
        "clocks": {
            s: summarize([r for r in rows if r["seconds"] == s])
            for s in sorted({r["seconds"] for r in rows})
        },
        "rows": rows,
    }
    print(out["summary"])
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n", "utf8")


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, default=ROOT / "models/retail-ladder")
    parser.add_argument("--data", type=Path, default=ROOT / "runs/ladder-data")
    parser.add_argument(
        "--legacy-models", type=Path, default=ROOT / "models/retail-memory"
    )
    parser.add_argument(
        "--out", type=Path, default=ROOT / "docs/retail-ladder/plan-scores.json"
    )
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    parser.add_argument("--pairs", type=int, default=32)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("must draw at least one pair")
    run(args)
