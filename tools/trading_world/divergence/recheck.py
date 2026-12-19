"""Compare the same buyers' decision opportunities with their open risk."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from .events import Tape, jobs, loads, path
from .measure import entrants

AGES = (0, 1, 3, 6, 18, 30)


def follow(tape, reviews, stops):
    t = tape.rallies()
    t = t[tape.classify(t) == 0]
    expected = [(a, age) for a in t for age in AGES]
    if [(r["at"], r["age"]) for r in reviews] != expected:
        raise ValueError("missing or unexpected cohort")
    opened, at, qty = np.asarray(stops, dtype=int).reshape(-1, 3).T
    origin = tape.total("chase_buy", t - 6, t)
    for k, age in enumerate(AGES):
        past, filled, bank, margin, rotate = entrants(tape, t, age)
        for i, r in enumerate(reviews[k :: len(AGES)]):
            start = r["at"]
            submitted = int(
                qty[
                    (opened >= start - 6)
                    & (opened < start)
                    & (at >= start)
                    & (at < start + age)
                ].sum()
            )
            initial = int(origin[i] - past[i])
            sold = int(filled[i] + bank[i] + margin[i] + rotate[i])
            if not (
                initial == r["held"] + sold
                and submitted >= filled[i]
                and 0 <= r["loss_unseen"] <= r["unseen"] <= r["held"]
                and r["loss_unseen"]
                <= r["loss_never_seen_at_loss"]
                <= r["loss"]
                <= r["held"]
                and 0
                <= r["stop_unseen"]
                <= r["stop_never_seen_at_loss"]
                <= r["stop"]
                <= r["loss"]
                and r["stop_unseen"] <= r["loss_unseen"]
                and (age or r["unseen"] == initial)
            ):
                raise ValueError(f"invalid account review {start}, +{10 * age}s")
            gain = tape.close[start] - tape.close[start - 6]
            move = tape.close[start + 6] - tape.close[start]
            totals = {key: v for key, v in r.items() if key not in ("at", "age")}
            totals.update(
                n=1,
                initial=initial,
                sold=sold,
                stop_asked=submitted,
                stop_filled=int(filled[i]),
            )
            yield start, "all", age, totals
            if move * 2 <= -gain:
                yield start, "half", age, totals
            if move <= -20:
                yield start, "fall20", age, totals


def recheck(natural, replay):
    sums = defaultdict(Counter)
    minute = defaultdict(lambda: defaultdict(Counter))
    count = 0
    for code, job in jobs(replay):
        seed = job["seed"]
        old, unit, idle, _ = loads(path(natural, code, seed).read_bytes())
        actual, u1, trace, _ = loads(path(replay, code, seed).read_bytes())
        reviews = trace.pop("reviews", [])
        stops = trace.pop("stops", [])
        if (
            dict(old, audit=job["audit"]) != job
            or actual != job
            or unit != u1
            or idle != trace
        ):
            raise ValueError(f"{code} {seed}: review changed the market")
        for _, group, age, totals in follow(Tape(unit, idle), reviews, stops):
            sums[group, age].update(totals)
            if age == 6:
                minute[code][group].update(totals)
        count += 1
    out = {"games": count, "minute_by_product": minute}
    for (group, age), total in sums.items():
        out.setdefault(group, {})[str(age * 10)] = total
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("natural", type=Path)
    p.add_argument("replay", type=Path)
    args = p.parse_args()
    report = recheck(args.natural, args.replay)
    (args.replay / "review.json").write_text(
        json.dumps(report, indent=1) + "\n", encoding="utf8"
    )
