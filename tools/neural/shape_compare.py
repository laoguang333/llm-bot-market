"""Compare shapes of non-overlapping 60-candle samples, never price levels."""

import gzip
import json
import sys
from itertools import chain
from pathlib import Path

from activity_data import SOURCE, digest, duckdb, np, windows
from activity_run import DIRECTION, hashes
from period_run import PLAN, ROOT, verify

GROUPS = {
    "candle": ["body", "doji", "both_wicks"],
    "path": ["return_ac", "displacement", "span"],
    "volatility": ["range_cv", "range_ac", "abs_return_ac"],
    "volume": ["volume_cv", "volume_ac", "volume_range"],
}
KEYS = list(chain.from_iterable(GROUPS.values()))
MAIN = ["v18_70", "hand_6", "shock_6", "base", "mixed", "local"]
WIDTHS = [5, 10, 20, 35, 70, 140]
HAND = [1, 2, 3, 4, 6, 8, 12, 16, 24, 48]
CODES = PLAN["products"]
STOCKS = ["T1", "T2", "T3", "T4", "C1", "C2", "C3", "E1", "E2", "E3"]


def bars(x, width, n=60):
    """Input paths are independent. Never join different worlds or instruments."""
    assert x.ndim == 3 and x.shape[1] % (width * n) == 0
    z = x.reshape(-1, n, width, 5)
    return np.stack(
        [
            z[:, :, 0, 0],
            z[:, :, :, 1].max(2),
            z[:, :, :, 2].min(2),
            z[:, :, -1, 3],
            z[:, :, :, 4].sum(2),
        ],
        axis=-1,
    )


def real(first, last):
    out = []
    with duckdb.connect(config={"threads": 2}) as q:
        for code in CODES:
            path = SOURCE / f"{code}.parquet"
            expected = json.loads(
                (ROOT / f"models/retail-v2/{code}.fit.json").read_text()
            )["data"]
            assert digest(path) == expected["sha256"]
            a = q.execute(
                """select day,minute,decision_day,contract,raw_high,raw_low,raw_close,volume_source
                from read_parquet(?) where day between ? and ? order by day,minute""",
                [str(path), first, last],
            ).fetchnumpy()
            assert (a["day"] > a["decision_day"]).all() and (
                a["volume_source"] > 0
            ).all()
            x, dates = windows(a, first - 1)
            out.append(
                (
                    x,
                    [f"{code.upper()} · {d} · #{i + 1}" for i, d in enumerate(dates)],
                    dates,
                )
            )
    return merge(out)


def merge(parts):
    return (
        np.concatenate([p[0] for p in parts]),
        list(chain.from_iterable(p[1] for p in parts)),
        np.concatenate([p[2] for p in parts]),
    )


def from_v18(folder, seed, q):
    # The stock report has one row per world tick and stock, including blanks.
    a = q.execute(
        """select tick,stock,high,low,close,volume from read_csv(?,header=true,parallel=false)
        order by stock,tick""",
        [str(folder / str(seed) / "bars.csv")],
    ).fetchnumpy()
    assert len(a["tick"]) == 100000
    assert (a["tick"].reshape(10, -1) == np.arange(10000)).all()
    names = a["stock"].reshape(10, -1)
    assert sorted(names[:, 0]) == sorted(STOCKS) and (names == names[:, :1]).all()

    def col(k):
        return np.ma.filled(a[k], 0).astype(float).reshape(10, -1)

    v = col("volume")
    c = col("close")
    ix = np.maximum.accumulate(np.where(v > 0, np.arange(10000), -1), axis=1)
    assert (ix[:, 699] >= 0).all()
    c = np.take_along_axis(c, ix, axis=1)
    o = np.roll(c, 1, axis=1)
    h = np.maximum(o, col("high"))
    l = np.minimum(o, np.where(v > 0, col("low"), o))
    x = np.stack([o, h, l, c, v], axis=-1)[:, 700:9100]
    return x, [f"{seed} · {n}" for n in names[:, 0]]


def simulations(folder, neural):
    data = {}
    with duckdb.connect(config={"threads": 2}) as q:
        old = [from_v18(folder, s, q) for s in range(89001, 89021)]
    v18 = np.concatenate([p[0] for p in old])
    labels = list(chain.from_iterable(p[1] for p in old))

    def group(src, names, seeds, width):
        x = bars(src, width)
        k = len(x) // len(names)
        return (
            x,
            [f"{name} · #{i + 1}" for name in names for i in range(k)],
            np.repeat(seeds, k),
        )

    for w in WIDTHS:
        data[f"v18_{w}"] = group(v18, labels, np.repeat(np.arange(89001, 89021), 10), w)
    for key, x in zip(
        ["hand", "shock"], np.load(folder / "hand.npz")["data"], strict=True
    ):
        seeds = np.arange(89001, 89033)
        for w in HAND:
            data[f"{key}_{w}"] = group(x, seeds, seeds, w)
    groups = {k: [] for k in ["base", "mixed", "local", "hard"]}
    labels = []
    seeds = []
    for code in CODES:
        for seed in range(86001, 86033):
            with gzip.open(neural / f"{code}-{seed}.json.gz") as f:
                d = json.load(f)
            verify(d, seed)
            seeds.append(seed)
            labels.append(f"{code.upper()} · {seed}")
            for m in d["modes"]:
                if m["regime"] in groups:
                    groups[m["regime"]].append(
                        np.array(dict(m["market"])["idle"])[:, :5]
                    )
    for k, paths in groups.items():
        data[k] = group(np.array(paths), labels, seeds, 1)
    return data


def features(x):
    assert x.shape[1:] in ((60, 5), (12, 5)) and np.isfinite(x).all()
    o, h, l, c, v = x.astype(float).transpose(2, 0, 1)
    assert (
        (o[:, 1:] == c[:, :-1]).all()
        and (h >= np.maximum(o, c)).all()
        and (l <= np.minimum(o, c)).all()
        and (v >= 0).all()
    )
    r = h - l
    change = c - o
    absolute = np.abs(change)
    width = h.max(1) - l.min(1)

    def divide(a, b):
        return np.divide(a, b, out=np.zeros_like(a, dtype=float), where=b > 0)

    def corr(a, b):
        a = a - a.mean(1, keepdims=True)
        b = b - b.mean(1, keepdims=True)
        return divide((a * b).sum(1), np.sqrt((a * a).sum(1) * (b * b).sum(1)))

    def ac(a):
        return corr(a[:, :-1], a[:, 1:])

    vals = [
        divide(absolute.sum(1), r.sum(1)),
        (change == 0).mean(1),
        ((h > np.maximum(o, c)) & (l < np.minimum(o, c))).mean(1),
        ac(change),
        divide(abs(c[:, -1] - o[:, 0]), width),
        divide(width, r.mean(1)),
        divide(r.std(1), r.mean(1)),
        ac(r),
        ac(absolute),
        divide(v.std(1), v.mean(1)),
        ac(v),
        corr(v, r),
    ]
    return np.column_stack(vals)


def quant(x):
    return np.quantile(x, np.arange(1, 100) / 100, axis=0)


def score(a, b):
    delta = np.mean(abs(quant(a) - quant(b)), axis=0) / b.std(axis=0)
    assert np.isfinite(delta).all()
    grouped = delta.reshape(4, 3).mean(1)
    return {
        **dict(zip(GROUPS, grouped.tolist(), strict=True)),
        "price": float(grouped[:3].mean()),
        "all": float(grouped.mean()),
    }


def typical(rows, f):
    x, names, _ = rows
    # Choose a central example without looking at another market.
    dist = abs(f - np.median(f, axis=0)) / np.maximum(f.std(axis=0), 1e-8)
    i = int(np.argmin(dist.mean(1)))
    rng = np.random.default_rng(89173)
    idx = [i, *rng.choice(np.delete(np.arange(len(x)), i), 15, replace=False)]

    def normalized(j):
        a = x[j].astype(float)
        a[:, :4] -= a[0, 0].item()
        a[:, :4] /= max(1e-9, (a[:, 1] - a[:, 2]).mean())
        a[:, 4] /= max(1, a[:, 4].max())
        return a.round(4).tolist()

    return [{"label": str(names[j]), "bars": normalized(j)} for j in idx]


def bootstrap(f, rows, n=300):
    # Independent clusters by real date or simulation seed. Shared reference
    # resample on both sides of each distance comparison.
    rng = np.random.default_rng(89193)
    keys = ["real", "base", "v18_70", "hand_6", "shock_6"]
    blocks = {
        k: [np.flatnonzero(rows[k][2] == s) for s in np.unique(rows[k][2])]
        for k in keys
    }

    def resample(key):
        m = blocks[key]
        return f[key][np.concatenate([m[i] for i in rng.integers(0, len(m), len(m))])]

    diffs = {k: [] for k in keys[2:]}
    for _ in range(n):
        ref = resample("real")
        base = score(resample("base"), ref)["price"]
        for k, vs in diffs.items():
            vs.append(score(resample(k), ref)["price"] - base)
    return {k: np.quantile(v, [0.025, 0.975]).tolist() for k, v in diffs.items()}


def direction_check(path, ref):
    meta = json.loads((path / "run.json").read_text())
    assert meta["plan"] == DIRECTION and meta["models"] == hashes(True)
    x = np.concatenate([np.load(path / f"{code}.npz")["data"] for code in CODES])
    assert x.shape == (320, 3, 8, 60, 7)
    out = {}
    for i, mode in enumerate(DIRECTION["modes"]):
        a = features(x[:, i, :, :, :5].reshape(-1, 60, 5))
        out[mode] = {
            "n": len(a),
            "distance": score(a, ref),
            "stats": dict(zip(KEYS, a.mean(0).tolist(), strict=True)),
        }
    return out


def compare(folder, neural, direction):
    rows = simulations(folder, neural)
    rows["real"] = real(20260701, 20261030)
    rows["early"] = real(20210101, 20211231)
    f = {k: features(z[0]) for k, z in rows.items()}
    five = {k: features(bars(z[0], 5, 12)) for k, z in rows.items()}
    results = {}
    for k, z in f.items():
        x = rows[k][0]
        results[k] = {
            "n": len(z),
            "stats": dict(zip(KEYS, z.mean(0).tolist(), strict=True)),
            "flat_windows": int((np.ptp(x[:, :, :4], axis=(1, 2)) == 0).sum()),
            "empty": float((x[:, :, 4] == 0).mean()),
            "distance": score(z, f["real"]),
            "to_5min": score(five[k], five["real"]),
            "to_2021": score(z, f["early"]),
        }
    product = {}
    charts = {}
    for code in CODES:

        def take(k, product_code=code):
            return np.array(
                [label.startswith(product_code.upper() + " ·") for label in rows[k][1]]
            )

        ref = f["real"][take("real")]
        product[code] = {
            k: score(f[k][take(k)] if k in ["base", "mixed", "local"] else f[k], ref)[
                "price"
            ]
            for k in MAIN
        }
        charts[code] = {}
        for k in ["real", *MAIN]:
            z = rows[k]
            if k in ["real", "base", "mixed", "local"]:
                mask = take(k)
                z = z[0][mask], list(np.asarray(z[1])[mask]), z[2][mask]
            charts[code][k] = typical(z, features(z[0]))
    summary = {
        "direction": direction_check(direction, f["real"]),
        "worlds": json.loads((folder / "manifest.json").read_text()),
        "results": results,
        "product": product,
        "bootstrap": bootstrap(f, rows),
    }
    (folder / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", "utf8")
    chart_data = json.dumps(charts, ensure_ascii=False, separators=(",", ":"))
    (folder / "charts.json").write_text(chart_data, "utf8")
    template = Path(__file__).with_suffix(".html").read_text("utf8")
    (folder / "compare.html").write_text(
        template.replace("__SHAPES__", chart_data), "utf8"
    )


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:]))
