"""Numerical checks on the reporting definitions without requiring a simulation."""

import unittest

from period_report import diff, estimate, market, response


def bars(delta, qty=10):
    return [
        [
            10000 + delta * i,
            10000 + delta * (i + 1),
            10000 + delta * i,
            10000 + delta * (i + 1),
            qty,
            0,
            0,
            qty // 2,
            qty - qty // 2,
            0,
            0,
            0,
            180,
            0,
        ]
        for i in range(480)
    ]


class PeriodTests(unittest.TestCase):
    def test_volume_clock_and_frequency(self):
        x = market(bars(1), 4)
        self.assertEqual(
            (x["one_way"], x["run"], x["osc"], x["at2000"]), (1, 0, 0, 200)
        )
        y = market(bars(2, 2), 4)
        self.assertEqual(
            (y["one_way"], y["run"], y["reached"], y["at2000"]), (1, 1, 0, None)
        )

    def test_forks_do_not_increase_precision(self):
        a = {("p", 1): 2, ("p", 2): 4}
        b = {**a, ("v", 1): 2, ("v", 2): 4}
        self.assertEqual(estimate(a), estimate(b))
        self.assertEqual(diff(b, b), [0, 0, 0])

    def test_share_and_activity_can_disagree(self):
        base = bars(1, 10)
        shock = bars(1, 20)
        for row in shock:
            row[7:9] = [8, 12]
        r = response(shock[:70], base, 1)
        self.assertEqual((r["opens"], r["closes"], r["width"]), (30, 0, 0))
        self.assertAlmostEqual(r["share"], -10)
        self.assertAlmostEqual(response(shock[:70], base, -1)["share"], 10)


if __name__ == "__main__":
    unittest.main()
