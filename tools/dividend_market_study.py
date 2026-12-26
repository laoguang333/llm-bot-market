"""Cross-check the five order books, seller receipts and entitlement histories.

All measurements use actual matches. A tagged stop and a profitable disposal are
different quantities and may overlap. Figures in cents or shares stay integral.
"""

from __future__ import annotations

import argparse
import json
from array import array
from collections import defaultdict
from pathlib import Path

import numpy as np
from dividend_cycle_check import CLASSIC_ROLES, ROLES
from dividend_market_check import verify_rights
from dividend_market_tapes import (
    NAMES,
    A,
    C,
    D,
    V,
    cache_market,
    load,
    original,
    people,
    require,
    sha,
    take,
)

KEYS = (
    "bought",
    "sold",
    "active",
    "at_gain",
    "active_gain",
    "trend_asks",
    "trend_hits",
    "trend_gains",
    "recipient_hits",
    "release",
    "chase_exit",
    "attempts",
    "offered",
    "taken",
    "net_floor_cents",
)
RIGHTS = ("rights_held", "rights_net", "rights_switch", "loss_hits", "grant_buys")
SIGNS = ("loss", "grant")
HORIZONS = ("before", "t30", "t200", "t1000")
FLOW = ("buys", "sales", "hits", "gain_hits")


def matches(base, observed):
    return len(base) == len(observed) and all(
        all(new[k] == v for k, v in old.items())
        for old, new in zip(base, observed, strict=True)
    )


def compare_replay(base, observed):
    for f in ["regimes.json", "activity.json"]:
        require(sha(base / f) == sha(observed / f), f"different replay of {f}")
    require(matches(people(base), people(observed)), "account ledger changed")
    require(
        matches(load(base / "balances.json"), load(observed / "balances.json")),
        "balance history changed",
    )
    before, after = [load(p / "roster.json") for p in (base, observed)]
    require(
        before["changes"] == after["changes"]
        and matches(before["events"], after["events"]),
        "succession changed",
    )
    del before, after
    before, after = [load(p / "bars.json") for p in (base, observed)]
    require(before["stocks"] == after["stocks"] == NAMES, "wrong stocks")
    require(
        all(matches(u, v) for u, v in zip(before["bars"], after["bars"], strict=True)),
        "unmatched bar, flow or trade count",
    )


def ledger(p, j):
    accounts = people(p)
    opening = np.array([r["opening_shares"] for r in accounts])
    closing = np.array([r["closing_shares"] for r in accounts])
    initial_supply = np.array([r["initial_shares"] for r in j["stocks"]])
    supply = initial_supply + np.array([r.get("issued", 0) for r in j["stocks"]])
    require(
        (opening.sum(axis=0) == initial_supply).all()
        and (closing.sum(axis=0) == supply).all(),
        "shares changed",
    )
    cash = sum(r["cash"] for r in accounts)
    initial = sum(r["initial_cash"] for r in accounts)
    require(cash + j["treasury"] == initial, "cash + treasury")
    require(
        sum(r["trades"] for r in accounts) == 2 * j["trades"], "not two sides per trade"
    )
    require(all(r["bad_debt"] == 0 for r in accounts), "bad debt")
    totals = {
        k: sum(r["statement"][k] for r in accounts)
        for k in ("paid", "combo", "deposited", "fees", "withdrawn", "rebates")
    }
    require(
        initial
        + totals["paid"]
        + totals["deposited"]
        + totals["rebates"]
        - totals["fees"]
        - totals["withdrawn"]
        == cash,
        "capital flow identity",
    )
    require(
        sum(r["stock_dividends"] for r in accounts) == totals["paid"] - totals["combo"],
        "stock cash by account",
    )
    for r in accounts:
        require(
            sum(r["dividends_by_stock"]) == r["stock_dividends"]
            and r["dividends"] == r["stock_dividends"] + r["combo_dividends"],
            "income mismatch",
        )
        if not r["eligible"]:
            require(
                not any(r["dividends_by_stock"])
                and r["dividends"] == r["passive_dividends"] == 0,
                "investor without income rights got paid",
            )
    receipts = np.array([r["dividends_by_stock"] for r in accounts])
    eligible = np.array([r["eligible"] for r in accounts])
    if "rights" in j["settings"]["five"]:
        status = verify_rights(p)
        r_open = (
            np.array([r["rights_open"] for r in accounts])[:, None]
            & (1 << np.arange(5))
            > 0
        )
        r_close = (
            np.array([r["rights_close"] for r in accounts])[:, None]
            & (1 << np.arange(5))
            > 0
        )
        require(
            (r_open.sum(axis=0) == status["recipients"]).all()
            and np.array_equal((closing * r_close).sum(axis=0), status["held"]),
            "closing recipient shares",
        )
    else:
        r_open = r_close = np.tile(eligible[:, None], (1, 5))
        status = {
            "recipients": int(eligible.sum()),
            "ever": [int(eligible.sum())] * 5,
            "regained": [0] * 5,
            "switches": 0,
            "held": (closing * r_close).sum(axis=0).tolist(),
        }
    n = status["recipients"]
    require(
        n == int(r_close.sum(axis=0).min()) == int(r_close.sum(axis=0).max()),
        "wrong number of active rights",
    )
    outcomes = []
    for s, name in enumerate(NAMES):
        q = closing[:, s]
        take = receipts[:, s]
        on = r_close[:, s]
        outcomes.append(
            {
                "stock": name,
                "slots": n,
                "ever": status["ever"][s],
                "regained": status["regained"][s],
                "positive": int((take > 0).sum()),
                "negative": int((take < 0).sum()),
                "zero": int((take == 0).sum()),
                "income_cents": int(take.sum()),
                "positive_cents": int(np.maximum(take, 0).sum()),
                "negative_cents": int(np.minimum(take, 0).sum()),
                "start_shares": int(opening[r_open[:, s], s].sum()),
                "end_shares": int(q[on].sum()),
                "inactive_shares": int(q[~on].sum()),
                "positions": int((q > 0).sum()),
                "active_positions": int(((q > 0) & on).sum()),
                "inactive_positions": int(((q > 0) & ~on).sum()),
                "public_shares": int(q[~eligible].sum()),
                "private_off_shares": int(q[eligible & ~on].sum()),
                "float": int(supply[s]),
            }
        )
    return dict(
        cash=cash,
        initial=initial,
        treasury=j["treasury"],
        **totals,
        stocks=outcomes,
        roster=j["roster"],
        trades=j["trades"],
        switches=status["switches"],
        rejects=sum(v["rejects"] for v in j["groups"].values()),
        liquidations=sum(v["liquidations"] for v in j["groups"].values()),
    )


def flows(p, j, bars):
    order = j["population"]["role_order"]
    require(order in (ROLES, ROLES + CLASSIC_ROLES), "role indices changed")
    raw = load(p / "bars.json")["bars"]
    n = j["ticks"] // 5
    result = np.empty((5, n, len(order)), dtype=np.int32)
    for i, row in enumerate(raw):
        result[i] = [r["net_roles"] for r in row]
        seats = np.fromiter(
            (
                r["net_chart"] + r["net_oracle"] + sum(r.get("net_funds", ()))
                for r in row
            ),
            dtype=np.int64,
            count=n,
        )
        require(
            (result[i].sum(axis=1) + seats == 0).all(), "signed flows by active style"
        )
    require(
        np.array_equal(
            bars[:, V], np.array([[r["volume"] for r in row] for row in raw])
        ),
        "cached volume differs",
    )
    return {k: result[:, :, i] for i, k in enumerate(order)}


def roll(a, n=6):
    acc = np.cumsum(a, axis=-1, dtype=np.int64)
    acc = np.concatenate([np.zeros_like(acc[..., :1]), acc], axis=-1)
    return acc[..., n:] - acc[..., :-n]


def highlights(bars, measures, custom=None):
    # For a 30-tick interval the first close is the one before its six bars.
    events = []
    for s in range(5):
        close = bars[s, C]
        n = len(close)
        drop = close[6:] / close[:-6] - 1.0
        parts = [
            ("full", 0, n),
            ("lift", n // 10, n * 9 // 10),
            ("late", n * 2 // 5, n),
            ("plateau", n * 19 // 20, n),
        ]
        for phase, lo, hi in parts:
            if hi - lo <= 6:
                continue
            for key in ("drop", "taken", "active_gain", "loss_hits"):
                if key == "drop":
                    i = int(np.argmin(drop[lo : hi - 6])) + lo
                else:
                    if key not in measures:
                        continue
                    score = roll(measures[key][s])[1:]
                    i = int(np.argmax(score[lo : hi - 6])) + lo
                    if not score[i]:
                        continue
                events.append((s, i, phase, key))
    if custom is not None:
        events.extend((s, custom // 5, "shared", "case") for s in range(5))
    return events


def per_event(bars, measures, events):
    result = []
    for s, i, phase, event in events:
        rng = slice(i + 1, i + 7)
        close = bars[s, C]
        v = bars[s, V, rng].sum()
        last = i + 6
        low = min(bars[s, 2, rng])
        row = dict(
            stock=NAMES[s],
            phase=phase,
            event=event,
            start=i * 5 + 4,
            end=last * 5 + 4,
            p0=int(close[i]),
            p1=int(close[last]),
            low=int(low),
            change=float(close[last] / close[i] - 1.0),
            center0=float(bars[s, D, i] / 100000),
            center1=float(bars[s, D, last] / 100000),
            volume=int(v),
            vwap=float(bars[s, A, rng].sum() / v),
            **{
                "p" + str(delta) + "after": int(close[last + delta // 5])
                if last + delta // 5 < len(close)
                else None
                for delta in [30, 200, 1000]
            },
        )
        for k, b in measures.items():
            row[k] = int(b[s, last] if k == "rights_held" else b[s, rng].sum())
        row["sellers"] = set()
        result.append(row)
    return result


def distinct_sellers(bins, n, width=6):
    """Count different filled sellers at each endpoint, once per stock."""
    diff = np.zeros((5, n + 1), dtype=np.int32)
    for (s, _), indices in bins.items():
        # Share one trade among all windows containing its bar.
        # Merge overlapping intervals for the same account before summing.
        u = np.unique(np.asarray(indices, dtype=np.int64))
        if not len(u):
            continue
        start = u.copy()
        start[1:] = np.maximum(u[1:], u[:-1] + width)
        stop = np.minimum(u + width, n)
        np.add.at(diff[s], np.minimum(start, n), 1)
        np.add.at(diff[s], stop, -1)
    return np.cumsum(diff[:, :-1], axis=1, dtype=np.int32)


def tickets(p, j, measures, highs):
    actors = defaultdict(lambda: array("I"))
    counted = np.zeros((5, j["ticks"] // 5, 6), dtype=np.int64)
    windows = {}
    for r in highs:
        for x in range(r["start"] // 5 + 1, r["end"] // 5 + 1):
            windows.setdefault((NAMES.index(r["stock"]), x), []).append(r)
    with (p / "profit-orders.jsonl").open("rb") as f:
        for line in f:
            v = json.loads(line)
            s, t = v["stock"], v["tick"] // 5
            fill = v["filled"]
            floor = v["floor_cents"]
            require(
                0 <= fill <= v["offered"] <= v["held"]
                and (
                    v["strategy"] in ROLES[:4]
                    if v.get("trailing")
                    else v["strategy"] == "trend"
                )
                and v["turnover_cents"] >= fill * v["bid"]
                and floor == v["turnover_cents"] - v["fee_cents"] - v["cost"] * fill
                and (fill == 0 or floor > 0),
                "ticket or fee mismatch",
            )
            row = counted[s, t]
            row[0] += 1
            row[1] += v["offered"]
            row[2] += fill
            row[3] += floor
            if fill:
                row[4] += 1
                actors[s, v["account"]].append(t)
                if v.get("trailing"):
                    row[5] += fill
                for r in windows.get((s, t), ()):
                    r["sellers"].add(v["account"])
    for i, k in enumerate(["attempts", "offered", "taken", "net_floor_cents"]):
        require(
            np.array_equal(counted[:, :, i], measures[k]),
            "profit orders disagree with receipts",
        )
    measures["sellers_30"] = distinct_sellers(actors, counted.shape[1])
    measures["sellers_5"] = distinct_sellers(actors, counted.shape[1], 1)
    for r in highs:
        r["sellers"] = len(r["sellers"])
        require(
            r["sellers"]
            == measures["sellers_30"][NAMES.index(r["stock"]), r["end"] // 5],
            "distinct profit sellers",
        )
    measures["filled_orders"] = counted[:, :, 4]
    require(
        np.array_equal(measures["trailing"], counted[:, :, 5]),
        "trailing orders not reconciled",
    )


def profits(p, j, bars, stats):
    records = load(p / "profit-bars.json")
    keys = KEYS + RIGHTS if (p / "rights-flow.jsonl").is_file() else KEYS
    raw = {
        key: np.array([[v[key] for v in row] for row in records], dtype=np.int64)
        for key in keys
    }
    raw["trailing"] = np.array(
        [[v.get("trailing", 0) for v in row] for row in records], dtype=np.int64
    )
    del records
    require(
        (raw["trailing"] <= raw["taken"]).all()
        and (raw["taken"] - raw["trailing"] <= raw["trend_hits"]).all(),
        "tagged sellers",
    )
    require(
        j["population"]["adaptive"].get("trail_pct", 0) > 0
        or not raw["trailing"].any(),
        "unexpected trail",
    )
    require(
        np.array_equal(raw["bought"], bars[:, V])
        and np.array_equal(raw["sold"], bars[:, V]),
        "profit receipt trade volume",
    )
    for small, large in [
        ("taken", "offered"),
        ("taken", "active"),
        ("active", "sold"),
        ("active_gain", "active"),
        ("at_gain", "sold"),
        ("active_gain", "at_gain"),
        ("trend_hits", "trend_asks"),
        ("trend_gains", "trend_hits"),
        ("trend_gains", "active_gain"),
        ("recipient_hits", "active"),
    ]:
        require(
            (raw[small] <= raw[large]).all() and (raw[small] >= 0).all(),
            f"invalid {small} / {large}",
        )
    if "rights_held" in raw:
        first = np.array([r["start_shares"] for r in stats["stocks"]])[:, None]
        last = np.array([r["end_shares"] for r in stats["stocks"]])
        require(
            np.array_equal(
                first + np.cumsum(raw["rights_net"] + raw["rights_switch"], axis=1),
                raw["rights_held"],
            ),
            "rights inventory roll-forward",
        )
        require(
            np.array_equal(raw["rights_held"][:, -1], last),
            "closing inventory mismatch",
        )
        require(
            (raw["loss_hits"] <= raw["active"]).all()
            and (raw["grant_buys"] <= raw["sold"] - raw["active"]).all(),
            "double counted transfers",
        )
    raw.update(flows(p, j, bars))
    # Frozen reference windows measure the same accounts at the same times.
    # Do not describe those hypothetical switches as actual losses or grants.
    observed = raw
    if not j["settings"]["five"].get("rights", {}).get("tenure"):
        observed = {
            k: v for k, v in raw.items() if k not in ("loss_hits", "grant_buys")
        }
    events = highlights(
        bars, observed, 188624 if j["seed"] == 601501 and j["ticks"] == 600000 else None
    )
    rows = per_event(bars, observed, events)
    tickets(p, j, raw, rows)
    return raw, rows


def window_data(p, j, raw):
    """Columns 0..4 identify the window. Following four blocks are disjoint."""
    first = load(p / "rights.json")
    rolling = j["settings"]["five"]["rights"]["tenure"] > 0
    if rolling:
        n = len(first["swaps"]) * 2
    else:
        with (p / "rights-flow.jsonl").open("rb") as f:
            n = sum(1 for _ in f)
    rows = np.empty((n, 5 + len(FLOW) * len(HORIZONS)), dtype=np.int32)
    with (p / "rights-flow.jsonl").open("rb") as f:
        got = 0
        for k, line in enumerate(f):
            r = json.loads(line)
            a = r["flow"]
            rows[k] = (
                r["tick"],
                r["stock"],
                r["account"],
                int(r["grant"]),
                r["held"],
                *(v[metric] for v in a for metric in FLOW),
            )
            got += 1
    require(len(rows) == got, "missing switches")
    if len(rows) == 0:
        return rows
    t, s, i, g = rows[:, :4].T
    flag = (np.array(first["initial"])[i] >> s) & 1
    is_new = np.r_[True, ((s[1:] != s[:-1]) | (i[1:] != i[:-1]))]
    require(
        (g[is_new] != flag[is_new]).all()
        and ((np.diff(t) > 0) | is_new[1:]).all()
        and ((np.diff(g) != 0) | is_new[1:]).all(),
        "rights not alternating",
    )
    require((rows[:, 4:] >= 0).all(), "negative shares")
    diff = np.diff(t)
    spacing = diff[~is_new[1:]]
    if len(spacing) and spacing.min() > 1200:
        # An isolated account cannot sell more shares than its starting position plus buys.
        q = rows[:, 4].copy()
        for col in (9, 13, 17):
            q += rows[:, col] - rows[:, col + 1]
            require((q >= 0).all(), "negative post-switch holdings")
    if rolling:
        swaps = np.array(first["swaps"])
        for side in (0, 1):
            take = np.stack([swaps[:, 0], swaps[:, 1], swaps[:, 2 + side]], axis=1)
            order = np.lexsort((take[:, 0], take[:, 1], take[:, 2]))
            require(
                np.array_equal(rows[g == side, :3], take[order]),
                "switch window on different account",
            )
        # Aggregate inventory moving between the two groups before those trades.
        net = np.zeros_like(raw["rights_switch"])
        np.add.at(net, (s, t // 5), (2 * g - 1) * rows[:, 4])
        require(
            np.array_equal(net, raw["rights_switch"]), "transferred inventory differs"
        )
    else:
        require(not raw["rights_switch"].any(), "virtual switch changed inventory")
    return rows


def input_digests(p):
    files = [
        "summary.json",
        "bars.json",
        "accounts.jsonl",
        "regimes.json",
        "activity.json",
        "roster.json",
        "balances.json",
        "profit-bars.json",
        "profit-orders.jsonl",
        "rights.json",
        "rights-flow.jsonl",
    ]
    return {key: sha(p / key) for key in files if (p / key).is_file()}


def private_rows(p, j):
    rows = []
    for i, account in enumerate(people(p)):
        require(i == account["id"], "private row order")
        mask = (
            account.get("rights_open", 31)
            if account["eligible"]
            else -1
            if "policy" in account
            else -2
        )
        exposure = account.get(
            "eligible_ticks", [j["ticks"] - 1 if mask == 31 else 0] * 5
        )
        rows.append(
            [
                mask,
                *exposure,
                *account["closing_shares"],
                *account["dividends_by_stock"],
            ]
        )
    return np.asarray(rows, dtype=np.int64)


def build_study(p, key, cache, old=None):
    cache.mkdir(exist_ok=True, parents=True)
    dest = cache / "studies" / f"{key}.npz"
    dest.parent.mkdir(exist_ok=True)
    if dest.exists():
        with np.load(dest) as v:
            meta = json.loads(str(v["meta"]))
        if meta.get("version") == 5 and meta["source"] == input_digests(p):
            return
    if old is not None:
        base, ref = old
        cache_market(base, key, cache, ref)
        compare_replay(base, p)
    else:
        cache_market(p, key, cache)
    meta, bars = take(cache, key)
    j = load(p / "summary.json")
    require(
        j["seed"] == meta["seed"]
        and j["ticks"] == meta["ticks"]
        and j["threads"] == 1
        and j["settings"]["five"]["growth"]
        == {"stock": 4, "multiple": meta["multiple"]},
        "trace parameters",
    )
    stats = ledger(p, j)
    raw, events = profits(p, j, bars, stats)
    raw["desks"] = private_rows(p, j)
    if "rights_held" in raw:
        raw["windows"] = window_data(p, j, raw)
    info = {
        "key": key,
        "version": 5,
        "replay": old is not None,
        "source": input_digests(p),
        "summary": stats,
        "events": events,
    }
    tmp = dest.with_suffix(".partial.npz")
    np.savez(tmp, meta=json.dumps(info), **raw)
    tmp.replace(dest)
    print(
        key,
        j["trades"],
        "trades,",
        len(events),
        "windows,",
        stats["switches"],
        "switches",
        flush=True,
    )


def study(cache, key, windows=False):
    with np.load(cache / "studies" / f"{key}.npz") as f:
        return json.loads(str(f["meta"])), {
            k: f[k] for k in f.files if k != "meta" and (windows or k != "windows")
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--original", type=Path, required=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--only", nargs="*")
    args = p.parse_args()
    known = {k: (p, r) for k, p, r in original(args.original)}
    path = args.root / args.batch
    info = load(path / "manifest.json")
    require(
        sha(Path("scenarios/dividend-five.toml")) == info["scenario_sha256"],
        "scenario differs from batch",
    )
    require(
        any(
            q.is_file() and sha(q) == info["exe_sha256"]
            for q in path.iterdir()
            if q.suffix in ("", ".exe")
        ),
        "stored binary changed",
    )
    jobs = info["commands"]
    if args.only:
        require(set(args.only) <= jobs.keys(), "unknown study")
    for key in args.only or jobs:
        flags = load(path / key / "summary.json")["args"]
        require(
            flags[:-1] == [*jobs[key], "--out"], "recorded command differs from run"
        )
        build_study(path / key, key, args.root / "tapes", known.get(key))


if __name__ == "__main__":
    main()
