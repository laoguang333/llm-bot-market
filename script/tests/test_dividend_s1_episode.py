"""Check the committed S1 episode without the full V4 archive."""

import csv
import unittest

import numpy as np

from script.dividend.analysis.episodes.s1_episode import DEST, GROUPS, TOUCHES, interval, load, study, verify


class S1EpisodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.series = load(DEST)
        with (DEST / "touches.csv").open(encoding="utf-8") as handle:
            cls.book = list(csv.DictReader(handle))

    def test_extrema_and_two_scales(self):
        raw, old, small, anchors, exit_at = study(self.series)
        self.assertEqual(raw.shape, (259, 8))
        self.assertEqual((old, small, exit_at), ((2410, 2448), (2407, 2423), 438497))
        self.assertEqual(
            anchors,
            [
                (438390, 2445),
                (438402, 2397),
                (438431, 2423),
                (438442, 2407),
                (438477, 2448),
                (438486, 2426),
                (438527, 2484),
                (438541, 2468),
            ],
        )
        # First push over the short box returned inside. Empty ticks are not price lows.
        after = interval(self.series, 438450, 438463)
        self.assertLess(after["low"].min(), small[1])
        traded = self.series[(self.series["tick"] >= exit_at) & (self.series["volume"] > 0)]
        self.assertGreater(traded["low"].min(), old[1])

    def test_same_price_opposite_aggressor(self):
        hits = [
            (int(r["tick"]), r["rest_side"], r["role"], int(r["qty"]))
            for r in self.book
            if r["price"] == "2397" and r["event"] == "hit"
        ]
        self.assertEqual(
            hits, [(TOUCHES[0], "bid", "rotation", 6), (TOUCHES[1], "ask", "fund_north", 10)]
        )
        damaged = [dict(v) for v in self.book]
        damaged[9]["rest_side"] = "ask"
        with self.assertRaises(ValueError):
            verify(self.series, damaged)

    def test_direct_trades_are_not_group_net(self):
        z = interval(self.series, 438390, 438442)
        self.assertEqual(sum(z[k].sum() for k in GROUPS[:3]), 1230)
        self.assertEqual(z["rotation"].sum(), -1253)
        self.assertEqual((z["rotation_to_funds"].sum(), z["funds_to_rotation"].sum()), (655, 0))
        self.assertTrue(np.all(self.series["active_sell"] <= self.series["volume"]))


if __name__ == "__main__":
    unittest.main()
