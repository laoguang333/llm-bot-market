"""Seed-clustered, paired v4 analysis. Never count sibling forks as independent."""

import gzip
import json
import sys
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from statistics import mean, median, stdev

from period_run import PLAN, verify


def avg(values):
    return round(mean(values), 5)


def estimate(rows):
    by_seed = defaultdict(list)
    for (_, seed), val in rows.items():
        by_seed[seed].append(val)
    blocks = list(map(mean, by_seed.values()))
    assert len({len(v) for v in by_seed.values()}) == 1
    mu = mean(blocks)
    half = 1.96 * stdev(blocks) / len(blocks) ** 0.5
    return [round(mu, 4), round(mu - half, 4), round(mu + half, 4)]


def diff(a, b):
    assert a.keys() == b.keys()
    return estimate({k: v - b[k] for k, v in a.items()})


def span(rows):
    return max(b[1] for b in rows) - min(b[2] for b in rows)


def crosses(rows, mid):
    sides = [b[3] > mid for b in rows if b[3] != mid]
    return sum(a != b for a, b in pairwise(sides))


def market(rows, unit):
    widths = []
    moves = []
    ranges = []
    fast = []
    one_way = []
    for j in range(0, 480, 60):
        block = rows[j : j + 60]
        width = span(block)
        move = abs(block[-1][3] - block[0][0])
        mid = (max(b[1] for b in block) + min(b[2] for b in block)) / 2
        ranges.append(int(width >= 3 and crosses(block, mid) >= 2))
        fast.append(
            int(
                move >= PLAN["displacement"] * unit
                and move >= PLAN["efficiency"] * width
            )
        )
        one_way.append(int(width > 0 and move >= PLAN["efficiency"] * width))
        widths.append(width)
        moves.append(move)
    # Pilot: suppressed turnover can hide a persistent trend. Keep a separate
    # direction-only endpoint, and a matched-volume clock with explicit coverage.
    vol = 0
    matched = None
    for b in rows:
        vol += b[4]
        if vol >= 2000:
            matched = abs(b[3] - rows[0][0])
            break
    return {
        "one_way": mean(one_way),
        "net480": abs(rows[-1][3] - rows[0][0]),
        "reached": int(matched is not None),
        "at2000": matched,
        "osc": mean(ranges),
        "run": mean(fast),
        "early": fast[0],
        "late": fast[-1],
        "any_run": int(any(fast)),
        "width": mean(widths),
        "move": mean(moves),
        "stop": mean(b[5] + b[6] for b in rows),
        "volume": mean(b[4] for b in rows),
        "forced": mean(b[13] for b in rows),
        "empty": sum(b[4] == 0 for b in rows),
        "boundary": int(
            min(b[2] for b in rows) <= 1 or max(b[1] for b in rows) >= 20000
        ),
    }


def response(b, idle, sign):
    # Signed displacement from the paired path. Cases share a book and RNG.
    mid = b[24:55]
    ref = idle[24:55]

    def center(x):
        return mean(r[3] for r in x)

    shift = sign * (center(mid) - center(ref))
    impact = sign * (b[9][3] - idle[9][3])
    gap = span(mid) - span(ref)
    k = int(sign < 0)

    def early(i):
        return sum(x[i] for x in b[10:20])

    def delta(i):
        return early(i) - sum(x[i] for x in idle[10:20])

    ratio = 100 * (
        early(7 + k) / max(1, early(4))
        - sum(x[7 + k] for x in idle[10:20]) / max(1, sum(x[4] for x in idle[10:20]))
    )
    sustained = (
        impact > 0
        and shift >= impact / 2
        and crosses(mid, center(mid)) >= 2
        and abs(center(mid[-15:]) - center(mid[:15])) <= span(mid) / 3
    )
    renewed = (
        sustained
        and sign * center(b[60:]) > max(sign * x[1 + k] for x in mid)
        and sign * (center(b[60:]) - center(idle[60:70])) > 0
    )
    return {
        "fill": sign * sum(x[11] for x in b),
        "impact": impact,
        "mid_shift": shift,
        "width": gap,
        "opens": delta(7 + k),
        "closes": delta(9 + k),
        "stops": delta(5 + k),
        "volume": delta(4),
        "share": ratio,
        "box": int(sustained),
        "wide": int(sustained and gap > 0),
        "renewed": int(renewed),
    }


def net(r, fee=PLAN["fee"]):
    return r["gross"] - r["volume"] * fee


def series(rows, key):
    return {k: v[key] for k, v in rows.items()}


def strategy(rows):
    values = {k: net(v) for k, v in rows.items()}
    data = sorted(values.values())
    r = list(rows.values())
    return {
        "net": estimate(values),
        "gross": avg(x["gross"] for x in r),
        "fee1": avg(net(x, 1) for x in r),
        "median": median(data),
        "profit": sum(x > 0 for x in data),
        "worst5": avg(data[: max(1, len(data) // 20)]),
        "worst": data[0],
        "dd": avg(x["drawdown2"] / 2 for x in r),
        "max_dd": max(x["drawdown2"] / 2 for x in r),
        "cap_hits": sum(x["peak_lots"] == 15 for x in r),
        "max_lots": max(x["peak_lots"] for x in r),
        "turnover": avg(x["volume"] for x in r),
        "passive": avg(x["passive"] for x in r),
        "far": avg(x["far_passive"] for x in r),
        "residual": sum(x["residual"] != 0 for x in r),
        "margin": sum(x["margin"] for x in r),
        "whale": avg(abs(x["whale_entry"]) for x in r),
        "whale_left": avg(abs(x["whale_end"]) for x in r),
        "products": {
            c: avg(x for (code, _), x in values.items() if code == c)
            for c in PLAN["products"]
        },
    }


def report(root):
    info = json.loads((root / "manifest.json").read_text("utf8"))
    assert info["codes"] == PLAN["products"]
    if info["phase"] == "main":
        assert info["seeds"] == list(
            range(PLAN["first"], PLAN["first"] + PLAN["seeds"])
        )
    markets = defaultdict(dict)
    events = defaultdict(dict)
    plays = defaultdict(lambda: defaultdict(dict))
    for code in info["codes"]:
        for seed in info["seeds"]:
            k = code, seed
            with gzip.open(root / f"{code}-{seed}.json.gz") as f:
                d = json.load(f)
            verify(d, seed)
            for m in d["modes"]:
                mode = m["regime"]
                a = dict(m["market"])
                markets[mode][k] = market(a["idle"], PLAN["unit"][code])
                for case in ["up", "rise", "fall"]:
                    events[mode + "_" + case][k] = response(
                        a[case], a["idle"], -1 if case == "fall" else 1
                    )
                for shock, rows in m["trials"]:
                    label = mode + ("_whale" if shock else "")
                    for r in rows:
                        plays[label][r["rule"]][k] = r

    def pack(t):
        return {
            name: {
                field: estimate(series(rows, field))
                for field in next(iter(rows.values()))
                if field != "at2000"
            }
            for name, rows in t.items()
        }

    result = {
        "manifest": info,
        "markets": pack(markets),
        "events": pack(events),
        "strategies": {
            name: {r: strategy(rows) for r, rows in rules.items()}
            for name, rules in plays.items()
        },
    }
    matched = {}
    for name, rows in markets.items():
        keys = [
            k for k, v in rows.items() if v["reached"] and markets["hard"][k]["reached"]
        ]
        matched[name] = {
            "n": len(keys),
            "self": avg(rows[k]["at2000"] for k in keys) if keys else None,
            "hard": avg(markets["hard"][k]["at2000"] for k in keys) if keys else None,
        }
    result["matched_volume"] = matched
    result["instability"] = {
        a + "-" + b: diff(series(markets[a], "run"), series(markets[b], "run"))
        for a, b in [
            ("mixed", "base"),
            ("charts", "hard"),
            ("signals", "hard"),
            ("wide", "hard"),
            ("joint", "hard"),
            ("joint", "wide"),
            ("slow", "joint"),
            ("slow", "paced"),
            ("paced", "hard"),
            ("wide", "uniform"),
        ]
    }

    def values(m, r):
        return {k: net(v) for k, v in plays[m][r].items()}

    pairs = {}
    for name, rules in plays.items():
        for r, base in [
            ("martingale", "random"),
            ("double_add", "equal_add"),
            ("grid", "touch_grid"),
            ("grid", "short_grid"),
        ]:
            pairs[f"{name}/{r}-{base}"] = diff(values(name, r), values(name, base))
        for r in rules:
            if name != "base":
                ref = name.removesuffix("_whale") if name.endswith("_whale") else "base"
                pairs[f"{name}-{ref}/{r}"] = diff(values(name, r), values(ref, r))
    result["paired_net"] = pairs
    return result


if __name__ == "__main__":
    root = Path(sys.argv[1])
    (root / "results.json").write_text(
        json.dumps(report(root), indent=2) + "\n", "utf8"
    )
