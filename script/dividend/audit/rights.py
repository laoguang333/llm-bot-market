"""Reconstruct grants, transfers, rights durations and payments for five stocks."""

import json

import numpy as np

from script.dividend.audit.five import read as load, require


def verify_rights(p):
    j = load(p / "summary.json")
    ticks = j["ticks"]
    accounts = [json.loads(row) for row in (p / "accounts.jsonl").read_bytes().splitlines()]
    plan = load(p / "rights.json")
    opening = np.array(plan["initial"], dtype=int)
    flags = 1 << np.arange(5)
    rights = (opening[:, None] & flags) != 0
    n = plan["recipients"]
    require(
        (rights.sum(axis=0) == n).all()
        and n == (j["earners"] * j["settings"]["five"]["rights"]["pct"] + 50) // 100,
        "bad quotas",
    )
    priv = np.array([r["eligible"] for r in accounts])
    require(not rights[~priv].any(), "initial grant to a trading-only account")
    pairs = load(p / "regimes.json")["pairs"]
    pair_legs = np.array([[v["a"], v["b"]] for v in pairs], dtype=int).reshape((-1, 2))
    duration = np.zeros((len(accounts), 5), dtype=np.int64)
    pair_periods = np.zeros((len(accounts), len(pairs)), dtype=np.int64)
    when = np.ones(len(accounts), dtype=np.int64)
    last = 0
    changes = np.zeros_like(duration)

    def add(i, t):
        delta = int(t - when[i])
        duration[i] += rights[i] * delta
        for l, rule in enumerate(pairs):
            if rights[i, rule["a"]] and rights[i, rule["b"]]:
                pair_periods[i, l] += delta
        when[i] = t

    for t, s, lost, new in plan["swaps"]:
        require(
            t >= last
            and 1 <= t < ticks
            and priv[lost]
            and priv[new]
            and rights[lost, s]
            and not rights[new, s],
            "invalid switch",
        )
        last = t
        for i in (lost, new):
            add(i, t)
            changes[i, s] += 1
            rights[i, s] = not rights[i, s]
    for i, row in enumerate(accounts):
        add(i, ticks)
        require(
            row["rights_open"] == opening[i]
            and row["rights_close"] == int(rights[i] @ flags),
            "mask mismatch",
        )
        require(
            np.array_equal(row["eligible_ticks"], duration[i]),
            "eligible period mismatch",
        )
        if row.get("dividends_by_stock") is not None:
            require(
                sum(row["dividends_by_stock"]) == row["stock_dividends"]
                and all(
                    d == 0 or duration[i, s] > 0
                    for s, d in enumerate(row["dividends_by_stock"])
                ),
                "ineligible payment",
            )
        if row["eligible"]:
            for k, (a, b) in enumerate(pair_legs):
                qty = min(row["opening_shares"][a], row["opening_shares"][b])
                require(
                    row["passive_pairs"][k]["set_ticks"] == qty * pair_periods[i, k],
                    "wrong passive exposure",
                )
        else:
            require(row["dividends"] == row["passive_dividends"] == 0, "public payment")
    require(
        (duration.sum(axis=0) == n * (ticks - 1)).all()
        and (rights.sum(axis=0) == n).all(),
        "payment capacity changed",
    )
    return {
        "switches": len(plan["swaps"]),
        "recipients": int(n),
        "ever": np.count_nonzero(duration, axis=0).tolist(),
        "regained": np.count_nonzero(
            (changes >= 2) & ((opening[:, None] & flags) != 0) | (changes >= 3), axis=0
        ).tolist(),
        "held": (np.array([r["closing_shares"] for r in accounts]) * rights)
        .sum(axis=0)
        .tolist(),
    }
