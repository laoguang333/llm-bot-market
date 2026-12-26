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
    closes = np.zeros((n, 5), np.int64)
    opening = read(folder / "regimes.json")["opening"]
    price = re.compile(rb'"close":(null|\d+)')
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
            trade = price.search(data, m.start(), m.end())
            require(trade, "missing close")
            prior = closes[j - 1, s] if j else opening[s]
            closes[j, s] = prior if trade[1] == b'null' else int(trade[1])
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
    require(np.all(closes > 0), "invalid last trade")
    for i, series in enumerate(sessions["bars"]):
        for j, row in enumerate(series):
            if row["close"] is not None:
                end = min(n, ((j + 1) * sessions["period"]) // 5)
                require(closes[end - 1, i] == row["close"], "daily close mismatch")
    return flows, closes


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


def intervals(ticks, calendar, period, opened, exit_length):
    """Full, non-overlapping observation windows within the discretionary phase."""
    require(period % 40 == 0 and 45 <= opened <= period, "session not aligned")
    start_exit = calendar // period * opened + min(calendar % period, opened) - exit_length
    t = np.arange(0, ticks, 40, dtype=np.int64)
    selected = t[(t % period + 45 <= opened) & (t + 45 <= ticks)
                 & (t // period * opened + t % period + 45 <= start_exit)]
    require(len(selected) > 0, "no full forecast windows")
    return selected


def responses(flows, t):
    # Skip the candle containing the forecast, then take exactly eight full bars.
    return np.add.reduce(flows[t[:, None] // 5 + np.arange(1, 9)], axis=1)


def trailing(closes, t, opening, period):
    """Simple public benchmark. Last 40 ticks' move, no signal at the open."""
    end = t // 5 - 1
    first = end - 8
    previous = np.where((first < 0)[:, None], opening, closes[first.clip(min=0)])
    moved = closes[end.clip(min=0)] - previous
    return np.where((t % period >= 40)[:, None], np.sign(moved), 0)


def reaction(pred, actual, i):
    """Count the desk's own trades after a signed view on both peers.

    A one-clip minimum keeps a handful of filled shares from turning a
    stalled order into an instance of following or opposing another desk.
    """
    others = [j for j in range(3) if i != j]
    out = {}
    for sign, label in ((1, "buy"), (-1, "sell")):
        view = np.all(sign * pred[:, others] > 0, axis=1)
        peers = np.all(sign * actual[:, others] >= 40, axis=1)
        own = sign * actual[:, i]
        out[label] = {
            "predicted": int(view.sum()),
            "material": int(peers.sum()),
            "confirmed": int((view & peers).sum()),
            "joined": int((view & peers & (own >= 40)).sum()),
            "opposed": int((view & peers & (own <= -40)).sum()),
        }
    return out


def joint(actual, guesses, before, after):
    """Joint trading is observable. Coordination or price impact is not identified."""
    out = {}
    for sign, key in [(1, "buy"), (-1, "sell")]:
        # A single maximum-size ticket per desk is the minimum material flow here.
        together = (sign * actual >= 40).all(axis=1)
        expected = (sign * guesses > 0).all(axis=1)
        move = sign * (after / before - 1.)
        agreed = together & expected
        out[key] = {
            "windows": int(together.sum()),
            "aligned_move": int((together & (move > 0)).sum()),
            "mean_signed_return": float(move[together].mean()) if together.any() else None,
            "all_six_correct": int(agreed.sum()),
            "all_six_aligned_move": int((agreed & (move > 0)).sum()),
        }
    return out


def comparisons(actual, calls, trend, previous, solo):
    """Match every forecast to the same target, stock and exchange time.

    The fixed paths were available to all participants. Reusing them verbatim
    here is a post-game benchmark only. Absent historical flow earns half.
    """
    targets = [j for i in range(3) for j in range(3) if i != j]
    realized = actual[:, targets]
    references = {
        "live": np.stack(calls, axis=1),
        "price": np.broadcast_to(trend[:, None], realized.shape),
        "previous": previous[:, targets],
        "solo": solo[:, targets],
    }
    return {name: direction(view, realized) for name, view in references.items()}


def past_net(folder, reference, selected, name=None):
    if __package__:
        from .dividend_funds import verify_opening
    else:
        from dividend_funds import verify_opening
    verify_opening(folder, reference)
    s = read(reference / "summary.json")
    require(s["audited_account_ticks"] == s["accounts"] * s["ticks"], "missing reference audit")
    if name is None:
        require("fund_probe" not in s, "need a previous match")
    else:
        require(s.get("fund_probe") == {"solo": name}
                and all(a["trades"] == 0 for a in s["funds"]["accounts"]
                        if a["group"] != name), "need the matching solo desk")
    flows, _ = tape(reference, s, read(reference / "sessions.json"))
    return responses(flows, selected)


def score(folder, *, replay=False, reference=None, solo_reference=None):
    s = read(folder / "summary.json")
    sessions = read(folder / "sessions.json")
    log = read(folder / "fund_forecasts.json")
    require(tuple(log["order"]) == FUND_NAMES, "forecast order")
    require((log["stride"], log["delay"], log["horizon"]) == (40, 5, 40), "horizon")
    period = sessions["period"]
    opened = period - sessions["closed"]
    calendar = s.get("calendar_ticks", s["ticks"])
    selected = intervals(s["ticks"], calendar, period, opened, s["funds"]["exit_open_ticks"])
    flows, closes = tape(folder, s, sessions)
    actual = responses(flows, selected)
    before, after = closes[selected // 5], closes[selected // 5 + 8]
    calls = []
    trend = trailing(closes, selected, read(folder / "regimes.json")["opening"], period)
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
        metrics = assess(pred, actual, i)
        metrics["reaction"] = reaction(pred, actual, i)
        others = np.delete(actual, i, axis=1)
        metrics["price_only"] = direction(np.broadcast_to(trend[:, None], others.shape), others)
        result["desks"][name] = metrics
        calls.extend(np.sign(pred[:, j]).astype(np.int8) for j in range(3) if j != i)
    if len(calls) == 6:
        result["joint"] = joint(actual, np.stack(calls, axis=1), before, after)
    if reference is not None or solo_reference is not None:
        require(reference is not None and solo_reference is not None
                and len(calls) == 6 and "fund_probe" not in s,
                "supply a match and both reference paths")
        previous = past_net(folder, reference, selected)
        solo = np.zeros_like(actual)
        for i, name in enumerate(FUND_NAMES):
            root = solo_reference / name.replace("fund_", "solo-")
            solo[:, i] = past_net(folder, root, selected, name)[:, i]
        result["comparisons"] = comparisons(actual, calls, trend, previous, solo)
    if replay:
        require(len(calls) == 6 and "fund_probe" not in s, "need all three active desks")
        # Each row contains two last prices, three signed inventory changes
        # and six directions in desk order, excluding each diagonal entry.
        rows = np.stack([before, after, *actual.transpose(1, 0, 2), *calls], axis=2)
        result["times"] = selected.tolist()
        result["rows"] = rows.tolist()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--reference", type=Path, help="matching previous three-desk game")
    parser.add_argument("--solo-reference", type=Path, help="parent of the prior solo-* runs")
    args = parser.parse_args()
    outcome = score(args.run, reference=args.reference, solo_reference=args.solo_reference)
    data = json.dumps(outcome, indent=2, allow_nan=False) + "\n"
    if args.out:
        args.out.write_text(data, encoding="utf-8")
    else:
        print(data, end="")
