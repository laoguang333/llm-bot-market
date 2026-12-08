import unittest

from diverse_data import np, targets


class ObjectiveTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(412)
        c = 5000 + rng.integers(-5, 6, size=240).cumsum()
        o = np.r_[c[0], c[:-1]]
        self.bars = np.column_stack(
            [o, np.maximum(o, c) + 2, np.minimum(o, c) - 2, c, np.ones_like(c)]
        )
        self.ix = np.arange(21, 210)

    def test_directional_symmetry(self):
        x = self.bars.copy()
        x[:, :4] = 10000 - x[:, [0, 2, 1, 3]]
        np.testing.assert_allclose(
            targets(x, self.ix, 4), -targets(self.bars, self.ix, 4), atol=1e-6
        )

    def test_no_influence_outside_label_window(self):
        x = self.bars.copy()
        x[:80, :4] += 100
        x[131:, :4] += 200
        ix = np.array([100])
        np.testing.assert_array_equal(targets(x, ix, 4), targets(self.bars, ix, 4))

    def test_trend_and_reversal_labels(self):
        t = np.arange(100)
        x = np.column_stack([t, t, t, t, t]).astype(float)
        ix = np.array([50])
        y = targets(x, ix, 4)[0]
        self.assertTrue((y[[0, 1, 2, 5]] > 0).all())
        self.assertEqual(y[3:5].tolist(), [0, 0])
        x[51:, :4] = 30
        y = targets(x, ix, 4)[0]
        self.assertTrue((y < 0).all())


if __name__ == "__main__":
    unittest.main()
