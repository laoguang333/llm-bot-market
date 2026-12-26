"""Synthetic tests for signed fills, quote pressure and counterfactual timing."""
import unittest

import numpy as np

if __package__:
    from .dividend_formation import intervals, peak_history, quote_context, role_flow, rotation_cases
    from .dividend_formation_branches import check_prefix, compare
    from .dividend_liquidity import EVENT, aggregate, reconcile
else:
    from dividend_formation import intervals, peak_history, quote_context, role_flow, rotation_cases
    from dividend_formation_branches import check_prefix, compare
    from dividend_liquidity import EVENT, aggregate, reconcile


class LiquidityTests(unittest.TestCase):
    def test_signed_receipts_replacement_and_empty_quotes_across_chunks(self):
        # Resting ask hit by 2 shares, new occupant of the same account
        # later sells 5 into a bid. An empty side never counts as a price jump.
        book = np.array([
            (1, 0, -2, 102, 0, 102, 0, 0, 0),
            (1, 1, -3, 104, 102, 102, 0, 0, 0),
            (2, 2, -2, 102, 102, 104, 0, 0, 3),
            (2, 1, 5, 98, 0, 98, 0, 0, 0),
            (3, 2, 4, 99, 98, 99, 0, 0, 0),
            (4, 2, 4, 99, 99, 98, 1, 0, 1),
            (5, 0, 5, 98, 98, 0, 0, 0, 3),
            (6, 1, -3, 104, 104, 0, 5, 0, 2),
        ], dtype=EVENT)
        lut = np.tile(np.arange(3), (10, 1))
        lut[5:, 0] = 2
        data, actual = aggregate(book, np.array([0, 1]), lut, 3, chunk=2)
        expected = np.array([[1, 2, 204, -2, 0, 2], [1, 5, 490, 0, 5, -5]])
        reconcile(data, actual, expected)
        for key, bar, role, amount in [
            ("buy", 0, 2, 2), ("rest_sell", 0, 0, 2), ("sell", 1, 2, 5),
            ("rest_buy", 1, 1, 5), ("lift", 0, 2, 2), ("raise_bid", 0, 2, 1),
            ("lose_bid", 0, 2, 1), ("hit", 1, 2, 0), ("empty_bid", 1, 2, 1),
            ("cancel_bid", 0, 2, 4), ("pull_ask", 1, 1, 3), ("lose_ask", 1, 1, 0),
        ]:
            self.assertEqual(data[key][bar, role], amount, key)
        with self.assertRaises(ValueError):
            reconcile(data, actual, expected[:, [0, 1, 2, 1, 4, 5]])
        with self.assertRaises(ValueError):
            aggregate(book, np.array([0]), lut, 3, chunk=2)

    def test_equal_windows_exclude_both_anchor_candles(self):
        self.assertEqual(intervals(2, 6, 9, 20), ((3, 7), (10, 21), (3, 6), (17, 20)))
        self.assertEqual(intervals(0, 8, 12, 13)[-2:], ((8, 8), (13, 13)))

    def test_opposite_touch_at_quote_time_not_print_time(self):
        a = np.zeros(4, dtype=EVENT)
        a["tick"] = [2, 3, 4, 5]
        a["signed"] = [-2, 3, -2, 3]
        a["before"] = [105, 98, 0, 102]
        a["after"] = [0, 102, 106, 98]
        a["kind"] = [3, 0, 0, 3]
        a["price"] = [105, 102, 106, 102]
        self.assertEqual(quote_context(a, 3), (0, 3, True))

    def test_bottom_mirrors_top_and_aggression_is_separate(self):
        flows = np.zeros((2, 1, 4, 1))
        flows[0, 0, :, 0] = [6, 2, 1, 8]
        flows[1, 0, :, 0] = [2, 6, 8, 1]
        take, rest = role_flow(flows, 0, np.array([1, -1]))
        np.testing.assert_array_equal(take, [[4], [4]])
        np.testing.assert_array_equal(rest, [[-7], [-7]])

    def test_history_accounting_does_not_move_a_late_peak_backwards(self):
        x = np.zeros((10, 5), dtype=np.int64)
        x[:, 3] = np.arange(10) + 100
        h = np.array([-1, 2, 4, 2, -1, -2, 1, 2, 3, 4])
        result = peak_history(x, np.arange(10), h, (0, 2, 5, 8, 9, 1))
        self.assertAlmostEqual(result["fresh1"] + result["history1"], 4)
        self.assertIsNone(result["fresh2"])

    def test_first_in_session_rotation_switch_is_selected_in_both_directions(self):
        rows = [dict(stock="S3", direction=1, pre=4, overnight=0, kind=4, extreme=i)
                for i in range(6)]
        rows[0]["kind"] = 1
        rows[1]["overnight"] = 1
        rows[2]["pre"] = 2
        rows[5]["direction"] = -1
        legs = np.zeros((len(rows), 2, 4, 2), dtype=int)
        legs[:, 0, 0, :] = [5, 95]
        legs[:, 1, 1, :] = [5, 95]
        legs[5] = legs[5, ::-1].copy()
        chosen = rotation_cases(rows, legs, ["rotation", "other"])
        self.assertEqual(chosen["rotation-S3-high"], ("S3", 3, "no-sell", "rotation"))
        self.assertEqual(chosen["rotation-S3-low"], ("S3", 5, "no-buy", "rotation"))

    def test_unchanged_prefix_includes_all_five_assets(self):
        row = b'{"end":4,"close":2},{"end":9,"close":3},'
        check_prefix(row * 5, row.replace(b"3", b"8") * 5, 5)
        sorted_row = b'{"close":2,"end":4},{"close":3,"end":9},'
        check_prefix(row * 5, sorted_row * 5, 5)
        with self.assertRaises(ValueError):
            check_prefix(row * 5, row * 4 + row.replace(b"2", b"9"), 5)

    def test_do_not_call_a_failed_attack_a_stronger_trend(self):
        x = np.full((16, 5), 100, dtype=np.int64)
        x[4, 1], x[7, 2], x[10, 1] = 109, 97, 108
        ticks = np.arange(16) * 5 + 4
        row = dict(start=4, prior=24, pull=39, extreme=59, observed=64, direction=1)
        x[12, 1] = 120  # later than the common end of the second attempt
        result = compare(x[:13], ticks[:13], row)
        self.assertFalse(result["broke"])
        self.assertEqual((result["price"], result["tick"]), (108, 54))
        self.assertEqual(result["recognized"], [])


if __name__ == "__main__":
    unittest.main()
