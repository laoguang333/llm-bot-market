"""Deterministic, standalone checks. No snapshot or training device required."""

import unittest

from activity_data import np, sample
from activity_report import activity, contrast
from activity_run import checked
from activity_validate import events


class Participation(unittest.TestCase):
    def series(self):
        n = 180
        return {
            "day": np.repeat([20240101, 20261001], n // 2),
            "minute": np.tile(np.arange(n // 2), 2),
            "contract": np.repeat(["v1", "v2"], n // 2),
            "raw_high": np.arange(n) + 3.0,
            "raw_low": np.arange(n) - 1.0,
            "raw_close": np.arange(n) + 1.0,
            "volume_source": np.arange(n) + 10,
        }

    def test_input_does_not_see_current_bar_or_gap(self):
        a = self.series()
        original = sample(a)
        self.assertEqual(original["windows"].shape, (1, 60, 5))
        self.assertEqual(len(original["x"]), 138)
        a["volume_source"][130:] += 10000
        a["raw_high"][130:] += 20000
        changed = sample(a)
        # Predictions for bars 21..89 and 111..130 precede the change.
        np.testing.assert_array_equal(original["x"][:89], changed["x"][:89])
        self.assertNotEqual(original["y"][88], changed["y"][88])
        self.assertNotEqual(original["x"][89, 0], changed["x"][89, 0])

    def test_first_large_bar_is_excluded_from_both_windows(self):
        b = np.tile([100.0, 101.0, 99.0, 100.0, 20.0], (2, 60, 1))
        b[0, 10] = [100.0, 110.0, 100.0, 110.0, 1000.0]
        b[0, 11:21] = [110.0, 114.0, 110.0, 113.0, 40.0]
        b[0, 22] = [113.0, 140.0, 113.0, 140.0, 1000.0]
        b[1, 50] = [100.0, 120.0, 100.0, 120.0, 1000.0]
        z = events(b)
        self.assertEqual(
            (z["events"], z["volume_ratio"], z["range_ratio"], z["continuation"]),
            (1, 2.0, 2.0, 1.0),
        )

    def test_more_lots_can_mean_a_lower_directional_share(self):
        def row(v, q):
            return {
                "v": v,
                "open": [q, 0],
                "close": [0, v - q],
                "loss": [0, 0],
                "h": 5,
                "l": 1,
                "trace": {
                    "flat": 10,
                    "rate": 180,
                    "fresh": [q, 0],
                    "add": [0, 0],
                    "reversal": [0, 0],
                },
            }

        diff = contrast(activity([row(200, 45)], 0), activity([row(100, 30)], 0))
        self.assertEqual((diff["opens"], diff["share"]), (15, -7.5))

    def test_remaining_inventory_cannot_be_hidden(self):
        task = {
            "qty": 300,
            "minutes": 3,
            "band": 0,
            "peg": True,
            "joint": True,
            "path": False,
        }
        leg = {"lots": 200, "span": 0, "passive": 200}
        r = {
            "entry": leg,
            "exit": dict(leg, lots=180, passive=180),
            "residual": 20,
            "market_span": 3,
            "round_span": 0,
        }
        checked({"grid": [task]}, [None] * 30, [r])
        r["residual"] = 0
        with self.assertRaises(AssertionError):
            checked({"grid": [task]}, [None] * 30, [r])


if __name__ == "__main__":
    unittest.main()
