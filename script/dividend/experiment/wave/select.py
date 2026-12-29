"""Prefix-only opportunities on the current 1080-open-tick clock."""

import argparse
import csv
import itertools
import json
import random
from collections import Counter, deque

import numpy as np

from script.dividend.analysis.macd import snapshots

from .run import ROOT


def tick(i):
    return int(i // 1080 * 1200 + i % 1080)


def candles(raw, days):
    # 10-open-tick bars. Carry the most recent close across empty intervals.
    time = raw[:, 0] // 1200 * 1080 + raw[:, 0] % 1200
    ix = np.searchsorted(time, np.arange(0, days * 1080 + 1, 10))
    x = []
    p = 1200
    for a, b in itertools.pairwise(ix):
        if b > a:
            q = raw[a:b, 1]
            p = q[-1]
            x.append([q[0], q.max(), q.min(), p, abs(raw[a:b, 2]).sum()])
        else:
            x.append([p, p, p, p, 0])
    return np.array(x)


def thirds(x):
    # Use only the first observation of the pullback pivot. Do not replace it
    # with the eventual extreme of a stroke, even if the latter looks cleaner.
    pts = deque(maxlen=6)
    last = 0
    for n, four in snapshots(x):
        if not pts:
            pts.extend(four)
        elif n == last:
            pts[-1] = four[-1]
            continue
        else:
            pts.append(four[-1])
        last = n
        if len(pts) < 6:
            continue
        d = -pts[-1].side
        a, b, c, e, peak, retest = [d * (z.high if z.side == 1 else z.low) for z in pts]
        lo, hi = max(b, e), min(a, c)
        if lo >= hi or peak <= max(a, c):
            continue
        i = pts[-1].at
        # Include *all* raw wicks since the breakout pivot, including confirmation.
        leg = x[pts[-2].row : i + 1]
        extreme = int(leg[:, 2].min() if d > 0 else -leg[:, 1].max())
        if extreme <= lo or peak <= retest:
            continue
        kind = "third" if extreme > hi else "inside"
        yield (
            i,
            (kind + ("Up" if d > 0 else "Down")),
            {
                "edge": int(d * hi),
                "outer": int(d * max(a, c)),
                "extreme": d * extreme,
                "pivot": tick(10 * pts[-1].row + 9),
                "peak": int(d * peak),
            },
        )


def candidates(x, stock, wait):
    special = {i: (k, meta) for i, k, meta in thirds(x)}
    for i in range(216, len(x) - (300 + wait + 9) // 10):
        t = i * 10 + 9
        if t % 1080 >= 959 or x[i, 4] == 0:
            continue
        p = int(x[i, 3])
        history = x[i - 108 : i + 1, 3]
        changes = np.diff(history[::36])
        ret = float(p / history[0] - 1)
        ef = float(abs(p - history[0]) / max(1, abs(np.diff(history[::6])).sum()))
        high, low = int(history.max()), int(history.min())
        loc = (p - low) / max(1, high - low)
        meta = {"edge": 0, "outer": 0, "extreme": 0, "pivot": 0, "peak": 0}
        if i in special:
            kind, extra = special[i]
            meta.update(extra)
        elif i % 6:
            continue
        elif abs(ret) >= 0.04 and ef >= 0.40 and np.all(changes * np.sign(ret) > 0):
            kind = "longUp" if ret > 0 else "longDown"
        elif abs(ret) < 0.02 and ef < 0.25 and 0.25 <= loc <= 0.75:
            kind = "range"
        elif abs(ret) < 0.025 and abs(p / history[-13] - 1) >= 0.02:
            kind = "shortUp" if p > history[-13] else "shortDown"
        else:
            continue
        yield dict(
            at=tick(t),
            stock=stock,
            price=p,
            kind=kind,
            **meta,
            ret=ret,
            efficiency=ef,
            location=loc,
            recent=float(p / history[-13] - 1),
            volume=int(x[i - 11 : i + 1, 4].sum()),
        )


def pool(base, wait):
    info = json.loads((base / "source/verified.json").read_text())
    days = info["through"] // 1200 + 1
    for s in range(5):
        raw = np.fromfile(base / f"source/{s}.bin", dtype="<i8").reshape(-1, 5)
        yield from candidates(candles(raw, days), s, wait)


def choose(rows, seed, quota, wait):
    used = []
    rng = random.Random(seed)
    # Random sampling without looking at any subsequent price, prioritise rare events.
    for k in (
        "thirdUp",
        "thirdDown",
        "insideUp",
        "insideDown",
        "longDown",
        "longUp",
        "range",
        "shortDown",
        "shortUp",
    ):
        choices = [r for r in rows if r["kind"] == k]
        rng.shuffle(choices)
        count = 0
        for r in choices:

            def clock(a):
                return a["at"] // 1200 * 1080 + a["at"] % 1200

            if any(
                u["stock"] == r["stock"] and abs(clock(u) - clock(r)) < 300 + wait
                for u in used
            ):
                continue
            used.append(r)
            count += 1
            if count == quota:
                break
    return sorted(used, key=lambda a: (a["at"], a["stock"]))


def save(base, name, rows, arms, wait):
    plan = json.loads((base / "source/plan.json").read_text())
    plan["experiment"] = {
        "reference": str(base / "source"),
        "wait": wait,
        "arms": arms,
        "cases": [[r["at"], r["stock"], r["price"]] for r in rows],
    }
    with (base / (name + ".csv")).open("x", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with (base / (name + ".json")).open("x") as f:
        json.dump(plan, f, indent=2)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name")
    p.add_argument("start", type=int)
    p.add_argument("count", type=int)
    p.add_argument("--learners", type=int, default=800)
    p.add_argument("--quota", type=int, default=5)
    p.add_argument("--wait", type=int, default=600)
    p.add_argument("--arms", type=json.loads)
    p.add_argument("--kinds", nargs="+")
    a = p.parse_args()
    for seed in range(a.start, a.start + a.count):
        base = ROOT / str(a.learners) / str(seed)
        rows = [r for r in pool(base, a.wait) if not a.kinds or r["kind"] in a.kinds]
        print(seed, Counter(r["kind"] for r in rows))
        sample = choose(rows, seed, a.quota, a.wait)
        print(Counter(r["kind"] for r in sample))
        if a.arms:
            save(base, a.name, sample, a.arms, a.wait)
