"""Unit checks for the time-window study's price statistics. No simulation needed."""

import math
import unittest

from dividend_window_report import horizons, paired, paths, spectrum, summarize_spectra
from dividend_windows import jobs


def candle(value):
    return {
        "close": value,
        "volume": 2 if value else 0,
        "turnover_cents": 2 * value if value else 0,
        "mean_center": 10,
    }


class PriceTests(unittest.TestCase):
    def test_nonoverlap_includes_both_endpoints_and_ignores_s5(self):
        stocks = [[candle(100 + i) for i in range(400)] for _ in range(10)]
        stocks[4] = [candle(15) for _ in range(400)]
        result = paths(stocks)
        self.assertEqual(result["three_moves_n"], 270)
        self.assertEqual(result["three_moves_pct"], 100)
        self.assertEqual(result["efficiency_pct"], 100)
        self.assertEqual(result["move100_n"], 162)
        stocks[2][-1] = candle(None)
        missing = paths(stocks)
        self.assertEqual(missing["three_moves_n"], 269)
        self.assertEqual(missing["move100_n"], 161)

    def test_flat_and_missing_are_distinct(self):
        sample = [candle(10) for _ in range(400)]
        self.assertEqual(paths([sample] * 10)["three_moves_pct"], 0)
        self.assertEqual(spectrum([sample] * 10), [])
        sample[-1] = candle(None)
        stats = horizons([sample] * 10)
        self.assertEqual(stats["vwap"]["20"]["n"], 9 * (360 - 12))
        self.assertEqual(stats["vwap"]["20"]["three_moves_pct"], 0)
        self.assertEqual(stats["vwap"], stats["close"])

    def test_spectral_peak_reconstructs_a_known_period(self):
        # Eight five-tick candles per cycle and exactly 45 cycles in 1800 ticks.
        sine = [
            candle(round(100000 * math.exp(0.02 * math.sin(2 * math.pi * i / 8))))
            for i in range(400)
        ]
        out = summarize_spectra({"known": spectrum([sine] * 10)})["known"]
        self.assertEqual(out["series"], 9)
        self.assertEqual(out["period_ticks"], 40)
        self.assertAlmostEqual(out["peak_pct"], 100, places=3)

    def test_pairing_uses_seed_and_never_silently_drops_a_market(self):
        rows = [
            {"seed": seed, "mode": mode, "metric": value}
            for seed, mode, value in [
                (1, "new", 2),
                (2, "new", 8),
                (2, "old", 7),
                (1, "old", 1),
            ]
        ]
        self.assertEqual(paired(rows, "new", "old", "metric")["positive"], 2)
        with self.assertRaises(ValueError):
            paired(rows[:-1], "new", "old", "metric")

    def test_job_matrices_are_unique(self):
        for plan, n in {
            "study": 80,
            "check": 80,
            "sensitivity": 112,
            "clocks": 32,
            "mark": 24,
            "stress": 9,
            "smoke": 2,
        }.items():
            self.assertEqual(len({j.name() for j in jobs(plan)}), n)
        self.assertEqual(len(list(jobs("study", audit=True))), 85)


if __name__ == "__main__":
    unittest.main()
