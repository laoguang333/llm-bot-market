"""Verify timing, phase separation, rollover, mirrored extrema and matched baselines."""

import unittest

import numpy as np
from memory_data import History
from memory_events import describe
from memory_features import WARM, context
from plan_stats import waves
from test_plans import minute


def staircase():
    return np.r_[
        np.full(WARM, 10000),
        10000 + np.arange(1, 41) * 4,
        (np.arange(10) + 1).repeat(7) * 2
        + 10160
        - np.tile([9, 16, 18, 14, 7, 4, 0], 10),
        10165,
        10163,
    ]


class LongHistory(unittest.TestCase):
    def test_delay_and_multiple_records_match_rust(self):
        c = staircase()
        x, event = context(c, 1)
        self.assertFalse(event[-2])
        self.assertTrue(event[-1])
        self.assertEqual(x[-2, 14], 9)
        self.assertEqual(x[-1, 14], 10)
        np.testing.assert_allclose(
            x[-1],
            [
                1.0,
                3.583519,
                -7.0,
                4.820282,
                1.0,
                5.560682,
                163.0,
                6.249975,
                7.63294,
                4.727388,
                8.609607,
                1.953334,
                -1.953334,
                7.63294,
                10.0,
                0.0,
            ],
            atol=1e-5,
        )
        z, rev = context(20000 - c, 1)
        np.testing.assert_array_equal(event, rev)
        np.testing.assert_allclose(x * np.tile([-1, 1], 8), z, atol=1e-7)

    def test_no_lookahead_or_cross_phase(self):
        c = staircase()
        other = np.arange(len(c)) * 1000
        s = np.column_stack([other, c]).ravel()
        x, event = context(s, 2)
        expected, mask = context(c, 1)
        np.testing.assert_array_equal(event[1::2], mask)
        np.testing.assert_allclose(x[1::2], expected)
        s[-1] += 20000
        z, e = context(s, 2)
        np.testing.assert_array_equal(x[:-1], z[:-1])
        np.testing.assert_array_equal(event[:-1], e[:-1])
        self.assertFalse(e[-1])

    def test_roll_adjusts_only_future_prices_and_discards_partial_grid(self):
        h = History()
        self.assertEqual(h.append(np.arange(59) + 1000, "a"), 0)
        self.assertEqual(h.append(np.arange(45) + 3000, "b"), 2)
        self.assertEqual(h.append(np.arange(41) + 3100, "b"), 4)
        np.testing.assert_array_equal(
            np.concatenate(h.closes), [1020, 1040, 1060, 1080, 1160, 1180]
        )

    def test_match_excludes_missing_buckets(self):
        s = describe([(0, (1,), [0]), (0, (1,), [1]), (2, (1,), [0]), (2, (2,), [1])])
        self.assertEqual(s["raw"][2]["n"], 2)
        self.assertEqual(s["matched"], {"n": 1, "rate": [0.0]})
        self.assertEqual(s["baseline"]["rate"], [0.5])

    def test_past_intervention_effect_uses_two_distinct_controls(self):
        rows = [minute(i) for i in range(310)]
        ref = [[100, 100, 99, 99, 1] for _ in range(50)]
        single = [([100, 103, 99, 103, 1], 0) for _ in range(50)]
        single[30][0][3] = 99
        single[49][0][3] = 105
        w = {
            "live": rows,
            "idle": rows,
            "without_fifth": rows[260:],
            "without_middle": [ref] * 3,
            "isolated": [single] * 4,
            "job": {"direction": 1, "dose": 10},
        }
        events = waves(w)["waves"]
        self.assertEqual([v["solo_dip"] for v in events], [0, 4, 4, 4, 4])
        self.assertEqual([v["previous_effect"] for v in events], [0, -2, -2, -2, -3])
        w["job"]["direction"] = -1
        self.assertEqual(waves(w)["waves"][-1]["solo_dip"], 2)
        self.assertEqual(
            [v["previous_effect"] for v in waves(w)["waves"]], [0, 2, 2, 2, 3]
        )


if __name__ == "__main__":
    unittest.main()
