"""Data-boundary and label checks. Run with the training interpreter."""

import unittest

from train import np, transitions


class TransitionTests(unittest.TestCase):
    def test_side_replenishment_and_frozen_prefix(self):
        # The two-unit trade at the old ask leaves eight offered. Three
        # further units appeared there and four left the bid.
        rows = np.array(
            [
                [20260901, 1, 100, 101, 10, 10, 100, 100],
                [20260901, 1, 100, 101, 6, 11, 101, 102],
                [20260901, 1, 99, 100, 9, 15, 100, 106],
            ]
        )
        x, a, y, _ = transitions(rows)
        self.assertEqual(a[0].tolist(), [2, -4, 0, 3, 0])
        self.assertEqual(y[0] // 25, 5)
        self.assertEqual(a[1].tolist(), [-4, 9, -1, 15, 1])
        self.assertLess(y[1] // 25, 4)
        rows[-1, 6:] = [200, 200]
        np.testing.assert_array_equal(x[:2], transitions(rows)[0][:2])

    def test_no_cross_segment_windows_or_cumulative_volume(self):
        r = np.tile([20260902, 1, 100, 101, 10, 10, 100, 12], (97, 1))
        r[32:, 1] = 2
        r[32:, 7] = 1000
        x, _, _, starts = transitions(r)
        self.assertEqual(starts.tolist(), [32, 64])
        self.assertEqual(x[32, 5], 0)


if __name__ == "__main__":
    unittest.main()
