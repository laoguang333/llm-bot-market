"""Past-only participation features and non-overlapping real reference windows."""

import json
import sys
import tomllib
from pathlib import Path

from retail_data import ROOT, SOURCE, digest, duckdb, np

PLAN = tomllib.loads((ROOT / "docs/retail-v3-plan.toml").read_text("utf8"))


def segments(a):
    d, t = a["day"], a["minute"]
    close = a["raw_close"]
    # The simulator opens each bar at the previous last trade.
    prev = np.roll(close, 1)
    spread = np.maximum(a["raw_high"], prev) - np.minimum(a["raw_low"], prev)
    same = (
        (d[1:] == d[:-1])
        & (np.diff(t) == 1)
        & (a["contract"][1:] == a["contract"][:-1])
    )
    segment = np.cumsum(np.r_[True, ~same])
    return segment, prev, spread


def sample(a):
    d = a["day"]
    v = a["volume_source"].astype(float)
    segment, _, spread = segments(a)
    ids = np.arange(21, len(d))
    ids = ids[segment[ids] == segment[ids - 21]]
    train = ids[d[ids] <= PLAN["train_end"]]
    level = v[train].mean()
    unit = np.median(spread[train])
    vol = np.log(v.clip(1) / level)
    amp = np.log((spread / unit + 0.5) / 1.5)

    # Features precede the predicted volume. No scheduled trading clock.
    def lags(z):
        cum = np.r_[0.0, np.cumsum(z)]
        return [(cum[ids] - cum[ids - k]) / k for k in (1, 5, 20)]

    x = np.stack(lags(vol) + lags(amp), axis=1)
    real, dates = windows(a, PLAN["validation_end"])
    return {
        "x": x.astype("f"),
        "y": vol[ids].astype("f"),
        "day": d[ids],
        "level": level,
        "unit": unit,
        "windows": real,
        "dates": dates,
    }


def windows(a, after):
    d = a["day"]
    segment, prev, _ = segments(a)
    # Anchor non-overlapping blocks inside each uninterrupted session.
    starts = np.flatnonzero(np.r_[True, np.diff(segment) != 0])
    lengths = np.diff(np.r_[starts, len(d)])
    blocks = np.array(
        [
            i
            for s, n in zip(starts, lengths, strict=True)
            if d[s] > after
            for i in range(s + 1, s + n - 59, 60)
        ]
    )
    ix = blocks[:, None] + np.arange(60)
    assert (segment[ix] == segment[blocks, None]).all()
    real = np.stack(
        [
            prev[ix],
            np.maximum(a["raw_high"], prev)[ix],
            np.minimum(a["raw_low"], prev)[ix],
            a["raw_close"][ix],
            a["volume_source"][ix],
        ],
        axis=-1,
    )
    return real, d[blocks]


def main(dest):
    dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config={"threads": 3}) as q:
        for c in PLAN["products"]:
            src = SOURCE / f"{c}.parquet"
            ref = json.loads((ROOT / f"models/retail-v2/{c}.fit.json").read_text())[
                "data"
            ]
            assert ref["snapshot"] == PLAN["snapshot"] and digest(src) == ref["sha256"]
            data = q.execute(
                """select day,minute,contract,decision_day,raw_high,raw_low,raw_close,volume_source
                from read_parquet(?) where day between ? and ? order by day,minute""",
                [str(src), PLAN["first"], PLAN["last"]],
            ).fetchnumpy()
            assert (data["decision_day"] < data["day"]).all() and (
                data["volume_source"] > 0
            ).all()
            out = sample(data)
            print(c, len(out["day"]), len(out["windows"]), out["unit"], out["level"])
            np.savez(dest / f"{c}.npz", **out)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
