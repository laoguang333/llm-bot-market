"""Reprice complete trades from the tape. Never infer fills from candles."""

from collections import defaultdict
from statistics import fmean

from ..scenario import CODES
from .stats import check_scene, interval, records


def cycles(row):
    """Reprice each complete round from fills, including both directions."""
    pos = net = lots = 0
    events = []
    for fill in row["trace"]["fills"]:
        if not pos:
            start = fill["at"]
        n = fill["signed"]
        pos += n
        lots += abs(n)
        net -= n * fill["price"] + 0.5 * abs(n)
        events.append([fill[k] for k in ("at", "price", "signed", "passive")])
        if pos == 0:
            yield {
                "start": start,
                "end": fill["at"],
                "net": net,
                "fees": lots / 2,
                "events": events,
            }
            net = lots = 0
            events = []
    if pos != row["account"]["position"]:
        raise ValueError("position differs from prints")


def segments(row):
    net = [0.0] * 4
    deals = [0] * 4
    for round_ in cycles(row):
        q = (round_["start"] - 1) // 14400
        net[q] += round_["net"]
        deals[q] += 1
    if sum(net) != row["status"]["closed_net"]:
        raise ValueError("round-trip sum differs")
    return net, deals


def handover_check(folder):
    """Paired across seeds. Background and crowd coevolve during preheating."""
    results = {}
    by_mode = {}
    for mode in ("handover", "transfer"):
        by_mode[mode] = panel_ = {}
        for data in records(folder / mode):
            c, s = check_scene(data, handover=mode == "handover")
            (row,) = data["rows"]
            if (c, s) in panel_ or row["roles"] != {
                "crowd": True,
                "operator": "ambush",
            }:
                raise ValueError(f"incorrect handover case {c} {s}")
            if row["net_flat"] is None:
                raise ValueError("unsettled handover trial")
            panel_[c, s] = segments(row)[0]
        seeds = {s for _, s in panel_}
        if len(panel_) != len(seeds) * len(CODES):
            raise ValueError("incomplete opening sample")
        results[mode] = {
            "n": len(panel_),
            "quarters": [fmean(v) for v in zip(*panel_.values())],
            "win": sum(sum(x) > 0 for x in panel_.values()),
            "mean": fmean(map(sum, panel_.values())),
            "ci": interval((s, sum(x)) for (_, s), x in panel_.items()),
        }
    warm, late = by_mode["transfer"], by_mode["handover"]
    if warm.keys() != late.keys():
        raise ValueError("unmatched opening experiments")
    for name, span in (
        ("first", slice(1)),
        ("rest", slice(1, None)),
        ("full", slice(None)),
    ):
        delta = [
            (s, sum(w[span]) - sum(late[c, s][span])) for (c, s), w in warm.items()
        ]
        results[name] = {"mean": fmean(x for _, x in delta), "ci": interval(delta)}
    return results


def time_blocks(directory, main):
    result = defaultdict(list)
    seen = set()
    for data in records(directory):
        c, seed = check_scene(data)
        for r in data["rows"]:
            crowd = r["roles"]["crowd"]
            key = c, seed, crowd, "ambush"
            if key in seen:
                raise ValueError(f"duplicate full replay {key}")
            seen.add(key)
            ref = main[key]
            # Audit a second independent run with no forks and full tape.
            for k in (
                "roles",
                "open",
                "last",
                "account",
                "execution",
                "market",
                "behavior",
                "status",
                "crowd_phase",
            ):
                if ref[k] != r[k]:
                    raise ValueError(f"replay mismatch {c} {seed} {k}")
            net, deals = segments(r)
            for code in (c, "all"):
                result[code, crowd].append((seed, net, deals))
    out = {}
    for key, rows in result.items():
        second = [(s, sum(t[1:])) for s, t, _ in rows]
        out[key] = {
            "n": len(rows),
            "net": [fmean(z) for z in zip(*(t for _, t, _ in rows))],
            "deals": [sum(z) for z in zip(*(r for _, _, r in rows))],
            "rest_ci": interval(second),
            "rest_win": sum(v > 0 for _, v in second),
        }
    return out


def game(directory):
    (data,) = records(directory)
    check_scene(data)
    by = {r["roles"]["operator"]: r for r in data["rows"] if r["roles"]["crowd"]}
    r = by["ambush"]
    if r["open"] != by["manual"]["open"] or not data["job"]["audit"]:
        raise ValueError("expected an audited no-player control")
    return {
        "seed": data["job"]["seed"],
        "code": data["code"],
        "bars": r["trace"]["bars"],
        "idle": [b[3] for b in by["manual"]["trace"]["bars"]],
        "trades": list(cycles(r)),
        "account": r["account"],
        "examples": r["behavior"]["examples"],
    }
