"""Offline replay of succession, investor transfers and live strategy attribution."""

from collections import Counter, defaultdict
from math import exp, isclose

from script.dividend.audit.five import div0, require

ROLES = [
    "carry",
    "rotation",
    "discount",
    "shield",
    "trend",
    "fade",
    "spread",
    "flow",
    "maker",
]
CLASSIC_ROLES = ["turtle", "sma", "bollinger", "pairs"]


def probabilities(prior, history, tick, public, merit):
    end = max(tick - 64, 0) // 5000
    base, weighted = {}, {}
    for name in ROLES[4:] + CLASSIC_ROLES if public else ROLES[:4]:
        if not prior.get(name):
            continue
        base[name] = prior[name]
        total, count = 0, 0
        if merit:
            for block in range(max(0, end - 2), end):
                s, n = history.get((name, block), (0, 0))
                total += s
                count += n
        mean = total / (40 + count)
        weighted[name] = base[name] * exp(min(2, max(-2, mean / 40)))
    return end * 5000, {
        name: 0.2 * base[name] / sum(base.values())
        + 0.8 * weighted[name] / sum(weighted.values())
        for name in weighted
    }


def verify_choice(draw, actual, prior, history, tick, public, merit):
    cutoff, probs = probabilities(prior, history, tick, public, merit)
    require(draw["cutoff"] == cutoff, "use of unfinished assessment blocks")
    require(0 <= draw["ticket"] < 2**32, "recruitment ticket")
    ticket = (draw["ticket"] + 0.5) / 2**32
    for name, p in probs.items():
        ticket -= p
        if ticket < 0:
            require(
                name == actual
                and isclose(p, draw["probability"], rel_tol=1e-12, abs_tol=1e-12),
                "recruitment probability",
            )
            return
    raise ValueError("empty recruitment pool")


def check_statements(result, log, people):
    """A change of manager moves custody, never volume, between strategies."""
    config = result["settings"]["five"]["capital"]
    recycling = result["settings"]["five"].get("reinvestment")
    order = result["population"]["role_order"]
    mode = result["population"]["succession"]
    expected = (
        ROLES + CLASSIC_ROLES if result["population"].get("classic_pct") else ROLES
    )
    require(order == expected and log is not None, "capital study requires roster")
    require(mode in {"inherit", "lottery", "merit"}, "recruitment mode")
    outside = None
    if result["settings"]["five"].get("open_capital"):
        from script.dividend.audit.open_capital import Outside

        outside = Outside(result, people)
    prior = Counter(a["group"] for a in people if "policy" in a)
    retired = set(result["population"].get("retired_roles", []))
    pool = result["settings"].get("pool") or {}
    require(
        retired == ({"shield"} if pool.get("retire_shield") else set()),
        "retired roles disagree with pool",
    )
    require(
        retired <= set(order) and retired.isdisjoint(prior), "retired opening strategy"
    )
    history = defaultdict(lambda: [0, 0])
    statements = {}
    roles = {a["id"]: a["group"] for a in people if "policy" in a}
    bases = {
        i: (
            0,
            people[i]["initial"],
            people[i]["initial_cash"],
            people[i]["opening_shares"],
            0,
        )
        for i in roles
    }
    entry_out = Counter()
    net = [[0] * len(order) for _ in range(5)]

    def transfer(group, shares, sign):
        for stock, q in enumerate(shares):
            net[stock][order.index(group)] += q * sign

    for i, role in roles.items():
        transfer(role, people[i]["opening_shares"], -1)

    def check(i, s, generation, tick, entry=None):
        desk = people[i]
        client = desk.get("client_funds", {}) if recycling else {}
        issue = None
        if outside:
            issue = outside.check(i, s, tick, generation, entry)
        else:
            principal = s["deposited"] - generation * config["entry_cents"]
            require(0 <= principal <= client.get("subscribed", 0), "subscription")
            if not desk["eligible"]:
                require(s["withdrawn"] <= principal, "return above client capital")
        require(s["rebates"] == config["refund_pct"] * s["fees"] // 100, "fee rebate")
        if not outside and (
            not config["withdraw_pct"] or (not desk["eligible"] and not client)
        ):
            require(s["withdrawn"] == 0, "unearned distribution")
        prev = statements.get(i, {})
        for k in (
            "withdrawn",
            "deposited",
            "fees",
            "rebates",
            "trades",
            "bad_debt",
            "notional",
        ):
            require(s[k] >= prev.get(k, 0), "decreasing statement " + k)
        if not people[i]["eligible"]:
            require(not s["paid"] and not s["combo"], "unearned income in statement")
        statements[i] = s
        return issue

    for e in log["events"]:
        i, t, k, name = (e[x] for x in ("account", "tick", "kind", "group"))
        s = e["statement"]
        marks = e["marks"]
        require(
            i in roles
            and name in order
            and name not in retired
            and (order.index(name) < 4) == people[i]["eligible"],
            "qualification change",
        )
        require(len(marks) == 5 and min(marks) > 0, "invalid event marks")
        require(
            e["cash"] + sum(q * p for q, p in zip(e["shares"], marks, strict=True))
            == e["equity"],
            "bad handover mark",
        )
        issue = check(i, s, e["generation"], t, e if k == "entry" else None)
        if k == "entry":
            entry_out[i] = s["withdrawn"]
            if mode != "inherit":
                verify_choice(
                    e["draw"],
                    name,
                    prior,
                    history,
                    t,
                    not people[i]["eligible"],
                    mode == "merit",
                )
            transfer(roles[i], e["shares"], 1)
            if issue:
                net[issue["stock"]][order.index(roles[i])] -= issue["qty"]
            transfer(name, e["shares"], -1)
            roles[i] = name
        require(
            name == roles[i] and e["entry_withdrawn"] == entry_out[i], "entry basis"
        )
        require(
            ("draw" in e) == (mode != "inherit" and k == "entry"), "unexpected draw"
        )
        require(("assessment" in e) == (k in ("review", "exit")), "assessment timing")
        if k in ("review", "exit"):
            start, opening, cash, shares, prior_net = bases[i]
            ref = cash + sum(q * p for q, p in zip(shares, marks, strict=True))
            adjusted = e["equity"] + s["withdrawn"] - s["deposited"] - prior_net
            raw = div0(
                (2 * adjusted - opening - ref) * 10_000_000,
                2 * max(1, opening) * max(300, t - start),
            )
            score = min(500, max(-500, raw))
            require(
                e["assessment"]
                == dict(
                    beginning=opening,
                    reference=ref,
                    adjusted=adjusted,
                    bps=score,
                    **{"from": start},
                ),
                "assessment score",
            )
            row = history[name, t // 5000]
            row[0] += score
            row[1] += 1
        if k in ("review", "entry"):
            bases[i] = (
                t,
                e["equity"],
                e["cash"],
                e["shares"],
                s["withdrawn"] - s["deposited"],
            )

    transfers = refunds = 0
    for a in people:
        i, s = a["id"], a["statement"]
        generation = 0
        if "policy" in a:
            require(
                a["policy"]["style"] == roles[i]
                and a["policy"].get("opening_style", a["group"]) == a["group"],
                "role at close",
            )
            transfer(roles[i], a["closing_shares"], 1)
            generation = a["policy"]["tenure"]["generation"]
            require(s["notional"] == a["notional"], "notional")
        check(i, s, generation, result["ticks"] - 1)
        require(
            s["paid"] == a["dividends"]
            and s["combo"] == a["combo_dividends"]
            and s["fees"] == a["fees"]
            and s["trades"] == a["trades"]
            and s["bad_debt"] == a["bad_debt"],
            "closing statement",
        )
        require(
            sum(a["dividends_by_stock"]) == a["stock_dividends"], "stock payment ledger"
        )
        require(
            a["adjusted"]
            == a["marked"]
            + s["withdrawn"]
            - s["deposited"]
            - a.get("outside", {}).get("issue_cost", 0),
            "adjusted wealth",
        )
        transfers += s["deposited"] - s["withdrawn"]
        refunds += s["rebates"]
    if outside:
        outside.finish()
    require(
        sum(a["statement"]["deposited"] for a in people)
        == config["entry_cents"] * result["roster"]["entries"]
        + (result["client_funds"]["subscribed"] if recycling else 0)
        + (outside.extras - outside.cost if outside else 0),
        "total subscriptions",
    )
    return net, transfers, refunds
