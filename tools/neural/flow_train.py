"""Fit two small logistic heads from the frozen best quotes and open interest."""

import argparse
import json
from pathlib import Path

from acceptance_run import CODES, OUT, ROOT
from retail_data import TICK, digest, duckdb, np

MODEL = ROOT / "models/retail-flow"
DOC = ROOT / "docs/retail-flow"
SPLIT = 20261001


def save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, allow_nan=False, indent=2) + "\n", "utf8")


def quotes(db, code):
    path = TICK / f"{code}.parquet"
    sha = digest(path)
    assert sha == json.loads((OUT / "scale.json").read_text("utf8"))[code]["tick_hash"]
    return read_quotes(db, path), sha


def read_quotes(db, path):
    t = db.execute(
        """select day, contract, sequence,
          ((epoch(cast(time as time))::bigint+21600)%86400)*1000+millisecond ms,
          BidPrice1 b, AskPrice1 a, BidVolume1 bq, AskVolume1 aq, LastPrice px,
          Volume::bigint vol, OpenInterest::double oi
          from read_parquet(?) order by day,sequence""",
        [str(path)],
    ).fetchnumpy()
    valid = (
        (t["b"] > 0)
        & (t["a"] < 1e6)
        & (t["a"] > t["b"])
        & (t["bq"] > 0)
        & (t["aq"] > 0)
        & (t["px"] > 0)
        & (t["oi"] >= 0)
    )
    dt = np.diff(t["ms"])
    same = (
        (np.diff(t["day"]) == 0)
        & (t["contract"][1:] == t["contract"][:-1])
        & valid[1:]
        & valid[:-1]
        & (np.diff(t["sequence"]) > 0)
        & (dt > 0)
        & (dt <= 2000)
        & (np.diff(t["vol"]) >= 0)
    )
    t["seg"] = np.r_[0, (~same).cumsum()]
    t["exact"] = np.r_[0, (~(same & (dt == 500))).cumsum()]
    return t


def book_x(b, a, bq, aq, px, side):
    """+1 posts at bid, -1 at ask. Features are mirrored into the order's frame."""
    skew = side * (bq - aq) / (bq + aq)
    last = np.clip(side * (2 * px - b - a) / (a - b), -1, 1)
    own, other = (bq, aq) if side == 1 else (aq, bq)
    thin = 10 / (10 + own)
    wide = 1 - 1 / (a - b)
    return np.column_stack(
        [
            np.ones_like(b),
            skew,
            last,
            thin,
            10 / (10 + other),
            wide,
            thin * last,
            skew * wide,
        ]
    )


def book_rows(t):
    # Label a retreat of the displayed side at any of four subsequent snapshots.
    # There is no assertion about a hypothetical order's fill or queue priority.
    i = np.arange(0, len(t["day"]) - 4, 4)
    i = i[t["exact"][i] == t["exact"][i + 4]]
    x, y = [], []
    for side, key in [(1, "b"), (-1, "a")]:
        x.append(
            book_x(*(t[k][i].astype(float) for k in ("b", "a", "bq", "aq", "px")), side)
        )
        future = t[key][i[:, None] + np.arange(1, 5)]
        y.append((side * (future - t[key][i, None]) < 0).any(1))
    label = np.concatenate(y).astype(float)
    return np.vstack(x), label, np.ones_like(label), np.tile(t["day"][i], 2)


def close_x(pnl, back, move, age):
    win = np.clip(pnl / 6, 0, 1)
    loss = np.clip(-pnl / 6, 0, 1)
    fade = np.clip(back / 6, 0, 1)
    shock = np.clip(-move / 2, 0, 1)
    bounce = np.clip(move / 2, 0, 1)
    return np.column_stack(
        [
            np.ones_like(win),
            shock,
            bounce,
            np.broadcast_to(age / 16, win.shape),
            win,
            loss,
            fade,
            shock * loss,
            fade * win,
        ]
    )


def single_lots(t):
    """Conservative proxy. Require a one-lot change and a print at the old touch."""
    dv = np.diff(t["vol"])
    change = np.diff(t["oi"])
    clean = (np.diff(t["seg"]) == 0) & (dv == 1) & (np.abs(change) == 1)
    # Long exits sell at the old bid. Short exits buy at the old ask.
    for side, key in [(1, "b"), (-1, "a")]:
        ok = clean & (t["px"][1:] == t[key][:-1])
        yield side, np.flatnonzero(ok) + 1, change[ok] < 0


def close_rows(t, unit):
    # Disjoint one-minute targets. The same event enters the three cost proxies
    # with weight 1/3, never as three independent observed investor decisions.
    end = (
        np.r_[np.diff(t["ms"] // 60000) != 0, True]
        | np.r_[np.diff(t["seg"]) != 0, True]
    )
    last = np.flatnonzero(end)
    ids = np.arange(16, len(last) - 1)
    first, final = last[ids - 16], last[ids + 1]
    valid = (
        (t["seg"][first] == t["seg"][final])
        & (t["ms"][first] % 60000 >= 58000)
        & (t["ms"][final] % 60000 >= 58000)
        & (t["ms"][final] // 60000 - t["ms"][first] // 60000 == 17)
    )
    ids = ids[valid]
    c = t["px"][last]
    x, y, count, day = [], [], [], []
    for side, pos, target in single_lots(t):
        n = np.bincount(np.searchsorted(last, pos), minlength=len(last))[ids + 1]
        success = np.bincount(np.searchsorted(last, pos[target]), minlength=len(last))[
            ids + 1
        ]
        k = ids[n > 0]
        for age in (2, 6, 16):
            pnl = side * (c[k] - c[k - age]) / unit
            move = side * (c[k] - c[k - 1]) / unit
            best = (side * c[k[:, None] - np.arange(age + 1)]).max(1)
            x.append(close_x(pnl, (best - side * c[k]) / unit, move, age))
            count.append(n[n > 0] / 3)
            y.append(success[n > 0] / n[n > 0])
            day.append(t["day"][last[k]])
    return np.vstack(x), np.concatenate(y), np.concatenate(count), np.concatenate(day)


def sigmoid(z):
    return 1 / (1 + np.exp(-z.clip(-35, 35)))


def fit(x, y, w):
    """Small ridge logistic model. Loss is weighted by underlying observations."""
    theta = np.zeros(x.shape[1])
    penalty = np.eye(len(theta)) * (w.sum() * 0.0001)
    penalty[0, 0] = 0
    for _ in range(18):
        p = sigmoid(x @ theta)
        grad = x.T @ ((p - y) * w) + penalty @ theta
        hess = x.T @ (x * (w * p * (1 - p))[:, None]) + penalty
        delta = np.linalg.solve(hess, grad)
        theta -= delta
        if np.abs(delta).max() < 1e-8:
            break
    assert np.isfinite(theta).all()
    return theta


def train(rows, restricted):
    x, y, w, date = rows
    early = date < SPLIT
    xt, yt, wt = x[early], y[early], w[early]
    xv, yv, wv = x[~early], y[~early], w[~early]
    base = np.average(yt, weights=wt)
    beta = fit(xt, yt, wt)
    short = fit(xt[:, :restricted], yt, wt)
    p = sigmoid(xv @ beta)

    def cost(q):
        return -yv * np.log(q) - (1 - yv) * np.log1p(-q)

    def loss(q):
        return float(np.average(cost(q), weights=wv))

    reduced = sigmoid(xv[:, :restricted] @ short)
    days, groups = np.unique(date[~early], return_inverse=True)
    saved = np.bincount(groups, weights=wv * (cost(reduced) - cost(p)))
    counts = np.bincount(groups, weights=wv)
    daily = {
        str(d): [float(n), float(v)]
        for d, n, v in zip(days, counts, saved, strict=True)
    }

    return {"bias_rate": float(base), "weights": beta.tolist()}, {
        "train": round(wt.sum()),
        "test": round(wv.sum()),
        "test_rate": float(np.average(yv, weights=wv)),
        "train_rate_loss": loss(base),
        "restricted_loss": loss(reduced),
        "loss": loss(p),
        "daily_count_and_loss_saved": daily,
        "prediction_quantiles": np.quantile(p, [0.1, 0.5, 0.9]).tolist(),
    }


def profiles(rows):
    x, y, w, day = rows
    six = (day >= SPLIT) & (x[:, 3] == 6 / 16)
    win = x[:, 4] > 0
    loss = x[:, 5] > 0
    shock = x[:, 1] >= 0.5
    return {
        name: [round(3 * w[six & mask].sum()), round(3 * (w * y)[six & mask].sum())]
        for name, mask in (
            ("win", win),
            ("flat_price", ~win & ~loss),
            ("loss", loss),
            ("loss_quiet", loss & ~shock),
            ("loss_adverse", loss & shock),
        )
    }


def aggregate(report):
    result = {}
    for key in ("book", "close"):
        heads = [r[key] for r in report.values()]
        days = sorted(heads[0]["daily_count_and_loss_saved"])
        assert all(sorted(h["daily_count_and_loss_saved"]) == days for h in heads)
        counts, saved = (
            np.array(
                [[h["daily_count_and_loss_saved"][d] for d in days] for h in heads]
            )
            .sum(0)
            .T
        )
        rng = np.random.default_rng(95689)
        ix = rng.integers(0, len(days), (5000, len(days)))
        average = saved[ix].sum(1) / counts[ix].sum(1)
        result[key] = {
            "train": sum(h["train"] for h in heads),
            "test": sum(h["test"] for h in heads),
            "days": len(days),
            "better_days": int((saved > 0).sum()),
            "gain_interval": np.quantile(average, [0.025, 0.975]).tolist(),
            **{
                k: sum(h["test"] * h[k] for h in heads) / sum(h["test"] for h in heads)
                for k in ("train_rate_loss", "restricted_loss", "loss")
            },
        }
    result["six_minute_proxy"] = {
        key: np.sum(
            [a["six_minute_proxy"][key] for a in report.values()], axis=0
        ).tolist()
        for key in next(iter(report.values()))["six_minute_proxy"]
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="check frozen weights instead of replacing them",
    )
    args = parser.parse_args()
    report = {}
    with duckdb.connect(config={"threads": 1}) as db:
        for code in CODES:
            unit = json.loads((ROOT / f"models/retail-v5/{code}.json").read_text())[
                "unit"
            ]
            t, sha = quotes(db, code)
            book, b = train(book_rows(t), 1)
            rows = close_rows(t, unit)
            close, c = train(rows, 4)
            del t
            data = {
                "version": 1,
                "code": code,
                "unit": unit,
                "book": book,
                "close": close,
            }
            path = MODEL / f"{code}.json"
            if args.verify:
                frozen = json.loads(path.read_text("utf8"))
                for key in ("book", "close"):
                    for field in ("weights", "bias_rate"):
                        np.testing.assert_allclose(
                            data[key][field], frozen[key][field], rtol=0, atol=1e-7
                        )
            else:
                save(path, data)
            report[code] = {
                "source": sha,
                "book": b,
                "close": c,
                "six_minute_proxy": profiles(rows),
            }
            print(code, b["loss"], c["loss"], flush=True)
    report["pooled"] = aggregate(report)
    print(report["pooled"])
    save(DOC / "fit.json", report)


if __name__ == "__main__":
    main()
