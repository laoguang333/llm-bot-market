"""Measure best-quote imbalance in the frozen L1 snapshots around real breakouts."""

import json
import os

import numpy as np
from activity_data import segments
from resilience_stats import CODES, OUT, measures, save, windows_build_budget
from retail_data import SOURCE, TICK, digest, duckdb


def imbalance(bid, ask, bid_qty, ask_qty):
    """Supply and demand change at the best quote between adjacent snapshots."""
    return (
        (bid[1:] >= bid[:-1]) * bid_qty[1:]
        - (bid[1:] <= bid[:-1]) * bid_qty[:-1]
        - (ask[1:] <= ask[:-1]) * ask_qty[1:]
        + (ask[1:] >= ask[:-1]) * ask_qty[:-1]
    )


def sample(db, code):
    source = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    minutes, ticks = SOURCE / f"{code}.parquet", TICK / f"{code}.parquet"
    assert (
        digest(minutes) == source["minute_hash"]
        and digest(ticks) == source["tick_hash"]
    )
    a = db.execute(
        """select day,minute,contract,raw_high,raw_low,raw_close,volume_source
           from read_parquet(?) where day between 20260901 and 20261030 order by day, minute""",
        [str(minutes)],
    ).fetchnumpy()
    t = db.execute(
        """select day, ((epoch(cast(time as time))::bigint + 21600) % 86400)//60+1 as minute,
                  BidPrice1 b, AskPrice1 a, BidVolume1 bq, AskVolume1 aq, LastPrice px
           from read_parquet(?) order by day,sequence""",
        [str(ticks)],
    ).fetchnumpy()
    for col in ("raw_close", "raw_high", "raw_low"):
        a[col] = a[col].round()
    seg, prev, _ = segments(a)
    index = a["day"].astype("int64") * 1440 + a["minute"]
    tick_index = t["day"].astype("int64") * 1440 + t["minute"]
    assert (np.diff(index) > 0).all() and (np.diff(tick_index) >= 0).all()
    idx = np.searchsorted(index, tick_index).clip(max=len(index) - 1)
    valid = (
        (index[idx] == tick_index)
        & (t["b"] > 0)
        & (t["a"] > t["b"])
        & (t["bq"] > 0)
        & (t["aq"] > 0)
    )
    same = (seg[idx[1:]] == seg[idx[:-1]]) & valid[1:] & valid[:-1]
    flow = imbalance(t["b"], t["a"], t["bq"], t["aq"])
    at = idx[1:][same]
    net = np.bincount(at, weights=flow[same], minlength=len(index))
    count = np.bincount(at, minlength=len(index))
    final = np.searchsorted(tick_index, index, side="right") - 1
    matched = (count > 0) & valid[final] & (t["px"][final] == a["raw_close"])
    bars = np.column_stack(
        [
            prev,
            np.maximum(prev, a["raw_high"]),
            np.minimum(prev, a["raw_low"]),
            a["raw_close"],
            a["volume_source"],
            net,
        ]
    )
    starts = np.flatnonzero(np.r_[True, np.diff(seg) != 0])
    windows = np.array(
        [
            j
            for start, end in zip(starts, np.r_[starts[1:], len(index)], strict=True)
            for j in range(start + 1, end - 69, 70)
        ]
    )[:, None] + np.arange(70)
    keep = matched[windows].all(1)
    return bars[windows[keep]], int((~keep).sum())


def summarize(w):
    x = measures(w[:, None])
    strong = x["strong"][:, 0]
    push, pause = w[:, 20:50, 5], w[:, 50:, 5]
    pos = push.sum(1) > 0
    reverse = pause.sum(1) < 0
    return {
        "windows": len(w),
        "breaks": int(strong.sum()),
        "positive_ofi_breaks": int((strong & pos).sum()),
        "negative_minutes_median": float(np.median((push[strong] < 0).sum(1)))
        if strong.any()
        else None,
        **{
            k: {
                "n": int(mask.sum()),
                "half": int(x["half_touch"][mask, 0].sum()),
                "down": int(x["down"][mask, 0].sum()),
            }
            for k, mask in [
                ("negative_next", strong & pos & reverse),
                ("nonnegative_next", strong & pos & ~reverse),
            ]
        },
    }


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    with duckdb.connect(config={"threads": 2}) as db:
        samples = {c: sample(db, c) for c in CODES}
    out = {
        c: {**summarize(w), "excluded": skipped} for c, (w, skipped) in samples.items()
    }
    out["pooled"] = summarize(np.concatenate([w for w, _ in samples.values()]))
    print(out)
    save("flow.json", out)
