"""Score anonymous rival forecasts after matching. No code here runs in a bot."""
import argparse
import json
import mmap
import re
from pathlib import Path

import numpy as np

if __package__:
    from .dividend_five_check import FUND_NAMES, read, require
else:
    from dividend_five_check import FUND_NAMES, read, require


def tape(folder, summary, sessions):
    """Read the compact five-tick bars without materializing the whole JSON file.

    Dimensions are time, desk and stock. Check every daily signed sum against
    the independently reconstructed buy/sell receipts, including forced exits.
    """
    require(tuple(summary["funds"]["flow_order"]) == FUND_NAMES, "flow order")
    n, tail = divmod(summary["ticks"], 5)
    require(not tail and sessions["period"] % 5 == 0, "need complete bars")
    flows = np.zeros((n, 3, 5), np.int64)
    bar = re.compile(rb'\{(?:"close":(?:null|\d+),)?"end":(\d+),[^{}]*\}')
    net = re.compile(rb'"net_funds":\[(-?\d+),(-?\d+),(-?\d+)\]')
    with (folder / "bars.json").open("rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as data:
        # Small fixtures serialize sorted keys, large tapes stream rows directly.
        header = json.loads(data[:data.find(b'"bars":[[')] + b'"bars":[]'
                            + data[data.rfind(b']]') + 2:])
        require(header["width"] == 5 and header["stocks"] == sessions["stocks"], "bars")
        count = 0
        for m in bar.finditer(data):
            s, j = divmod(count, n)
            require(s < 5 and int(m[1]) == j * 5 + 4, "unexpected bar")
            b = net.search(data, m.start(), m.end())
            if b:
                flows[j, :, s] = b.groups()
            count += 1
        require(count == 5 * n, "missing bars")
    days = read(folder / "fund_days.json")
    daily = np.add.reduceat(flows, np.arange(0, n, sessions["period"] // 5))
    for i, name in enumerate(FUND_NAMES):
        expected = [[x["buy_qty"] - x["sell_qty"] for x in d] for d in days[name]]
        require(np.array_equal(daily[:, i], expected), "daily net " + name)
    return flows


def direction(view, realized):
    """Negative and positive labels have equal weight. Zero view gets half credit."""
    require(view.shape == realized.shape, "prediction dimensions")
    active = realized != 0
    signed = np.sign(view) * np.sign(realized)
    called = active & (view != 0)
    both = [(signed[realized * sign > 0] + 1.) / 2 for sign in (-1, 1)]
    return {
        "nonzero": int(active.sum()),
        "called": int(called.sum()),
        "coverage": float(called.sum() / active.sum()) if active.any() else None,
        "accuracy_called": float((signed[called] > 0).mean()) if called.any() else None,
        "balanced": float((both[0].mean() + both[1].mean()) / 2)
        if all(x.size for x in both) else None,
    }


def assess(pred, actual, i):
    """At opposite signs a single tape-wide direction cannot identify both desks."""
    a, b = [j for j in range(3) if i != j]
    u, v = actual[:, a], actual[:, b]
    clash = u * v < 0
    va, vb = pred[:, a], pred[:, b]
    return {
        "by_target": {
            FUND_NAMES[j]: direction(pred[:, j], actual[:, j]) for j in [a, b]
        },
        "net_direction": direction(pred[:, [a, b]], actual[:, [a, b]]),
        "combined": direction(va + vb, u + v),
        "opposite": direction((va - vb)[clash], u[clash]),
        "both_signs_correct": int(((va * u > 0) & (vb * v > 0) & clash).sum()),
        "both_signs_called_opposite": int(((va * vb < 0) & clash).sum()),
    }


def score(folder):
    s = read(folder / "summary.json")
    sessions = read(folder / "sessions.json")
    log = read(folder / "fund_forecasts.json")
    require(tuple(log["order"]) == FUND_NAMES, "forecast order")
    require((log["stride"], log["delay"], log["horizon"]) == (40, 5, 40), "horizon")
    period = sessions["period"]
    opened = period - sessions["closed"]
    calendar = s.get("calendar_ticks", s["ticks"])
    start_exit = (calendar // period * opened + min(calendar % period, opened)
                  - s["funds"]["exit_open_ticks"])
    # The first bar *after* the emission tick avoids sampling its own partial bar.
    t = np.arange(0, s["ticks"], 40, dtype=np.int64)
    require(period % 40 == 0, "session not aligned")
    selected = t[(t % period + 45 <= opened) & (t + 45 <= s["ticks"])
                 & (t // period * opened + t % period + 45 <= start_exit)]
    require(len(selected) > 0, "no full forecast windows")
    flows = tape(folder, s, sessions)
    actual = np.add.reduce(flows[selected[:, None] // 5 + np.arange(1, 9)], axis=1)
    result = {"windows": len(selected), "stocks": 5, "seed": s["seed"], "desks": {}}
    for i, name in enumerate(FUND_NAMES):
        rows = log["samples"][name]
        if not rows and "fund_probe" in s:
            continue
        times = np.array([r[0] for r in rows])
        require(np.all(times[1:] > times[:-1]), "duplicate or unordered forecasts")
        pos = np.searchsorted(times, selected)
        require(np.all(pos < times.size) and np.array_equal(times[pos], selected),
                "missing predictions " + name)
        pred = np.asarray([r[1] for r in rows], dtype=float)[pos]
        require(pred.shape == actual.shape and np.all(np.abs(pred) <= 1)
                and not np.any(pred[:, i]), "invalid predictions " + name)
        result["desks"][name] = assess(pred, actual, i)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    data = json.dumps(score(args.run), indent=2, allow_nan=False) + "\n"
    if args.out:
        args.out.write_text(data, encoding="utf-8")
    else:
        print(data, end="")
