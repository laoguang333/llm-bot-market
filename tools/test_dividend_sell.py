"""Synthetic checks for the V4 intervention study. No match needed."""

import unittest

import numpy as np

if __package__:
    from . import dividend_sell_results as results
else:
    import dividend_sell_results as results


class SellStudyTests(unittest.TestCase):
    def test_single_lower_last_trade_is_not_a_failed_breakout(self):
        prices = np.full(64, 107)
        prices[31] = 91
        r = results.outcome(prices, 105, 100)
        self.assertFalse(r["held"])
        prices[16:32] = 103
        r = results.outcome(prices, 105, 100)
        self.assertTrue(r["held"])
        self.assertFalse(r["stopped"])
        self.assertTrue(r["back_above"])
        prices[16:32] = 100
        self.assertTrue(results.outcome(prices, 105, 100)["stopped"])

    def test_identical_execution_cannot_supply_three_distinct_wins(self):
        rows = [
            {
                "at": 9,
                "window": 40,
                "style": "ceiling",
                "cap": 40,
                "cover": True,
                "lag": k,
                "stock": 0,
                "held": True,
                "stopped": False,
                "no_cross": True,
                "cost": -1,
                "marked": 400,
                "sold": 40,
                "end": 1000,
                "kind": 4,
                "back_above": True,
                "distinct": ((8, 1000, -40, 40, 1),),
            }
            for k in range(5)
        ]
        result = results.clusters(rows)[0]
        self.assertTrue(result["passed"])
        self.assertFalse(result["diverse"])
        for k in range(3):
            rows[k]["distinct"] = ((k + 1, 1000, -40, 40, 1),)
        self.assertTrue(results.clusters(rows)[0]["diverse"])

    def test_lower_isolated_success_and_one_share_are_not_thresholds(self):
        rows = [
            {"cap": qty, "diverse": ok}
            for qty, ok in [(1, True), (10, True), (20, False), (40, True), (80, True)]
        ]
        self.assertEqual(results.threshold(rows)["cap"], 40)
        rows[-1]["diverse"] = False
        self.assertIsNone(results.threshold(rows))
        self.assertIsNone(results.threshold(rows[:1]))

    def test_cash_limit_uses_confirmation_and_not_the_winning_fill(self):
        cases = [{"at": 42, "price": 2500}]
        cells = [
            {
                "at": 42,
                "window": 80,
                "style": style,
                "cap": q,
                "diverse": q == 200,
                "stopped": 4,
                "no_cross": 3,
                "sold": 199,
                "value": 4975,
                "cost": 99,
            }
            for q in [200, 400, 800]
            for style in ["early", "even"]
        ]
        # At 25.00 per share the exact 10,000 limit admits 400 but not
        # 800 shares, even if both actually traded only 199.
        for cell in cells:
            cell["cost"] = cell["cap"] // 10
        out = results.cash_limits(cases, cells)
        self.assertEqual(out[0]["median_cost_yuan"], 40)
        self.assertEqual(out[0]["repeat"], 0)
        self.assertEqual(out[0]["below_confirmation"], 1)
        self.assertEqual(out[0]["never_above"], 0)
        self.assertEqual(out[1]["median_cost_yuan"], 80)

    def test_two_desks_may_not_offset_each_others_inventory_shortfall(self):
        row = {
            "plan": {"style": "even", "cover": True, "cap": 60},
            "sold": 40,
            "bought": 40,
            "cash_change": -300,
            "positions": [[18, 18, -100], [22, 22, -200]],
        }
        results.verify_positions(row, 2)
        row["positions"] = [[18, 19, -100], [22, 21, -200]]
        with self.assertRaises(ValueError):
            results.verify_positions(row, 2)
        row["positions"] = [[18, 18, -100], [22, 22, -100]]
        with self.assertRaises(ValueError):
            results.verify_positions(row, 2)

    def test_partial_cover_has_no_closed_profit_and_must_match_before_extension(self):
        bars = np.zeros((64, 12), dtype=int)
        bars[:, :5] = [1000, 1000, 1000, 1000, 15]
        bars[:, 11] = 15000
        bars[0, 8] = -10
        bars[32, 8] = 8
        raw = {
            "case": {"at": 4, "price": 1000, "high": 1020, "stock": 1},
            "plan": {"style": "early", "cap": 10, "lag": 0, "cover": True},
            "sold": 10,
            "bought": 8,
            "proceeds": 10000,
            "spent": 8080,
            "fees": 18,
            "cash_change": 1902,
            "passive": 0,
            "direct": [0, 0, 0],
            "fills": [[1, 1000, -10, 10, 0], [161, 1010, 8, 8, 0]],
            "bars": bars.tolist(),
        }
        r = results.summarize(raw, 40)
        self.assertIsNone(r["cost"])
        self.assertTrue(r["incomplete"])
        raw["fills"].append([241, 1030, 2, 2, 0])
        raw["bars"][48][8] = 2
        raw.update(bought=10, spent=10140, fees=20, cash_change=-160)
        follow = results.summarize(raw, 40, deadline=560)
        self.assertAlmostEqual(follow["cost"], 1.60)
        self.assertEqual(r["same_prefix"], follow["same_prefix"])
        results.add_completion([r], [follow])
        self.assertAlmostEqual(r["cost"], 1.60)
        self.assertEqual(r["bought"], 8)
        self.assertEqual(r["finish"], 241)
        raw["bars"][47][0] += 1
        self.assertNotEqual(results.digest_prefix(raw), r["same_prefix"])


if __name__ == "__main__":
    unittest.main()
