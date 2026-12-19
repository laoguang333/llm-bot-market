"""Matched single-wave effects and finite instruction accounting."""

import numpy as np

STARTS = (60, 110, 160, 210, 260)
BARS = (1, 6, 30, 180)  # 10-second blocks


def taker_fills(rows, fills):
    makers = np.array([r["plans"].get("timed_maker", [[0, 0]] * 4) for r in rows])
    assert (makers >= 0).all() and (makers <= fills[:, :, :2]).all()
    return fills[:, :, :2] - makers


def inventory(rows):
    # The first slot is decided before the test account trades. Keep incomplete
    # longer instructions when the pulse begins inside a native candle.
    n = len(rows)
    opened = np.zeros((n, 4, 4), dtype=np.int64)
    first = np.zeros_like(opened)
    fills = np.array([r["plans"]["fills"] for r in rows])
    expired = np.array([r["plans"]["expired"] for r in rows])
    for t, r in enumerate(rows):
        starts = r["plans"]["starts"]
        assert [(x[0], x[1]) for x in starts] == [
            (i, slot)
            for slot in range(6)
            for i, h in enumerate(BARS)
            if (6 * t + slot) % h == 0
        ]
        for x in starts:
            i, slot = x[:2]
            opened[t, i] += x[3:7]
            if slot == 0:
                first[t, i] = x[3:7]
    left = np.cumsum(opened - fills - expired, axis=0)
    assert (left >= 0).all()
    for i, h in enumerate(BARS):
        assert not left[(np.arange(n) + 1) * 6 % h == 0, i].any()
    assert np.array_equal(
        taker_fills(rows, fills).sum(2), np.asarray([r["flow"][:4] for r in rows])
    )
    assert np.array_equal(
        opened[:, :, :2].sum((1, 2)), np.asarray([r["requested"] for r in rows])
    )
    first[1:] += left[:-1]
    return first, opened, fills, expired, left


def controls(w):
    return [
        [r["bar"] for r in w["idle"][60:110]],
        *w["without_middle"],
        [r["bar"] for r in w["without_fifth"]],
    ]


def waves(w):
    live = w["live"]
    sign = w["job"]["direction"]
    dose = w["job"]["dose"]
    first, opened, fills, expired, left = inventory(live)
    results = []
    for t, other in zip(STARTS, controls(w), strict=True):
        assert len(other) == 50 and other[0][0] == live[t]["bar"][0]
        d = sign * (first[t, :, 0] - first[t, :, 1])
        actual = sign * sum(r["whale"] for r in live[t : t + 30])
        end = live[t + 29]["bar"][3]
        rise = sign * (end - live[t]["bar"][0])
        dip = max([0] + [sign * (end - r["bar"][3]) for r in live[t + 30 : t + 50]])
        effect = sign * (end - other[29][3])
        unit = sum(r["bar"][1] - r["bar"][2] for r in live[t - 20 : t]) / 20
        assert 0 <= actual <= dose
        results.append(
            {
                "votes": int((d > 0).sum()),
                "remaining_delta": d.tolist(),
                "executed": actual,
                "filled": actual >= dose * 0.9,
                "rise": rise,
                "breakout": unit > 0
                and rise >= 2 * unit
                and sign * end
                > max(sign * r["bar"][1 if sign > 0 else 2] for r in live[t - 20 : t]),
                "dip": dip,
                "deep": rise > 0 and dip * 2 >= rise and dip >= 2 * unit,
                "effect": effect,
                "effect_20": sign * (live[t + 49]["bar"][3] - other[-1][3]),
            }
        )
        if "isolated" in w:
            # Same time and seed, with the preceding pulses removed as well.
            idx = len(results) - 1
            single = (
                w["isolated"][idx - 1]
                if idx
                else [(r["bar"], r["whale"]) for r in live[t : t + 50]]
            )
            solo = sign * (single[29][0][3] - w["idle"][t + 29]["bar"][3])
            # Each pause is measured from its own last trade-minute close.
            # Comparing waves 1 and 5 alone confounds clock phase with history.
            solo_dip = max(
                [0] + [sign * (single[29][0][3] - bar[3]) for bar, _ in single[30:50]]
            )
            results[-1].update(
                solo=solo,
                solo_dip=solo_dip,
                previous_effect=effect - solo,
                solo_qty=sign * sum(r[1] for r in single),
            )
    return {
        "waves": results,
        "opened": opened.sum(0).tolist(),
        "filled": fills.sum(0).tolist(),
        "expired": expired.sum(0).tolist(),
        "left": left[-1].tolist(),
        "wait_ticks": np.sum([r["plans"]["waiting"] for r in live], 0).tolist(),
    }


def summarize(rows, interval):
    plans = [r["plans"] for r in rows]
    flow = {
        k: np.sum([p[k] for p in plans], 0).tolist()
        for k in ("opened", "filled", "expired", "left", "wait_ticks")
    }
    events = [
        {**q, "wave": i, "seed": r["seed"], "dose": r["dose"]}
        for r in rows
        for i, q in enumerate(r["plans"]["waves"])
    ]

    def detail(items):
        if not items:
            return {"n": 0}
        qualified = [x for x in items if x["filled"]]
        result = {
            "n": len(items),
            "sufficient": len(qualified),
            "execution": sum(x["executed"] for x in items)
            / sum(x["dose"] for x in items),
            "positive": sum(x["rise"] > 0 for x in items),
            "breaks": sum(x["breakout"] for x in items),
            "positive_effect": sum(x["effect"] > 0 for x in items),
            "deep": sum(x["deep"] for x in items),
            "impact": interval(items, lambda x: x["effect"]),
            "after": interval(items, lambda x: x["effect_20"]),
            "per_k": interval(qualified, lambda x: 1000 * x["effect"] / x["executed"])
            if qualified
            else None,
        }
        if "solo" in items[0]:
            result.update(
                solo=interval(items, lambda x: x["solo"]),
                previous_effect=interval(items, lambda x: x["previous_effect"]),
                solo_execution=sum(x["solo_qty"] for x in items)
                / sum(x["dose"] for x in items),
            )
        return result

    return {
        "budget": flow,
        "overall": detail(events),
        "by_wave": [detail([x for x in events if x["wave"] == i]) for i in range(5)],
        "by_support": [
            detail([x for x in events if x["votes"] == i]) for i in range(5)
        ],
        "last_minus_first": interval(rows, lambda r: r["fifth"] - r["first"]),
    }
