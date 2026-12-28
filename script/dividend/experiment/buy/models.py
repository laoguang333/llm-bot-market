"""Freeze screening scores on one V4 world and score independent markets."""

import csv
from dataclasses import dataclass

import numpy as np

from script.dividend.experiment.buy.results import (
    BINARY,
    avg,
    diff,
    key,
    load_rows,
    ordinary,
    splits,
    summarize,
    values,
)
from script.dividend.experiment.buy.runs import DEST, ORIGINAL, SEEDS, folder
from script.dividend.analysis.liquidity import require
from script.dividend.experiment.sell.results import save_csv

PUBLIC = ("price_", "book_")
LAYERS = {
    "chart": ("price_",),
    "book": PUBLIC,
    "center": PUBLIC + ("shape_",),
    "divergence": PUBLIC + ("div_",),
    "both": PUBLIC + ("shape_", "div_"),
    "flow": PUBLIC + ("shape_", "div_", "tape_"),
    "role": PUBLIC + ("shape_", "div_", "tape_", "role_"),
    "motive": PUBLIC + ("shape_", "div_", "tape_", "role_", "motive_"),
}
PARENT = {
    "chart": None,
    "book": "chart",
    "center": "book",
    "divergence": "book",
    "both": "book",
    "flow": "both",
    "role": "flow",
    "motive": "role",
}
TARGETS = ("extra_end", "continued", "late", "extra_late", "helped_flat", "strong")
BALANCE = ("extra_end", "continued", "extra_late", "helped_flat")
ENDPOINTS = (
    "extra_end",
    "continued",
    "extra_late",
    "late",
    "helped_flat",
    "strong",
    "base_late",
    "follow",
    "extra_follow",
    "all_three",
    "accelerated",
    "delta_continue",
    "high_flat",
    "delta_flat",
    "retained",
    "advantage",
    "extra_incumbent",
)


def rank(x):
    """One-based midranks, also for a constant prediction."""
    _, index, counts = np.unique(np.asarray(x), return_inverse=True, return_counts=True)
    return (counts.cumsum() - (counts - 1) / 2)[index]


def quality(y, score, binary):
    a = rank(score)
    if binary:
        m = np.count_nonzero(y)
        if not 0 < m < len(y):
            return None
        return (a[y > 0].sum() - m * (m + 1) / 2) / (m * (len(y) - m))
    b = rank(y)
    if not (np.ptp(a) and np.ptp(b)):
        return None
    return float(np.corrcoef(a, b)[0, 1])


def set_targets(rows, threshold):
    for r in rows:
        r["strong"] = int(
            r["extra_end"] >= threshold and r["all_three"] and r["helped_flat"]
        )


def matrix(rows, fields):
    a = np.array([[r[k] for k in fields] for r in rows], float)
    require(np.isfinite(a).all(), "non-finite model data")
    return a


@dataclass
class Score:
    fields: list
    mean: np.ndarray
    scale: np.ndarray
    bias: np.ndarray
    slope: np.ndarray
    cut: np.ndarray

    def predict(self, rows):
        x = (matrix(rows, self.fields) - self.mean) / self.scale
        return np.clip(x, -4, 4) @ self.slope + self.bias


def fit(dev, layer):
    require(
        all(r["seed"] == ORIGINAL and r["clock"] for r in dev), "unsealed fitting set"
    )
    fields = sorted(k for k in dev[0] if k.startswith(LAYERS[layer]))
    data = matrix(dev, fields)
    mean = data.mean(axis=0)
    scale = data.std(axis=0)
    scale[scale < 1e-9] = 1
    x = np.clip((data - mean) / scale, -4, 4)
    target = matrix(dev, TARGETS)
    idx = [TARGETS.index(k) for k in BALANCE]
    std = np.maximum(target.std(axis=0), 1e-8)
    blend = ((target - target.mean(axis=0)) / std)[:, idx].mean(axis=1)
    y = np.column_stack((target, blend))
    centered = x - x.mean(axis=0)
    beta = np.linalg.solve(
        centered.T @ centered + 0.02 * len(dev) * np.eye(len(fields)),
        centered.T @ (y - y.mean(axis=0)),
    )
    bias = y.mean(axis=0) - x.mean(axis=0) @ beta
    return Score(
        fields, mean, scale, bias, beta, np.quantile(x @ beta + bias, 0.8, axis=0)
    )


def thresholds(dev):
    require(all(r["seed"] == ORIGINAL for r in dev), "test thresholds")
    return {
        "turnover": float(np.median(values(dev, "turnover"))),
        "discount": float(np.quantile(values(dev, "motive_discount_gap"), 0.75)),
        "rotation": float(np.quantile(values(dev, "motive_rotation_gap"), 0.25)),
        "extra_end": float(np.median(values(dev, "extra_end"))),
    }


def manual(q, cut):
    low = values(q, "turnover") <= cut["turnover"]
    rising = values(q, "price_move80") > 0
    up = values(q, "state") == 1
    peers = values(q, "price_market80") > 0
    dip = values(q, "price_location240") < 0.5
    below = values(q, "price_relative") <= 1
    discount = values(q, "motive_discount_gap") >= cut["discount"]
    rotation = values(q, "motive_rotation_gap") <= cut["rotation"]
    return {
        "all": np.ones(len(q), bool),
        "low": low,
        "relative": below,
        "up": up,
        "low_up": low & up,
        "low_down": low & (values(q, "state") == -1),
        "low_rising": low & rising,
        "low_up_rising": low & up & rising,
        "low_relative": low & below,
        "peers": peers,
        "low_peers": low & peers,
        "up_peers": up & peers,
        "low_up_peers": low & up & peers,
        "peers_dip": peers & dip,
        "low_peers_dip": low & peers & dip,
        "audit_discount": discount,
        "audit_rotation": rotation,
        "audit_low_discount": low & discount,
    }


def check_scores(q, dev, models, split, forecasts):
    losses = {}
    all_scores = {}
    errors = [{"seed": r["seed"], "day": r["day"]} for r in q]
    for layer, m in models.items():
        pred = m.predict(q)
        all_scores[layer] = pred
        for i, k in enumerate(TARGETS):
            y = values(q, k) / (100 if k in BINARY else 1)
            scores = pred[:, i]
            loss = (y - (np.clip(scores, 0, 1) if k in BINARY else scores)) ** 2
            naive = (y - avg(dev, k) / (100 if k in BINARY else 1)) ** 2
            denom = max(1e-9, naive.mean())
            losses[layer, k] = loss
            prev = PARENT[layer]
            improvement = 100 * ((losses[prev, k] if prev else naive) - loss) / denom
            name = layer + "_" + k
            for row, v in zip(errors, improvement, strict=True):
                row[name] = v
            key = "auc" if k in BINARY else "spearman"
            stat = quality(y, scores, k in BINARY)
            forecasts.append(
                {
                    "split": split,
                    "layer": layer,
                    "target": k,
                    "n": len(q),
                    "fields": len(m.fields),
                    "rank_metric": key,
                    "quality": None if stat is None else round(float(stat), 6),
                    "vs_dev_mean_pct": round(float(100 * (1 - loss.mean() / denom)), 6),
                    "parent": prev or "dev_mean",
                }
            )
    ci = diff(errors, [], tuple(k for k in errors[0] if k not in ("seed", "day")))
    for r in forecasts:
        if r["split"] == split:
            r["gain_pct"], r["low"], r["high"] = ci[r["layer"] + "_" + r["target"]]
    return all_scores


def screens(q, cut, models, scores):
    for k, mask in manual(q, cut).items():
        yield "manual", k, mask
    for layer, m in models.items():
        for i, k in enumerate(TARGETS + ("blend",)):
            yield layer, k, scores[layer][:, i] >= m.cut[i]


def _entry(split, layer, k, x):
    return {"split": split, "layer": layer, "screen": k, **x}


def screen_table(q, split, cut, models, scores, selected, comparisons):
    for layer, k, mask in screens(q, cut, models, scores):
        kept = [r for r, ok in zip(q, mask, strict=True) if ok]
        if not kept:
            continue
        selected.append(
            _entry(
                split,
                layer,
                k,
                {
                    "pool": len(q),
                    **summarize(kept),
                    "strong": round(avg(kept, "strong"), 6),
                    "n_strong": sum(r["strong"] for r in kept),
                },
            )
        )
        if layer not in ("manual", "book", "both") or len(kept) == len(q):
            continue
        # Same population appears in the benchmark and its selected subset.
        tests = diff(kept, q, ENDPOINTS)
        if split == "test":
            for label, t, control, keys in (
                (
                    "full",
                    [r for r in kept if r["fill"] >= 0.98],
                    [r for r in q if r["fill"] >= 0.98],
                    ENDPOINTS[:6],
                ),
                (
                    "long",
                    [r for r in kept if r["long"] is not None],
                    [r for r in q if r["long"] is not None],
                    ("extra_long", "long"),
                ),
                (
                    "stable",
                    [r for r in kept if r["stable"]],
                    [r for r in q if r["stable"]],
                    ("extra_at_stable", "stable_level"),
                ),
            ):
                if t:
                    for target, (gap, lo, hi) in diff(t, control, keys).items():
                        comparisons.append(
                            _entry(
                                split,
                                layer,
                                k,
                                {
                                    "subset": label,
                                    "n": len(t),
                                    "metric": target,
                                    "selected": round(avg(t, target), 6),
                                    "pool": round(avg(control, target), 6),
                                    "gap": gap,
                                    "low": lo,
                                    "high": hi,
                                },
                            )
                        )
        for target, (gap, lo, hi) in tests.items():
            comparisons.append(
                _entry(
                    split,
                    layer,
                    k,
                    {
                        "subset": "all",
                        "n": len(kept),
                        "metric": target,
                        "selected": round(avg(kept, target), 6),
                        "pool": round(avg(q, target), 6),
                        "gap": gap,
                        "low": lo,
                        "high": hi,
                    },
                )
            )


def coefficients(model):
    # Reconstruct each score by intercept + sum of clipped z times beta.
    output = []
    for i, k in enumerate(TARGETS + ("blend",)):
        for j, name in enumerate(model.fields):
            output.append(
                {
                    "target": k,
                    "cut": model.cut[i],
                    "intercept": model.bias[i],
                    "feature": name,
                    "mean": model.mean[j],
                    "std": model.scale[j],
                    "beta": model.slope[j, i],
                }
            )
    return output


def join_targets(pool):
    for seed in sorted({r["seed"] for r in pool}):
        with (folder(seed) / "targets.csv").open(encoding="utf8") as f:
            table = {
                key(r): {k: float(v) for k, v in r.items() if k.startswith("motive_")}
                for r in csv.DictReader(f)
            }
        for r in pool:
            if r["seed"] == seed:
                r.update(table[key(r)])


def publish(rows, destination):
    pool = ordinary(rows)
    join_targets(pool)
    dev = [r for r in pool if r["seed"] == ORIGINAL]
    cut = thresholds(dev)
    set_targets(pool, cut["extra_end"])
    models = {k: fit(dev, k) for k in LAYERS}
    save_csv(destination / "thresholds.csv", [cut])
    save_csv(destination / "coefficients.csv", coefficients(models["book"]))
    forecasts = []
    selected = []
    comparisons = []
    for split, q in splits(pool):
        if split == str(ORIGINAL) or not q:
            continue
        scores = check_scores(q, dev, models, split, forecasts)
        screen_table(q, split, cut, models, scores, selected, comparisons)
    save_csv(destination / "forecasts.csv", forecasts)
    save_csv(destination / "screens.csv", selected)
    save_csv(destination / "selection.csv", comparisons)


if __name__ == "__main__":
    publish([r for seed in SEEDS for r in load_rows(seed)], DEST)
