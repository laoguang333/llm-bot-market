"""Identical minute-close pullback tests for futures and simulated interventions."""

import json
import os

import numpy as np
from acceptance_run import CODES, OUT, ROOT
from retail_run import windows_build_budget

DEST = ROOT / "docs/retail-resilience"


def save(name, data):
    DEST.mkdir(exist_ok=True)
    (DEST / name).write_text(
        json.dumps(data, allow_nan=False, indent=2, ensure_ascii=False) + "\n",
        encoding="utf8",
    )


def measures(w, push_minutes=30):
    """Last axis OHLCV. The other axes are path, wave, trading minute."""
    assert w.ndim == 4 and w.shape[2] > 20 + push_minutes
    end = 20 + push_minutes
    pre, push, pause = w[:, :, :20], w[:, :, 20:end], w[:, :, end:]
    unit = (pre[..., 1] - pre[..., 2]).mean(2)
    high = pre[..., 1].max(2)
    close = push[:, :, -1, 3]
    rise = close - push[:, :, 0, 0]
    dip = np.maximum(0, close - pause[..., 3].min(2))
    rest = pause[:, :, -1, 3] - close
    strong = (unit > 0) & (close > high) & (rise >= 2 * unit)
    return {
        "unit": unit,
        "rise": rise,
        "rest": rest,
        "dip": dip,
        "positive": rise > 0,
        "strong": strong,
        "neg_bars": (push[..., 3] < push[..., 0]).sum(2),
        "half_touch": (rise > 0) & (dip * 2 >= rise),
        "half_end": (rise > 0) & (-rest * 2 >= rise),
        "failed": pause[:, :, -1, 3] <= high,
        "down": (unit > 0) & (rest <= -unit),
        "up": (unit > 0) & (rest >= unit),
        "two_unit_dip": (unit > 0) & (dip >= 2 * unit),
    }


def median(a):
    return float(np.median(a)) if len(a) else None


def outcomes(x, mask):
    return {
        "n": int(mask.sum()),
        **{
            k: int(x[k][mask].sum())
            for k in (
                "half_touch",
                "half_end",
                "down",
                "up",
                "failed",
                "two_unit_dip",
            )
        },
        "rise_units": median(x["rise"][mask] / x["unit"][mask]),
        "dip_units": median(x["dip"][mask] / x["unit"][mask]),
        "rest_units": median(x["rest"][mask] / x["unit"][mask]),
        "negative_minutes": median(x["neg_bars"][mask]),
    }


def summarize(x):
    strong = x["strong"]
    return {
        "all": int(strong.size),
        "eligible": int((x["unit"] > 0).sum()),
        "positive": int(x["positive"].sum()),
        "breakouts": outcomes(x, strong),
        "twice_to_six": outcomes(x, strong & (x["rise"] <= 6 * x["unit"])),
        "above_six": outcomes(x, strong & (x["rise"] > 6 * x["unit"])),
    }


def sequence(x):
    result = {}
    moderate = (x["rise"] >= x["unit"]) & (x["unit"] > 0)
    for k, hit in [
        ("positive", x["positive"]),
        ("one_unit", moderate),
        ("strong", x["strong"]),
    ]:
        paths = np.logical_and.accumulate(hit, axis=1)
        smooth = np.logical_and.accumulate(hit & ~x["half_touch"], axis=1)
        deep = x["half_touch"] & x["two_unit_dip"]
        result[k] = {
            "n": len(paths),
            "successive": paths.sum(0).tolist(),
            "no_half_touch": smooth.sum(0).tolist(),
            "deep_at_least_once": (paths & np.logical_or.accumulate(deep, axis=1))
            .sum(0)
            .tolist(),
            "deep_late_given_five": int(deep[paths[:, 4], 3:].any(1).sum()),
            "two_unit_late_given_five": int(
                x["two_unit_dip"][paths[:, 4], 3:].any(1).sum()
            ),
            "half_late_given_five": int(x["half_touch"][paths[:, 4], 3:].any(1).sum()),
            "by_prior_success": [
                {
                    "wave": j + 1,
                    **{
                        label: {
                            "paths": int(mask.sum()),
                            "hit": int((mask & hit[:, j]).sum()),
                            "deep_on_hits": int((mask & hit[:, j] & deep[:, j]).sum()),
                        }
                        for label, mask in [
                            ("all", paths[:, j - 1]),
                            ("other", ~paths[:, j - 1]),
                        ]
                    },
                }
                for j in (3, 4)
            ],
        }
    return result


def real_windows(db, code, first, last):
    from activity_data import segments
    from retail_data import SOURCE, digest

    path = SOURCE / f"{code}.parquet"
    expected = json.loads((OUT / "scale.json").read_text("utf8"))[code]["minute_hash"]
    assert digest(path) == expected
    a = db.execute(
        """select day,minute,contract,decision_day,raw_high,raw_low,raw_close,volume_source
           from read_parquet(?) where day between ? and ? order by day,minute""",
        [str(path), first, last],
    ).fetchnumpy()
    day = a["day"]
    assert (a["decision_day"] < day).all() and (a["volume_source"] > 0).all()
    for col in ("raw_high", "raw_low", "raw_close"):
        assert np.allclose(a[col], a[col].round(), rtol=0, atol=1e-7)
        a[col] = a[col].round()
    seg, prev, _ = segments(a)
    bars = np.column_stack(
        [
            prev,
            np.maximum(prev, a["raw_high"]),
            np.minimum(prev, a["raw_low"]),
            a["raw_close"],
            a["volume_source"],
        ]
    )

    def blocks(key, length):
        starts = np.flatnonzero(np.r_[True, np.diff(key) != 0])
        sizes = np.diff(np.r_[starts, len(day)])
        # The first print supplies the preceding close. Fixed, non-overlapping windows.
        return np.array(
            [
                i
                for start, n in zip(starts, sizes, strict=True)
                for i in range(start + 1, start + n - length + 1, length)
            ]
        )

    single = blocks(seg, 70)
    assert (seg[single - 1] == seg[single + 69]).all()
    # One fixed schedule per sufficiently long trading day, including recesses.
    five = blocks(day, 270)
    assert len(np.unique(day[five])) == len(five)
    assert (day[five - 1] == day[five + 269]).all()
    assert (a["contract"][five - 1] == a["contract"][five + 269]).all()
    one = bars[single[:, None, None] + np.arange(70)]
    full = bars[five[:, None, None] + np.arange(5)[None, :, None] * 50 + np.arange(70)]
    short = blocks(seg, 95)
    assert (seg[short - 1] == seg[short + 94]).all()
    mini = bars[short[:, None, None] + np.arange(5)[None, :, None] * 15 + np.arange(35)]
    return one, full, mini


def real():
    from retail_data import PLAN, duckdb

    result = {"snapshot": PLAN["snapshot"]}
    with duckdb.connect(config={"threads": 2}) as db:
        for first, last in [(20220101, 20251231), (20260101, 20261030)]:
            src = {c: real_windows(db, c, first, last) for c in CODES}
            src["pooled"] = tuple(
                np.concatenate(a) for a in zip(*src.values(), strict=True)
            )
            period = result[f"{first}-{last}"] = {}
            for name, (single, full, mini) in src.items():
                x = measures(full)
                period[name] = {
                    "uninterrupted": summarize(measures(single)),
                    "five": sequence(x),
                    "scheduled": summarize(x),
                    "five_short_uninterrupted": sequence(measures(mini, 10)),
                }
            print(first, period["pooled"], flush=True)
    save("real.json", result)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    real()
