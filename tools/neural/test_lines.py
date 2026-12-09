import unittest

from lines_train import SPAN, WIDTHS, labels, lines, np


class LineHistoryTest(unittest.TestCase):
    def test_pooled_two_lines_match_a_direct_chart_and_ignore_future_closes(self):
        t = np.arange(5000)
        close = 5300 + (t * 17 % 31) - t // 63
        at, period = 4000, 1000
        x, orient = lines(close, np.array([at]), period)
        ma = np.convolve(close, np.ones(period) / period, mode="valid")
        pair = np.stack((close[period - 1 :], ma), axis=1)
        end = at - period + 2
        anchor = pair[end - 1, 1]
        shape = []
        for width in WIDTHS:
            shape.extend((pair[end - width : end].mean(0) - anchor) * orient[0])
            end -= width
        shape = np.array(shape)
        expected = shape / (np.sqrt((shape**2).mean()) + abs(shape))
        np.testing.assert_allclose(x[0], expected, atol=1e-6)
        changed = close.copy()
        changed[at + 1 :] += 5500
        np.testing.assert_array_equal(lines(changed, np.array([at]), period)[0], x)
        changed[at - SPAN + 1] += 1500
        self.assertGreater(
            abs(lines(changed, np.array([at]), period)[0] - x).max(), 0.01
        )

    def test_average_catching_a_flat_price_is_quiet(self):
        close = np.full(5000, 100)
        close[4000:] = 130
        at = np.array([4001])
        _, side = lines(close, at, 80)
        self.assertEqual(side[0], 1)
        self.assertEqual(labels(close, at, side).tolist(), [[1, 1, 1]])
        close[at + 5] = 120
        close[at + 15] = 145
        self.assertEqual(labels(close, at, side).tolist(), [[0, 2, 1]])


if __name__ == "__main__":
    unittest.main()
