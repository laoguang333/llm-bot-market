"""Before-order measurements only. Causal outcomes are joined separately."""

import argparse
from bisect import bisect_right

import numpy as np

from script.dividend.experiment.buy.plan import STOP
from script.dividend.experiment.buy.runs import SEEDS, folder, reference
from script.dividend.experiment.buy.source import ledgers
from script.dividend.experiment.center.study import SESSION, regime, scales, triples
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd import evidence, pairs, signed_indicators
from script.dividend.analysis.macd_tape import BAR, DAY, NAMES, candles
from script.dividend.experiment.sell.results import read, save_csv

REGIONS = ("below", "lower", "core", "upper", "above", "old")
STYLES = ("rotation", "flow", "trend", "discount", "spread")


def region(r, price):
    if not r:
        return "old"
    if price < r["low"]:
        return "below"
    if price < r["lo"]:
        return "lower"
    if price <= r["hi"]:
        return "core"
    return "above" if price > r["high"] else "upper"


def signals(x):
    bars, ends = candles(x, BAR)
    ind = signed_indicators(bars)
    result = []
    for a in pairs(bars):
        flags = evidence(bars, ind, a)
        if flags["side_ok"]:
            result.append({"t": int(ends[a[-2]]), "kind": flags["kind"], "side": a[-1]})
    return result


def snapshots(x):
    centers = [r for r in triples(x) if r["dense"]]
    events = signals(x)
    return [(rows, [a["t"] for a in rows]) for rows in [centers, events]]


def recent(history, t):
    rows, times = history
    pos = bisect_right(times, t) - 1
    return rows[pos] if pos >= 0 and t - times[pos] <= 40 else None


def shape(history, t, price):
    center, sig = (recent(h, t) for h in history)
    where = region(center, price)
    out = {
        "region": where,
        "shape_recent": int(bool(center)),
        "upper_edge": center["high"] if center else 0,
        "lower_edge": center["low"] if center else 0,
    }
    for k in REGIONS[:-1]:
        out["shape_" + k] = int(k == where)
    out["shape_direction"] = center["side"] if center else 0
    out["shape_age"] = (t - center["t"]) / 40 if center else 0
    out["shape_width"] = (center["high"] - center["low"]) / price if center else 0
    out["shape_density"] = center["hits"] / (center["t"] - center["a"]) if center else 0
    out["shape_distance"] = (
        (price - center["low"]) / max(1, center["high"] - center["low"]) - 0.5
        if center
        else 0
    )
    for tag, d in (("low", -1), ("high", 1)):
        selected = sig and sig["side"] == d
        out["div_" + tag] = int(bool(selected))
        for k in (1, 2, 3, 4):
            out["div_" + tag + str(k)] = int(bool(selected and sig["kind"] == k))
    out["div_recency"] = (t - sig["t"]) / 40 if sig else 0
    return out


def amount_bars(seed, s):
    # The independently checked tape carries the resting side sign.
    n = 500 * DAY // BAR
    ref = np.memmap(reference(seed) / (s + ".bin"), mode="r", dtype="<i4").reshape(
        -1, 5
    )
    turn = np.zeros(n, dtype=np.int64)
    for first in range(0, len(ref), 500000):
        q = ref[first : first + 500000]
        turn += np.bincount(
            q[:, 0] // BAR, np.abs(q[:, 4]).astype(np.int64) * q[:, 3], minlength=n
        ).astype(np.int64)
    return turn.reshape(500, DAY // BAR)[:, :SESSION].ravel()


def ledger(seed, s, x):

    def clean(a):
        return (
            a.reshape(500, DAY // BAR, -1)[:, :SESSION]
            .reshape(len(x), -1)
            .astype(np.int64)
        )

    result = {"value": amount_bars(seed, s)}
    with np.load(ledgers(seed) / (s + ".npz")) as z:
        names = list(z["groups"])
        buy, sell, rb, rs = [
            clean(z[k]) for k in ("buy", "sell", "rest_buy", "rest_sell")
        ]
        net = buy + rb - sell - rs
        require(
            np.array_equal((buy + sell).sum(axis=1), x[:, 4])
            and np.array_equal(net[:, -3:], x[:, 5:])
            and not net.sum(axis=1).any(),
            "incumbent ledger",
        )
        result["active"] = (buy - sell).sum(axis=1)
        result["funds"] = net[:, -3:].sum(axis=1)
        for role in STYLES:
            result[role] = net[:, names.index(role)]
        for k in (
            "post_bid",
            "post_ask",
            "raise_bid",
            "lower_ask",
            "lose_ask",
            "lose_bid",
            "lift",
            "hit",
        ):
            result[k] = clean(z[k]).sum(axis=1)
    return {k: np.r_[0, v.cumsum()] for k, v in result.items()}


def book_features(row):
    p = float(row["start"])
    a, u = [float(row[k]) for k in ("ask1", "ask2")]
    b, v = [float(row[k]) for k in ("bid1", "bid2")]
    q, r, s, t = [float(row[k]) for k in ("askqty1", "askqty2", "bidqty1", "bidqty2")]
    aq = (a * q + u * r) / 100
    bq = (b * s + v * t) / 100
    return {
        "ask_value": aq,
        "bid_value": bq,
        "book_sell": np.log1p(aq),
        "book_buy": np.log1p(bq),
        "book_imbalance": (bq - aq) / max(1, bq + aq),
        "book_sell1": np.log1p(a * q / 100),
        "book_buy1": np.log1p(b * s / 100),
        "book_spread": (a - b) / p if a * b else 0,
        "book_gap": (u - a) / p if a * u else 0,
        "book_bidgap": (b - v) / p if b * v else 0,
        "book_last": (p - b) / (a - b) if a * b and a > b else 0.5,
        "book_thin": int(not u),
        "book_empty": int(not a),
    }


def relative_activity(flow, t):
    """Match the same 80 open ticks of each of the last ten sessions."""
    # The first few bars of the window may be in the previous session.
    ends = t + 1 - np.arange(11) * SESSION
    ends = ends[ends >= 16]
    amount = flow[ends] - flow[ends - 16]
    require(len(amount) >= 10 and (amount >= 0).all(), "activity history")
    return float(amount[0] / max(1, np.median(amount[1:])))


def prices_for_windows(tape):
    """Carry the last print for arithmetic only. Keep empty bars out of pivots."""
    marked = np.array(tape, copy=True)
    for stock, t in zip(*np.where(tape[:, :, 4] == 0), strict=True):
        require(t > 0 and marked[stock, t - 1, 3] > 0, "missing initial price")
        marked[stock, t, :4] = marked[stock, t - 1, 3]
    return marked


def prior(x, t, levels, tape, s, flows, history):
    p = x[t, 3]
    state = regime(levels, t + 1)
    out = {
        "state": state,
        "price_regime": state,
        "price_log": np.log(p),
        "price_time": (t % SESSION) / SESSION,
        "price_day": t // SESSION + 1,
        "price_clock": int(t % SESSION < 16),
        "price_cross": int(t % SESSION >= SESSION - 64),
        "price_s5": int(s == 4),
        "price_relative": relative_activity(flows["value"], t),
    }
    for n in (4, 16, 48):
        start = t + 1 - n
        bars = x[start : t + 1]
        lo, hi = bars[:, 2].min(), bars[:, 1].max()
        volume = max(1, bars[:, 4].sum())
        part = {k: v[t + 1] - v[start] for k, v in flows.items()}
        market = tape[:, t, 3] / np.maximum(1, tape[:, t - n, 3]) - 1
        main = {
            "move": p / max(1, x[t - n, 3]) - 1,
            "motion": np.abs(np.diff(x[t - n : t + 1, 3])).sum() / p,
            "average": (bars[:, 1] - bars[:, 2]).mean() / p,
            "width": (hi - lo) / p,
            "location": (p - lo) / max(1, hi - lo),
            "market": (market.sum() - market[s]) / 4,
            "value": np.log1p(part["value"] / 100),
            "volume": np.log1p(volume),
        }
        out.update({"price_" + k + str(5 * n): v for k, v in main.items()})
        if n == 16:
            out["turnover"] = part["value"] / 100
            out["range80"] = 100 * (hi - lo) / p
        if n in (4, 16):
            detail = {
                "active": part["active"] / volume,
                "post": (part["post_bid"] - part["post_ask"]) / volume,
                "push": (part["raise_bid"] - part["lower_ask"]) / p,
                "withdraw": (part["lose_ask"] - part["lose_bid"]) / p,
                "sweep": (part["lift"] - part["hit"]) / p,
                "offer": part["post_ask"] / volume,
            }
            out.update({"tape_" + k + str(5 * n): v for k, v in detail.items()})
            out.update(
                {"role_" + k + str(5 * n): part[k] / volume for k in (*STYLES, "funds")}
            )
    out.update(shape(history, t, p))
    return out


def extract(seed):
    file = folder(seed)
    tape = np.load(file / "tape.npy", mmap_mode="r")
    prices = prices_for_windows(tape)
    events = read(file / "events.json")
    result = []
    for s, stock in enumerate(NAMES):
        x = tape[s]
        history = snapshots(x[: STOP * SESSION])
        levels = scales(x)
        flows = ledger(seed, stock, x)
        for item in events:
            if item["stock"] != s:
                continue
            t = item["t"]
            require(x[t, 3] == item["price"], "price")
            fields = prior(prices[s], t, levels, prices, s, flows, history)
            if item.get("new_center"):
                require(
                    fields["shape_recent"] and fields["shape_age"] == 0, "center timing"
                )
            if signal := item.get("macd"):
                require(recent(history[1], t) == {"t": t, **signal}, "signal timing")
            result.append({"stock": s, "at": item["at"], **fields})
        print(seed, stock, len(result), flush=True)
    require(len(events) == len(result), "features")
    save_csv(file / "features.csv", result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("seeds", type=int, nargs="+", choices=SEEDS)
    for seed in p.parse_args().seeds:
        extract(seed)
