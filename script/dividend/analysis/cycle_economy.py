"""Investor and operator accounts in the long five-stock experiments.

All raw prices, fees, income and capital are integral cents. CSV money columns
are in yuan (unless suffixed _cents). Percentages use 100 for the full amount.
"""

from collections import Counter, defaultdict
from math import ceil
from statistics import median

from script.dividend.audit.cycle import ROLES
from script.dividend.audit.five import require


def pct(a, b):
    return 100 * a / b if b else None


def budget(a):
    """One continuously funded mandate, including every replacement."""
    s = a.get("statement", {})
    capital = s.get("deposited", 0)
    issue_cost = a.get("outside", {}).get("issue_cost", 0)
    issue_gain = a.get("outside", {}).get("issue_gain", 0)
    saved = s.get("withdrawn", 0)
    refund = s.get("rebates", 0)
    earned = a["dividends"] - a["passive_dividends"]
    # gross measures the cash from rebalancing and the end value of the
    # shares bought/sold, not a hypothetical forced liquidation.
    gross = (
        a["cash_change"]
        - capital
        + saved
        - a["dividends"]
        + a["fees"]
        - refund
        - a["bad_debt"]
        + a["residual_mark"]
    )
    net = gross - a["fees"] + refund
    gain = a["marked"] + saved - capital - issue_cost - a["initial"]
    require(
        a["excess"] == net + earned + issue_gain + a["bad_debt"],
        "mandate decomposition",
    )
    require(gain == a["passive"] - a["initial"] + a["excess"], "investor P&L")
    return {
        "capital": capital,
        "issue_cost": issue_cost,
        "issue_gain": issue_gain,
        "saved": saved,
        "refund": refund,
        "initial": a["initial"],
        "equity": a["marked"],
        "cash": a["cash"],
        "cash_change": a["cash_change"],
        "investor_gain": gain,
        "raw_gain": a["marked"] - a["initial"],
        "excess": a["excess"],
        "passive_gain": a["passive"] - a["initial"],
        "paid": a["dividends"],
        "combo": a["combo_dividends"],
        "extra_yield": earned,
        "trading_gross": gross,
        "trading_net": net,
        "fee": a["fees"],
        "net_cost": a["fees"] - refund,
        "bad_debt": a["bad_debt"],
    }


def distribution(values):
    xs = sorted(values)
    total = sum(xs)
    n = len(xs)
    return {
        "gini": (
            sum((2 * i - n - 1) * x for i, x in enumerate(xs, 1)) / (n * total)
            if total and xs[0] >= 0
            else None
        ),
        "top10_pct": pct(sum(xs[-ceil(n / 10) :]), total),
        "top1_pct": pct(sum(xs[-ceil(n / 100) :]), total),
        "p10": xs[int((n - 1) * 0.10)] / 100,
        "p50": median(xs) / 100,
        "p90": xs[int((n - 1) * 0.90)] / 100,
    }


def opening_groups(people, focus):
    """Do not label all prior returns with the name of the final operator."""
    cohorts = defaultdict(list)
    all_net = 0
    for a in people:
        b = budget(a)
        all_net += b["trading_gross"]
        cohorts[a["group"]].append((a, b))
        if "policy" in a:
            cohorts["private" if a["eligible"] else "public"].append((a, b))
            cohorts["ordinary"].append((a, b))
    require(all_net == 0, "trading gross does not net to zero across all seats")
    out = []
    for key, rows in cohorts.items():
        n = len(rows)
        total = {k: sum(v[k] for _, v in rows) for k in rows[0][1]}
        notional = sum(a.get("notional", 0) for a, _ in rows)
        out.append(
            {
                "group": key,
                "n": n,
                **{k: x / n / 100 for k, x in total.items()},
                "median_excess": median(v["excess"] for _, v in rows) / 100,
                "positive_excess_pct": pct(sum(v["excess"] > 0 for _, v in rows), n),
                "positive_gain_pct": pct(
                    sum(v["investor_gain"] > 0 for _, v in rows), n
                ),
                "trades_per_account": sum(a["trades"] for a, _ in rows) / n,
                "notional_per_account": notional / n / 100 if notional else None,
                "gross_bps": 10_000 * total["trading_gross"] / notional
                if notional
                else None,
                "cost_bps": 10_000 * total["net_cost"] / notional if notional else None,
                "focus_net_shares": sum(a["inventory_change"][focus] for a, _ in rows),
                "focus_paid_per_account": (
                    sum(a["dividends_by_stock"][focus] for a, _ in rows) / n / 100
                    if "statement" in rows[0][0]
                    else None
                ),
                **{
                    "wealth_" + k: v
                    for k, v in distribution(a["marked"] for a, _ in rows).items()
                },
                **{
                    "including_saved_" + k: v
                    for k, v in distribution(
                        a["marked"] + b["saved"] for a, b in rows
                    ).items()
                },
                **{
                    "cash_" + k: v
                    for k, v in distribution(a["cash"] for a, _ in rows).items()
                },
            }
        )
    return out


def operator_accounts(result, path, people, log, *, public_tenures=None):
    """Attribute returns and seat-time between real handovers.

    Holding income in a vacancy stays separate. A new hire receives actual
    shares at the observed mark plus cash after subscription. Distributions
    are credited back for returns. Fees and the last still-open book are
    included, with no invented sale, fee, dividend or stock.
    """
    if "capital" not in result["settings"]["five"]:
        return []
    seats = {a["id"]: a for a in people if "policy" in a}
    current = {
        i: (a["group"], 0, a["initial_cash"], a["opening_shares"], a["initial"], {})
        for i, a in seats.items()
    }
    stats = defaultdict(Counter)
    generations = Counter()
    for a in seats.values():
        stats[a["group"]]["open_n"] += 1

    issues = {
        (a["id"], v["tick"]): v
        for a in seats.values()
        for v in a.get("outside", {}).get("issues", [])
    }

    def segment(i, t, cash, shares, equity, marks, s, policy):
        name, begin, cash0, q0, value, before = current[i]
        row = stats[name]
        delta = {k: s[k] - before.get(k, 0) for k in s}
        hold = cash0 + sum(q * p for q, p in zip(q0, marks, strict=True))
        saved = delta["withdrawn"] - delta["deposited"]
        cost = delta["fees"] - delta["rebates"]
        in_kind = issue_mark = 0
        if (issue := issues.get((i, t))) is not None:
            require(name == "vacancy", "new shares entered an active tenure")
            in_kind = issue["price"] * issue["qty"]
            issue_mark = marks[issue["stock"]] * issue["qty"]
        pnl = equity + saved - value - in_kind
        trading = equity + saved - hold - issue_mark - delta["paid"] - delta["bad_debt"]
        if name == "vacancy":
            require(trading == 0 and not delta["trades"], "trading in vacancy")
        elif not result["settings"]["five"].get("open_capital") and (
            not result["settings"]["five"].get("reinvestment") or seats[i]["eligible"]
        ):
            require(delta["deposited"] == 0, "subscription during an active tenure")
        if (
            public_tenures is not None
            and name != "vacancy"
            and seats[i]["policy"]["trading_only"]
        ):
            require(
                not delta["paid"] and not delta["bad_debt"],
                "unexpected income or debt on public desk",
            )
            public_tenures.append(
                {
                    "account": i,
                    "generation": generations[i],
                    "classic_trail": policy.get("classic_trail"),
                    "turtle_reset": policy.get("turtle_reset"),
                    "group": name,
                    "begin": begin,
                    "end": t,
                    "ticks": t - begin,
                    "initial": value,
                    "trades": delta["trades"],
                    "fees": cost,
                    "pnl": pnl,
                    "excess": trading,
                }
            )
        row.update(
            {
                "spells": 1,
                "ticks": t - begin,
                "value_ticks": value * (t - begin),
                "price_pnl": hold - value + issue_mark - in_kind,
                "pnl": pnl,
                "trading_net": trading,
                "gross": trading + cost,
                "net_cost": cost,
                "positive": int(pnl > 0),
                "paid": delta["paid"],
                "trades": delta["trades"],
                "notional": delta["notional"],
                "bad_debt": delta["bad_debt"],
            }
        )

    for e in log["events"]:
        name, i, k, t = (e[x] for x in ("group", "account", "kind", "tick"))
        if "assessment" in e:
            stats[name].update({"assessments": 1, "total_bps": e["assessment"]["bps"]})
        if k not in ("exit", "entry"):
            continue
        require(
            current[i][0] == (name if k == "exit" else "vacancy"), "operator identity"
        )
        segment(
            i,
            t,
            e["cash"],
            e["shares"],
            e["equity"],
            e["marks"],
            e["statement"],
            e,
        )
        stats[name][k] += 1
        if k == "entry" and public_tenures is not None:
            generations[i] = e["generation"]
        current[i] = (
            name if k == "entry" else "vacancy",
            t,
            e["cash"],
            e["shares"],
            e["equity"],
            e["statement"],
        )

    final = [s["mark"] for s in result["stocks"]]
    for i, a in seats.items():
        name = current[i][0]
        stats[name]["close_n"] += 1
        # The manager continues to occupy a desk during liquidation.
        if name != "vacancy" and a["policy"]["tenure"]["state"] == "trading":
            stats[name]["trading_n"] += 1
        segment(
            i,
            result["ticks"],
            a["cash"],
            a["closing_shares"],
            a["marked"],
            final,
            a["statement"],
            a["policy"],
        )
    expected = Counter()
    for a in seats.values():
        b = budget(a)
        expected.update(
            {
                "pnl": b["investor_gain"],
                "net_cost": b["net_cost"],
                "paid": b["paid"],
                "ticks": result["ticks"],
                "trades": a["trades"],
                "notional": a["notional"],
            }
        )
    for key, x in expected.items():
        require(
            sum(r[key] for r in stats.values()) == x, "operator reconciliation " + key
        )

    def outcome(name, v):
        tot = v["ticks"]
        return {
            "role": name,
            **{
                k: v[k]
                for k in (
                    "open_n",
                    "close_n",
                    "trading_n",
                    "entry",
                    "exit",
                    "spells",
                    "ticks",
                    "trades",
                    "assessments",
                )
            },
            "mean_bps": v["total_bps"] / v["assessments"] if v["assessments"] else None,
            "positive_spell_pct": pct(v["positive"], v["spells"]),
            "mean_seats": tot / result["ticks"],
            "exits_per_100k": 100_000 * v["exit"] / tot if tot else None,
            "trading_bps": 10_000 * v["trading_net"] / v["notional"]
            if v["notional"]
            else None,
            "cost_bps": 10_000 * v["net_cost"] / v["notional"]
            if v["notional"]
            else None,
            **{
                k: v[k] / 100
                for k in (
                    "pnl",
                    "price_pnl",
                    "paid",
                    "gross",
                    "trading_net",
                    "net_cost",
                    "notional",
                )
            },
            **{
                k + "_per_1k": v[k] * 10 / tot if tot else None
                for k in (
                    "pnl",
                    "price_pnl",
                    "paid",
                    "gross",
                    "net_cost",
                    "trading_net",
                )
            },
        }

    order = result.get("population", {}).get("role_order", ROLES)
    return [outcome(name, stats[name]) for name in (*order, "vacancy")]


def first_assessments(ticks, hires, events):
    """Compare the first assessment for different draws on the observed vacancies.

    Only draws with completed history and a full 5,000-tick follow-up qualify.
    Use self-normalised weights within the same dividend pool. No attempt is
    made to predict the book, later hiring or equilibrium after a policy change.
    """
    # keys are (account, generation); a second review never replaces the first.
    pending = {
        k: v.copy()
        for k, v in hires.items()
        if v["cutoff"] and v["tick"] + 5000 < ticks
    }
    if not pending:
        return []
    for e in events:
        if "assessment" not in e:
            continue
        v = pending.get((e["account"], e["generation"]))
        if v is None or "done" in v:
            continue
        a = e["assessment"]
        require(
            a["from"] == v["tick"] and e["group"] == v["role"], "new hire assessment"
        )
        v["done"] = True
        require(e["tick"] >= v["tick"], "early assessment")
        if e["tick"] - v["tick"] > 5000:
            continue
        v["outcome"] = {
            "score_bps": a["bps"],
            "gain_pct": 100 * int(a["adjusted"] > a["beginning"]),
            "exit_pct": 100 * int(e["kind"] == "exit"),
        }

    rows = []
    for pool in ("private", "public"):
        for part in ("all", "first_fifth", "later"):
            eligible = [
                v
                for v in pending.values()
                if v["pool"] == pool
                and (
                    part == "all" or (part == "first_fifth") == (v["tick"] * 5 < ticks)
                )
            ]
            if not eligible:
                continue
            seen = [v for v in eligible if "outcome" in v]
            row = {
                "pool": pool,
                "period": part,
                "eligible": len(eligible),
                "observed": len(seen),
                "censored": len(eligible) - len(seen),
            }
            for scheme in ("lottery", "merit"):
                weights = [v[scheme] / v["actual"] for v in seen]
                total = sum(weights)
                row[scheme + "_effective_n"] = (
                    total**2 / sum(w * w for w in weights) if total else None
                )
                for metric in ("score_bps", "gain_pct", "exit_pct"):
                    row[scheme + "_" + metric] = (
                        sum(
                            w * v["outcome"][metric]
                            for w, v in zip(weights, seen, strict=True)
                        )
                        / total
                        if total
                        else None
                    )
            rows.append(row)
    return rows


def hiring(j, people, log):
    """Compare actual hires to an age- and ticket-matched lottery.

    This holds the observed openings fixed. A separately rerun lottery
    market is still needed for the endogenously different exit process.
    """
    from script.dividend.audit.cycle import probabilities

    mode = j["population"].get("succession", "inherit")
    if mode == "inherit":
        return {"hiring": [], "probation": []}
    hires = {}
    prior = Counter(a["group"] for a in people if "policy" in a)
    history = defaultdict(lambda: [0, 0])
    actual = Counter()
    lottery = Counter()
    expected = Counter()
    neutral = Counter()
    after = Counter()
    labels = {a["id"]: a["group"] for a in people}
    for e in log["events"]:
        t, name = e["tick"], e["group"]
        if "assessment" in e:
            score = history[name, t // 5000]
            score[0] += e["assessment"]["bps"]
            score[1] += 1
        if e["kind"] != "entry":
            continue
        public = not people[e["account"]]["eligible"]
        cutoff, p = probabilities(prior, history, t, public, True)
        _, random = probabilities(prior, history, t, public, False)
        key = e["account"], e["generation"]
        require(key not in hires, "repeated entry")
        hires[key] = {
            "tick": t,
            "role": name,
            "pool": "public" if public else "private",
            "cutoff": cutoff,
            "merit": p[name],
            "lottery": random[name],
            "actual": e["draw"]["probability"],
        }
        actual[name] += 1
        labels[e["account"]] = name
        if cutoff:
            after[name] += 1
        ticket = (e["draw"]["ticket"] + 0.5) / 2**32
        for role, v in random.items():
            ticket -= v
            if ticket < 0:
                lottery[role] += 1
                break
        expected.update(p)
        neutral.update(random)
    if mode == "lottery":
        require(actual == lottery, "lottery ticket reproduction")
    # Last assignment, even for vacant accounts. closing_roles joins the tenure ledger.
    end = Counter(labels[i] for i, a in enumerate(people) if "policy" in a)
    require(sum(lottery.values()) == j["roster"]["entries"], "lost lottery draw")
    counts = [
        {
            "role": name,
            "initial": prior[name],
            "closing": end[name],
            "hires": actual[name],
            "hires_after_first_block": after[name],
            "lottery_same_tickets": lottery[name],
            "vs_tickets": actual[name] - lottery[name],
            "merit_expected": expected[name],
            "neutral_expected": neutral[name],
            "merit_lift": expected[name] - neutral[name],
        }
        for name in j["population"].get("role_order", ROLES)
    ]
    return {
        "hiring": counts,
        "probation": first_assessments(j["ticks"], hires, log["events"]),
    }


def closing_roles(table):
    """Join hiring decisions with the actual occupied desks at the close.

    The ledger tracks the most recent assignment even while a desk is empty.
    Tenure events provide the count of managers who have not formally left.
    """
    if not table["hiring"]:
        return []
    seats = {r["role"]: r for r in table["operators"]}
    out = []
    for row in table["hiring"]:
        name = row["role"]
        role = seats.get(name, {})
        assigned = row["closing"]
        closing = role.get("close_n", 0)
        trading = role.get("trading_n", 0)
        require(
            row["initial"] == role.get("open_n", 0)
            and row["hires"] == role.get("entry", 0)
            and closing == row["initial"] + row["hires"] - role.get("exit", 0)
            and assigned >= closing >= trading >= 0,
            f"unmatched closing role {name}",
        )
        out.append(
            {
                **row,
                "last_assigned": assigned,
                "vacant": assigned - closing,
                "closing": closing,
                "trading": trading,
            }
        )
    require(
        sum(r["vacant"] for r in out) == seats.get("vacancy", {}).get("close_n", 0)
        and sum(r["last_assigned"] for r in out) == sum(r["initial"] for r in out),
        "unmatched closing vacancies",
    )
    return out


def financing(j, people):
    """Track repeated subscriptions and adjusted returns, without survivorship filtering.

    Group by realized number of replacements, not by which strategy happened
    to hold the mandate at the end. These cohorts are outcomes of the run.
    """
    rows = defaultdict(list)
    for a in people:
        if "policy" not in a:
            continue
        entries = a["policy"]["tenure"]["generation"]
        label = str(entries) if entries < 2 else "2-4" if entries < 5 else "5+"
        rows["private" if a["eligible"] else "public", label].append(
            (entries, budget(a))
        )
    result = []
    for (pool, band), cohort in sorted(rows.items()):
        n = len(cohort)
        entries = sum(c for c, b in cohort)
        amounts = {k: sum(b[k] for _, b in cohort) for k in cohort[0][1]}
        result.append(
            {
                "pool": pool,
                "entries_per_seat": band,
                "n": n,
                "entries": entries,
                "subscriptions": amounts["capital"] / 100,
                "withdrawals": amounts["saved"] / 100,
                "dividends": amounts["paid"] / 100,
                "end_cash": amounts["cash"] / 100,
                "max_entries": max(c for c, _ in cohort),
                "mean_gain": amounts["investor_gain"] / 100 / n,
                "median_gain": median(b["investor_gain"] for _, b in cohort) / 100,
                "mean_raw_gain": amounts["raw_gain"] / 100 / n,
                "mean_excess": amounts["excess"] / 100 / n,
                "gain_positive_pct": pct(
                    sum(b["investor_gain"] > 0 for _, b in cohort), n
                ),
                "excess_positive_pct": pct(sum(b["excess"] > 0 for _, b in cohort), n),
            }
        )
    require(
        sum(r["entries"] for r in result) == j["roster"]["entries"],
        "subscription cohort count",
    )
    require(
        sum(r["n"] for r in result) == j["roster"]["initial"],
        "subscription cohort size",
    )
    return result
