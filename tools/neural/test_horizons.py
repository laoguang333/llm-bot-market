"""Causal sampling, training boundaries and paired comparisons in the horizon market."""

import unittest

import numpy as np
from horizon_data import SPLIT, grid, labels, refill, segment
from horizon_report import episode, grouped_diff
from horizon_run import verify


def book(n):
    ids = np.arange(n)
    return {
        "day": np.full(n, SPLIT - 1),
        "seg": np.zeros(n, int),
        "ms": 500 * ids,
        "a": np.full(n, 104),
        "b": np.full(n, 100),
        "bq": np.full(n, 10),
        "aq": np.full(n, 15),
        "px": np.full(n, 104),
        "vol": ids,
    }


class Horizons(unittest.TestCase):
    def test_next_packet_is_not_an_input(self):
        t = book(3641)
        (ix,) = grid(t)
        before = segment(t, ix, 1, np.random.default_rng(0))
        t["vol"][3601:] += 100
        t["bq"][3601:] = 100
        t["px"][3601:] = 100
        after = segment(t, ix, 1, np.random.default_rng(0))
        self.assertEqual(before["x"].shape, (2, 36))
        np.testing.assert_array_equal(before["x"][0], after["x"][0])
        self.assertEqual(after["y"][0, 0], 120)
        self.assertEqual(after["y"][0, 1], -120)
        self.assertNotEqual(before["x"][1, 4], after["x"][1, 4])
        self.assertEqual(before["tape"][0, 0, 0], 1)
        self.assertEqual(after["tape"][0, 0, 0], -101)

    def test_clock_never_uses_next_quote_or_spans_session_breaks(self):
        t = book(3641)
        t["ms"][3600] += 1
        (ix,) = grid(t)
        self.assertEqual(ix[3600], 3599)
        t["seg"][2000:] = 1
        self.assertEqual(list(grid(t)), [])

    def test_later_session_cannot_change_refill_law(self):
        t = book(20)
        t["day"][10:] = SPLIT
        t["seg"][10:] = 1
        original = refill(t, 1)
        t["b"][10::2] += 1
        np.testing.assert_array_equal(original, refill(t, 1))
        t["b"][2] += 1
        self.assertFalse(np.array_equal(original, refill(t, 1)))

    def test_label_symmetry_and_zero_trades(self):
        y = np.zeros((5, 8))
        y[:, 0] = [10, 10, 0, 10, 10]
        y[:, 1] = [-6, -2, 0, 2, 6]
        np.testing.assert_array_equal(labels(y, [12, 20, 40], [5, 10]), np.arange(5))

    def test_sell_mirror_and_omitted_fifth(self):
        def run(side):
            def row(price, order=0):
                return {
                    "bar": [price] * 4 + [abs(order)],
                    "whale": order,
                    "counterpart": [0, abs(order), 0],
                    "background_pos": [0, 0],
                    "scalper_pos": 0,
                    "scalper_sides": abs(order),
                    "scalper_mark": 0,
                }

            w = {
                "job": {"seed": 1, "direction": side, "dose": 3000, "retail": 4000},
                "idle": [row(10000)] * 480,
                "even": {"desk": {}},
                "adaptive": {"desk": {}},
            }
            live = w["idle"][:310]
            for wave in range(5):
                start = 60 + 50 * wave
                for j in range(30):
                    live[start + j] = row(10000 + side * j, side * 100)
            live[309] = dict(
                live[309],
                background_pos=[side * 200, -side * 13000],
                scalper_pos=side * 100,
                scalper_mark=12345,
            )
            w.update(
                live=live, relative=live, frozen=live, without_fifth=[row(10000)] * 50
            )
            return episode("p", "multi", w)

        for direction in (1, -1):
            result = run(direction)
            self.assertEqual(result["five"], 1)
            self.assertEqual(result["same_without"], 0)
            self.assertEqual(result["first_effect"], [29, 29, 29])
            self.assertEqual(result["fifth"], 29)
            self.assertEqual(result["exposure"]["direct"], [0, 15000, 0])
            self.assertEqual(result["exposure"]["after_five"], [2300, -100, 12800])
            self.assertEqual(result["exposure"]["scalpers_live"], [12345, 15000, 4845])

    def test_bootstrap_uses_seed_clusters(self):
        rows = [{"seed": seed, "x": x} for seed in (1, 2) for x in (5, -5)]
        self.assertEqual(grouped_diff(rows, lambda r: r["x"]), [0.0, 0.0, 0.0])
        self.assertIsNone(grouped_diff(rows, lambda _: np.nan))

    def test_same_minute_margin_exit_counts_both_sides(self):
        empty = {
            "bar": [100, 100, 100, 100, 0],
            "whale": 0,
            "flow": [0] * 7,
            "counterpart": [0, 0, 0],
            "scalper_pos": 0,
            "scalper_sides": 0,
            "scalper_mark": 0,
            "quotes": 120,
            "requested": 0,
        }
        idle = [empty] * 480
        bars = idle.copy()
        bars[67] = dict(
            empty,
            bar=[100, 101, 100, 100, 6],
            flow=[0] * 6 + [6],
            counterpart=[0, 0, 6],
        )
        desk = {
            "opened": 3,
            "closed": 3,
            "entry_value": 303,
            "exit_value": 300,
            "fees": 3,
            "net_flat": -6,
            "residual": 0,
        }
        funded = {"bars": bars, "desk": desk}
        result = {
            "idle": idle,
            "job": {
                "idle_only": False,
                "makers": 0,
                "retail": 0,
                "short": False,
                "direction": 1,
                "dose": 6000,
            },
            "live": idle[:310],
            "relative": idle[:310],
            "frozen": idle[:310],
            "without_fifth": idle[:50],
            "even": funded,
            "adaptive": funded,
        }
        verify(result)
        desk["fees"] = 0
        with self.assertRaises(AssertionError):
            verify(result)


if __name__ == "__main__":
    unittest.main()
