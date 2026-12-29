"""Measure both paths on a common start price, never from a future extreme."""

import csv
import itertools
import json
from pathlib import Path

import numpy as np

from .run import digest

PUSH = 120


def curve(tape, p, end, width=10):
    t, px, q = tape[:, :3].T
    ix = np.searchsorted(t, np.arange(0, end + 1, width), side="right")
    out = [float(p)]
    for a, b in itertools.pairwise(ix):
        w = np.abs(q[a:b])
        out.append(float(px[a:b] @ w / w.sum()) if b > a else out[-1])
    return 100 * (np.array(out) / p - 1)


def shape(z):
    step = np.diff(z)
    gain = z[-1]
    dd = max(np.maximum.accumulate(z) - z)
    progress = int((step > 0).sum())
    efficiency = gain / max(abs(step).sum(), 1e-9)
    jump = max(step)
    smooth = (
        gain >= 2
        and progress >= 8
        and efficiency >= 0.65
        and dd <= gain * 0.30
        and jump <= gain * 0.45
    )
    return {
        "smooth": int(smooth),
        "steps": progress,
        "eff": efficiency,
        "drawdown": dd,
        "jump": jump,
    }


def vwap(tape):
    q = abs(tape[:, 2])
    return float(tape[:, 1] @ q / q.sum()) if len(q) else float("nan")


def path(a, n, d, wait):
    p = a["case"][2]
    tape = np.array(a["tape"], dtype=np.int64).reshape(-1, 5)
    t, px, q, taker, maker = tape.T
    last = PUSH + wait
    z = curve(tape, p, last) * d
    native = tape[taker != n]
    y = curve(native, p, PUSH) * d
    stop = z[12]
    late = np.median(z[-12:])
    early = np.median(z[13:25])
    post = (t > PUSH) & (t <= PUSH + 120)
    # All attributions are by actual stock and maker/taker slot.
    flow = q[post].sum() * d
    funds = d * (
        q[post]
        @ ((taker[post] >= n - 3).astype(int) - (maker[post] >= n - 3).astype(int))
    )
    # Post-stop flow is split by initiating party. Inventory includes both sides.
    volume_by_seat = {}
    for group, lo, hi in (
        ("ordinary", 0, n - 7),
        ("research", n - 7, n - 3),
        ("tide", n - 3, n - 2),
        ("north", n - 2, n - 1),
        ("south", n - 1, n),
    ):
        active = post & (taker >= lo) & (taker < hi)
        passive = post & (maker >= lo) & (maker < hi)
        volume_by_seat[group + "_flow"] = d * q[active].sum()
        volume_by_seat[group + "_net"] = d * (q[active].sum() - q[passive].sum())
    if (
        sum(v for k, v in volume_by_seat.items() if k.endswith("_net")) != 0
        or sum(v for k, v in volume_by_seat.items() if k.endswith("_flow")) != flow
    ):
        raise ValueError("unattributed trade during observation")
    top = max(z[12:])
    bottom = min(z[12:])
    result = dict(
        **shape(z[:13]),
        **volume_by_seat,
        stop=stop,
        native=y[-1],
        native_smooth=shape(y)["smooth"],
        close=d * (px[t <= PUSH][-1] / p - 1) * 100,
        early=early,
        late=late,
        follow=late - stop,
        bounce=stop - early,
        reversal=stop - late,
        reverse1=int(stop - early >= 1),
        reverse2=int(stop - late >= 2),
        carry=int(stop > 0 and late > stop),
        half=int(stop >= 2 and late >= stop / 2),
        held=int(late > 0),
        back=int(late <= 0),
        max_fade=stop - bottom,
        extension=top - stop,
        flow=flow,
        funds=funds,
        volume_post=abs(q[post]).sum(),
        active_same=abs(q[post & (q * d > 0)]).sum(),
        active_other=abs(q[post & (q * d < 0)]).sum(),
    )
    # Fixed later windows separate bounce from the low from an overshoot of controls.
    for i in (60, 120, 240, 360, 600, 1080, 2160):
        if i <= wait:
            v = np.median(z[12 + (i - min(i, 120)) // 10 + 1 : 13 + i // 10])
            result[f"level{i}"] = v
            result[f"fade{i}"] = stop - v
            result[f"carry{i}"] = int(stop > 0 and v > stop)
            result[f"half{i}"] = int(stop >= 2 and v >= stop / 2)
            result[f"held{i}"] = int(v > 0)
    result.update(
        strict=int(result["smooth"] and result["steps"] >= 10 and result["eff"] >= 0.8),
        max_early_reversal=stop - min(z[13:25]),
        stop2=int(stop >= 2),
        latemove=int(late > stop),
        positive_flow=int(flow > 0),
        flip=int(stop > 0 and late <= 0),
    )
    # A later recovery can pass half while a stop-to-end investor saw a deep reversal.
    # Inspect every ten-tick observation and pairs of consecutive observations.
    for i in (600, 2160):
        if i <= wait:
            segment = z[13 : 13 + i // 10]
            result[f"continuous{i}"] = int(stop >= 2 and min(segment) >= stop / 2)
            result[f"above{i}"] = int(stop > 0 and min(segment) > 0)
            result[f"recover{i}"] = int(
                stop >= 2 and min(segment) <= 0 and np.median(segment[-12:]) >= stop / 2
            )
            result[f"reversed{i}"] = int(
                np.any((segment[:-1] <= stop - 1) & (segment[1:] <= stop - 1))
            )
    # Robustness to a longer measurement step and to the closing print.
    result["late_vwap"] = d * (vwap(tape[(t > last - 120) & (t <= last)]) / p - 1) * 100
    result["stop_vwap"] = d * (vwap(tape[(t > 100) & (t <= 120)]) / p - 1) * 100
    return result, z, tape


def marked(tape, end):
    """Window uses physical ticks, truncating towards zero as in StockMarket."""
    active = tape[tape[:, 0] > end - 20]
    return int(vwap(active)) if len(active) else int(tape[-1, 1])


def economics(a, tape, n, d, wait, initial_mark):
    p = a["case"][2]
    t, px, q, k, m = tape.T
    active = k == n
    entry = active & (t <= PUSH)
    exit_ = active & (t > PUSH + wait)
    size = abs(q[entry]).sum()
    value = px[entry] @ abs(q[entry])
    cost = px[exit_] @ abs(q[exit_])
    fee = np.maximum(
        abs(q[active]), (px[active] * abs(q[active]) * 2 + 9999) // 10000
    ).sum()
    if (
        q[active].sum() != a["net"]
        or fee != a["fees"]
        or -px[active] @ q[active] - fee != a["cash"]
        or np.any(active & ~(entry | exit_))
        or np.any(m == n)
    ):
        raise ValueError("desk ledger mismatch")
    end = PUSH + wait + 180
    # Only the last 20 ticks matter. Truncate the open clock at the session boundary.
    since_open = (a["case"][0] % 1200 + end) % 1080
    mark = marked(tape, end + max(0, 19 - since_open))
    pnl = a["cash"] + a["net"] * mark
    return {
        "qty": size,
        "fill": size / abs(a["arm"][0]),
        "value": value / 100,
        "entry": vwap(tape[entry]) / 100,
        "slippage": d * (vwap(tape[entry]) / p - 1) * 100,
        "exit": vwap(tape[exit_]) / 100,
        "exit_qty": abs(q[exit_]).sum(),
        "net": a["net"],
        "gross": d * (cost - value) / 100,
        "fees": fee / 100,
        "cash": a["cash"] / 100,
        "excess": pnl / 100,
        "absolute": (pnl + a["inventory"] * (mark - initial_mark)) / 100,
        "inventory": a["inventory"],
        "start_mark": initial_mark / 100,
        "mark": mark / 100,
        "flat": int(a["net"] == 0 and size > 0),
        "orders": len(a["orders"]),
        "fills": int(active.sum()),
        "against_funds": abs(q[entry & (m >= n - 3)]).sum(),
    }


def read_cases(base, name):
    dest = base / name
    plan = json.loads((dest / "plan.json").read_text())
    info = json.loads((dest / "verified.json").read_text())
    manifest = json.loads((base / (name + ".manifest.json")).read_text())
    x = plan["experiment"]
    if (
        info["cases"] != len(x["cases"])
        or info["seed"] != plan["seed"]
        or manifest["plan"] != digest(dest / "plan.json")
        or x["wait"] < 120
        or x["wait"] % 10
    ):
        raise ValueError("plan identity or observation window")
    with (base / (name + ".csv")).open() as f:
        meta = list(csv.DictReader(f))
    with (dest / "paths.jsonl").open() as f:
        for case, r in zip(x["cases"], meta, strict=True):
            arms = x["arms"] + [[0, 0]]
            records = [json.loads(next(f)) for _ in arms]
            if [int(r[k]) for k in ("at", "stock", "price")] != case or any(
                a["case"] != case or a["arm"] != arm for a, arm in zip(records, arms)
            ):
                raise ValueError("mispaired case")
            yield info["seed"], info["accounts"], x["wait"], r, records
        if f.read():
            raise ValueError("unexpected extra arms")


def measure(base, name, board=None, *, midpoint=False):
    bars = [
        np.memmap(base / f"source/{s}.bin", dtype="<i8", mode="r").reshape(-1, 5)
        for s in range(5)
    ]
    for seed, n, wait, r, records in read_cases(base, name):
        tape0 = bars[int(r["stock"])]
        at = int(r["at"])
        lo, hi = np.searchsorted(tape0[:, 0], [at - 1079, at + 1])
        head = tape0[lo:hi]
        initial_mark = marked(head, at)
        if head[-1, 1] != int(r["price"]):
            raise ValueError("anchor price")
        # Previous 120 open ticks. Keep volatility, signed flow, and relative liquidity separate.
        clock0 = at // 1200 * 1080 + at % 1200
        before = head[head[:, 0] // 1200 * 1080 + head[:, 0] % 1200 > clock0 - 120]
        if int(abs(before[:, 2]).sum()) != int(r["volume"]):
            raise ValueError("past volume")
        recent_flow = int(before[:, 2].sum()) / int(r["volume"])
        daypath = np.arange(clock0 - 1080, clock0 + 1, 10)
        endticks = daypath // 1080 * 1200 + daypath % 1080
        pos = np.searchsorted(tape0[:, 0], endticks, side="right") - 1
        history = 100 * (tape0[pos, 1] / int(r["price"]) - 1)
        peers = []
        for b in bars:
            ix = np.searchsorted(b[:, 0], endticks[[-13, -1]], side="right") - 1
            peers.append(b[ix[1], 1] / b[ix[0], 1] - 1)
        peers.pop(int(r["stock"]))
        if board is not None:
            board.add(
                seed,
                records[-1],
                tape0,
                np.asarray(records[-1]["tape"], dtype=np.int64),
                wait,
            )
        for a in records[:-1]:
            d = 1 if a["arm"][0] > 0 else -1
            metrics, z, tape = path(a, n, d, wait)
            control, ref, _ = path(records[-1], n, d, wait)
            if board is not None:
                board.add(seed, a, tape0, tape, wait)
            extra = economics(a, tape, n, d, wait, initial_mark)
            if midpoint:
                # Only the desk's own fills through the first half of the wave.
                selected = (tape[:, 0] <= PUSH // 2) & (tape[:, 3] == n)
                extra["qty60"] = abs(tape[selected, 2]).sum()
                extra["mid60"] = z[(PUSH // 2) // 10]
                extra["base_mid60"] = ref[(PUSH // 2) // 10]
            edge = int(r["edge"])
            p = int(r["price"])

            def cross(b, edge=edge, p=p, d=d):
                return int(edge != 0 and (p * (1 + b * d / 100) - edge) * d > 0)

            yield dict(
                seed=seed,
                executed=int(extra["qty"] > 0),
                executed_smooth=int(extra["qty"] > 0 and metrics["smooth"]),
                new_smooth=int(metrics["smooth"] and not control["smooth"]),
                lost_smooth=int(not metrics["smooth"] and control["smooth"]),
                overshoot_early=int(metrics["early"] < control["early"]),
                rebound_above=int(
                    metrics["reverse1"] and metrics["early"] < control["early"]
                ),
                extra_reverse=int(metrics["reverse1"] and not control["reverse1"]),
                lost_reverse=int(control["reverse1"] and not metrics["reverse1"]),
                added_hold=int(metrics["held"] and not control["held"]),
                lost_hold=int(control["held"] and not metrics["held"]),
                accounts=n,
                **r,
                side=d,
                cap=abs(a["arm"][0]),
                slope=a["arm"][1],
                recent_flow=recent_flow,
                peers=np.mean(peers),
                **metrics,
                **{"base_" + k: v for k, v in control.items()},
                **{"delta_" + k: v - control[k] for k, v in metrics.items()},
                **extra,
                edge_hold=cross(metrics["late"]),
                base_edge_hold=cross(control["late"]),
                both=int(metrics["smooth"] and metrics["half"]),
                smooth_carry=int(metrics["smooth"] and metrics["carry"]),
                late1=int(metrics["late"] - control["late"] >= 1),
                late_negative=int(metrics["late"] - control["late"] < 0),
                exit_drag=d
                * (p * (1 + d * metrics["late"] / 100) - extra["exit"] * 100)
                * extra["exit_qty"]
                / 100
                if extra["exit_qty"]
                else 0.0,
                history=" ".join(f"{x:.4f}" for x in history),
                path=" ".join(f"{x * d:.4f}" for x in z),
                base_path=" ".join(f"{x * d:.4f}" for x in ref),
            )


def write(path, rows):
    with Path(path).open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    k: (round(float(v), 6) if np.isfinite(v) else None)
                    if isinstance(v, float)
                    else v
                    for k, v in r.items()
                }
            )
