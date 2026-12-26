"""Independent, offline checks of a five-stock dividend-lab run.

All monetary comparisons use cents. The simulated market has already
finished when we open the output. No policy can read this module's results.
"""

import json
from collections import Counter
from hashlib import sha256
from itertools import groupby, pairwise
from pathlib import Path

import numpy as np

FUND_NAMES = ("fund_tide", "fund_north", "fund_south")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_bytes())


def matched(reference, arm, people, bars):
    """Check the counterfactual opportunity set before comparing strategies.

    Retain only fingerprints, even for a batch with many distinct seeds.
    """

    def same(key, values):
        fingerprint = sha256(
            json.dumps(values, separators=(",", ":")).encode()
        ).digest()
        require(
            reference.setdefault(key, fingerprint) == fingerprint, f"unmatched {key}"
        )

    same(
        "mandates",
        [
            (
                p["id"],
                p["eligible"],
                p["group"],
                p.get("slot"),
                p["initial_cash"],
                p["opening_shares"],
            )
            for p in people
        ],
    )
    if arm != "flat":
        same("passive stock payments", [p["passive_stock_dividends"] for p in people])
        same(
            "private panels",
            [[(b["mean_center"], b["mean_sample"]) for b in series] for series in bars],
        )


def div0(value, divisor):
    """Signed integer quotient, truncating toward zero as in the ledger."""
    return (-1 if value < 0 else 1) * (abs(value) // divisor)


def centers(result, path, bars):
    """Reconstruct the cross-sectional SUM from the segment endpoints."""
    ticks = result["ticks"]
    n = result["earners"]
    rights = result["settings"]["five"].get("rights")
    if rights:
        n = (n * rights["pct"] + 50) // 100
        require(0 < n < result["earners"], "empty or universal right")
    base = result["settings"]["centers"]
    rule = result["settings"]["five"]["regimes"]
    total = np.zeros((5, ticks), dtype=np.int64)
    direction = np.zeros((5, ticks), dtype=np.int8)
    tail = [(0, x) for x in base]
    for r in path["segments"]:
        s, t, end, start, finish = (
            r[k] for k in ("stock", "start", "end", "from", "to")
        )
        require(tail[s] == (t, start) and end > t and t < ticks, "broken segment chain")
        duration = end - t
        delta = finish - start
        if rule:
            lo, hi = rule["duration"]
            require(
                lo <= duration <= hi and abs(finish - base[s]) <= rule["amplitude"],
                "segment bounds",
            )
            require(delta == 0 or abs(delta) >= rule["min_move"], "small drift")
        else:
            require(delta == 0, "flat control changed center")
        dt = np.arange(min(ticks, end) - t, dtype=np.int64)
        total[s, t:end] = start * n + np.sign(delta) * (abs(delta) * dt * n // duration)
        direction[s, t:end] = np.sign(delta)
        tail[s] = (end, finish)
    require(min(t for t, _ in tail) >= ticks, "uncovered center tail")
    settings = result["settings"]["five"]
    cycles = settings.get("earnings_cycles")
    require(bool(cycles) == ("factors" in path), "unmatched earnings cycles")
    if cycles:
        if __package__:
            from .dividend_session_check import apply_factors
        else:
            from dividend_session_check import apply_factors

        apply_factors(total, n, cycles, path["factors"])
    growth = settings.get("growth")
    calendar = settings.get("growth_ticks", ticks)
    require(growth or "growth_ticks" not in settings, "growth calendar without growth")
    if growth:
        i = growth["stock"]
        multiple = growth["multiple"]
        require(
            rule
            and 100 <= calendar <= result.get("calendar_ticks", ticks)
            and (
                calendar <= ticks
                or (
                    (
                        "book_study" in result
                        or (
                            "fund_probe" in result
                            and "funds" in result
                            and result["threads"] == 1
                        )
                    )
                    and result.get("audited_account_ticks")
                    == ticks * result["accounts"]
                )
            )
            and 0 <= i < 5
            and 1 <= multiple <= 10
            and base[i] > 0,
            "invalid growth settings",
        )
        t = np.arange(ticks, dtype=np.int64)
        start, full, settled = calendar // 10, calendar * 9 // 10, calendar * 19 // 20
        initial, delta = n * base[i], total[i] - n * base[i]
        wave = np.sign(delta) * (
            abs(delta) * (settled - t.clip(full, settled)) // (settled - full)
        )
        elapsed = t.clip(start, full) - start
        span = full - start
        amount = initial * (multiple - 1)
        if settings.get("growth_waves"):
            # Reconstruct each knot on the original calendar, even in a short replay.
            levels = [0, 6, 6, 2, 9, 16, 12, 12, 18]
            lift = np.zeros_like(elapsed)
            u = elapsed * 8
            for k, (a, b) in enumerate(pairwise(levels)):
                here = (u >= k * span) & (u < (k + 1) * span)
                num = a * span + (b - a) * (u[here] - k * span)
                lift[here] = amount * num // (18 * span)
            lift[elapsed == span] = amount
        else:
            lift = amount * elapsed // span
        total[i] = initial + wave + lift
        require(
            int(total[i, 0]) == initial
            and np.all(total[i, settled:] == initial * multiple),
            "growth endpoint",
        )
        direction[i] = 0
    moving = np.sum(direction != 0, axis=0)
    if rule:
        require(int(moving.min()) >= rule["min_moving"], "gap in moving centers")
    if cycles:
        direction.fill(0)
        direction[:, :-1] = np.sign(np.diff(total, axis=1))
    elif growth:
        direction[i, :-1] = np.sign(np.diff(total[i]))
    for i, series in enumerate(bars):
        for row in series:
            expected = total[i, row["end"]] / n
            require(
                abs(expected - row["mean_center"]) < 1e-9,
                "realized mean center != hidden segment",
            )
    return total / n, direction


def accounts(result, path, people, bars, log=None):
    """Reconcile every mandate and counterparty, including discontinued operators."""
    ticks = result["ticks"]
    scale = result["scale"]
    opening = path["opening"]
    rules = path["pairs"]
    marks = [r["mark"] for r in result["stocks"]]
    require(
        len(people) == result["accounts"] and len(marks) == 5,
        "wrong headcount or width",
    )
    require([a["id"] for a in people] == list(range(len(people))), "non-unique account")
    require(sum(a["eligible"] for a in people) == result["earners"], "earner count")
    require(scale == path["scale"], "scale")
    fund_names = result.get("funds", {}).get("flow_order", [])
    role_net = None
    transfers, refunds = 0, 0
    if result.get("settings", {}).get("five", {}).get("capital") is not None:
        from dividend_cycle_check import check_statements

        role_net, transfers, refunds = check_statements(result, log, people)

    def value(q, p):
        return sum(a * b for a, b in zip(q, p, strict=True))

    for row in people:
        start = row["opening_shares"]
        end = row["closing_shares"]
        issue = row.get("outside", {}).get("issued", [0] * 5)
        diff = [b - a - add for a, b, add in zip(start, end, issue, strict=True)]
        require(
            len(start) == 5 and min(end) >= 0 and row["inventory_change"] == diff,
            "share position",
        )
        require(
            row["initial"] == row["initial_cash"] + value(start, opening),
            "opening wealth",
        )
        require(row["marked"] == row["cash"] + value(end, marks), "closing wealth")
        require(row["residual_mark"] == value(diff, marks), "mark on active shares")
        require(row["cash_change"] == row["cash"] - row["initial_cash"], "cash change")
        require(
            row["passive"]
            == row["initial_cash"] + row["passive_dividends"] + value(start, marks),
            "hold value",
        )
        require(
            row["excess"] == row.get("adjusted", row["marked"]) - row["passive"],
            "excess",
        )
        if "policy" in row:
            require(row["eligible"] != row["policy"]["trading_only"], "policy mismatch")
        for p in ("", "passive_"):
            paired = row[p + "pairs"]
            require(
                row[p + "dividends"]
                == row[p + "stock_dividends"] + row[p + "combo_dividends"],
                "dividend total",
            )
            require(
                sum(b["paid"] for b in paired) == row[p + "combo_dividends"],
                "pair total",
            )
            if not row["eligible"]:
                require(
                    not paired
                    and not row[p + "dividends"]
                    and not row[p + "stock_dividends"],
                    "paid ineligible",
                )
                continue
            for rule, item in zip(rules, paired, strict=True):
                sets = item["set_ticks"]
                units = sets * rule["bonus"]
                require(
                    sets >= 0
                    and item["paid"] == div0(units, scale)
                    and units == item["paid"] * scale + item["remainder"],
                    "signed pair ledger",
                )
                # For per-stock rights verify_rights reconstructs both eligible
                # legs from the complete ledger of exchanges in load_run().
                if p and not result.get("settings", {}).get("five", {}).get("rights"):
                    baseline = min(start[rule["a"]], start[rule["b"]])
                    require(sets == baseline * (ticks - 1), "passive paired sets")

    def sums(key):
        return sum(a[key] for a in people)

    require(
        sums("trades")
        == 2 * result["trades"]
        == 2 * sum(b["trades"] for series in bars for b in series),
        "two-sided trade count",
    )
    require(
        sums("cash_change")
        == -result["treasury"]
        == sums("dividends") - sums("fees") + sums("bad_debt") + transfers + refunds,
        "treasury",
    )
    require(
        sums("excess")
        == sums("cash_change")
        - sums("passive_dividends")
        - transfers
        + sum(a.get("outside", {}).get("issue_gain", 0) for a in people),
        "aggregate P&L",
    )
    for i, series in enumerate(bars):
        stock = result["stocks"][i]
        start = stock["initial_shares"]
        finish = start + stock.get("issued", 0)
        require(
            sum(a["opening_shares"][i] for a in people) == start
            and sum(a["closing_shares"][i] for a in people)
            == finish
            == stock.get("closing_shares", finish),
            "float",
        )
        require(len(series) == (ticks + 4) // 5, "bar count")
        net = Counter()
        for a in people:
            if role_net is None or "policy" not in a:
                net[a.get("slot", a["group"])] += a["inventory_change"][i]
        if role_net is not None:
            net.update(dict(enumerate(role_net[i])))
        for j, b in enumerate(series):
            require(b["end"] == min(5 * (j + 1), ticks) - 1, "bar clock")
            if b["trades"]:
                require(
                    0
                    < b["low"]
                    <= min(b["open"], b["close"])
                    <= max(b["open"], b["close"])
                    <= b["high"]
                    and b["volume"] >= b["trades"]
                    and b["low"] * b["volume"]
                    <= b["turnover_cents"]
                    <= b["high"] * b["volume"],
                    "OHLCV",
                )
            else:
                require(b["close"] is None and not b["volume"], "fabricated candle")
            require(
                sum(b["net_slots"])
                + b["net_oracle"]
                + b["net_chart"]
                + sum(b.get("net_funds", ()))
                == 0,
                "net buyer/seller flow",
            )
            require(
                sum(b["net_slots"][4:]) == b["net_public"]
                and sum(b["net_slots"][:4])
                == b["net_early"] + b["net_late"] + b["net_resilient"],
                "trader eligibility in flows",
            )
            if role_net is not None:
                roles = b["net_roles"]
                expected = roles[:8]
                expected[6] += roles[8]
                if result["population"].get("classic_pct"):
                    expected[4] += sum(roles[9:11])
                    expected[5] += sum(roles[11:13])
                require(
                    len(roles) == len(role_net[i]) and expected == b["net_slots"],
                    "dynamic flows",
                )
            for k, x in enumerate(
                b["net_roles"] if role_net is not None else b["net_slots"]
            ):
                net[k] -= x
            if "net_funds" in b:
                for key, amount in zip(fund_names, b["net_funds"], strict=True):
                    net[key] -= amount
            for key in ("chart", "oracle"):
                net[key] -= b["net_" + key]
        require(not any(net.values()), "ending share changes differ from actual fills")


def roster(result, log, people, balances=None):
    """Replay transitions in personal-tick order, checking each generation."""
    summary = result["roster"]
    rule = result["settings"]["five"]["turnover"]
    seats = {a["id"]: a for a in people if "policy" in a}
    size = len(seats)
    floor = (size * rule["floor_pct"] + 99) // 100 if rule else size
    require((summary["initial"], summary["floor"]) == (size, floor), "roster capacity")
    phase = {i: "trading" for i in seats}
    gen = Counter()
    opening = {i: (0, a["initial"]) for i, a in seats.items()}
    reference = opening.copy()
    strategy = {i: a["group"] for i, a in seats.items()}
    start_out, review_out = Counter(), Counter()
    recycling = result["settings"]["five"].get("capital")
    succession = result.get("population", {}).get("succession", "inherit")
    recent_only = 0
    observed = {}
    absent = Counter()
    changes = [{"tick": 0, "trading": size, "unwinding": 0, "vacant": 0}]
    invest = result["settings"]["five"].get("open_capital")
    issued = {
        (a["id"], v["generation"]): v
        for a in people
        for v in a.get("outside", {}).get("issues", [])
    }
    waits = set()
    waiting = timed_out = 0
    if invest:
        changes[0]["holding"] = 0
    counts = Counter()

    def no_outside_cash(before, after):
        require(
            all(before[k] == after[k] for k in ("deposited", "withdrawn")),
            "investor flow while not trading",
        )

    pulses = log["events"]
    require(not pulses or rule, "changes in fixed roster")
    current = (-1, -1)
    for t, batch in groupby(pulses, key=lambda e: e["tick"]):
        changed = False
        for e in batch:
            i = e["account"]
            k = e["kind"]
            changed |= k != "review"
            require(
                current < (t, i) and 0 <= t < result["ticks"], "transition sequence"
            )
            current = t, i
            statement = e.get("statement", {})
            out = statement.get("withdrawn", 0) - statement.get("deposited", 0)
            if k == "entry" and succession != "inherit":
                strategy[i] = e["group"]
            require(i in seats and strategy[i] == e["group"], "group identity")
            require(min(e["shares"]) >= 0 and len(e["shares"]) == 5, "invalid custody")
            require(
                rule["loss_bps"][0] <= e["loss_bps"] <= rule["loss_bps"][1], "loss draw"
            )
            soft = rule["active_loss_bps"]
            if soft:
                require(soft[0] <= e["active_loss_bps"] <= soft[1], "active draw")
            if k == "review":
                window = rule["review_ticks"]
                require(
                    phase[i] == "trading"
                    and window
                    and t >= reference[i][0] + window[0],
                    "unexpected risk review",
                )
                require(
                    e["breached"] is None
                    and window[0] <= e["deadline"] - t <= window[1],
                    "pending loss silently reset",
                )
                reference[i] = (t, e["equity"])
                review_out[i] = out
            elif k in ("hold", "resume", "release", "stop"):
                was_waiting = phase[i] == "holding"
                if was_waiting:
                    no_outside_cash(observed[i]["statement"], statement)
                require(phase[i] in ("trading", "holding"), "invalid loss decision")
                require(
                    e["entered"] + rule["min_tenure"]
                    <= e["breached"]
                    <= t - rule["confirm_ticks"],
                    "early stop",
                )
                capital = max(e["entry_equity"], 1)
                loss = (e["entry_equity"] - e["equity"] - out + start_out[i]) * 10000
                period_wealth = e["equity"] + out - review_out[i]
                shortfall = (e["reference"] - period_wealth) * 10000
                past, wealth = reference[i]
                active = max(1, wealth) * (e["active_loss_bps"] or 0)
                recent = (wealth - period_wealth) * 10000
                losing = loss >= capital * e["loss_bps"] or (
                    soft
                    and recent * 4 >= active
                    and shortfall >= active
                    and t >= past + rule["min_tenure"]
                )
                if was_waiting:
                    before = observed[i]
                    require(
                        before["kind"] == "hold"
                        and before["breached"] == e["breached"],
                        "wait changed stop basis",
                    )
                    if (
                        result["threads"] == 1
                        and not result["groups"][e["group"]]["liquidations"]
                    ):
                        require(
                            before["shares"] == e["shares"]
                            and before["statement"]["trades"] == statement["trades"],
                            "trade while holding",
                        )
                    marked = sum(
                        q * p for q, p in zip(before["shares"], e["marks"], strict=True)
                    )
                    recovered = marked >= before["recovery_value"]
                    require(recovered or t >= before["deadline"], "early end to hold")
                    require(
                        k
                        == ("resume" if recovered else "stop" if losing else "release"),
                        "wrong hold outcome",
                    )
                    waiting -= 1
                if k == "hold":
                    require(
                        invest
                        and invest["hold_pct"] > 0
                        and losing
                        and (i, gen[i]) not in waits
                        and not was_waiting,
                        "unexpected wait",
                    )
                    delay = e["deadline"] - t
                    gross = e["equity"] - e["cash"]
                    goal = gross + max(
                        max(1, gross // 50),
                        min(max(1, gross // 8), wealth - period_wealth),
                    )
                    require(
                        gross > 0
                        and e["recovery_value"] == goal
                        and delay % invest["period"] == 0
                        and 2 <= delay // invest["period"] <= 6,
                        "hold threshold or horizon",
                    )
                    waits.add((i, gen[i]))
                    waiting += 1
                    phase[i] = "holding"
                elif k == "stop":
                    require(
                        losing and e["deadline"] == t + rule["unwind_ticks"],
                        "premature turnover",
                    )
                    timed_out += int(was_waiting)
                    recent_only += int(loss <= 0)
                    phase[i] = "unwind"
                else:
                    require(
                        was_waiting
                        and e["deadline"] is None
                        and e["recovery_value"] == before["recovery_value"],
                        "not holding",
                    )
                    phase[i] = "trading"
            elif k == "exit":
                require(phase[i] == "unwind" and e["deadline"] > t, "invalid departure")
                if invest:
                    no_outside_cash(observed[i]["statement"], statement)
                require(
                    rule["vacancy_ticks"][0]
                    <= e["deadline"] - t
                    <= rule["vacancy_ticks"][1],
                    "vacancy draw",
                )
                require(
                    0 <= e["sold"] <= e["offered"] and e["fees"] >= 0,
                    "sale was not executable",
                )
                prev = observed[i]
                require(
                    (prev["loss_bps"], prev["active_loss_bps"], prev["breached"])
                    == (e["loss_bps"], e["active_loss_bps"], e["breached"]),
                    "exit changed risk terms",
                )
                if (
                    result["threads"] == 1
                    and not result["groups"][e["group"]]["liquidations"]
                ):
                    cap = [
                        max(0, q - (base if rule["retain_core"] else 0))
                        * rule["unwind_pct"]
                        // 100
                        for q, base in zip(
                            prev["shares"], seats[i]["opening_shares"], strict=True
                        )
                    ]
                    sold = [
                        q - last
                        for q, last in zip(prev["shares"], e["shares"], strict=True)
                    ]
                    require(
                        sum(sold) == e["sold"]
                        and all(0 <= s <= c for s, c in zip(sold, cap, strict=True)),
                        "unwind crossed inventory floor",
                    )
                    require(t >= prev["deadline"] or sold == cap, "early handoff")
                phase[i] = "vacant"
            elif k == "entry":
                require(
                    phase[i] == "vacant" and observed[i]["deadline"] <= t,
                    "early replacement",
                )
                before = observed[i]
                require(
                    e["equity"] == e["entry_equity"] and e["entered"] == t,
                    "fictitious new basis",
                )
                if not result["groups"][e["group"]]["liquidations"]:
                    expected = before["shares"].copy()
                    issue = issued.get((i, e["generation"]))
                    if issue:
                        expected[issue["stock"]] += issue["qty"]
                    require(expected == e["shares"], "vacancy changed holdings")
                    if invest:
                        prev = before["statement"]
                        bundled = (
                            statement["deposited"]
                            - prev["deposited"]
                            + (issue["price"] * issue["qty"] if issue else 0)
                        )
                        require(
                            bundled == recycling["entry_cents"]
                            and statement["withdrawn"] == prev["withdrawn"]
                            and statement["trades"] == prev["trades"],
                            "unexpected change in vacancy",
                        )
                        net = sum(
                            statement[k] - prev[k]
                            for k in ("deposited", "paid", "rebates", "bad_debt")
                        )
                        require(
                            e["cash"] == before["cash"] + net,
                            "vacancy cash and dividend settlement",
                        )
                    elif not seats[i]["eligible"]:
                        change = (recycling or {}).get("entry_cents", 0)
                        if result["settings"]["five"].get("reinvestment"):
                            prev = before["statement"]
                            change = prev["withdrawn"] - prev["deposited"] - out
                        require(
                            before["cash"] + change == e["cash"],
                            "public replacement received cash outside settled flows",
                        )
                absent[i] += t - before["tick"] - 1
                phase[i] = "trading"
                gen[i] += 1
                opening[i] = (t, e["equity"])
                reference[i] = opening[i]
                start_out[i] = review_out[i] = out
            else:
                raise ValueError("unknown transition")
            require(
                gen[i] == e["generation"]
                and opening[i] == (e["entered"], e["entry_equity"]),
                "generation mismatch",
            )
            observed[i] = e
            require(
                (e["reviewed"], e["review_equity"]) == reference[i],
                "wrong assessment period",
            )
            counts[k] += 1
        if not changed:
            continue
        closing = counts["stop"] - counts["exit"]
        vacant = counts["exit"] - counts["entry"]
        trading = size - vacant - closing - waiting
        require(
            floor <= trading <= size and closing >= 0 and vacant >= 0,
            "roster out of bounds",
        )
        changes.append(
            {"tick": t, "trading": trading, "unwinding": closing, "vacant": vacant}
        )
        if invest:
            changes[-1]["holding"] = waiting
    require(changes == log["changes"], "headcount path")
    if invest:
        require(
            summary["waits"]
            == {
                "started": counts["hold"],
                "recovered": counts["resume"],
                "released": counts["release"],
                "stopped": timed_out,
                "peak": max(c["holding"] for c in changes),
                "pending": waiting,
            },
            "wait totals",
        )
    require(
        counts["review"] == summary["reviews"]
        and recent_only == summary["recent_only"],
        "review count",
    )
    require(
        (counts["stop"], counts["exit"], counts["entry"])
        == (summary["stops"], summary["exits"], summary["entries"]),
        "event totals",
    )
    require(
        min(x["trading"] for x in changes) == summary["min_trading"]
        and size - max(x["vacant"] for x in changes) == summary["min_present"],
        "minimum headcount",
    )
    for i, a in seats.items():
        meta = a["policy"].get("tenure")
        if recycling is not None:
            require(a["policy"]["style"] == strategy[i], "wrong closing operator")
        if not rule:
            require(not meta, "fixed roster unexpectedly tracked")
            continue
        require(
            meta["generation"] == gen[i] and meta["state"] == phase[i], "closing status"
        )
        require(
            (meta["reviewed"], meta["review_equity"]) == reference[i],
            "closing risk basis",
        )
        if invest and phase[i] != "trading":
            no_outside_cash(observed[i]["statement"], a["statement"])
        if (
            phase[i] == "holding"
            and result["threads"] == 1
            and not result["groups"][a["group"]]["liquidations"]
        ):
            require(
                a["closing_shares"] == observed[i]["shares"]
                and a["trades"] == observed[i]["statement"]["trades"],
                "unresolved holder traded",
            )
        if phase[i] == "vacant":
            absent[i] += result["ticks"] - observed[i]["tick"] - 1
            if not result["groups"][a["group"]]["liquidations"]:
                require(
                    observed[i]["shares"] == a["closing_shares"], "trade while vacant"
                )
        require(meta["vacant"] <= absent[i], "invented vacancy callbacks")
    activity = result["activity"]["ordinary"]
    require(
        activity["vacant"]
        <= sum(absent.values())
        <= activity["vacant"] + activity["skipped"],
        "vacant time",
    )
    require(
        sum(activity[k] for k in ("callbacks", "rested", "vacant", "skipped"))
        == size * result["ticks"],
        "lost account time",
    )
    decisions = activity["active"] + activity["vacant_decisions"]
    require(
        decisions <= activity["planned"] <= decisions + activity["skipped"],
        "decision budget",
    )
    if balances is not None:
        pos = 0
        for t, rows in groupby(balances, key=lambda b: b["tick"]):
            while pos + 1 < len(changes) and changes[pos + 1]["tick"] <= t:
                pos += 1
            snap = changes[pos]
            batch = list(rows)
            require(sum(r["count"] for r in batch) == size, "balance population")
            for key in ("trading", "unwind", "vacant", "holding"):
                target = "unwinding" if key == "unwind" else key
                require(
                    sum(r.get(key, 0) for r in batch) == snap.get(target, 0),
                    "balance timeline",
                )
    return changes


def unwind_orders(result, log, rows):
    """Check each audited sell IOC against its operator's time and inventory."""
    stops = {}
    exits = {}
    for e in log["events"]:
        key = e["account"], e["generation"]
        if e["kind"] == "stop":
            stops[key] = e
        elif e["kind"] == "exit":
            exits[key] = e
    previous = (-1, -1)
    totals = {k: Counter() for k in stops}
    for row in rows:
        account = row["account"]
        key = account, row["generation"]
        require(key in stops, "sale without stop")
        t, s = row["tick"], row["stock"]
        stop = stops[key]
        last = exits[key]["tick"] if key in exits else result["ticks"]
        require(
            previous < (t, account) and stop["tick"] < t < min(last, stop["deadline"]),
            "out-of-window or duplicate sale",
        )
        previous = t, account
        offered, filled, amount, fees = (
            row[k] for k in ("offered", "filled", "turnover_cents", "fees")
        )
        require(
            0 <= s < 5
            and row["limit"] > 0
            and offered > 0
            and 0 <= filled <= offered
            and amount >= filled * row["limit"]
            and fees >= 0
            and (filled or amount == fees == 0),
            "invalid sale receipt",
        )
        c = totals[key]
        c.update(offered=offered, sold=filled, fees=fees)
        c[s] += filled
    # An incomplete unwind can still have receipts waiting for the final
    # decision. Only a completed exit claims lifetime order totals.
    for key, e in exits.items():
        c = totals[key]
        require(
            all(c[k] == e[k] for k in ("offered", "sold", "fees")),
            "sale totals differ from exit",
        )
        if result["threads"] == 1 and not result["groups"][e["group"]]["liquidations"]:
            require(
                all(c[s] == stops[key]["shares"][s] - e["shares"][s] for s in range(5)),
                "sale stock differs from exit",
            )


def samples(result, path, people, balances, log=None):
    """Sampling clocks, group sizes and matched shares, without assuming
    that asynchronous maker notifications have already cleared."""
    cadence = result["balances_every"]
    ticks = result["ticks"]
    expected = list(range(cadence - 1, ticks - 1, cadence)) + [ticks - 1]
    population = Counter(a["group"] for a in people if "policy" in a)
    eligible = {a["group"] for a in people if a["eligible"]}
    changes = iter(e for e in (log or {}).get("events", []) if e["kind"] == "entry")
    event = next(changes, None)
    roles = {a["id"]: a["group"] for a in people if "policy" in a and "id" in a}
    seen = []
    for t, rows in groupby(balances, key=lambda b: b["tick"]):
        seen.append(t)
        batch = list(rows)
        while event and event["tick"] <= t:
            account = event["account"]
            population[roles[account]] -= 1
            roles[account] = event["group"]
            population[roles[account]] += 1
            event = next(changes, None)
        require(
            len(batch) == len(+population)
            and {r["group"]: r["count"] for r in batch} == dict(+population),
            "unbalanced sample cohort",
        )
        for r in batch:
            require(
                r["count"]
                == r["trading"] + r["unwind"] + r["vacant"] + r.get("holding", 0)
                and 0 <= r["fully_reserved"] <= r["count"]
                and r["available"] >= 0,
                "invalid sampled balance",
            )
            require(
                len(r["shares"]) == 5 and min(r["shares"]) >= 0,
                "invalid sampled shares",
            )
            for pairs, rule in zip(r["sets"], path["pairs"], strict=True):
                limit = (
                    min(r["shares"][rule["a"]], r["shares"][rule["b"]])
                    if r["group"] in eligible
                    else 0
                )
                require(0 <= pairs <= limit, "impossible sampled pairs")
    require(seen == expected, "incomplete balance timeline")


def check_funds(folder, result, people):
    f = result["funds"]
    names = f["flow_order"]
    multiple, k = f["multiple"], f["rotation"]
    seats = [a for a in people if a["group"] in FUND_NAMES]
    require(tuple(names) == FUND_NAMES and 0 <= k < 3 and multiple > 0, "fund setup")
    require(
        seats == f["accounts"] and [a["group"] for a in seats] == names[k:] + names[:k],
        "fund seats",
    )
    first = next(a for a in people if "policy" in a)
    board = {}
    for a in seats:
        name = a["group"]
        require(
            a["initial_cash"] == first["initial_cash"] * multiple
            and a["opening_shares"] == [q * multiple for q in first["opening_shares"]],
            "fund endowment",
        )
        require(
            not (
                a["eligible"]
                or a["dividends"]
                or a["passive_dividends"]
                or a.get("rights_open")
                or a.get("rights_close")
                or any(a.get("eligible_ticks", ()))
                or "policy" in a
                or "outside" in a
                or "client_funds" in a
                or a["statement"]["withdrawn"]
                or a["statement"]["deposited"]
            ),
            "fund income or special access",
        )
        complete = (
            a["residual_abs_shares"] == 0
            and a["bad_debt"] == 0
            and result["groups"][name]["liquidations"] == 0
            and result.get("calendar_ticks", result["ticks"]) == result["ticks"]
        )
        board[name] = a["cash_change"] if complete else None
        require(
            a["residual_abs_shares"] == sum(map(abs, a["inventory_change"])),
            "fund residual",
        )
    require(
        Counter(v["group"] for v in f["standings"]) == Counter(names),
        "fund leaderboard",
    )
    valid = sorted([v for v in board.values() if v is not None], reverse=True)
    for row in f["standings"]:
        score = board[row["group"]]
        rank = valid.index(score) + 1 if score is not None else None
        require(
            row["score"] == score
            and row["complete"] == (score is not None)
            and row.get("rank") == rank,
            "fund rank or unsettled score",
        )
    if not result.get("unwind_audit"):
        return
    ledger = read(folder / "fund_days.json")
    require(set(ledger) == set(names), "fund receipts missing")
    period = result["activity"]["settings"]["sessions"]["period"]
    for a in seats:
        days = ledger[a["group"]]
        require(
            len(days) == (result["ticks"] + period - 1) // period
            and all(len(day) == 5 for day in days),
            "fund calendar",
        )
        total = Counter()
        changes = [0] * 5
        for day in days:
            for s, row in enumerate(day):
                total.update(row)
                changes[s] += row["buy_qty"] - row["sell_qty"]
                require(
                    min(row.values()) >= 0
                    and max(row["maker_qty"], row["vs_funds_qty"], row["trades"])
                    <= row["buy_qty"] + row["sell_qty"],
                    "fund volume",
                )
        require(
            changes == a["inventory_change"]
            and total["trades"] == a["trades"]
            and total["fees"] == a["fees"]
            and total["sold"] + total["bought"] == a["notional"]
            and total["sold"]
            - total["bought"]
            - total["fees"]
            + a["statement"]["rebates"]
            == a["cash_change"],
            "fund tape differs from settlement",
        )


def load_run(folder, *, verify=True):
    folder = Path(folder)
    result = read(folder / "summary.json")
    path = read(folder / "regimes.json")
    log = read(folder / "roster.json")
    raw = read(folder / "bars.json")
    bars = raw["bars"]
    require(raw["width"] == 5 and len(bars) == 5, "not a five-stock study")
    people = [
        json.loads(row) for row in (folder / "accounts.jsonl").read_bytes().splitlines()
    ]
    balances = read(folder / "balances.json") if "balances_every" in result else None
    levels, direction = centers(result, path, bars)
    if verify:
        if result["settings"]["five"].get("rights"):
            from dividend_market_check import verify_rights

            verify_rights(folder)
        if result["settings"]["five"].get("reinvestment"):
            from dividend_session_check import verify_capital

            verify_capital(folder, result, people, log)
        if result.get("activity", {}).get("settings", {}).get("sessions"):
            from dividend_session_check import verify_sessions

            verify_sessions(folder, result, raw, people)
        accounts(result, path, people, bars, log)
        if "funds" in result:
            check_funds(folder, result, people)
        if result.get("classic_audit"):
            from dividend_classics import audit_orders, tenures

            audit_orders(folder, tenures(result, people, log["events"]))
        roster(result, log, people, balances)
        if result.get("unwind_audit"):
            unwind_orders(result, log, read(folder / "unwind.json"))
        if balances is not None:
            samples(result, path, people, balances, log)
    return result, path, bars, people, log, levels, direction, balances


if __name__ == "__main__":
    import sys

    for name in sys.argv[1:]:
        print(name, load_run(name)[0]["roster"])
