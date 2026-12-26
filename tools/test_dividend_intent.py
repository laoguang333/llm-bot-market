import unittest

import numpy as np

if __package__:
    from .dividend_intent import assess, direction
else:
    from dividend_intent import assess, direction


class ForecastTests(unittest.TestCase):
    def test_abstention_and_imbalance(self):
        y = np.array([-1, 0, 2, 3, 6])
        same = direction(np.ones(5), y)
        self.assertEqual(same["balanced"], .5)
        self.assertEqual(same["accuracy_called"], .75)
        skip = direction(np.array([0, 1, 0, 0, 0]), y)
        self.assertEqual(skip["called"], 0)
        self.assertEqual(skip["balanced"], .5)
        self.assertIsNone(skip["accuracy_called"])

    def test_opposite_direction_requires_distinct_predictions(self):
        y = np.array([[[2, 1, 0], [3, -7, -1], [-1, 4, -2]]])
        p = np.sign(y)
        a = assess(p, y, 0)
        self.assertEqual(a["opposite"]["nonzero"], 2)
        self.assertEqual(a["opposite"]["balanced"], 1.)
        self.assertEqual(a["both_signs_correct"], 2)
        self.assertEqual(assess(p[:, [0, 2, 1]], y, 0)["opposite"]["balanced"], 0.)
        self.assertEqual(assess(np.ones_like(p), y, 0)["opposite"]["balanced"], .5)


if __name__ == "__main__":
    unittest.main()
