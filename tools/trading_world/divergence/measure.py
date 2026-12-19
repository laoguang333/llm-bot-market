"""Measurements relative to a completed, observable rally. All prices in ticks."""

from collections import defaultdict
from pathlib import Path

import numpy as np

from ..scenario import CODES
from .events import HORIZONS, MOTIVES, jobs, load, space


def stack(rows):
    return {k: np.concatenate([r[k] for r in rows]) for k in rows[0]}


def entrants(tape, t, horizon):
    """Follow the very same accounts. Partial exits reduce their remaining lots."""
    first, last, why, qty = tape.exits.T
    out = np.zeros((len(t), 5), dtype=int)
    for i, at in enumerate(t):
        lo, mid, hi = last.searchsorted([at - 6, at, at + horizon])
        for a, b, active in ((lo, mid, False), (mid, hi, True)):
            ix = slice(a, b)
            hit = (first[ix] >= at - 6) & (first[ix] < at)
            if active:
                np.add.at(out[i], why[ix][hit], qty[ix][hit])
            else:
                out[i, 0] = qty[ix][hit].sum()
    return out.T


def stopped_cohorts(tape, start, duration):
    """Stop fills by chase entry time relative to the signal, in absolute bars.

    Entry tags are carried across a fork. Exclude untagged longs (including
    pre-session entries) from all bins. Only the original episode is tracked.
    """
    first, last, why, qty = tape.exits.T
    lo, hi = last.searchsorted([start, start + duration])
    ix = slice(lo, hi)
    stop = why[ix] == MOTIVES.index("stop")
    group = np.digitize(start - first[ix][stop], [1, 7, 31, 181])
    return np.bincount(group, weights=qty[ix][stop], minlength=5).astype(np.int64)


def snapshot(tape, t, width=3, detailed=False, first=None):
    m = t - width if first is None else first
    a = m - width
    c = tape.close
    gain = c[t] - c[a]
    x = {
        "at": t,
        "kind": tape.classify(t, width, first=m),
        "early": c[m] - c[a],
        "late": c[t] - c[m],
        "bids": tape.total("bid", a, m),
        "vol": tape.total("volume", a, m),
    }
    for bars in HORIZONS:
        h = bars * 10
        d = c[t + bars] - c[t]
        x[f"change{h}"] = d
        x[f"down{h}"] = d < 0
        x[f"flat{h}"] = d == 0
        x[f"half{h}"] = d * 2 <= -gain
        x[f"full{h}"] = d <= -gain
    if not detailed:
        return x

    x["fill_kind"] = tape.classify(t, width, fill=True)
    x["last10"] = c[t] - c[t - 1]
    x["previous"] = c[a] - c[t - 30]
    x["prior_range"] = np.ptp(c[t[:, None] - np.arange(6, 31)], axis=1)
    x["spread"] = np.where(
        np.isfinite(tape.mid[t]), tape.quote[t - 1, 1] - tape.quote[t - 1, 0], np.nan
    )
    x["bounce"] = c[t] - tape.mid[t]
    x["bid_depth"] = tape.quote[t - 1, 2]
    x["ask_depth"] = tape.quote[t - 1, 3]
    x["under_both"] = x["down60"] & x["down180"]
    x["half_both"] = x["half60"] & x["half180"]
    # Only finished bars can be ordered strictly. On a tie, the ten-second
    # data cannot say whether the sale preceded the fall within that bar.
    edges = t[:, None] + np.arange(1, 7)

    def first(occurred):
        return np.where(occurred.any(axis=1), occurred.argmax(axis=1) + 1, 7)

    x["first_half"] = first((c[t, None] - c[edges]) * 2 >= gain[:, None])
    for flow in ("stop_sell", "chase_sell"):
        x["onset_" + flow] = first(tape.flow[flow][edges - 1] > 0)
    offsets = t[:, None] + np.arange(-6, 19)
    x["path"] = c[offsets] - c[t, None]
    for flow in (
        "bid",
        "chase_buy",
        "chase_sell",
        "stop_sell",
        "background",
        "ordinary",
    ):
        x["path_" + flow] = tape.flow[flow][offsets[:, 1:] - 1]
    for bars in HORIZONS:
        h = bars * 10
        x[f"mid{h}"] = tape.mid[t + bars] - tape.mid[t]
        x[f"return{h}"] = tape.total("bid", t, t + bars) > 0
    for label, start, end in (
        ("first", a, m),
        ("last", m, t),
        ("next", t, t + 3),
        ("minute", t, t + 6),
        ("three", t, t + 18),
    ):
        for k in tape.flow:
            x[f"{label}_{k}"] = tape.total(k, start, end)
    for length in (6, 18, 30):
        sold, *by_reason = entrants(tape, t, length)
        x["held"] = tape.total("chase_buy", a, t) - sold
        x[f"sold{10 * length}"] = np.sum(by_reason, axis=0)
        for reason, lots in zip(MOTIVES[1:5], by_reason):
            x[f"own_{reason}{10 * length}"] = lots
    stopped = np.array([stopped_cohorts(tape, at, 6) for at in t], dtype=int).reshape(
        -1, 5
    )
    if not np.array_equal(stopped[:, 1], x["own_stop60"]):
        raise ValueError("mismatched chase stops")
    for key, values in zip(("new", "recent", "1_5", "5_30", "older"), stopped.T):
        x[f"minute_stopped_{key}"] = values
    x["minute_stopped_untagged"] = x["minute_stop_sell"] - stopped.sum(axis=1)
    if (x["minute_stopped_untagged"] < 0).any():
        raise ValueError("overcounted chase stops")
    return x


def samples(tape):
    """Each variant is detected afresh. Outcomes never enter event selection."""
    t = tape.rallies()
    yield "main", snapshot(tape, t, detailed=True)
    for high in ("rise", "trade", "settled"):
        yield high, snapshot(tape, tape.rallies(high=high))
    yield "long", snapshot(tape, tape.rallies(width=6), 6)
    recent, prior = tape.second_highs()
    yield "second", snapshot(tape, recent, first=prior)
    all_t = tape.rallies(gap=0)
    yield "all", snapshot(tape, all_t)
    # Also count late signals in a rally that began with sustained demand.
    zero = all_t[tape.classify(all_t) == 0]
    yield "first_zero", snapshot(tape, space(zero, 30))


def collect(directory, out):
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    data = defaultdict(list)
    for code, job in jobs(directory):
        tape, _ = load(directory, code, job)
        data["session"].append({k: np.array([v[-1]]) for k, v in tape.cum.items()})
        for name, sample in samples(tape):
            t = sample["at"]
            sample["code"] = np.full_like(t, CODES.index(code))
            sample["seed"] = np.full_like(t, job["seed"])
            data[name].append(sample)
    for name, rows in data.items():
        np.savez(out / f"{name}.npz", **stack(rows))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("out", type=Path)
    collect(**vars(parser.parse_args()))
