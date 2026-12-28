"""Read only a completed --motive-audit replay. Never publish account signals to bots."""

import json

import numpy as np

from script.dividend.experiment.center.study import BAR, DAY, SESSION, WORK
from script.dividend.analysis.liquidity import ROOT, require, roles, sha

AUDIT = WORK / "motive"
ROW = np.dtype(
    [
        (k, t)
        for t, names in [
            ("<u4", "tick"),
            ("<u2", "slot"),
            ("u1", "stock role"),
            ("<i4", "held base target raw power"),
            ("<f4", "score entry income trend no_trend"),
            ("i1", "bias old defensive flags"),
        ]
        for k in names.split()
    ]
)
METRICS = (
    "n",
    "gap",
    "want",
    "switch",
    "risk",
    "cut",
    "cash",
    "bias",
    "score",
    "private",
    "momentum",
    "buy",
    "sell",
    "reset_buy",
    "reset_sell",
    "strong_buy",
    "strong_sell",
    "new_buy",
    "new_sell",
)
ROLES = ("carry", "rotation", "discount", "trend", "fade", "flow")
GROUP = (0, 1, 2, 4, 5, 7)


def aggregate(rows, lut, days):
    # One observation per stock, person and 5-tick bar. Last assessment wins.
    result = np.zeros((days * SESSION, 5, len(GROUP), len(METRICS)), np.float64)
    role_map = np.full(8, -1)
    role_map[list(GROUP)] = np.arange(len(GROUP))
    cursor = 0
    for day in range(days):
        stop = rows["tick"].searchsorted(np.uint32((day + 1) * DAY))
        q = rows[cursor:stop]
        cursor = stop
        require(
            len(q) > 0 and np.all(q["tick"][1:] >= q["tick"][:-1]), "decision order"
        )
        t = q["tick"]
        slot = q["slot"]
        require(
            np.all(t % DAY < 960) and np.all((q["flags"] & 2) == 2),
            "session or scoring version",
        )
        person = lut[t, slot]
        key = ((t % DAY // BAR).astype(np.int64) * 5 + q["stock"]) * 65536 + person
        ids = np.unique(key[::-1], return_index=True)[1]
        q = q[len(q) - 1 - ids]
        group = role_map[q["role"]]
        require(
            np.all(group >= 0)
            and np.all(q["raw"] >= q["target"])
            and np.all(q["entry"] > 0),
            "targets",
        )
        k = (q["tick"].astype(np.int64) % DAY // BAR * 5 + q["stock"]) * len(
            GROUP
        ) + group
        gap = q["target"] - q["held"]
        base = np.maximum(q["base"], 1)
        score = q["score"] / q["entry"]
        income = q["no_trend"] / q["entry"]
        buy, sell = gap > 0, gap < 0
        a = result[day * SESSION : (day + 1) * SESSION].reshape(-1, len(METRICS))
        for i, v in enumerate(
            (
                np.ones(len(q)),
                (gap / base).clip(-3, 3),
                np.sign(gap),
                q["bias"] - q["old"],
                q["defensive"],
                q["raw"] > q["target"],
                (gap > q["power"]) & buy,
                q["bias"],
                score.clip(-4, 4),
                income.clip(-4, 4),
                (score - income).clip(-4, 4) * (q["role"] == 1),
                buy,
                sell,
                buy & (q["target"] <= q["base"]),
                sell & (q["target"] >= q["base"]),
                buy & (score >= 1),
                sell & (score <= -1),
                buy & (score >= 1) & (income < 1),
                sell & (score <= -1) & (income > -1),
            )
        ):
            a[:, i] = np.bincount(k, v, minlength=len(a))
        if day % 100 == 99:
            print("days", day + 1, "decisions", cursor, flush=True)
    return result, cursor


def collect(work=WORK, source=ROOT / "official"):
    require(ROW.itemsize == 52, "trace layout")
    audit = work / "motive"
    for f in (
        "bars.json",
        "sessions.json",
        "accounts.jsonl",
        "fund_days.json",
        "roster.json",
        "fund_forecasts.json",
    ):
        require(sha(audit / f) == sha(source / f), "replay differs " + f)
    groups, lut = roles(source, by_person=True)
    trace = np.memmap(audit / "motives.bin", dtype=ROW, mode="r")
    # Resolve entrants rather than assuming that the slot kept its original style.
    ids = np.array([ROLES.index(role) if role in ROLES else -1 for role in groups])
    for offset in range(0, len(trace), 500000):
        q = trace[offset : offset + 500000]
        require(
            np.array_equal(np.array(GROUP)[ids[lut[q["tick"], q["slot"]]]], q["role"])
            and np.all(ids[lut[q["tick"], q["slot"]]] >= 0),
            "strategy mismatch",
        )
    data, n = aggregate(trace, lut, 495)
    np.save(work / "intent.npy", data)
    (work / "intent.json").write_text(
        json.dumps(
            {
                "rows": len(trace),
                "used": int(n),
                "observations": int(data[..., 0].sum()),
                "metrics": METRICS,
                "roles": ROLES,
                "trace": sha(audit / "motives.bin"),
            },
            indent=2,
        ),
        encoding="utf8",
    )


if __name__ == "__main__":
    collect()
