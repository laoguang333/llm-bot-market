"""Boundary and accounting checks for the five-wave report."""

import unittest

import numpy as np
from resilience_flow import imbalance
from resilience_report import wave_table
from resilience_stats import measures, sequence


class TestPullbacks(unittest.TestCase):
    def setUp(self):
        # Previous range is exactly two. Wave ends exactly two ranges higher.
        self.w = np.full((2, 5, 70, 5), [100, 101, 99, 100, 1])
        self.w[:, :, 49:, :4] = [104, 104, 104, 104]
        self.w[:, :, 49, 0] = 100

    def test_mid_pause_dip_is_not_terminal_reversal(self):
        self.w[0, 3, 55, :4] = [104, 104, 101, 102]
        self.w[1, 3, 55, :4] = [104, 104, 101, 104]  # wick alone
        x = measures(self.w)
        self.assertTrue(x["strong"].all())
        self.assertEqual(x["half_touch"].sum(), 1)
        self.assertEqual(x["half_end"].sum(), 0)
        self.assertEqual(x["down"].sum(), 0)
        series = sequence(x)["positive"]
        self.assertEqual(series["no_half_touch"], [2, 2, 2, 1, 1])
        self.assertEqual(series["deep_late_given_five"], 0)
        self.w[0, 3, 55, :4] = [104, 104, 100, 100]
        self.assertEqual(
            sequence(measures(self.w))["positive"]["deep_late_given_five"], 1
        )

    def test_exclude_equal_high_or_zero_unit_and_low_fills(self):
        self.w[0, 0, :20, 1:3] = [104, 102]
        self.w[1, 0, :20, 1:3] = 100
        x = measures(self.w)
        self.assertFalse(x["strong"][:, 0].any())
        x["impact"] = np.array([[2.0, 1.5, 0.0, 2.0, 1.0], [-1.0, 0.0, 0.0, 0.0, 0.0]])
        x["extra"] = x["impact"]
        x["enough"] = np.ones_like(x["strong"])
        x["enough"][0, -1] = False
        result = wave_table(x)
        self.assertEqual(result["first_positive_and_filled"], [1, 1, 1, 1, 0])
        self.assertEqual(result["weaker_by_quarter"], [0, 1, 1, 0, 0])

    def test_quote_changes_count_replenishment_and_withdrawal(self):
        # Same prices, bid steps up, ask steps down, both revert.
        b, a, bq, aq = np.array(
            [
                [100, 100, 101, 101, 100],
                [104, 104, 104, 103, 104],
                [4, 7, 8, 8, 4],
                [8, 6, 6, 10, 6],
            ]
        )
        self.assertEqual(imbalance(b, a, bq, aq).tolist(), [5, 8, -10, 2])


if __name__ == "__main__":
    unittest.main()
