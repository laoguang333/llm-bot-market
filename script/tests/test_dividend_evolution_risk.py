import math
import unittest

from script.dividend.experiment.evolution_risk import measure


class EvolutionRisk(unittest.TestCase):
    def test_opening_peak_and_complete_sessions(self):
        samples = {tick: 100 for tick in range(49, 2400, 50)}
        samples[49] = 80
        samples[1199] = 110
        samples[2399] = 121
        result = measure(100, samples, 2400)
        self.assertEqual(result["sessions"], 2)
        self.assertAlmostEqual(result["sampled_max_drawdown"], 0.2)
        self.assertIsNone(result["daily_sharpe"])
        self.assertAlmostEqual(result["terminal_net_return"], 0.21)

    def test_nonconstant_returns_and_missing_sample(self):
        samples = {tick: 100 for tick in range(49, 2400, 50)}
        samples[1199] = 110
        samples[2399] = 105
        r = measure(100, samples, 2400)
        x, y = 0.1, 105 / 110 - 1
        expected = (x + y) / 2 / (abs(x - y) / math.sqrt(2))
        self.assertAlmostEqual(r["daily_sharpe"], expected)
        self.assertAlmostEqual(r["sharpe_252_convention"], expected * math.sqrt(252))
        del samples[49]
        with self.assertRaises(ValueError):
            measure(100, samples, 2400)
