"""Pure numerical checks for the candle comparison."""

import unittest

from shape_compare import bars, features, np, score


class ShapeChecks(unittest.TestCase):
    def test_aggregation_uses_whole_bar_and_volume(self):
        close = np.arange(1, 61)
        x = np.stack([close - 1, close + 1, close - 2, close, close], axis=-1)[None]
        y = bars(x, 5, 12)
        self.assertEqual(y.shape, (1, 12, 5))
        self.assertEqual(y[0, 0].tolist(), [0, 6, -1, 5, 15])
        self.assertEqual(y[0, -1, 3], 60)
        self.assertEqual(y[:, :, 4].sum(), close.sum())

    def test_shape_independent_of_units_and_participant_size(self):
        rng = np.random.default_rng(321)
        delta = rng.integers(-4, 5, (50, 60))
        c = delta.cumsum(1)
        o = c - delta
        h = np.maximum(o, c) + rng.integers(0, 3, c.shape)
        l = np.minimum(o, c) - rng.integers(0, 3, c.shape)
        v = rng.integers(1, 100, c.shape)
        x = np.stack([o, h, l, c, v], axis=-1)
        y = x.copy()
        y[:, :, :4] = 10000 + 7 * y[:, :, :4]
        y[:, :, 4] *= 5
        a, b = features(x), features(y)
        np.testing.assert_allclose(a, b, atol=1e-10)
        self.assertLess(score(a, b)["all"], 1e-10)

    def test_empty_bar_is_retained(self):
        x = np.zeros((1, 60, 5))
        result = features(x)
        self.assertTrue(np.isfinite(result).all())
        self.assertEqual(result[0, 1], 1.0)


if __name__ == "__main__":
    unittest.main()
