"""Compare L1 behaviour only. Quote changes do not identify who traded."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np

from tools.trading_world.scenario import CODES, ROOT, SCALE


def historical(db, code):
    source = ROOT / "runs/neural-futures-v1" / f"{code}.parquet"
    with source.open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == SCALE[code]["tick_hash"]
    data = db.execute(
        """
        select day,((epoch(cast(time as time))::bigint + 21600) % 86400)*1000 + millisecond ms,
         LastPrice as last, BidPrice1 bid, BidVolume1 bq, AskPrice1 ask, AskVolume1 aq, Volume v
        from read_parquet(?) where day between 20261001 and 20261030 order by day,sequence
    """,
        [str(source)],
    ).fetchnumpy()
    for col, a in data.items():
        assert np.all(a == np.round(a))
        data[col] = a.astype(np.int64)
    data["delta"] = np.diff(data["ms"], prepend=-999999)
    same = np.diff(data["day"], prepend=-1) == 0
    data["delta"][~same] = 0
    v = data.pop("v")
    data["volume"] = np.diff(v, prepend=0)
    assert np.all(data["volume"][same] >= 0)
    return data


def simulated(db, folder, code):
    jobs = json.loads((folder / f"{code}.json").read_text("utf8"))["cases"]
    samples = []
    for run in jobs:
        path = folder / f"{code}-{run['job']['seed']}.csv"
        assert path.is_file()
        samples.append(
            db.execute(
                "select * from read_csv(?,header=true)", [str(path)]
            ).fetchnumpy()
        )
        assert len(samples[-1]["last"]) == 57600
    d = {k: np.concatenate([s[k] for s in samples]) for k in samples[0]}
    index = np.arange(len(d["last"]))
    d["day"] = index // 57600
    d["ms"] = (index % 57600) * 500
    d["delta"] = np.where(d["ms"] == 0, 0, 500)
    return d


def rates(mask, **kwargs):
    return {
        "n": int(mask.sum()),
        **{k: float(v[mask].mean()) if mask.any() else None for k, v in kwargs.items()},
    }


def quant(x):
    return dict(
        zip(
            ("p10", "median", "p90", "p99"),
            map(float, np.percentile(x, [10, 50, 90, 99])),
            strict=True,
        )
    )


def follow_quotes(d, link):
    # Require every intervening 500 ms snapshot. A missing side, midday
    # recess or a gap terminates the window, including on the simulated tape.
    horizons = (1, 2, 4, 10)
    seq = (~link).cumsum()
    index = np.arange(1, len(seq) - max(horizons))
    index = index[seq[index - 1] == seq[index + max(horizons)]]
    b, a, px, v = (d[k] for k in ("bid", "ask", "last", "volume"))
    spread = a - b
    rows = []
    for side in [1, -1]:
        price = side * (a if side > 0 else b)
        size = d["aq" if side > 0 else "bq"]
        old = price[index - 1]
        q = size[index - 1]
        jump = price[index] - old
        # The last print is beyond the old inside, cumulative volume
        # advanced by at least the displayed amount. Not a labelled sweep.
        sweep = (jump > 0) & (side * px[index] > old) & (v[index] >= q)
        loss = (jump == 0) & (size[index] * 2 <= q) & (q >= 5) & (v[index] > 0)
        select = sweep | loss
        i = index[select]
        q = q[select]
        old = old[select]
        jump = jump[select]
        info = {
            "sweep": sweep[select],
            "loss": loss[select],
            "jump": jump,
            "prev": q,
            "spread": spread[i - 1],
            "after": spread[i],
            "volume": v[i],
            "block": d["day"][i],
            "ratio": v[i] / q,
            "remaining": size[i] / q,
            "phase": (d["ms"][i] // 500) % 20,
        }
        revisit = np.zeros(len(i), dtype=bool)
        refill = revisit.copy()
        alive = np.ones(len(i), dtype=bool)
        for k in range(1, max(horizons) + 1):
            revisit |= price[i + k] <= old
            alive &= price[i + k] == old
            refill |= alive & (size[i + k] >= q)
            if k in horizons:
                info[f"ret{k}"] = revisit.copy()
                info[f"fill{k}"] = refill.copy()
                info[f"inside{k}"] = price[i + k] <= old
                info[f"mid{k}"] = (
                    side * ((b[i + k] + a[i + k]) - (b[i - 1] + a[i - 1])) / 2
                )
        rows.append(info)
    out = {key: np.r_[rows[0][key], rows[1][key]] for key in rows[0]}
    out["observed_sides"] = 2 * len(index)
    return out


def details(e):
    s = e["sweep"]
    l = e["loss"]
    common = s & (e["jump"] == 1) & (e["spread"] == 1)
    return {
        "windows": e["observed_sides"],
        "sweep_rate": float(s.sum() / e["observed_sides"]),
        "sweep": rates(
            s,
            **{k: e[k] for k in ("ret1", "ret2", "ret4", "ret10", "inside10", "mid10")},
        ),
        "one": rates(
            common,
            **{k: e[k] for k in ("ret1", "ret2", "ret4", "ret10", "inside10", "mid10")},
        ),
        "large": rates(
            s & (e["jump"] >= 2),
            **{k: e[k] for k in ("ret1", "ret2", "ret4", "ret10", "inside10", "mid10")},
        ),
        "loss": rates(l, **{k: e[k] for k in ("fill1", "fill2", "fill4", "fill10")}),
        "phase": [rates(s & (e["phase"] == i), revisit=e["ret2"]) for i in range(20)],
    }


def standardize(real, sim, kind):
    """Use the real event mix over cells with >=30 events on both sides."""
    qty = [6, 16, 31, 61, 121]
    ratio = [1, 2, 4, 8]

    def cells(e):
        take = e[kind] & (e["spread"] == 1)
        if kind == "sweep":
            take &= e["jump"] == 1
        cell = np.digitize(e["prev"], qty) * 10 + np.digitize(e["ratio"], ratio)
        cell = cell * 2 + (e["after"] > 1)
        if kind == "loss":
            cell = cell * 2 + (e["remaining"] > 0.25)
        return np.where(take, cell, -1)

    a, b = cells(real), cells(sim)
    width = int(max(a.max(), b.max())) + 1
    freq = [np.bincount(c[c >= 0], minlength=width) for c in [a, b]]
    both = (freq[0] >= 30) & (freq[1] >= 30)
    assert both.any()
    weight = freq[0][both]
    out = {
        "cells": int(both.sum()),
        "share": [float(t[both].sum() / t.sum()) for t in freq],
    }
    # Independent block resampling, holding the real mix fixed. Discard
    # replicates missing a shared cell instead of creating artificial zeros.
    rng = np.random.default_rng(1209)
    estimates = []
    for e, c, n, label in zip([real, sim], [a, b], freq, ["real", "sim"], strict=True):
        included = c >= 0
        blocks, group = np.unique(e["block"][included], return_inverse=True)
        indices = group * width + c[included]
        size = len(blocks) * width
        counts = np.bincount(indices, minlength=size).reshape(-1, width)[:, both]
        boot = rng.multinomial(
            len(blocks), np.full(len(blocks), 1 / len(blocks)), size=4000
        )
        denominators = boot @ counts
        measures = []
        for k in (1, 2, 4, 10):
            key = ("ret" if kind == "sweep" else "fill") + str(k)
            hits = np.bincount(
                indices, weights=e[key][included], minlength=size
            ).reshape(-1, width)[:, both]
            measures.append(float(np.average(hits.sum(0) / n[both], weights=weight)))
            if k == 2:
                draws = (boot @ hits) / np.where(denominators > 0, denominators, np.nan)
                estimates.append(np.average(draws, axis=1, weights=weight))
        out[label] = measures
    difference = estimates[1] - estimates[0]
    out["valid_draws"] = int(np.isfinite(difference).sum())
    out["one_second_diff_ci"] = np.nanpercentile(difference, [2.5, 97.5]).tolist()
    return out


def summarize(d):
    valid = (d["bq"] > 0) & (d["aq"] > 0) & (d["ask"] > d["bid"]) & (d["bid"] > 0)
    spread = d["ask"] - d["bid"]
    link = (d["delta"] == 500) & valid & np.roll(valid, 1)
    mid = (d["ask"] + d["bid"]) / 2
    midmove = mid - np.roll(mid, 1)
    last = d["last"]
    v = d["volume"]
    depth = np.r_[d["bq"][valid], d["aq"][valid]]
    dq = d["aq"] - np.roll(d["aq"], 1)
    events = follow_quotes(d, link)
    phase = (d["ms"] // 500) % 20
    metrics = {
        "n": len(v),
        "sessions": len(np.unique(d["day"])),
        "both": float(valid.mean()),
        "depth": quant(depth),
        "touch": float(np.mean(spread[valid] == 1)),
        "half_volume": quant(v[link]),
        "quoted_spread": quant(spread[valid]),
        "blank": float(np.mean(v[link] == 0)),
        "adjacent": int(link.sum()),
        "quote_change": float(np.mean(midmove[link] != 0)),
        "ask_change": float(
            np.mean(((dq != 0) | (d["ask"] != np.roll(d["ask"], 1)))[link])
        ),
        "mid_two_ticks": float(np.mean(abs(midmove[link]) >= 2)),
        "price_dist": float(np.mean(((last > d["ask"]) | (last < d["bid"]))[valid])),
        "mean_half_lots": float(np.mean(v[link])),
        "by_phase": [
            rates(
                link & (phase == i),
                volume=v,
                no_trade=v == 0,
                move=midmove != 0,
                spread=spread,
                qty=(d["bq"] + d["aq"]) / 2,
            )
            for i in range(20)
        ],
        "events": details(events),
    }
    if "bid_all" in d:
        for name in ["band", "all", "levels"]:
            metrics[name] = quant(np.r_[d["bid_" + name], d["ask_" + name]])
        metrics["aggressive"] = [
            float(d[k + "_qty"].sum() / v.sum())
            for k in ("retail", "maker", "background")
        ]
        metrics["minute"] = quant(v.reshape(-1, 120).sum(1))
    return metrics, events


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    result = {}
    with duckdb.connect(config={"threads": 1, "preserve_insertion_order": True}) as db:
        for code in args.codes:
            r, re = summarize(historical(db, code))
            s, se = summarize(simulated(db, args.folder, code))
            result[code] = {
                "real": r,
                "sim": s,
                "adjusted": {k: standardize(re, se, k) for k in ("sweep", "loss")},
            }
            print(
                code,
                "depth",
                r["depth"],
                s["depth"],
                "adjusted",
                result[code]["adjusted"],
                flush=True,
            )
    (args.out or args.folder / "natural.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
