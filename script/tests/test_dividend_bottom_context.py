"""Boundary tests and reconciliation against the published V4 context ledgers."""

import unittest
from collections import Counter

import numpy as np

from script.dividend.analysis.episodes.bottom_context import combinations, context, first_breach, load, scales
from script.dividend.analysis.episodes.bottoms import auc, load_events
from script.dividend.analysis.reentry import clock


class ContextTests(unittest.TestCase):
    def test_unclosed_bars_do_not_affect_context(self):
        x = np.tile(np.array([100, 101, 99, 100, 5, 0, 0, 0]), (384, 1))
        x[:, :4] += np.arange(384)[:, None]
        # Last row of a session closes both scales. Five short bars into
        # the next session neither of the two larger bars has closed.
        initial = context(scales(x), 196)
        self.assertEqual((initial["end30"], initial["end120"]), (959, 959))
        self.assertEqual(initial["state120"], 1)
        x[192:, :4] = 20
        self.assertEqual(initial, context(scales(x), 196))
        changed = context(scales(x), 197)
        self.assertEqual((changed["end30"], changed["end120"]), (1229, 959))
        self.assertLess(changed["move30"], 0)
        self.assertEqual(context(scales(x), 215)["end120"], 1319)

    def test_breach_order(self):
        x = np.tile([100, 110, 90, 100, 1], (50, 1))
        r = {"t": 1, "r": 110, "floor": 90}
        self.assertIsNone(first_breach(x, r))
        x[3, 2] = 89
        self.assertEqual(first_breach(x, r), 3)
        x[3, 1] = 111
        self.assertIsNone(first_breach(x, r))
        x[3, 1] = 110
        x[2, 1] = 111
        self.assertIsNone(first_breach(x, r))

    def test_closed_scales_and_unchanged_outcomes(self):
        rows = load("context")
        prior = {(r["stock"], r["at"]): r for r in load_events()}
        self.assertEqual(len(rows), 1755)
        for r in rows:
            self.assertEqual(r["result"], prior.pop((r["stock"], r["at"]))["result"])
            for width in (30, 120):
                self.assertLess(clock(r[f"pre_end{width}"]) // 5, r["a"])
                self.assertLessEqual(r[f"end{width}"], r["at"])
        self.assertFalse(prior)
        self.assertAlmostEqual(auc(rows, "up_before"), 0.81516, places=4)
        table = [r for r in load("scales") if r["split"] == "test"]
        self.assertEqual([r for r in combinations(rows) if r["split"] == "test"], table)
        self.assertEqual(sum(r["count"] for r in table), 926)

    def test_reversal_clock_and_chart(self):
        broken = load("breach")
        self.assertEqual(len(broken), 549)
        for r in broken:
            self.assertLess(r["base"], r["breach"])
            self.assertEqual(clock(r["at"]) - clock(r["breach"]), 40)
            self.assertLess(r["low"], r["floor"])
            self.assertEqual(r["recovered"], int(r["close"] >= r["floor"]))
            self.assertLessEqual(r["steady"], r["close_over"])
            self.assertLessEqual(r["close_over"], r["over"])
        both = [r for r in broken if r["kind"] == 4]
        self.assertTrue(all(r["wave"] == "separate" for r in both))
        self.assertEqual(
            Counter(r["result"] for r in both), {"up": 4, "range": 51, "down": 9}
        )
        for stock in ("S2", "S3"):
            bars = [r for r in load("context-bars") if r["stock"] == stock]
            r = next(
                z for z in both if z["stock"] == stock and z["at"] == bars[0]["at"]
            )
            self.assertEqual(bars[59]["tick"], r["at"])
            self.assertEqual(np.median([z["close"] for z in bars[-8:]]), r["median"])
            self.assertEqual(
                max(z["high"] for z in bars[60:]) > r["high"], bool(r["over"])
            )
            big = [z for z in load("macro") if z["stock"] == stock]
            self.assertEqual(big[-1]["tick"], r["pre_end120"])
            self.assertAlmostEqual(
                big[-1]["close"] / big[-7]["close"] - 1, r["pre_move120"]
            )
