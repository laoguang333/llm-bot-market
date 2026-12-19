"""Offline reconstruction of individual plans. Requires --plan-detail."""

from plan_stats import BARS


def roles(lots):
    return [lots[0], lots[1], sum(lots[2::2]), sum(lots[3::2])]


def instruction(start, signal, spec, source=None):
    clock, _, anchor = start[:3]
    length = 20 * BARS[clock]
    q = length // 4
    prices = spec["limit"] + spec["prices"]
    timeline = [a + b for a, b in zip(spec["fast"], spec["slow"], strict=True)]
    amounts = list(map(sum, zip(*timeline, strict=True)))
    assert roles(amounts) == spec["total"] == start[3:7]
    assert prices[:4] == start[7:] and min(prices) > 0
    assert spec["atr20"] >= spec["radius20"] >= 20 and all(
        min(row) >= 0 for row in timeline
    )
    for i, release in enumerate(spec["release"]):
        for s in (0, 1):
            assert i * q == release[s] < release[2 + s] < release[4 + s] < (i + 1) * q
    due = [0, 0]
    attempts = [[], []]
    prev = -1
    for at, s, qty in spec["ioc"]:
        assert prev < at < length and s in (0, 1)
        assert due[s] <= qty <= sum(v[s] for v in timeline[: at // q + 1])
        attempts[s].extend((at, qty))
        prev = at
        due[s] = qty
    assert due == amounts[:2]
    return {
        **({"source": source} if source is not None else {}),
        **{k: spec[k] for k in ("peg", "chase") if k in spec},
        "anchor": anchor,
        "atr": spec["atr20"] / 20,
        "radius": spec["radius20"] / 20,
        "signal": signal,
        "prices": prices,
        "display": spec["display"],
        "amounts": amounts,
        "calendar": timeline,
        "release": spec["release"],
        "attempts": attempts,
        "fills": [0] * 8,
        "slots": 0,
    }


def reconstruct(rows):
    histories = [[], [], [], []]
    for minute, row in enumerate(rows):
        tr = row["plans"]
        detail = tr["ladder"]
        cases = detail.get("cases", [None] * len(tr["starts"]))
        orders = iter(
            zip(tr["starts"], tr["signals"], detail["schedules"], cases, strict=True)
        )
        assert len(detail["by_slot"]) == 6
        actual = [[0] * 4 for _ in BARS]
        expired = [[0] * 4 for _ in BARS]
        for slot, matrix in enumerate(detail["by_slot"]):
            for i, h in enumerate(BARS):
                if (minute * 6 + slot) % h == 0:
                    start, signal, spec, source = next(orders)
                    assert start[:2] == [i, slot]
                    histories[i].append(instruction(start, signal, spec, source))
                plan = histories[i][-1]
                plan["slots"] += 1
                assert len(matrix[i]) == 8 and min(matrix[i]) >= 0
                for k, qty in enumerate(matrix[i]):
                    plan["fills"][k] += qty
                    assert plan["fills"][k] <= plan["amounts"][k]
                for k, qty in enumerate(roles(matrix[i])):
                    actual[i][k] += qty
                if plan["slots"] == h:
                    unfilled = [
                        a - b
                        for a, b in zip(plan["amounts"], plan["fills"], strict=True)
                    ]
                    for k, qty in enumerate(roles(unfilled)):
                        expired[i][k] += qty
        assert next(orders, None) is None
        assert actual == tr["fills"] and expired == tr["expired"]
        if audit := detail.get("audit"):
            deadline_losses = [[0, 0] for _ in BARS]
            for i, slot, side, left, inside, outside in audit["deadlines"]:
                assert (minute * 6 + slot + 1) % BARS[i] == 0
                assert min(left, inside, outside) >= 0
                deadline_losses[i][side] += max(0, left - inside)
            assert deadline_losses == [r[:2] for r in expired]
            for j, name in enumerate(("high", "low"), 1):
                point = audit[name]
                assert (point[1] if point else row["bar"][0]) == row["bar"][j]
    return histories


def audit_branches(w):
    """Expensive cross-branch checks for explicit audit jobs only."""

    def check(rows):
        plans = reconstruct(rows)
        job = w["job"]
        if job.get("policy") not in ("retrieval", "retrieval_random"):
            return
        share = job["background_bps"]
        weights = [(share * n + 40) // 80 for n in (20, 25, 20)]
        weights.append(share - sum(weights))
        for clock, (history, bps) in enumerate(zip(plans, weights, strict=True)):
            previous = None
            for p in history:
                case = p["source"]
                assert 20260101 <= case["day"] < 20261001
                assert 0 <= case["ms"] < 86400000
                assert case["ohlcv"][4] == sum(case["proxy"][:2])
                assert case["rank"] == p["signal"][3]
                if job.get("history"):
                    search = case["search"]
                    carry = search["reason"] == "continue"
                    assert 1 <= search["fresh_rank"] <= 8
                    assert case["rank"] == (0 if carry else search["fresh_rank"])
                    assert 1 <= search["age"] <= 4 and (search["age"] > 1) == carry
                    assert case["distance2"] == search["compact2"] + (
                        0 if job["history"] == "chain" else search["macd2"] // 8
                    )
                    assert case["distance2"] <= search["cutoff2"]
                    if not carry:
                        assert (
                            search["fresh_row"] == case["row"]
                            and search["fresh2"] == case["distance2"]
                        )
                    elif previous:
                        assert previous["search"]["age"] + 1 == search["age"]
                        assert (
                            previous["day"] == case["day"]
                            and previous["contract"] == case["contract"]
                        )
                        assert (case["ms"] - previous["ms"]) % 86400000 == 10000 * BARS[
                            clock
                        ]
                        assert previous["ohlcv"][3] == case["ohlcv"][0]
                    previous = case
                elif job["policy"] == "retrieval":
                    assert 1 <= case["rank"] <= 8 and case["distance2"] >= 0
                else:
                    assert case["rank"] == 0 and case["distance2"] is None
                assert ("participation_bps" in case) == bool(job.get("participation"))
                factor = case.get("participation_bps", 10000)
                assert 4000 <= factor <= 25000
                effective = (bps * factor + 5000) // 10000
                assert [
                    (a * effective + 5000) // 10000 for a in case["proxy"]
                ] == roles(p["amounts"])

    check(w["idle"])
    if w["job"].get("shock"):
        check(w["shock"])
    if w["job"]["idle_only"]:
        return
    for key in ("live", "frozen", "relative", "even", "adaptive"):
        rows = w[key]["bars"] if key in ("even", "adaptive") else w[key]
        check(rows)
        if key not in ("frozen", "relative"):
            continue
        for t, row in enumerate(rows):
            ref = w["idle"][t]["plans"]
            path = row["plans"]
            assert path["signals"] == ref["signals"]
            assert path["ladder"].get("cases") == ref["ladder"].get("cases")
            for j, (a, b) in enumerate(zip(path["starts"], ref["starts"], strict=True)):
                assert a[:2] == b[:2] and a[3:7] == b[3:7]
                new = path["ladder"]["schedules"][j]
                old = ref["ladder"]["schedules"][j]
                if key == "frozen":
                    assert a == b and new == old
                else:
                    assert new.keys() == old.keys()
                    for name in old:
                        if name not in ("prices", "limit"):
                            assert new[name] == old[name]
                            continue
                        for x, y in zip(new[name], old[name], strict=True):
                            # A price may be clipped to the minimum legal tick.
                            if min(x, y) > 1:
                                assert x - a[2] == y - b[2]
