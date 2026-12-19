"""Select signals using completed bars only. Times count completed 10 s bars."""

import json
from pathlib import Path

import numpy as np

try:
    from orjson import loads
except ImportError:
    loads = json.loads

from ..scenario import Scenario

BARS = 480 * 6
FOLLOW = 30
HORIZONS = (1, 3, 6, 12, 18, 30)
MOTIVES = ("chase", "stop", "bank", "margin", "rotate", "quote", "passive")


def path(directory, code, seed):
    return Path(directory) / f"{code}-{seed}.json"


def load(directory, code, job):
    old, unit, trace, arms = loads(path(directory, code, job["seed"]).read_bytes())
    if (
        dict(old, audit=job["audit"]) != job
        or len(trace["rows"]) != BARS
        or trace["withheld"]
    ):
        raise ValueError(f"wrong idle scenario for {code} {job['seed']}")
    return Tape(unit, trace), arms


def jobs(directory):
    run = loads((Path(directory) / "run.json").read_bytes())
    for seed in range(run["seed"], run["seed"] + run["seeds"]):
        for code in run["codes"]:
            job = Scenario(code, seed, "parent", run["execution"], True).job(
                run["audit"]
            )
            yield code, job


class Tape:
    """Prices at boundaries, flows over half-open slices of bars [a,b)."""

    def __init__(self, unit, trace):
        self.unit = unit
        rows = trace["rows"]

        def array(key):
            return np.array([r[key] for r in rows], dtype=np.int64)

        self.bar = array("bar")
        self.close = np.r_[self.bar[0, 0], self.bar[:, 3]]
        self.quote = array("quote")
        bid, ask = self.quote[:, :2].T
        self.mid = np.r_[
            np.nan, np.where((bid > 0) & (ask > bid), (bid + ask) / 2, np.nan)
        ]
        self.exits = np.array(trace["exits"], dtype=np.int64).reshape(-1, 4)
        self.flow = dict(
            zip(("ordinary", "maker", "background", "crowd"), array("net").T)
        )
        self.flow.update(
            zip(
                ("sampled", "ready", "hot", "orders", "bid", "offer"), array("demand").T
            )
        )
        self.flow["volume"] = self.bar[:, 4]
        for name, pair in zip(MOTIVES, array("filled").transpose(1, 2, 0)):
            self.flow[name + "_buy"], self.flow[name + "_sell"] = pair
        self.cum = {k: np.r_[0, v.cumsum()] for k, v in self.flow.items()}

    def total(self, name, a, b):
        return self.cum[name][b] - self.cum[name][a]

    def surge(self, t, width=3):
        a = t - width
        return (
            (self.close[t] - self.close[a] >= max(3, self.unit / 2))
            & (self.total("orders", a, t) >= 4)
            & (self.total("bid", a, t) >= 16)
            & (self.total("chase_buy", a, t) >= 12)
        )

    def rallies(self, width=3, gap=FOLLOW, high="close"):
        t = np.arange(FOLLOW, len(self.close) - FOLLOW)
        m = t - width
        ready = self.surge(m, width) & (self.close[t] > self.close[m])
        if high == "close":
            for i in range(1, 2 * width + 1):
                ready &= self.close[t] > self.close[t - i]
        elif high == "trade":
            # New closing high at the best print in the window.
            for i in range(1, 2 * width + 1):
                ready &= self.close[t] > self.close[t - i]
                ready &= self.close[t] >= self.bar[t - i, 1]
        elif high == "settled":
            # The last ten seconds cannot be the first jump to a new high.
            for i in range(2, 2 * width + 1):
                ready &= self.close[t - 1] > self.close[t - i]
            ready &= self.close[t] >= self.close[t - 1]
        elif high != "rise":
            raise ValueError(high)
        return space(t[ready], gap)

    def second_highs(self):
        """A second push through a previous high, with a real pullback.

        Select the most recent tie for the old high. All comparisons stop at
        the new high, with no requirement that either leg subsequently falls.
        """
        t = np.arange(33, len(self.close) - FOLLOW)
        prev = self.close[t[:, None] - np.arange(1, 31)]
        t = t[self.close[t] > prev.max(axis=1)]
        offsets = np.arange(3, 31)
        old = self.close[t[:, None] - offsets]
        distance = 3 + old.argmax(axis=1)
        first = t - distance
        bottom = np.where(offsets <= distance[:, None], old, np.inf).min(axis=1)
        keep = self.surge(first) & (self.close[first] - bottom >= 3)
        chosen = space(t[keep], FOLLOW)
        return chosen, first[np.searchsorted(t, chosen)]

    def classify(self, t, width=3, fill=False, first=None):
        key = "chase_buy" if fill else "bid"
        first = t - width if first is None else first
        a = self.total(key, first - width, first)
        b = self.total(key, t - width, t)
        return np.select([b == 0, b * 4 <= a, b * 4 < 3 * a], [0, 1, 2], default=3)


def space(t, gap):
    """First qualifying observation, then a common pause irrespective of demand."""
    chosen = []
    for v in t:
        if not chosen or v - chosen[-1] >= gap:
            chosen.append(v)
    return np.array(chosen, dtype=int)


def schedule(tape):
    # Do not condition this trial on the occurrence of a later divergence.
    t = np.arange(FOLLOW, len(tape.close) - FOLLOW)
    hot = tape.surge(t)
    for i in range(1, 4):
        hot &= tape.close[t] > tape.close[t - i]
    for at in space(t[hot], 60):
        yield {"at": int(at), "block": "buy_chase", "duration": 3, "follow": 18}

    # These are different experiments, AFTER the observed drying-up.
    t = tape.rallies()
    for at in t[tape.classify(t) == 0]:
        for block in ("recent_exits", "long_stops", "sell_chase", "buy_chase"):
            yield {"at": int(at), "block": block, "duration": 6, "follow": 18}


def trials(directory, code, job):
    tape, _ = load(directory, code, job)
    return sorted(schedule(tape), key=lambda x: x["at"])
