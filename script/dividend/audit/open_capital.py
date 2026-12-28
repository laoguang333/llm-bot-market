"""Reconcile personal cash flows and in-kind share issues, offline only."""

from collections import Counter

from script.dividend.audit.five import require


class Outside:
    def __init__(self, result, people):
        self.result = result
        self.rules = result["settings"]["five"]["open_capital"]
        self.ticket = result["settings"]["five"]["capital"]["entry_cents"]
        self.people = people
        self.issues = {}
        self.cash = {}
        self.positions = {}
        self.issued = [0] * 5
        self.net = Counter()
        self.generation = Counter()
        self.deposits = Counter()
        self.withdrawals = Counter()
        self.last = Counter()
        self.choice = {}
        self.price = [row["mark"] for row in result["stocks"]]
        self.cost = self.extras = self.count = 0
        for a in people:
            require(
                ("policy" in a) == ("outside" in a),
                "unfunded or non-trader outside account",
            )
            if "outside" not in a:
                continue
            i = a["id"]
            ledger = a["outside"]
            self.cash[i] = iter(ledger["transfers"])
            self.positions[i] = next(self.cash[i], None)
            cost = 0
            issued = [0] * 5
            for v in ledger["issues"]:
                g, s, q, p = (v[k] for k in ("generation", "stock", "qty", "price"))
                require(
                    self.rules["stock_pct"] > 0
                    and g > 0
                    and (i, g) not in self.issues
                    and 0 <= s < 5
                    and p > 0
                    and 0 < q == min(60, self.ticket // 2 // p),
                    "invalid issuance",
                )
                self.issues[i, g] = v
                cost += q * p
                issued[s] += q
                self.issued[s] += q
                self.count += 1
            self.cost += cost
            require(
                ledger["issue_cost"] == cost
                and ledger["issued"] == issued
                and ledger["issue_gain"]
                == sum(p * q for p, q in zip(self.price, issued, strict=True)) - cost,
                "issue valuation",
            )

    def check(self, i, statement, tick, generation, entry=None):
        if i not in self.cash:
            require(
                not statement["deposited"] and not statement["withdrawn"],
                "flow to privileged account",
            )
            return
        while (v := self.positions[i]) and v["tick"] <= tick:
            t, g, kind, amount, gain, basis, free = (
                v[k]
                for k in (
                    "tick",
                    "generation",
                    "kind",
                    "amount",
                    "gain",
                    "basis",
                    "free",
                )
            )
            require(
                self.rules["investor_pct"] > 0
                and g == self.generation[i]
                and t >= self.last[i] + 5 * self.rules["period"]
                and free >= 0
                and kind == self.choice.setdefault((i, g), kind),
                "investor timing or behavior",
            )
            self.last[i] = t
            hurdle = max(1, basis // 50)
            net = self.net[i, g]
            if kind == "follow":
                require(
                    gain >= hurdle
                    and amount == min(self.ticket // 10, self.ticket // 2 - net) > 0,
                    "chase budget",
                )
            elif kind == "average":
                require(
                    gain <= -hurdle and net == 0 and amount == self.ticket // 5 > 0,
                    "loss top-up",
                )
            else:
                require(
                    kind == "spend"
                    and gain >= hurdle
                    and -amount
                    == min(gain // 4 + net, free // 2, self.ticket // 5)
                    > 0,
                    "profit withdrawal",
                )
            self.net[i, g] += amount
            self.deposits[i] += max(0, amount)
            self.extras += max(0, amount)
            self.withdrawals[i] += max(0, -amount)
            self.positions[i] = next(self.cash[i], None)
        issue = None
        if entry:
            self.generation[i] += 1
            self.last[i] = tick
            issue = self.issues.pop((i, generation), None)
            cost = 0
            if issue:
                s = issue["stock"]
                require(
                    issue["tick"] == tick
                    and (
                        self.result["threads"] != 1
                        or entry["marks"][s] == issue["price"]
                    ),
                    "issue time or mark",
                )
                cost = issue["price"] * issue["qty"]
            self.deposits[i] += self.ticket - cost
        require(
            generation == self.generation[i]
            and self.deposits[i] == statement["deposited"]
            and self.withdrawals[i] == statement["withdrawn"],
            "outside cash mismatch",
        )
        return issue

    def finish(self):
        require(
            not self.issues and not any(self.positions.values()),
            "unassigned outside event",
        )
        for i in self.cash:
            ledger = self.people[i]["outside"]
            require(
                ledger["payouts"] == self.withdrawals[i]
                and ledger["additions"]
                == self.deposits[i]
                - self.ticket * self.generation[i]
                + ledger["issue_cost"],
                "owner closing cash",
            )
        require(
            [row["issued"] for row in self.result["stocks"]] == self.issued,
            "outstanding new shares",
        )
        require(
            self.result["outside"]
            == {
                "admissions": sum(self.deposits.values()) - self.extras,
                "additions": self.extras,
                "payouts": sum(self.withdrawals.values()),
                "stock_entries": self.count,
                "issue_cost": self.cost,
                "issued": self.issued,
                "net_cash": sum(self.deposits.values())
                - sum(self.withdrawals.values()),
            },
            "outside totals",
        )
