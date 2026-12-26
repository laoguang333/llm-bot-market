"""Receipt and ranking edge cases for the five-stock fund desks."""

import copy
import unittest

from dividend_five_check import FUND_NAMES, check_funds
from dividend_funds import performance


class FundCup(unittest.TestCase):
    def test_closed_basket_counts_fees_and_open_inventory_only_once(self):
        def trade(qty, amount):
            return {
                "buy_qty": max(qty, 0),
                "sell_qty": max(-qty, 0),
                "bought": max(amount, 0),
                "sold": max(-amount, 0),
                "maker_qty": 0,
                "vs_funds_qty": 0,
                "fees": abs(qty),
            }

        a = {
            "group": "fund_tide",
            "initial": 3000,
            "marked": 3026,
            "inventory_change": [0, 0],
            "opening_shares": [10, 10],
            "excess": 26,
        }
        receipts = [[trade(2, 200), trade(-2, -200)], [trade(-2, -220), trade(2, 190)]]
        result = performance(a, receipts, [[100, 100], [95, 110], [400, 5]], 50)
        self.assertEqual(result["pnl"], [0, -32, 26])
        self.assertEqual(result["stocks"][-1], [16, 6])
        self.assertEqual(result["position"], [[0, 0], [2, -2], [0, 0]])
        self.assertEqual(result["fees"], 8)
        receipts[1][1]["bought"] += 1
        with self.assertRaisesRegex(ValueError, "unreconciled"):
            performance(a, receipts, [[100, 100], [95, 110], [400, 5]], 50)

    def test_unfinished_position_cannot_win_and_ties_share_first(self):
        names = list(FUND_NAMES)
        people = [
            {
                "group": "public",
                "initial_cash": 500,
                "opening_shares": [2] * 5,
                "policy": {},
            }
        ]
        for i, name in enumerate(names):
            people.append(
                {
                    "group": name,
                    "initial_cash": 15000,
                    "opening_shares": [60] * 5,
                    "eligible": False,
                    "dividends": 0,
                    "passive_dividends": 0,
                    "statement": {"withdrawn": 0, "deposited": 0},
                    "cash_change": 10000 if i == 0 else -10,
                    "residual_abs_shares": int(i == 0),
                    "inventory_change": [-int(i == 0), 0, 0, 0, 0],
                    "bad_debt": 0,
                }
            )
        board = [
            {"group": name, "rank": 1, "complete": True, "score": -10}
            for name in names[1:]
        ]
        board.append({"group": names[0], "complete": False, "score": None})
        summary = {
            "groups": {name: {"liquidations": 0} for name in names},
            "ticks": 6000,
            "funds": {
                "flow_order": names,
                "accounts": people[1:],
                "rotation": 0,
                "multiple": 30,
                "standings": board,
            },
        }
        check_funds(None, summary, people)
        tampered = copy.deepcopy(summary)
        tampered["funds"]["standings"][-1].update(rank=1, complete=True, score=10000)
        with self.assertRaisesRegex(ValueError, "unsettled"):
            check_funds(None, tampered, people)
        people[2]["rights_open"] = 1
        with self.assertRaisesRegex(ValueError, "access"):
            check_funds(None, summary, people)
