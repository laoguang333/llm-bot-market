"""Trading-only tenure accounting and classic order diagnostics."""

import unittest
from pathlib import Path
from unittest.mock import patch

from script.dividend.analysis.classics import audit_orders, by_style, tenures


def statement(deposited, withdrawn, fees, trades):
    return {
        "paid": 0,
        "combo": 0,
        "bad_debt": 0,
        "deposited": deposited,
        "withdrawn": withdrawn,
        "fees": fees,
        "rebates": 0,
        "trades": trades,
        "notional": trades * 100,
    }


class DailyStrategies(unittest.TestCase):
    def test_handover_is_not_a_fill_or_a_gain(self):
        # Manager one: 10 shares at 100, 100 cash, loses 10 versus holding.
        # Manager two receives 2 shares in kind and 100 cash. Withdraws 30.
        summary = {
            "ticks": 100,
            "stocks": [{"mark": 120}],
            "settings": {"five": {"capital": {}, "open_capital": {"period": 10}}},
        }
        people = [
            {
                "id": 4,
                "initial": 1100,
                "initial_cash": 100,
                "opening_shares": [10],
                "group": "turtle",
                "marked": 1620,
                "fees": 7,
                "trades": 3,
                "bad_debt": 0,
                "notional": 300,
                "cash": 180,
                "cash_change": 80,
                "closing_shares": [12],
                "eligible": False,
                "dividends": 0,
                "combo_dividends": 0,
                "passive_dividends": 0,
                "excess": 10,
                "residual_mark": 0,
                "passive": 1300,
                "outside": {
                    "issue_cost": 220,
                    "issue_gain": 20,
                    "issues": [{"price": 110, "qty": 2, "stock": 0, "tick": 50}],
                },
                "statement": statement(120, 30, 7, 3),
                "policy": {
                    "trading_only": True,
                    "style": "sma",
                    "classic_trail": False,
                    "tenure": {"generation": 1, "state": "trading"},
                },
            }
        ]
        events = [
            {
                "kind": "exit",
                "account": 4,
                "generation": 0,
                "group": "turtle",
                "classic_trail": True,
                "tick": 40,
                "marks": [110],
                "equity": 1210,
                "shares": [10],
                "cash": 110,
                "statement": statement(20, 0, 4, 2),
            },
            {
                "kind": "entry",
                "account": 4,
                "generation": 1,
                "group": "sma",
                "tick": 50,
                "marks": [110],
                "cash": 210,
                "shares": [12],
                "equity": 1530,
                "statement": statement(120, 0, 4, 2),
            },
        ]
        rows = tenures(summary, people, events)
        self.assertEqual([r["ticks"] for r in rows], [40, 50])
        self.assertEqual(
            [r["group"] for r in by_style(rows, split=True)],
            ["turtle_trail", "sma_base"],
        )
        self.assertEqual([r["excess"] for r in rows], [-10, 0])
        self.assertEqual([r["pnl"] for r in rows], [90, 120])
        self.assertEqual([r["fees"] for r in rows], [4, 3])
        self.assertEqual([r["trades"] for r in rows], [2, 1])
        people[0]["policy"]["tenure"]["state"] = "vacant"
        people[0].update(
            {
                "statement": events[0]["statement"],
                "outside": {},
                "cash": 110,
                "cash_change": 10,
                "closing_shares": [10],
                "marked": 1310,
                "excess": -10,
                "fees": 4,
                "trades": 2,
                "notional": 200,
            }
        )
        self.assertEqual(tenures(summary, people, events[:1]), rows[:1])

    def test_no_trade_tenure_stays_in_denominator(self):
        a = {
            "group": "turtle",
            "ticks": 1000,
            "trades": 1,
            "initial": 10000,
            "fees": 2,
            "excess": -6,
            "pnl": 10,
        }
        b = {**a, "trades": 0, "fees": 0, "excess": 0}
        reset = dict(a, classic_trail=True, turtle_reset=True)
        self.assertEqual(next(by_style([reset], split=True))["group"], "turtle_reset")
        self.assertEqual(next(by_style([reset]))["group"], "turtle")
        stats = next(by_style([a, b]))
        self.assertEqual(stats["active"], 1)
        self.assertEqual(stats["tenures"], 2)
        self.assertEqual(stats["mean_excess"], -0.03)
        self.assertEqual(stats["after_fee_bps_1000"], -3)

    def test_pair_purchase_cannot_spend_unfilled_shares_or_fees(self):
        row = {
            "account": 10,
            "generation": 1,
            "group": "pairs",
            "begin": 1,
            "end": 4000,
        }
        sale = {
            **row,
            "tick": 2550,
            "stock": 2,
            "reason": "rotate_out",
            "limit": 100,
            "submitted": 8,
            "filled": 2,
            "notional": 200,
            "fees": 2,
        }
        buy = {
            **sale,
            "tick": 2551,
            "stock": 0,
            "reason": "rotate_in",
            "limit": 99,
            "notional": 198,
        }
        with (
            patch("script.dividend.analysis.classics.read", side_effect=[{"period": 100}, [sale, buy]]),
            self.assertRaisesRegex(ValueError, "unfilled sale"),
        ):
            audit_orders(Path("."), [row])
        buy.update(notional=196)
        with patch(
            "script.dividend.analysis.classics.read", side_effect=[{"period": 100}, [sale, buy]]
        ):
            self.assertEqual(
                audit_orders(Path("."), [row])["pairs"]["filled_shares"]["rotate_in"], 2
            )

    def test_reentry_starts_after_last_real_sale_and_counts_only_first_order(self):
        row = {
            "account": 8,
            "generation": 0,
            "group": "turtle",
            "begin": 0,
            "end": 5000,
            "classic_trail": True,
        }

        def order(tick, reason, price, qty=1):
            return {
                **row,
                "tick": tick,
                "stock": 3,
                "reason": reason,
                "limit": price,
                "submitted": 4,
                "filled": qty,
                "notional": price * qty,
                "fees": qty,
            }

        orders = [
            order(2300, "enter", 80, 4),
            order(2400, "trail", 97),
            order(2500, "trail", 101, 3),
            order(2501, "enter", 98, 0),
            order(3000, "enter", 110),
            order(3001, "enter", 109),
        ]

        def stats():
            with patch("script.dividend.analysis.classics.read", side_effect=[{"period": 100}, orders]):
                return audit_orders(Path("."), [row], split=True)["turtle_trail"]

        self.assertEqual(stats()["reentries_5d"], 1)
        self.assertEqual(stats()["reentries_higher_5d"], 1)
        self.assertAlmostEqual(stats()["median_reentry_change_pct"], 10)
        orders[4]["tick"] = 2599
        with self.assertRaisesRegex(ValueError, "sale day"):
            stats()
        orders[4]["tick"] = 3100
        orders[5]["tick"] = 3101
        self.assertEqual(stats()["reentries_5d"], 0)

    def test_warmup_and_sales_are_per_tenure(self):
        row = {
            "account": 10,
            "generation": 1,
            "group": "turtle",
            "begin": 1,
            "end": 4000,
        }
        sale = {
            **row,
            "tick": 2550,
            "stock": 2,
            "reason": "stop",
            "limit": 100,
            "submitted": 8,
            "filled": 2,
            "notional": 200,
            "fees": 2,
        }
        with (
            patch(
                "script.dividend.analysis.classics.read",
                side_effect=[{"period": 100}, [{**sale, "reason": "trail"}]],
            ),
            self.assertRaisesRegex(ValueError, "order reason"),
        ):
            audit_orders(Path("."), [row])
        for tick, message in [(1599, "signal window"), (2550, "actual tactical fills")]:
            with (
                patch(
                    "script.dividend.analysis.classics.read",
                    side_effect=[{"period": 100}, [{**sale, "tick": tick}]],
                ),
                self.assertRaisesRegex(ValueError, message),
            ):
                audit_orders(Path("."), [row])
