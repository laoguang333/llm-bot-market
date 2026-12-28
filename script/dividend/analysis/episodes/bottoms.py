"""Online three-leg bottom candidates, from sealed five-stock V4 bars.

Only the first confirmation of each new down leg is usable. Outcomes,
including the subsequent sales of net buyers, are scored separately.
"""

import argparse
import csv

import numpy as np

from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd import snapshots
from script.dividend.analysis.macd_tape import BAR, NAMES, OPEN, read_tape, tick
from script.dividend.analysis.episodes.s1_episode import DEST

SESSION = OPEN // BAR
SPLIT, END = 330 * SESSION, 495 * SESSION
AHEAD = 40

PRICE = ("fall", "width", "lower_high", "low_delta", "close_pos", "five_move", "time_ratio", "inside")
VOLUME = ("vol_31", "vol_32", "recent_volume", "red_share")
INSIDE = ("active_buy", "rot_net", "fund_net", "income_net", "raise_rate", "lower_rate", "transfer")


def candidates(x):
    """Yield bar numbers, including the first tradable decision bar. No later bar used."""
    ids = np.flatnonzero(x[:, 4] > 0)
    last_count = 0
    last_at = -AHEAD
    for n, pts in snapshots(x[ids, :5]):
        if n == last_count:
            continue
        last_count = n
        if pts[0].side != 1:
            continue
        a, b, c, d = (int(ids[p.row]) for p in pts)
        t = int(ids[pts[-1].at])
        if (
            a < SESSION
            or t - a > SESSION
            or t - last_at < AHEAD
            or (x[a - SESSION + 1 : t + 1, 4] == 0).any()
        ):
            continue
        p, q, r, s = (int(x[i, col]) for i, col in ((a, 1), (b, 2), (c, 1), (d, 2)))
        lo, hi = max(q, s), min(p, r)
        if lo >= hi or x[t, 3] > r:
            continue
        top = int(x[b - 59 : b + 1, 1].max())
        if (top - q) * 100 < 3 * top:
            continue
        last_at = t
        yield (a, b, c, d, t)


def features(x, points):
    a, b, c, d, t = points
    p, q, r, s = map(int, (x[a, 1], x[b, 2], x[c, 1], x[d, 2]))
    lo, hi = max(q, s), min(p, r)
    top = x[b - 59 : b + 1, 1].max()
    leg = x[a + 1 : t + 1, :5]
    v1, v2, v3 = (x[i + 1 : j + 1, 4].mean() for i, j in ((a, b), (b, c), (c, d)))
    recent = x[t - 4 : t + 1, :5]
    return {
        "a": a,
        "b": b,
        "c": c,
        "d": d,
        "t": t,
        "at": tick(t),
        "day": t // SESSION + 1,
        "p": p,
        "q": q,
        "r": r,
        "s": s,
        "lo": lo,
        "hi": hi,
        "floor": int(x[a : t + 1, 2].min()),
        "close": int(x[t, 3]),
        "volume": int(leg[:, 4].sum()),
        "fall": 1 - q / top,
        "width": (hi - lo) / q,
        "lower_high": (p - r) / (r - q),
        "low_delta": (s - q) / (r - q),
        "close_pos": (x[t, 3] - q) / (r - q),
        "five_move": x[t, 3] / x[t - 5, 3] - 1,
        "time_ratio": np.log((d - c) / (b - a)),
        "inside": np.mean((leg[:, 3] >= lo) & (leg[:, 3] <= hi)),
        "vol_31": np.log(v3 / v1),
        "vol_32": np.log(v3 / v2),
        "recent_volume": np.log(recent[:, 4].mean() / leg[:, 4].mean()),
        "red_share": leg[leg[:, 3] < leg[:, 0], 4].sum() / leg[:, 4].sum(),
    }


def outcome(row, future):
    """Local exit only. Keep undecided cases. One trade through a line is insufficient."""
    require(len(future) == AHEAD, "incomplete horizon")
    last = future[-8:]
    closes = last[last[:, 4] > 0, 3]
    require(len(closes) > 0, "no terminal trades")
    end = float(np.median(closes))
    result = "up" if end > row["r"] else "down" if end < row["floor"] else "range"
    return {
        "result": result,
        "median": end,
        "under": int(future[future[:, 4] > 0, 2].min() < row["floor"]),
        "over": int(future[:, 1].max() > row["r"]),
    }


def sample(tape):
    out = []
    for stock, x in zip(NAMES, tape, strict=True):
        for points in candidates(x[:END]):
            t = points[-1]
            if t + AHEAD >= END or t < SPLIT <= t + AHEAD:
                continue
            start = features(x, points)
            after = outcome(start, x[t + 1 : t + AHEAD + 1])
            out.append(dict(stock=stock, split="train" if t < SPLIT else "test", **start, **after))
    return out


def exact(z, r):
    a, b, c, d, t = (r[k] for k in "abcdt")
    # endpoints are actual extremes through the right neighbor
    return (
        z[a : c + 1, 2].min() == r["q"]
        and z[b : d + 1, 1].max() == r["r"]
        and z[c : t + 1, 2].min() == r["s"]
        and z[a : b + 1, 1].max() == r["p"]
        and r["inside"] >= 0.5
    )


def predictions(train, others, keys):
    """Ridge logistic score for an upward exit. All preprocessing is fit on earlier days."""

    def matrix(rows):
        return np.array([[r[k] for k in keys] for r in rows], float)

    raw = matrix(train)
    mean, sd = raw.mean(axis=0), raw.std(axis=0)

    def design(x):
        z = ((x - mean) / np.where(sd > 0, sd, 1.0)).clip(-4, 4)
        return np.column_stack([np.ones(len(z)), z])

    def prob(z):
        return 1 / (1 + np.exp(-z.clip(-40, 40)))

    x = design(raw)
    y = np.array([r["result"] == "up" for r in train], float)
    beta = np.zeros(x.shape[1])
    penalty = np.eye(len(beta)) * 0.02 * len(train)
    penalty[0, 0] = 0
    for _ in range(40):
        p = prob(x @ beta)
        grad = x.T @ (p - y) + penalty @ beta
        h = x.T @ ((p * (1 - p))[:, None] * x) + penalty
        change = np.linalg.solve(h, grad)
        beta -= change
        if np.abs(change).max() < 1e-9:
            break
    else:
        raise RuntimeError("failed to converge")
    return prob(design(matrix(others)) @ beta)


MODELS = {
    "k": PRICE,
    "kv": PRICE + VOLUME,
    "with_transfer": PRICE + VOLUME + ("transfer",),
    "with_orders": PRICE + VOLUME + INSIDE,
}


def scores(rows, models=MODELS, prefix=""):
    train = [r for r in rows if r["split"] == "train"]
    test = [r for r in rows if r["split"] == "test"]
    for key, fields in models.items():
        for tag, samples in [("up_", train), ("dir_", [r for r in train if r["result"] != "range"])]:
            for r, p in zip(test, predictions(samples, test, fields), strict=True):
                r[prefix + tag + key] = float(p)
    return test


def auc(rows, key):
    pos = np.array([r[key] for r in rows if r["result"] == "up"])
    neg = np.sort([r[key] for r in rows if r["result"] != "up"])
    return (neg.searchsorted(pos).mean() + neg.searchsorted(pos, side="right").mean()) / (2 * len(neg))


def interval(rows, key, other=None):
    """Resample contiguous five-day blocks, all stocks together, on fixed test scores."""
    days = np.array([(r["day"] - 331) // 5 for r in rows])
    values = np.array([r[key] for r in rows])
    positive = np.array([r["result"] == "up" for r in rows])
    weights = np.random.default_rng(569999045).multinomial(33, np.full(33, 1 / 33), size=1000)

    def weighted(v):
        # Pairwise wins aggregated by calendar blocks before bootstrapping.
        win = (v[positive, None] > v[~positive]).astype(float) + 0.5 * (
            v[positive, None] == v[~positive]
        )
        left, right = days[positive], days[~positive]
        by_block = np.bincount(
            (left[:, None] * 33 + right).ravel(), win.ravel(), minlength=33**2
        ).reshape(33, 33)
        denom = (weights @ np.bincount(left, minlength=33)) * (
            weights @ np.bincount(right, minlength=33)
        )
        return ((weights @ by_block) * weights).sum(axis=1) / denom

    z = weighted(values)
    if other:
        z -= weighted(np.array([r[other] for r in rows]))
    return np.quantile(z, [0.025, 0.975])


def brief(test):
    def count(rr):
        return tuple(sum(r["result"] == outcome for r in rr) for outcome in ("up", "down", "range"))

    print("up / down / unresolved")
    for label, rows in [
        ("all", test),
        ("dense", [r for r in test if r["inside"] >= 0.5]),
        ("exact", [r for r in test if r["exact"]]),
    ]:
        print(label, len(rows), count(rows))
        for result in ("up", "down", "range"):
            g = [r for r in rows if r["result"] == result]

            def total(k, group=g):
                return sum(x[k] for x in group)

            print(
                result,
                "retained",
                round(total("kept") / total("moved"), 4),
                "rot - to +",
                sum(x["rot_net"] < 0 < x["future_rot"] for x in g),
                "net flow / volume",
                {
                    k: round(total(k) / len(g), 4)
                    for k in ("rot_net", "fund_net", "future_rot", "future_fund")
                },
            )
    for rows, keys, prefix in [
        (test, MODELS, ""),
        ([r for r in test if "change40" in r], LATE_MODELS, "wait_"),
    ]:
        resolved = [r for r in rows if r["result"] != "range"]
        for k in keys:
            key = prefix + "dir_" + k
            print(
                key,
                "AUC up",
                round(auc(rows, prefix + "up_" + k), 4),
                "direction",
                round(auc(resolved, key), 4),
                "block 95%",
                interval(resolved, key).round(3),
            )
        print(
            "orders - public, direction",
            interval(
                resolved,
                prefix + "dir_" + list(keys)[-1],
                prefix + "dir_" + ("tape40" if prefix else "kv"),
            ).round(3),
        )
        if prefix:
            for k in ("change40", "early_fund"):
                print(k, [count([x for x in rows if (x[k] > 0) == b]) for b in (True, False)])


def early_features(r, x):
    t = r["t"]
    data = x[t + 1 : t + 9, :5]
    require(len(data) == 8, "missing 40-tick window")
    if (data[:, 4] == 0).any() or data[:, 2].min() < r["floor"] or data[:, 1].max() > r["r"]:
        return {}
    high = data[:, 1].max()
    low = data[:, 2].min()
    span = r["r"] - r["floor"]
    return {
        "change40": (data[-1, 3] - r["close"]) / span,
        "high40": (high - r["close"]) / span,
        "low40": (low - r["close"]) / span,
        "range40": (data[-1, 3] - low) / max(1, high - low),
        "volume40": np.log(data[:, 4].mean() * (t - r["a"]) / r["volume"]),
        "red40": data[data[:, 3] < data[:, 0], 4].sum() / data[:, 4].sum(),
    }


def delayed(rows, tape):
    for r in rows:
        r.update(early_features(r, tape[NAMES.index(r["stock"])]))
    return [r for r in rows if "change40" in r]


EARLY = ("change40", "high40", "low40", "range40", "volume40", "red40")
LATE_MODELS = {
    "start": PRICE + VOLUME,
    "tape40": PRICE + VOLUME + EARLY,
    "orders40": PRICE + VOLUME + EARLY + INSIDE + ("early_rot", "early_fund"),
}


def signature(z, r):
    # Endpoints fixed to the three legs. Only pre-confirmation candles enter distance.
    t = r["t"]
    a, b, c, d = [r[k] for k in "abcd"]
    legs = ((a, b), (b, c), (c, d))
    u = np.concatenate([np.linspace(i, j, 9) for i, j in legs] + [[t]])
    price = np.interp(u, np.arange(a, t + 1), z[a : t + 1, 3]) / r["q"]
    times = np.log([j - i for i, j in legs])
    vol = np.log([z[i + 1 : j + 1, 4].mean() for i, j in legs])
    return np.r_[(price - 1) * 100 / np.sqrt(len(u)), times / np.sqrt(3), vol / np.sqrt(3)]


def fork(tape):
    """S1 has a provisional low at +165, *before* the equal low at +205."""
    from script.dividend.analysis.reentry import clock
    from script.dividend.analysis.episodes.s1_centers import CASE, OPEN0, ROT, candles, reload_tapes

    part = reload_tapes()[ROT]
    bars = candles(part[part["tick"] > CASE["at"]], BAR)
    x = tape[0].copy()
    i = (clock(CASE["at"]) + 1) // BAR
    x[i : i + len(bars), :5] = np.column_stack(
        [bars[k] for k in ("open", "high", "low", "close", "volume")]
    )
    x[i : i + len(bars), 5:] = 0
    x[i : i + len(bars), 5] = bars["funds"]
    j = clock(OPEN0 + 1) // BAR
    bounds = tuple(j + k // BAR - 1 for k in (35, 85, 110, 165, 170))
    t = bounds[-1]
    pivots = next(p for _, p in snapshots(x[: t + 1]) if p[-1].at == t)
    require(
        tuple(p.row for p in pivots) == bounds[:-1] and tick(t) == OPEN0 + 170, "first live confirmation"
    )
    r = features(x, bounds)
    r.update(stock="S1", split="fork")
    r.update(outcome(r, x[t + 1 : t + AHEAD + 1]))
    return x, r, bars["rotation"], i


def matched_bars(tape, test):
    from script.dividend.experiment.sell.results import save_csv

    x, case, rotation, offset = fork(tape)
    target = signature(x, case)

    def distance(r):
        return np.linalg.norm(target - signature(tape[NAMES.index(r["stock"])], r))

    other = min((r for r in test if r["inside"] >= 0.5 and r["result"] == "down"), key=distance)
    require((other["stock"], other["at"]) == ("S2", 578594), "different nearest failed case")
    print("nearest down", other["stock"], other["at"], "distance", distance(other))
    records = []
    for r in (case, other):
        t = r["t"]
        ids = np.arange(t - 39, t + 1 + AHEAD)
        if r is case:
            z = x[ids]
            flow = rotation[ids - offset]
        else:
            z = tape[NAMES.index(r["stock"]), ids]
            walls = np.array([tick(i) // BAR for i in ids])
            with np.load(ROOT / ("formation/" + r["stock"] + ".npz")) as logs:
                j = list(logs["groups"]).index("rotation")
                flow = sum(
                    s * logs[k][walls, j]
                    for s, k in [(1, "buy"), (1, "rest_buy"), (-1, "sell"), (-1, "rest_sell")]
                )
            require(
                np.isclose(flow[(ids > r["a"]) & (ids <= t)].sum(), r["rot_net"] * r["volume"])
                and np.isclose(flow[ids > t].sum(), r["future_rot"] * z[ids > t, 4].sum()),
                "bar group flow",
            )
        require((z[:, 4] > 0).all(), "incomplete picture")
        for i, b, net in zip(ids, z, flow, strict=True):
            pivot = next((k for k in "abcdt" if i == r[k]), "")
            records.append(
                {
                    "stock": r["stock"],
                    "tick": tick(i),
                    "offset": (i - t) * BAR,
                    "pivot": pivot,
                    "open": b[0],
                    "high": b[1],
                    "low": b[2],
                    "close": b[3],
                    "volume": b[4],
                    "rotation": net,
                    "funds": b[5:].sum(),
                }
            )
    save_csv(DEST / "bottom-bars.csv", records)


def prepare(rows, tape):
    for r in rows:
        r["exact"] = int(exact(tape[NAMES.index(r["stock"])], r))
    test = scores(rows)
    scores(delayed(rows, tape), LATE_MODELS, "wait_")
    return test


def export(test, tape):
    from script.dividend.analysis.episodes.s1_breakout import extract
    from script.dividend.experiment.sell.results import save_csv

    matched_bars(tape, test)
    groups, orders, pre = extract()
    print("S1 prior", {k: round(float(v), 4) for k, v in pre.items()})
    save_csv(DEST / "rotation-cohorts.csv", groups)
    save_csv(DEST / "breakout.csv", orders)
    # Hold-out ledger. Training features and raw records are rebuilt from the audit.
    keys = (
        "stock",
        "at",
        "day",
        "p",
        "q",
        "r",
        "s",
        "lo",
        "hi",
        "floor",
        "close",
        "exact",
        "volume",
        "result",
        "median",
        "over",
        "under",
        *PRICE,
        *VOLUME,
        "moved",
        "kept",
        "no_sale",
        "replaced",
        "known_out",
        "known_in",
        "seller_rate",
        "buyer_rate",
        "transfer",
        "past_seller",
        "past_seller_qty",
        "past_buyer",
        "past_buyer_qty",
        "rot_net",
        "fund_net",
        "active_buy",
        "income_net",
        "raise_rate",
        "lower_rate",
        "future_rot",
        "future_fund",
        "future_buy",
        "future_add",
        "future_flip",
        "future_flat",
        *EARLY,
        "early_rot",
        "early_fund",
    )
    scores_all = [
        suffix + kind + k
        for suffix, models in (("", MODELS), ("wait_", LATE_MODELS))
        for k in models
        for kind in ("up_", "dir_")
    ]

    def format_value(x):
        return format(float(x), ".9g") if isinstance(x, (np.floating, float)) else x

    save_csv(
        DEST / "bottom-events.csv",
        [{k: format_value(r.get(k, "")) for k in (*keys, *scores_all)} for r in test],
    )


def load_events():
    with (DEST / "bottom-events.csv").open(encoding="utf-8") as f:
        return [
            {
                k: v if k in ("stock", "result") else float(v) if any(s in v for s in ".e") else int(v)
                for k, v in row.items()
                if v
            }
            for row in csv.DictReader(f)
        ]


def main():
    from script.dividend.replay.bottoms_plot import draw

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="rebuild from the V4 archive and order logs"
    )
    args = parser.parse_args()
    if args.refresh:
        from script.dividend.analysis.episodes.bottom_accounts import enrich

        tape = read_tape(ROOT / "official")
        rows = sample(tape)
        enrich(rows, tape, AHEAD)
        export(prepare(rows, tape), tape)
    test = load_events()
    require(len(test) == 1755 and len({(r["stock"], r["at"]) for r in test}) == len(test), "test ledger")
    brief(test)
    draw()


if __name__ == "__main__":
    main()
