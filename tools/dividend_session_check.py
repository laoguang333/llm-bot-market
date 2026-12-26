"""Post-run five-stock checks. Recompute cash, earnings and opening prints."""

from collections import Counter
from math import isclose

import numpy as np

if __package__:
    from .dividend_five_check import FUND_NAMES, read, require
else:
    from dividend_five_check import FUND_NAMES, read, require


def apply_factors(total, n, rule, factors):
    ticks = total.shape[1]
    period, closed = rule["period"], rule["closed"]

    def curve(legs, bound, limits=None):
        out = np.zeros(ticks, dtype=np.int64)
        t = prev = 0
        for leg in legs:
            start, end, a, b, shape = (
                leg[k] for k in ("start", "end", "from", "to", "shape")
            )
            require(
                start == t < min(end, ticks) and max(abs(a), abs(b)) <= bound,
                "earnings coverage or bound",
            )
            require(t or not a, "nonzero opening factor")
            d = end - t
            if limits:
                lo, hi = limits
                require(
                    a == prev and lo * period <= d <= hi * period, "cycle discontinuity"
                )
                require(shape in ("accelerate", "decelerate"), "cycle shape")
                x = np.arange(min(d, ticks - t), dtype=np.int64)
                area = x * (x if shape == "accelerate" else 2 * d - x)
                out[t:end] = a * n + np.sign(b - a) * (abs(b - a) * n * area // (d * d))
            else:
                require(
                    a == b
                    and shape == "level"
                    and (end + closed) % period <= closed // 2,
                    "company report timing",
                )
                out[t:end] = a * n
            t, prev = end, b
        require(t >= ticks, "incomplete earnings data")
        return out

    demand = curve(factors["market"], 24, (5, 14))
    sector = curve(factors["rotation"], 20, (2, 8))
    for row, exposure, legs in zip(
        total, [1, 1, -1, -1, 0], factors["firms"], strict=True
    ):
        row += demand + exposure * sector + curve(legs, 18)


def verify_capital(folder, result, people, log):
    """Replay custody by account, using only dated, already withdrawn money."""
    rule = result["settings"]["five"]["reinvestment"]
    entry = result["settings"]["five"]["capital"]["entry_cents"]
    period, ticks = rule["period"], result["ticks"]
    lag = result["max_tick_skew"] + 1
    records = read(folder / "reinvestment.json")
    require(len(records) == (ticks + lag - 1) // period, "cash cutoff count")
    ranks = {}
    harvested = collected = 0
    for a in people:
        m, s = a.get("client_funds"), a["statement"]
        if "policy" not in a:
            require(m is None, "research account received a mandate")
        elif a["eligible"]:
            require(
                0 <= m["collected"] <= s["withdrawn"]
                and "rank" not in m
                and m["subscribed"] == m["returned"] == m["requested"] == 0,
                "dividend client",
            )
            harvested += s["withdrawn"]
            collected += m["collected"]
        else:
            require(
                not m["collected"]
                and 0
                <= m["returned"]
                == s["withdrawn"]
                <= m["requested"]
                <= m["subscribed"],
                "trading client",
            )
            ranks[a["id"]] = m["rank"]
    size = len(ranks)
    require(size and sorted(ranks.values()) == list(range(size)), "client ranks")
    groups = min(size, 3)
    principal = np.zeros(size, dtype=np.int64)
    requested = np.zeros_like(principal)
    checks = iter(e for e in log["events"] if e["account"] in ranks)
    current = next(checks, None)

    def check_notice(rank, s):
        remaining = int(principal[rank] - requested[rank])
        due = int(requested[rank]) - s["withdrawn"]
        if remaining and rule["redeem_pct"]:
            due += max(1, remaining * rule["redeem_pct"] // 100)
        require(
            s.get("redemption") == (due if principal[rank] else None),
            "redemption notice",
        )

    def before(deadline):
        nonlocal current
        while current and current["tick"] < deadline:
            rank, s = ranks[current["account"]], current["statement"]
            require(
                s["deposited"] == current["generation"] * entry + principal[rank]
                and s["withdrawn"] <= requested[rank],
                "out-of-period client cash",
            )
            check_notice(rank, s)
            current = next(checks, None)

    paid = 0
    for i, b in enumerate(records):
        due = (i + 1) * period
        cutoff = due - lag
        before(cutoff)
        base = principal - requested
        if rule["redeem_pct"]:
            requested += np.where(
                base > 0, np.maximum(1, base * rule["redeem_pct"] // 100), 0
            )
        paid += b["returned"]
        require(0 <= b["returned"] and paid <= requested.sum(), "premature redemption")
        before(due)
        recipients = np.arange(i % groups, size, groups)
        deposit = b["collected"] * rule["pct"] // 100 if due < ticks else 0
        require(
            b["cutoff"] == cutoff
            and b["collected"] >= 0
            and b["subscribed"] == deposit
            and b["release"] == (due if due < ticks else None)
            and b["mandates"] == (len(recipients) if due < ticks else 0),
            "client batch",
        )
        each, extra = divmod(deposit, len(recipients))
        principal[recipients] += each
        principal[np.roll(recipients, i // groups)[:extra]] += 1
    before(ticks)
    late = 0
    for account, rank in ranks.items():
        a = people[account]
        m = a["client_funds"]
        check_notice(rank, a["statement"])
        late += int(m["requested"] > m["returned"])
        require(
            m["subscribed"] == principal[rank]
            and m["requested"] == requested[rank]
            and a["statement"]["deposited"]
            == m["subscribed"] + a["policy"]["tenure"]["generation"] * entry,
            "final client balance",
        )
    subscribed = int(principal.sum())
    require(
        sum(b["collected"] for b in records) == collected
        and sum(people[i]["client_funds"]["returned"] for i in ranks) == paid
        and result["client_funds"]
        == {
            "harvested": harvested,
            "subscribed": subscribed,
            "returned": paid,
            "outstanding": subscribed - paid,
            "overdue": int(requested.sum()) - paid,
            "late_accounts": late,
            "admissions": entry * result["roster"]["entries"],
        },
        "funding totals",
    )


def verify_sessions(folder, result, raw, people):
    activity = result["activity"]
    clock = activity["settings"]["sessions"]
    period, closed, ticks = clock["period"], clock["closed"], result["ticks"]
    length = period - closed
    shifts = read(folder / "shifts.json")
    require(Counter(s["group"] for s in shifts) == activity["shifts"], "shift counts")
    planned = Counter()
    for a, s in zip(people, shifts, strict=True):
        lo, hi, group = (s[k] for k in ("start", "end", "group"))
        seat = a["group"] in {"chart", "oracle", *FUND_NAMES}
        require(
            a["id"] == s["account"]
            and 0 <= lo < hi <= length
            and seat == (group == "research"),
            "account shift",
        )
        if group in ("research", "flexible"):
            require(lo == 0 and hi == length, "flexible hours")
        else:
            require(
                (group == "early" and lo == 0)
                or (group == "late" and hi == length)
                or (group == "middle" and abs(length - hi - lo) <= 1),
                "limited hours",
            )
        planned["seats" if seat else "ordinary"] += s["planned"]
    for kind, arr in read(folder / "activity.json").items():
        require(
            len(arr) == ticks
            and planned[kind] == activity[kind]["planned"]
            and all(
                not (r["active"] or r["actions"])
                for t, r in enumerate(arr)
                if t % period >= length
            ),
            "off-session activity",
        )

    data = read(folder / "sessions.json")
    require(
        data["period"] == period
        and data["closed"] == closed
        and data["stocks"] == raw["stocks"],
        "session mismatch",
    )
    width = raw["width"]
    for series, days, stock, summary in zip(
        raw["bars"], data["bars"], data["stocks"], result["sessions"], strict=True
    ):
        prev = None
        changes = []
        require(len(days) == (ticks + period - 1) // period, "missing days")
        for i, day in enumerate(days):
            start = i * period
            end = min(start + length, ticks)
            traded = [
                b
                for b in series[start // width : (start + period) // width]
                if b["trades"]
            ]
            require(
                (day["start"], day["end"]) == (start, end)
                and day["pause_trades"] == 0
                and all(start <= b["end"] < end for b in traded),
                "pause trade",
            )
            early = [b for b in traded if b["end"] < start + 30]
            low = min((b["low"] for b in traded), default=None)
            high = max((b["high"] for b in traded), default=None)
            opening = traded[0]["open"] if traded else None
            require(
                day["volume"] == sum(b["volume"] for b in traded)
                and day["open"] == opening
                and day["high"] == high
                and day["low"] == low
                and day["close"] == (traded[-1]["close"] if traded else None)
                and day["close_30"] == (early[-1]["close"] if early else None)
                and day["first_bar_end"] == (traded[0]["end"] if traded else None)
                and day["last_bar_end"] == (traded[-1]["end"] if traded else None),
                "session OHLC",
            )
            previous = outside = separate = None
            if traded and prev and prev["close"]:
                previous = prev["close"]
                change = (opening - previous) * 10000 / previous
                changes.append(change)
                require(isclose(day["gap_bps"], change), "first trade vs prior close")
                outside = opening - min(max(opening, prev["low"]), prev["high"])
                if end == start + length:
                    separate = max(0, low - prev["high"]) + min(0, high - prev["low"])
            else:
                require(day["gap_bps"] is None, "bridged an empty session")
            require(
                (day["previous_close"], day["open_outside"], day["range_gap"])
                == (previous, outside, separate),
                "traded range gap",
            )
            prev = day
        require(
            summary["stock"] == stock
            and summary["observed"] == len(changes)
            and summary["at_least_1pct"] == sum(abs(x) >= 100 for x in changes)
            and summary["opened_outside"] == sum(bool(d["open_outside"]) for d in days)
            and summary["separate_ranges"] == sum(bool(d["range_gap"]) for d in days)
            and not summary["pause_trades"],
            "gap totals",
        )
