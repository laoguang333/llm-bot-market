"""Causality, finite budgets, independent decision clocks and branch accounting."""

import unittest

import numpy as np
from plan_data import CLOCKS, grids, measured, samples, targets
from plan_stats import BARS, inventory, waves


def tape(size):
    ix = np.arange(size)
    return {
        "a": np.full(size, 101),
        "b": np.full(size, 100),
        "px": np.full(size, 101),
        "bq": np.full(size, 20),
        "aq": np.full(size, 30),
        "vol": ix.copy(),
        "seg": ix * 0,
        "ms": ix * 500,
    }


def minute(t):
    starts = [
        [i, s, 100, 10, 7, 4, 3, 101, 99, 99, 101]
        for s in range(6)
        for i, h in enumerate(BARS)
        if (6 * t + s) % h == 0
    ]
    # No fills except a single partial long-clock aggressive trade.
    fills = [[0] * 4 for _ in BARS]
    fills[3][0] = int(t % 30 == 2) * 6
    expired = [[0] * 4 for _ in BARS]
    for i, h in enumerate(BARS):
        if (t + 1) * 6 % h == 0:
            expired[i] = [q * (6 if i == 0 else 1) for q in (10, 7, 4, 3)]
    if t % 30 == 29:
        expired[3][0] -= 6
    return {
        "plans": {
            "starts": starts,
            "fills": fills,
            "expired": expired,
            "waiting": [0] * 4,
        },
        "flow": [0, 0, 0, fills[3][0], 0, 0, 0],
        "requested": 17 * len(starts),
        "bar": [100, 101, 99, 100, 10],
        "whale": 0,
    }


class NativePlans(unittest.TestCase):
    def test_targets_are_future_but_all_inputs_are_causal(self):
        for h, n in CLOCKS:
            start = h * n
            t = tape(start + h + 1)

            def read(t=t, h=h, n=n):
                (ix,) = grids(t)
                return samples(measured(t, ix, 1, np.random.default_rng(14)), h, n)

            x, y, aligned = read()
            self.assertEqual(x.shape, (1, n * 4))
            self.assertTrue(aligned[0])
            np.testing.assert_array_equal(
                y[0, :16].reshape(4, 4).sum(0), [h, 0, 20, 30 + h]
            )
            # A much larger sell flow and a lower range in the next candle.
            t["px"][start + 1 :] = 95
            t["vol"][start + 1 :] += 99
            xx, yy, _ = read()
            np.testing.assert_array_equal(x, xx)
            self.assertEqual(yy[0, 1], h // 4 + 99)
            self.assertEqual(yy[0, 17], 7)
            self.assertNotEqual(y[0, 0], yy[0, 0])

    def test_segments_cannot_bridge_a_gap(self):
        t = tape(180)
        t["ms"][30] += 1
        (ix,) = grids(t)
        self.assertEqual(ix[30], 29)
        t["seg"][90:] = 1
        self.assertEqual(list(grids(t)), [])

    def test_label_mirroring_and_unchanged_training_thresholds(self):
        rng = np.random.default_rng(13)
        p = rng.integers(1, 90, size=(100, 24))
        fit = np.arange(len(p)) < 60
        y, volume, side = targets(p, fit)
        mirrored = p.reshape(-1, 12, 2)[:, :, ::-1].reshape(p.shape)
        np.testing.assert_array_equal(targets(mirrored, fit)[0], y // 5 * 5 + 4 - y % 5)
        p[60:] *= 100
        later, v, s = targets(p, fit)
        self.assertEqual((volume, side), (v, s))
        np.testing.assert_array_equal(later[:60], y[:60])

    def test_rollover_and_unfinished_long_clock(self):
        rows = [minute(t) for t in range(32)]
        first, _, _, _, left = inventory(rows)
        self.assertEqual(first[2, 3, 0], 10)
        self.assertEqual(first[3, 3, 0], 4)
        self.assertEqual(first[29, 3, 0], 4)
        self.assertEqual(left[29, 3, 0], 0)
        self.assertEqual(first[30, 3, 0], 10)
        rows[7]["plans"]["starts"].append([3, 0, 100, 1, 2, 3, 4, 105, 95, 99, 101])
        with self.assertRaises(AssertionError):
            inventory(rows)

    def test_support_is_measured_before_the_trade(self):
        data = [minute(t) for t in range(310)]
        refs = [[100, 100, 99, 99, 1] for _ in range(50)]
        w = {
            "live": data,
            "idle": data,
            "without_fifth": data[260:],
            "without_middle": [refs] * 3,
            "job": {"direction": 1, "dose": 10},
        }
        events = waves(w)["waves"]
        self.assertEqual([e["votes"] for e in events], [4, 3, 3, 4, 3])
        self.assertEqual([e["effect"] for e in events], [0, 1, 1, 1, 0])
        w["job"]["direction"] = -1
        self.assertEqual([e["votes"] for e in waves(w)["waves"]], [0, 1, 1, 0, 1])


if __name__ == "__main__":
    unittest.main()
