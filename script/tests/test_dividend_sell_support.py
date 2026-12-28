"""Checks for intervention isolation and attribution, without the private archive."""

import unittest

import numpy as np

from script.dividend.experiment.sell.support import (
    audit_pause,
    first_close_above,
    flows,
    four_above,
)


class FundDemand(unittest.TestCase):
    def setUp(self):
        self.before = [75, 2759, -20, 807, 804]
        self.parent = {"prints": [self.before], "fills": [], "bids": []}
        self.row = {
            "prints": [self.before, [76, 2757, -6, 804, 21], [81, 2771, 4, 805, 78]],
            "fills": [],
            "bids": [],
            "support": {"cleared": 0},
            "pause": {"accounts": {"start": 804, "end": 807}, "start": 76, "end": 80, "clear": True},
        }

    def test_inclusive_freeze_permits_sales_and_later_reentry(self):
        self.assertEqual(audit_pause(self.row, self.parent), 0)
        self.row["prints"].insert(2, [80, 2710, -10, 807, 806])
        with self.assertRaisesRegex(ValueError, "fund bought"):
            audit_pause(self.row, self.parent)
        self.row["pause"]["clear"] = False
        self.assertEqual(audit_pause(self.row, self.parent), 10)
        self.row["prints"][2] = [80, 2710, 10, 806, 31]
        with self.assertRaisesRegex(ValueError, "aggressive buy"):
            audit_pause(self.row, self.parent)

    def test_shared_prefix_includes_counterparties(self):
        self.row["prints"][0] = [75, 2759, -20, 807, 805]
        with self.assertRaisesRegex(ValueError, "changed before"):
            audit_pause(self.row, self.parent)

    def test_active_selling_and_net_positions_are_different(self):
        r = {
            "prints": [
                self.before,
                [75, 2754, -6, 236, 21],
                [75, 2755, 4, 804, 45],
                [75, 2756, -3, 35, 805],
                [75, 2757, 5, 36, 805],
            ]
        }
        self.assertEqual(
            flows(r, 75, 75),
            {
                "new_sales": 20,
                "ordinary_aggressive_sells": 9,
                "ordinary_net": -2,
                "fund_net": 22,
                "fund_active_buys": 4,
                "fund_passive_buys": 23,
                "direct": 20,
            },
        )

    def test_four_closes_restart_after_an_interruption(self):
        bars = np.zeros((24, 4), dtype=int)
        bars[:, 3] = 2877
        self.assertEqual(four_above(bars, 2876), 100)
        bars[19, 3] = 2876
        self.assertEqual(four_above(bars, 2876), 120)
        bars[21, 3] = 0
        self.assertIsNone(four_above(bars, 2876))

    def test_recovery_requires_a_close_not_a_touch(self):
        b = [[0, 2782, 2731, 2767], [0, 2782, 2731, 2766], [0, 2780, 2711, 2768]]
        self.assertEqual(first_close_above(b, 2766, after=5), 15)
        self.assertIsNone(first_close_above(b, 2768, after=5))


if __name__ == "__main__":
    unittest.main()
