"""Causal trading-time targets with explicit boundaries and two EMA baselines."""

import unittest

import numpy as np
from memory_features import context
from outlook_data import Tape, supervision
from outlook_report import contrast, summarize


def record(prices, step=1, start=180):
    blocks = np.ones((len(prices), 6), dtype="i8")
    blocks[:, 5] = 20260901
    extra, _ = context(prices, step)

    def target():
        return supervision(blocks, prices, extra, step, np.array([start]), 20261001)

    return blocks, extra, target


class ForecastTargets(unittest.TestCase):
    def test_fifth_effect_and_slope_keep_the_same_seed_pairs(self):
        def sample(seed, four, previous):
            return {
                "key": (seed, "pp", "private", 1),
                "seed": seed,
                "four": four,
                "five": 0,
                "five_deep": 0,
                "late": 0,
                "last_deep": 0,
                "dose": 1,
                "effect": 10 + previous,
                "solo": 10,
                "prior": previous,
                "dip": 0,
                "solo_dip": 0,
                "extra_dip": 0,
                "extra_dips": [0] * 5,
                "dips": [0] * 5,
                "dip_change": 0,
                "slope": previous / 4,
                "matched": True,
                "by_wave": [i * previous / 4 for i in range(5)],
            }

        a = [sample(1, True, -4), sample(2, False, 4)]
        b = [sample(1, False, -3), sample(2, True, 5)]
        result = summarize(a)
        self.assertEqual(result["prior"][0], 0)
        self.assertEqual(result["after_four"][0], -4)
        self.assertEqual(contrast(a, b)["prior"], [-1, -1, -1])
        with self.assertRaises(AssertionError):
            contrast(a, b[::-1])

    def test_flat_reference_uses_only_decision_time_information(self):
        step = 3
        t = 600
        c = np.r_[np.arange(t + 1) % 23, np.full(50, t % 23)].astype(float) + 10000
        a = record(c, step, t)[2]()
        self.assertTrue(a["valid"].all())
        np.testing.assert_array_equal(a["future"][0, :, 6:], np.zeros((3, 2)))
        c[t + 1 :] += 200
        b = record(c, step, t)[2]()
        np.testing.assert_array_equal(a["flat"], b["flat"])
        np.testing.assert_array_equal(a["slope"], b["slope"])
        self.assertTrue((b["future"][0, :, 6:] > 0).all())

    def test_windows_exclude_now_and_include_the_last_native_close(self):
        p = np.full(240, 100)
        p[183] = 108
        p[184] = 91
        blocks, _, read = record(p)
        blocks[180, 0] = 1000
        blocks[183, 0] = 7
        blocks[184, 3] = 13
        z = read()["future"][0]
        self.assertAlmostEqual(z[0, 0], (9 - 3) / (9 + 3))
        self.assertEqual(z[0, 1], 0.0)
        self.assertEqual(z[1, 1], -0.5)
        np.testing.assert_array_equal(z[:, 2:4], [[8, 0], [8, 9], [8, 9]])

    def test_training_split_rollover_and_truncation_are_per_horizon(self):
        blocks, _, read = record(np.arange(194))
        blocks[185:, 5] = 20261001
        z = read()
        np.testing.assert_array_equal(z["valid"], [[True, False, False]])
        self.assertFalse(z["future"][0, 1:].any())
        blocks[185:, 5] = 20260902
        blocks[190:, 4] = 2
        np.testing.assert_array_equal(read()["next_day"], [[False, True, False]])
        np.testing.assert_array_equal(read()["valid"], [[True, True, False]])
        np.testing.assert_array_equal(
            record(np.arange(192))[2]()["valid"], [[True, True, False]]
        )

    def test_price_reflection_reverses_signs_and_swaps_extremes(self):
        c = 10000 + np.arange(210) % 17
        a, _, x = record(c)
        b, _, y = record(20000 - c)
        a[:, 0] = b[:, 1] = 3
        a[:, 3] = b[:, 2] = 9
        m, n = x()["future"], y()["future"]
        signed = [0, 1, 4, 5, 6, 7]
        np.testing.assert_allclose(m[:, :, signed], -n[:, :, signed], atol=1e-6)
        np.testing.assert_array_equal(m[:, :, [2, 3]], n[:, :, [3, 2]])

    def test_volume_and_quotes_reset_at_each_grid(self):
        tape = Tape()
        for start, contract in ((900, "a"), (0, "a"), (400, "b")):
            sums = (np.arange(45) + start)[:, None] * np.arange(1, 6)
            tape.capture((sums,), contract, 1)
        out = tape.arrays()
        np.testing.assert_array_equal(out[:, :4], np.tile([20, 40, 60, 80], (6, 1)))
        np.testing.assert_array_equal(out[:, 4], [1, 1, 1, 1, 2, 2])


if __name__ == "__main__":
    unittest.main()
