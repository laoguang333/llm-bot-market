"""Online V4 forecasts, kept separate from retrospective breakout attribution."""

import argparse
import csv

import numpy as np

from script.dividend.analysis.episodes.bottoms import auc, interval, predictions
from script.dividend.experiment.center.study import (
    AHEAD,
    DEST,
    END,
    SESSION,
    SPLIT,
    WORK,
    flows,
    scales,
    setups,
    triples,
)
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd_tape import BAR, DAY, NAMES, read_tape, tick
from script.dividend.experiment.center.motive_trace import METRICS, ROLES
from script.dividend.experiment.sell.results import save_csv

MODELS = ("price", "book", "roles", "private")
COHORTS = ("rotation", "flow", "trend", "funds", "discount", "spread")


def rolling(a):
    return np.concatenate([np.zeros_like(a[:1]), a.cumsum(axis=0)])


def market(stock, x):
    with np.load(ROOT / "formation" / f"{stock}.npz") as z:
        labels = list(z["groups"])

        def get(key):
            return (
                z[key]
                .reshape(500, DAY // BAR, -1)[:, :SESSION]
                .reshape(len(x), -1)
                .astype(np.int64)
            )

        buy, sell, rb, rs = (get(k) for k in ("buy", "sell", "rest_buy", "rest_sell"))
        active = buy - sell
        passive = rb - rs
        improve = get("raise_bid") - get("lower_ask")
        retreat = get("lose_ask") - get("lose_bid")
        take = get("lift") - get("hit")
        post = get("post_bid") - get("post_ask")
        total = buy + sell
        require(np.array_equal(total.sum(1), x[:, 4]), "volume")
        public = np.column_stack(
            [v.sum(1) for v in (total, active, improve, retreat, take, post)]
        )
        role = []
        for name in COHORTS:
            k = (
                slice(-3, None)
                if name == "funds"
                else slice(labels.index(name), labels.index(name) + 1)
            )
            role.append(
                np.column_stack(
                    [
                        v[:, k].sum(1)
                        for v in (active + passive, passive, improve, retreat)
                    ]
                )
            )
    return rolling(public), rolling(np.stack(role, axis=1))


def phase(row, ledger, start, end, d, label):
    pub, actions, internal = ledger
    vol, active, improve, retreat, take, post = pub[end + 1] - pub[start + 1]
    v = max(1, vol)
    n = end - start
    for k, y in zip(
        ("active", "bid", "pull", "hit", "post"),
        (active / v, improve / n, retreat / n, take / n, post / v),
        strict=True,
    ):
        row["book_" + label + k] = d * y
    for name, (net, rest, quote, pull) in zip(
        COHORTS, actions[end + 1] - actions[start + 1], strict=True
    ):
        for k, y in zip(
            ("net", "rest", "quote", "pull"),
            (net / v, rest / v, quote / n, pull / n),
            strict=True,
        ):
            row["roles_" + label + name + k] = d * y
    if internal is None:
        return
    delta = internal[end + 1] - internal[start + 1]
    for name, values in zip(ROLES, delta, strict=True):
        if name not in ("rotation", "flow", "trend", "discount"):
            continue
        fields = dict(zip(METRICS, values, strict=True))
        for k in (
            "gap",
            "want",
            "bias",
            "switch",
            "risk",
            "cut",
            "cash",
            "score",
            "private",
            "momentum",
        ):
            if k in ("private", "momentum") and name != "rotation":
                continue
            sign = 1 if k in ("risk", "cut", "cash") else d
            row["private_" + label + name + k] = sign * fields[k] / max(1, fields["n"])


def geometry(x, t, d, lo, hi):
    close = x[t, 3]
    span = max(1, hi - lo)
    y = x[t - 7 : t + 1]
    return {
        "price_side": d,
        "price_width": np.log(span / close),
        "price_location": d * ((close - lo) / span - 0.5),
        "price_near": np.log1p(max(0, hi - close if d > 0 else close - lo)),
        "price_distance": np.log1p(max(0, close - lo if d > 0 else hi - close)),
        "price_recent": d * (close - x[t - 5, 3]) / span,
        "price_spread": (y[:, 1].max() - y[:, 2].min()) / span,
        "price_vol": np.log1p(y[:, 4].mean()),
        "price_daytime": (t % SESSION) / SESSION,
    }


def metadata(stock, t, task, y):
    return {
        "stock": stock,
        "at": tick(t),
        "day": t // SESSION + 1,
        "task": task,
        "result": "up" if y else "other",
    }


def examples(stock, x, ledger):
    # Each candidate uses its own first confirmation, not the later final extrema.
    events = list(triples(x[:END]))
    levels = scales(x)
    observations = iter(setups(stock, x, levels, flows(stock, x), events))
    for r in events:
        a, b, c, t = (r[k] for k in "bcdt")
        if t + AHEAD >= (SPLIT if t < SPLIT else END) or a < SPLIT <= t:
            continue
        z = next(observations)
        require(z["at"] == tick(t), "setup clock")
        d = z["side"]
        p = x[a, 2 if d > 0 else 1]
        q = p + d * z["change"]
        h = q - d * z["reverse"]
        lo, hi = sorted((q, max(p, h) if d > 0 else min(p, h)))
        ratio = z["reverse"] / z["change"]
        closes = x[a + 1 : t + 1, 3]
        row = metadata(stock, t, "formation", z["success"])
        row.update(geometry(x, t, d, lo, hi))
        row.update(
            price_size=np.log(z["change"]),
            price_retrace=np.log(ratio),
            price_mismatch=abs(np.log(ratio)),
            price_balance=np.log((b - a) / (c - b)),
            price_length=np.log(t - a),
            price_inside=np.mean((closes >= lo) & (closes <= hi)),
            price_rebound=d * (x[t, 3] - h) / z["reverse"],
            price_state=d * z["state"],
            price_volume=np.log(
                x[b + 1 : c + 1, 4].mean() / x[a + 1 : b + 1, 4].mean()
            ),
        )
        phase(row, ledger, a, b, d, "one")
        phase(row, ledger, b, c, -d, "two")
        phase(row, ledger, t - 4, t, d, "now")
        yield row
    require(next(observations, None) is None, "extra setup")
    with (WORK / "triples.csv").open(encoding="utf8") as f:
        for z in csv.DictReader(f):
            if z["stock"] != stock or z["selected"] != "1":
                continue
            r = {k: int(v) for k, v in z.items() if k != "stock"}
            a, b, c, t = (r[k] for k in "abct")
            for d in (1, -1):
                row = metadata(stock, t, "leave", r["outer200"] == d)
                row.update(geometry(x, t, d, r["low"], r["high"]))
                row.update(
                    price_state=d * r["state"],
                    price_mid=d * r["mid"],
                    price_macro=d * r["macro"],
                    price_duration=np.log(t - a),
                    price_inside=r["hits"] / (t - a),
                    price_shape=r["side"] * d,
                    price_back=d * (x[t, 3] - x[c, 3]) / (r["high"] - r["low"]),
                    price_core=(r["hi"] - r["lo"]) / (r["high"] - r["low"]),
                )
                phase(row, ledger, a, t, d, "whole")
                phase(row, ledger, c, t, d, "third")
                phase(row, ledger, t - 4, t, d, "now")
                row["first"] = int(r["first"] == d)
                yield row
            if r["first"]:
                d = r["first"]
                j = t + r["delay"] // BAR
                k = j + 8
                row = metadata(stock, k, "hold", r["later"] == 1)
                row.update(geometry(x, k, d, r["low"], r["high"]))
                row.update(
                    price_state=d * r["state"],
                    price_still=r["back"],
                    price_touch=r["revisit"],
                    price_delay=r["delay"],
                    price_extension=d * (x[k, 3] - x[j, 3]) / (r["high"] - r["low"]),
                )
                phase(row, ledger, j - 4, j, d, "exit")
                phase(row, ledger, j, k, d, "follow")
                yield row


def fit(rows, task, private):
    train = [r for r in rows if r["day"] <= 330]
    test = [r for r in rows if r["day"] > 330]
    y = np.array([r["result"] == "up" for r in test])
    models = (*MODELS, "targets") if private else MODELS[:-1]
    result = []
    keys = []
    for i, name in enumerate(models):
        if name == "targets":
            # Compare private targets to the anonymous book without attributed trades.
            keys = [k for k in keys if not k.startswith("roles_")]
        else:
            keys.extend(k for k in train[0] if k.startswith(name + "_"))
        p = predictions(train, test, keys)
        for r, value in zip(test, p, strict=True):
            r[name] = float(value)
        area = auc(test, name)
        base = "book" if name == "targets" else models[i - 1] if i else ""
        low, high = interval(test, name, base) if i else (0.0, 0.0)
        best = np.argsort(p)[-len(y) // 5 :]
        result.append(
            {
                "task": task,
                "model": name,
                "train": len(train),
                "test": len(test),
                "positive": int(y.sum()),
                "features": len(keys),
                "reference": base,
                "auc": round(float(area), 5),
                "brier": round(float(np.mean((y - p) ** 2)), 6),
                "step_low": round(float(low), 5),
                "step_high": round(float(high), 5),
                "top_n": len(best),
                "top_yes": int(y[best].sum()),
            }
        )
        print(result[-1], flush=True)
    if private and task in ("formation", "first", "attempt"):
        drop_targets(train, test, task)
    return result, [
        {k: r[k] for k in ("stock", "at", "task", "price_side", "result", *models)}
        | {"task": task}
        for r in test
    ]


def drop_targets(train, test, task):
    """Retain every reported trade. Hide each group's private inputs in turn."""
    full = auc(test, "private")
    fields = [
        k for k in train[0] if k.startswith(("price_", "book_", "roles_", "private_"))
    ]
    result = []
    for name in ("rotation", "flow", "trend", "discount"):
        keys = [k for k in fields if not (k.startswith("private_") and name in k)]
        require(len(keys) < len(fields), "missing target group")
        for r, v in zip(test, predictions(train, test, keys), strict=True):
            r["omitted"] = float(v)
        area = auc(test, "omitted")
        low, high = interval(test, "private", "omitted")
        result.append(
            {
                "task": task,
                "omitted": name,
                "n": len(test),
                "full": round(float(full), 5),
                "without": round(float(area), 5),
                "difference": round(float(full - area), 5),
                "low": round(float(low), 5),
                "high": round(float(high), 5),
            }
        )
    save_csv(DEST / f"motive-drop-{task}.csv", result)


def build(tape, private):
    groups = {k: [] for k in ("formation", "leave", "hold")}
    data = np.load(WORK / "intent.npy", mmap_mode="r") if private else None
    for i, (stock, x) in enumerate(zip(NAMES, tape, strict=True)):
        ledger = (*market(stock, x), rolling(data[:, i]) if private else None)
        for r in examples(stock, x, ledger):
            groups[r["task"]].append(r)
        print(stock, flush=True)
    stats, tests = [], []
    for name, rows in groups.items():
        result, scored = fit(rows, name, private)
        if private:
            fields = [
                "stock",
                "at",
                "day",
                "price_side",
                "price_state",
                "result",
                *MODELS,
            ]
            fields += [
                k
                for k in rows[0]
                if k.startswith(("private_", "roles_"))
                and k.endswith(
                    ("gap", "bias", "private", "momentum", "net", "rest", "switch")
                )
            ]
            if name == "formation":
                fields.append("price_retrace")
            save_csv(
                WORK / (name + "-features.csv"),
                [{k: r[k] for k in fields} for r in rows if r["day"] > 330],
            )
        stats.extend(result)
        tests.extend(scored)
        if name == "leave":
            for r in rows:
                r["result"] = "up" if r["first"] else "other"
            result, extra = fit(rows, "first", private)
            stats.extend(result)
            tests.extend(extra)
    save_csv((DEST if private else WORK) / "motive-models.csv", stats)
    save_csv(WORK / ("forecast.csv" if private else "forecast-actions.csv"), tests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actions-only", action="store_true")
    build(read_tape(ROOT / "official"), not parser.parse_args().actions_only)
