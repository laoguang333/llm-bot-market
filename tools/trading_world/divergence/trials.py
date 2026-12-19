"""Measure targeted, temporary omissions relative to unmodified continuation."""

from collections import defaultdict
from itertools import zip_longest

import numpy as np

from .events import Tape, jobs, loads, path, schedule
from .measure import entrants, stopped_cohorts
from .stats import means


def branch_name(trial):
    return "early" if trial["duration"] == 3 else trial["block"]


def target(tape, start, duration, block):
    if block == "recent_exits":
        sold = entrants(tape, np.array([start]), duration)
        return int(sold[[1, 2, 4]].sum())
    side = {
        "buy_chase": "chase_buy",
        "sell_chase": "chase_sell",
        "long_stops": "stop_sell",
    }
    return tape.total(side[block], start, start + duration)


def compare(tape, t, fork, trace, seed):
    at = t["at"]
    duration = t["duration"]
    end = at + duration
    before = tape.close[at]
    gain = before - tape.close[at - duration]
    count = target(tape, at, duration, t["block"])
    result = {
        "seed": seed,
        "at": at,
        "exposed": count > 0,
        "removed": count,
        "untouched": trace["withheld"] == 0,
    }
    for bar in (1, 3, 6, 18):
        a = tape.close[at + bar] - before
        b = fork.close[bar] - before
        h = bar * 10
        result.update(
            {
                f"diff{h}": b - a,
                f"mid{h}": fork.mid[bar] - tape.mid[at + bar],
                f"lower{h}": b < a,
                f"higher{h}": b > a,
                f"before{h}": a < 0,
                f"after{h}": b < 0,
                f"down{h}": int(b < 0) - int(a < 0),
                f"half{h}": int(2 * b <= -gain) - int(2 * a <= -gain),
            }
        )
    a = tape.close[end] - before
    b = fork.close[duration] - before
    stops = stopped_cohorts(fork, at, duration) - stopped_cohorts(tape, at, duration)
    result["older_chase_stops"] = stops[2:].sum()
    result["recent_chase_stops"] = stops[1]
    result["began_to_fall"] = bool(a >= 0 and b < 0)
    result["avoided_fall"] = bool(a < 0 and b >= 0)
    result["unchanged_price"] = bool(a == b)
    for flow in ("ordinary", "background", "chase_buy", "chase_sell", "stop_sell"):
        result[flow] = fork.total(flow, 0, duration) - tape.total(flow, at, end)
    return result


def paired(natural, diagnostic):
    data = defaultdict(list)
    cases = 0
    for code, job in jobs(diagnostic):
        seed = job["seed"]
        baseline, u0, idle, _ = loads(path(natural, code, seed).read_bytes())
        actual, u1, rerun, arms = loads(path(diagnostic, code, seed).read_bytes())
        if (
            dict(baseline, audit=job["audit"]) != job
            or idle != rerun
            or u0 != u1
            or actual != job
        ):
            raise ValueError(f"{code} {seed}: different idle market")
        tape = Tape(u0, idle)
        if job["audit"]:
            control, trace = arms.pop(0)
            i = control["at"]
            if (
                control["block"] != "none"
                or trace["rows"] != idle["rows"][i : i + control["follow"]]
            ):
                raise ValueError("diagnostic control changed the market")
        for t, arm in zip_longest(sorted(schedule(tape), key=lambda x: x["at"]), arms):
            if arm is None or arm[0] != t:
                raise ValueError("schedule mismatch")
            trace = arm[1]
            fork = Tape(u1, trace)
            row = compare(tape, t, fork, trace, seed)
            key = branch_name(t)
            data[key].append(row)
        cases += 1
    results = {"games": cases}
    for key, rows in data.items():
        x = {k: np.array([r[k] for r in rows]) for k in rows[0]}
        seed = x.pop("seed")
        x.pop("at")
        results[key] = {
            "n": len(seed),
            "active": int(x["exposed"].sum()),
            "transitions": {
                k: int(x[k].sum())
                for k in ("began_to_fall", "avoided_fall", "unchanged_price")
            },
            "metrics": means(seed, x),
        }
    return results
