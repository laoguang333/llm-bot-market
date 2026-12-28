"""Small synthetic ledgers for the retrospective swing study."""

import unittest
from dataclasses import replace

import numpy as np

from script.dividend.analysis.liquidity import CANCEL, EVENT, HIT, POST, PULL
from script.dividend.analysis.macd import Point
from script.dividend.analysis.swing import bid_depth, screen, stage


class TestSwing(unittest.TestCase):
    def setUp(self):
        # A real excursion below the lower envelope, followed by a higher low.
        rows = [160, 170, 180, 190, 200, 210, 220, 230]
        prices = [110, 99, 104, 100, 103, 97, 105, 101]
        self.pens = [
            Point(i * 5, r, r + 1, 1 if i % 2 == 0 else -1, v, v)
            for i, (r, v) in enumerate(zip(rows, prices))
        ]
        close = np.rint(
            np.interp(np.arange(412), [0, *rows, 240, 411], [107, *prices, 113, 115])
        ).astype(int)
        self.x = np.tile(close[:, None], (1, 4))

    def selected(self):
        return list(screen(self.x, "S1", self.pens))

    def test_three_strokes_then_recovery(self):
        (s,) = self.selected()
        self.assertEqual(s.core, (100, 103))
        self.assertTrue(np.all(self.x[s.reclaim - 3 : s.reclaim + 1, 3] > 110))
        self.assertLessEqual(self.x[s.reclaim - 4, 3], 110)

    def test_no_late_center_or_false_reversal(self):
        self.pens[4] = replace(self.pens[4], at=209)
        self.assertFalse(self.selected())
        self.pens[4] = replace(self.pens[4], at=201)
        self.x[300, 2] = 96
        self.assertFalse(self.selected())
        self.x[300, 2] = 111
        self.x[371:391, 3] = 110
        self.assertFalse(self.selected())

    def test_overnight_book_and_inclusive_five_cents(self):
        ev = np.zeros(7, dtype=EVENT)
        ev["tick"] = [958, 958, 958, 959, 960, 1200, 1201]
        ev["price"] = [94, 95, 100, 100, 95, 100, 94]
        ev["signed"] = [10, 5, 8, 1, 5, 7, 10]
        ev["kind"] = [POST, POST, POST, HIT, PULL, CANCEL, HIT]
        ev["before"] = [0, 94, 95, 100, 100, 100, 94]
        ev["after"] = [94, 95, 100, 100, 100, 94, 0]
        np.testing.assert_array_equal(bid_depth(ev, 958, 1201), [12, 10, 0])
        ev["before"][-1] = 95
        with self.assertRaisesRegex(ValueError, "prior best bid"):
            bid_depth(ev, 958, 1201)

    def test_aggressor_and_passive_side_are_distinct(self):
        ev = np.zeros(3, dtype=EVENT)
        ev["signed"] = [7, -4, -2]
        f = (ev, np.array([1, 1, 0]), np.array([0, 0, 1]), abs(ev["signed"]))
        r = stage(f, np.array(["rotation", "fund_north"]), np.array([20, 30]))
        self.assertEqual((r["volume"], r["active_sell"], r["funds_net"]), (13, 7, 9))
        self.assertEqual((r["rotation_to_funds"], r["funds_to_rotation"]), (11, 2))


if __name__ == "__main__":
    unittest.main()
