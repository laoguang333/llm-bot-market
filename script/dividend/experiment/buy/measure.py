"""Cash, volume, quote and same-start checks, then paired path measurements."""

import argparse
import json

import numpy as np

from script.dividend.experiment.buy.plan import MAIN, SHORT, WINDOW, schedule
from script.dividend.experiment.buy.runs import SEEDS, WORK, folder, reference
from script.dividend.experiment.buy.source import check
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import tick
from script.dividend.experiment.sell.results import closes, digest, read, save_csv

AGES = (20, 40, 60, 80, 100, 120, 160, 240, 320, 480, 640, 960)


def cost(p, q):
    return p * q + max(q, (2 * p * q + 9999) // 10000)


def audit_orders(r):
    budget = r["budget"]
    fills = iter(r["fills"])
    match = next(fills, None)
    paid = fees = shares = prev = 0
    sizes = [0] * (len(r["bars"]))
    for age, spent, p, q, u, v, n in r["orders"]:
        require(
            prev < age <= WINDOW
            and spent == paid
            and p > 0
            and q > 0
            and ((u == 0 and v == 0) or (u > p and v > 0)),
            "order or quote clock",
        )
        prev = age
        wanted = (budget * age // WINDOW - paid) // cost(u or p, 1)
        require(n == min(wanted, 40) and n > 0, "cash pace")
        for price, level in ((p, q), (u, v)):
            left = min(level, n)
            n -= left
            while left > 0:
                require(
                    match and match[0] == age and match[1] == price,
                    "execution time or price",
                )
                _, _, qty, fee, maker = match
                require(
                    0 < qty <= left
                    and 0 <= maker < 807
                    and qty * price + fee == cost(price, qty),
                    "counterparty or fees",
                )
                left -= qty
                shares += qty
                sizes[(age - 1) // 5] += qty
                paid += qty * price + fee
                fees += fee
                match = next(fills, None)
        require(paid <= budget * age // WINDOW, "exceeded released budget")
    require(
        not match and (paid, fees, shares) == (r["paid"], r["fees"], r["shares"]),
        "balance",
    )
    require(
        all(
            b[8] == z and b[4] == b[8] + b[12]
            for b, z in zip(r["bars"], sizes, strict=True)
        ),
        "volume",
    )
    require(budget or not (paid or shares or r["orders"]), "trading control")


def plateau(close, p):
    # Earliest fully post-intervention band through age 320, never backdate.
    windows = np.lib.stride_tricks.sliding_window_view(
        close[WINDOW // 5 : SHORT // 5], 16
    )
    half = np.median(windows.reshape(-1, 2, 8), axis=2)
    ok = (100 * np.ptp(windows, axis=1) <= 2 * p) & (
        200 * np.abs(half[:, 0] - half[:, 1]) <= p
    )
    if not ok.any():
        return 0, 0.0
    i = int(np.flatnonzero(ok)[0])
    return WINDOW + 5 * (i + 16), float(np.median(windows[i]))


def path(r, p):
    bars = np.asarray(r["bars"], dtype=np.int64)
    c = closes(bars, p)
    # Exclude all experimental transactions when auditing the last natural print.
    other = closes(bars[:, [0, 1, 2, 11]], p)
    stop = float(np.median(c[12:16]))
    late = float(np.median(c[48:64]))
    early = float(np.median(c[16:32]))
    age, flat = plateau(c, p)
    # Require the final window itself to be quiet, as a sensitivity check.
    tail = c[48:64]
    quiet = (
        100 * np.ptp(tail) <= 2 * p
        and 200 * abs(np.median(tail[:8]) - np.median(tail[8:])) <= p
    )
    out = {
        "end": stop,
        "max_floor": int(
            np.lib.stride_tricks.sliding_window_view(c[:16], 4).min(axis=1).max()
        ),
        "peak": int(bars[:16, 1].max()),
        "incumbent": float(np.median(other[12:16])),
        "early": early,
        "late": late,
        "lifted": int(stop > p),
        "continued": int(late > stop > p),
        "over": int(late > p),
        "retained": int(late > p and late - p >= 0.5 * (stop - p) and stop > p),
        "stable": int(age > 0),
        "stable_at": age,
        "stable_level": flat,
        "quiet": int(quiet),
        "quiet_high": int(quiet and late > p),
        "fund_during": int(bars[:16, 5:8].sum()),
        "fund_after": int(bars[16:64, 5:8].sum()),
        "active_during": int(bars[:16, 9].sum()),
        "active_after": int(bars[16:64, 9].sum()),
        "volume_during": int(bars[:16, 12].sum()),
        "volume_after": int(bars[16:64, 12].sum()),
        "empty": int((bars[:, 4] == 0).sum()),
    }
    if len(bars) >= 192:
        out["long"] = float(np.median(c[176:192]))
    for k in AGES:
        if k <= len(c) * 5:
            out[f"price{k}"] = float(np.median(c[k // 5 - 4 : k // 5]))
    return out


def pair(row):
    case = row["case"]
    at, p = case["at"], case["price"]
    base = path(row["paths"][-1], p)
    untouched = closes(np.asarray(row["paths"][-1]["bars"], dtype=np.int64), p)
    for r in row["paths"]:
        if not r["budget"]:
            continue
        z = path(r, p)
        sample = {
            "stock": case["stock"],
            "at": at,
            "start": p,
            "budget": r["budget"],
            "paid": r["paid"],
            "fees": r["fees"],
            "shares": r["shares"],
            "fill": r["paid"] / r["budget"],
            "terminal": len(r["bars"]) * 5,
        }
        for side in ("ask", "bid"):
            for idx, key in enumerate(("1", "qty1", "2", "qty2")):
                sample[side + key] = row[side][idx]
        for k in ("peak", "end", "incumbent", "early", "late", "long"):
            if k in z:
                sample[k] = (z[k] - p) * 100 / p
                sample["base_" + k] = (base[k] - p) * 100 / p
                sample["extra_" + k] = (z[k] - base[k]) * 100 / p
            else:
                sample[k] = sample["base_" + k] = sample["extra_" + k] = ""
        for k in (
            "lifted",
            "max_floor",
            "continued",
            "over",
            "retained",
            "stable",
            "stable_at",
            "quiet",
            "quiet_high",
            "fund_during",
            "fund_after",
            "active_during",
            "active_after",
            "volume_during",
            "volume_after",
            "empty",
        ):
            sample[k] = z[k]
            sample["base_" + k] = base[k]
        sample["stable_level"] = (
            (z["stable_level"] - p) * 100 / p if z["stable"] else ""
        )
        sample["base_stable_level"] = (
            (base["stable_level"] - p) * 100 / p if base["stable"] else ""
        )
        sample["extra_stable"] = (
            (z["stable_level"] - base["stable_level"]) * 100 / p
            if base["stable"] and z["stable"]
            else ""
        )
        # Compare both paths over precisely the window in which the treated
        # price first settles. This statistic still selects on a future event.
        stop = z["stable_at"] // 5
        sample["extra_at_stable"] = (
            (z["stable_level"] - np.median(untouched[stop - 16 : stop])) * 100 / p
            if stop
            else ""
        )
        sample["high_flat"] = int(bool(stop) and z["stable_level"] > p)
        sample["helped_flat"] = int(
            sample["high_flat"] and sample["extra_at_stable"] > 0
        )
        sample["base_high_flat"] = int(base["stable"] and base["stable_level"] > p)
        sample["end_cents"] = z["end"] - base["end"]
        sample["late_cents"] = z["late"] - base["late"]
        sample["late_price"] = z["late"]
        sample["base_late_price"] = base["late"]
        sample["follow"] = sample["late"] - sample["end"]
        sample["base_follow"] = sample["base_late"] - sample["base_end"]
        sample["extra_follow"] = sample["extra_late"] - sample["extra_end"]
        for age in AGES:
            name = f"price{age}"
            sample[f"move{age}"] = (z[name] - p) * 100 / p if name in z else ""
            sample[f"impact{age}"] = (
                (z[name] - base[name]) * 100 / p if name in z else ""
            )
        sample["vwap"] = (r["paid"] - r["fees"]) / r["shares"] if r["shares"] else ""
        sample["direct_funds"] = sum(f[2] for f in r["fills"] if f[4] >= 804)
        yield sample


def verify(seed, job, tape, *, binary=None, observe=None):
    base = folder(seed)
    out = base / job
    manifest = read(base / (job + ".manifest.json"))
    spec = read(out / "plan.json")
    meta = read(out / "verified.json")
    require(
        digest(WORK / "pulse.exe" if binary is None else binary) == manifest["binary"]
        and digest(out / "plan.json")
        == manifest["plan"]
        == digest(base / (job + ".json")),
        "wrong run",
    )
    require(
        meta["seed"] == spec["seed"] == seed
        and meta["accounts"] == 807
        and meta["clip"] == 40
        and meta["audits"] > 0
        and spec["window"] == WINDOW
        and spec["reference"] == reference(seed).as_posix(),
        "run parameters",
    )
    count = controls = 0
    with (out / "results.jsonl").open("rb") as f:
        for case in spec["cases"]:
            row = json.loads(next(f))
            require(case == row["case"], "case order")
            t = case["at"] // 1200 * 192 + case["at"] % 1200 // 5
            x = tape[case["stock"]]
            n = spec["horizon"] // 5
            require(tick(t) == case["at"] and case["price"] == x[t, 3], "entry")
            paths = row["paths"]
            require(
                [p["budget"] for p in paths]
                == ([0] if case["repeat_control"] else []) + case["budgets"] + [0],
                "sequence",
            )
            require(
                not case["repeat_control"] or paths[0] == paths[-1], "control restore"
            )
            for r in paths:
                count += 1
                require(len(r["bars"]) == n, "duration")
                audit_orders(r)
                if not r["budget"]:
                    controls += 1
                    require(
                        np.array_equal(
                            np.array(r["bars"])[:, :8], x[t + 1 : t + n + 1]
                        ),
                        "control disagrees with original",
                    )
            if observe is not None:
                observe(row, t)
            yield from pair(row)
        require(
            not f.read() and count == meta["trials"] and controls == meta["controls"],
            "incomplete paths",
        )


def measure(seed, jobs):
    check(seed)
    data = folder(seed)
    tape = np.load(data / "tape.npy", mmap_mode="r")
    if jobs == ["pilot"]:
        rows = list(verify(seed, "pilot", tape))
        save_csv(data / "pilot-measures.csv", rows)
        return
    items = read(data / "events.json")
    for job in jobs:
        spec = read(data / (job + ".json"))
        planned = [
            a
            for r in items
            for name, h, a in [schedule(seed, r)]
            if name == job and h == spec["horizon"]
        ]
        require(planned == spec["cases"], "sampling changed")
        rows = list(verify(seed, job, tape))
        require(
            sum(r["budget"] == MAIN for r in rows) == len(planned), "missing treatment"
        )
        save_csv(data / (job + "-measures.csv"), rows)
        print(seed, job, len(rows), "verified", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("seeds", nargs="+", type=int, choices=SEEDS)
    p.add_argument("--jobs", nargs="+", default=["part1", "part2", "part3", "long"])
    args = p.parse_args()
    for seed in args.seeds:
        measure(seed, args.jobs)
