"""Stock contributions enter custody separately from trades and dividends."""

import unittest

from script.dividend.analysis.cycle_economy import budget
from script.dividend.audit.open_capital import Outside


class OpenFundingTests(unittest.TestCase):
    def setUp(self):
        self.issue = {"tick": 100, "generation": 1, "stock": 0, "price": 12, "qty": 4}
        self.flow = {
            "tick": 700,
            "generation": 1,
            "kind": "average",
            "amount": 20,
            "gain": -20,
            "basis": 1000,
            "free": 10,
        }
        self.ledger = {
            "issued": [4, 0, 0, 0, 0],
            "issue_cost": 48,
            "issue_gain": 8,
            "issues": [self.issue],
            "additions": 20,
            "payouts": 0,
            "transfers": [self.flow],
        }
        self.a = {"id": 0, "policy": {}, "outside": self.ledger}
        self.s = {
            "threads": 1,
            "settings": {
                "five": {
                    "open_capital": {
                        "period": 100,
                        "stock_pct": 100,
                        "investor_pct": 100,
                    },
                    "capital": {"entry_cents": 100},
                }
            },
            "stocks": [{"mark": 14, "issued": v} for v in self.ledger["issued"]],
            "outside": {
                "net_cash": 72,
                "issue_cost": 48,
                "stock_entries": 1,
                "issued": self.ledger["issued"],
                "admissions": 52,
                "additions": 20,
                "payouts": 0,
            },
        }

    def play(self):
        check = Outside(self.s, [self.a])
        check.check(0, {"deposited": 52, "withdrawn": 0}, 100, 1, {"marks": [12] * 5})
        check.check(0, {"deposited": 72, "withdrawn": 0}, 910, 1)
        check.finish()

    def test_a_mixed_endowment_is_counted_once(self):
        self.play()
        self.ledger["issues"].append(self.issue.copy())
        with self.assertRaisesRegex(ValueError, "invalid issuance"):
            self.play()

    def test_unearned_topup_and_wrong_issuance_price_are_rejected(self):
        self.flow["gain"] = -19
        with self.assertRaisesRegex(ValueError, "loss top-up"):
            self.play()
        self.flow["gain"] = -20
        self.issue["price"] = 11
        with self.assertRaisesRegex(ValueError, "issue valuation"):
            self.play()

    def test_no_trade_gain_from_new_shares(self):
        row = {
            **self.a,
            "statement": {"deposited": 72, "withdrawn": 0},
            "cash_change": 72,
            "initial": 1000,
            "marked": 1128,
            "passive": 1000,
            "cash": 1072,
            "fees": 0,
            "dividends": 0,
            "passive_dividends": 0,
            "combo_dividends": 0,
            "bad_debt": 0,
            "excess": 8,
            "residual_mark": 0,
        }
        b = budget(row)
        self.assertEqual(
            (b["trading_gross"], b["issue_gain"], b["investor_gain"]), (0, 8, 8)
        )
