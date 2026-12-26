"""Offline price, chronology and classification checks. No simulator needed."""

import unittest

import numpy as np

if __package__:
    from .dividend_macd import (
        candles, evidence, histogram, line_peaks, local_edge, macd, pairs,
        reverse_wave, signed_indicators, tick,
    )
else:
    from dividend_macd import (
        candles, evidence, histogram, line_peaks, local_edge, macd, pairs,
        reverse_wave, signed_indicators, tick,
    )


class DivergenceTests(unittest.TestCase):
    def test_aggregation_keeps_the_exchange_clock_and_does_not_invent_trades(self):
        v = np.zeros((12, 8), np.int64)
        v[1] = [100, 102, 99, 101, 7, 3, -2, 0]
        v[2] = [101, 104, 100, 103, 8, 3, 0, 1]
        v[8] = [105, 108, 104, 106, 12, -8, 0, 1]
        x, ends = candles(v, 20)
        self.assertEqual(x.tolist(), [[100, 104, 99, 103, 15, 6, -2, 1], v[8].tolist()])
        self.assertEqual(ends.tolist(), [3, 11])
        self.assertEqual((tick(191), tick(192)), (959, 1204))

    def test_parameters(self):
        dif, dea, hist = macd(np.array([100, 110, 91, 86]))
        self.assertAlmostEqual(dif[1], 10 * (2 / 25 - 2 / 53))
        self.assertAlmostEqual(dea[1], dif[1] / 5)
        np.testing.assert_allclose(hist, 2 * (dif - dea))

    def test_distinct_waves_peak_lag_and_zero_side(self):
        anchors = 0, 2, 5, 8, 9, 1
        x = np.ones((11, 8))
        h = np.array([-1., 1, 4, 7, 1, -1, -1, 1, 3, 2, 50])
        d = np.array([1., 8, 9, 10, 6, 4, 5, 6, 7, 8, 28])
        e = np.array([1., 6, 7, 8, 9, 6, 5, 5, 6, 7, 80])
        m = evidence(x, {1: (d, e, h)}, anchors)
        self.assertEqual((m["kind"], m["area1"], m["area2"], m["h1"]), (4, 13, 6, 7))
        self.assertEqual((m["dif1"], m["dea1"], m["dif2"], m["dea2"]), (10, 9, 8, 7))
        self.assertEqual(m, evidence(x[:10], {1: (d[:10], e[:10], h[:10])}, anchors))
        self.assertEqual(evidence(x, {1: (d, e, h * 0)}, anchors)["kind"], 3)
        e[8] = -1
        self.assertEqual(evidence(x, {1: (d, e, h)}, anchors)["kind"], 0)
        self.assertIsNone(line_peaks(np.arange(15, 0, -1), 0, 4, 11)[1])

    def test_same_colour_needs_independent_history_and_a_real_second_push(self):
        x = np.full((412, 8), 100.)
        x[:, 1] = 101
        x[:, 2] = 99
        anchors = 400, 402, 404, 409, 410, -1
        h = np.zeros(len(x))
        h[400:411] = [2, 10, 8, 4, 2, 3, 4, 5, 7, 6, 4]
        self.assertFalse(histogram(x, h, anchors)["column"])
        x[409, 2] = 80
        self.assertTrue(histogram(x, h, anchors)["column"])
        self.assertFalse(histogram(x, h, (*anchors[:-1], 1))["column"])
        h[405:411] = [1.8, 1.5, 1.4, 1.2, 1.1, 1.]
        self.assertFalse(histogram(x, h, anchors)["column"])

    def test_zone_is_known_before_the_break(self):
        x = np.zeros((9, 8), int)
        x[2:5, 1:3] = [[2853, 2841], [2850, 2849], [2850, 2849]]
        x[5, :4] = [2850, 2876, 2849, 2869]
        self.assertEqual(local_edge(x, 1, 5, 1), (2849, 2850, 2850))
        x[5, 3] = 2850
        self.assertIsNone(local_edge(x, 1, 5, 1))

    def test_wave_cannot_claim_a_prior_new_high(self):
        x = np.full((32, 8), 100)
        x[:, 1] += 1
        x[:, 2] -= 1
        x[20:, :4] -= np.arange(12)[:, None] * 2
        self.assertEqual(reverse_wave(x, 20, 1), (23, 1.))
        x[22, 1] = 105
        self.assertEqual(reverse_wave(x, 20, 1), (None, None))

    def test_later_extremes_cannot_change_observed_pairs(self):
        rng = np.random.default_rng(75)
        p = 1500 + rng.integers(-15, 16, 3000).cumsum()
        x = np.column_stack((p, p + 1, p - 1, p))
        original = list(pairs(x))
        self.assertGreater(len(original), 10)
        reference = signed_indicators(x)
        for anchor in original[::7]:
            prefix = x[:anchor[4] + 1]
            self.assertEqual(list(pairs(prefix))[-1], anchor)
            self.assertEqual(evidence(prefix, signed_indicators(prefix), anchor),
                             evidence(x, reference, anchor))


if __name__ == "__main__":
    unittest.main()
