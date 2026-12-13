"""Tests for tick labels and paired intervention statistics."""

import json
import unittest

import numpy as np
from flow_report import paired_interval
from flow_train import (
    MODEL,
    book_rows,
    book_x,
    close_rows,
    close_x,
    sigmoid,
    single_lots,
    train,
)


def tape(n):
    return {
        key: np.full(n, value, dtype=np.int64)
        for key, value in (
            ("vol", 0),
            ("oi", 50),
            ("seg", 0),
            ("exact", 0),
            ("b", 100),
            ("a", 102),
            ("bq", 25),
            ("aq", 75),
            ("px", 100),
            ("day", 20260910),
        )
    } | {"ms": np.arange(n, dtype=np.int64) * 500}


class TestFlow(unittest.TestCase):
    def test_book_labels_use_future_only_in_target(self):
        t = tape(9)
        x, y, _, _ = book_rows(t)
        self.assertEqual(y.tolist(), [0] * 4)
        t["b"][2] = 99
        t["a"][6] = 104
        x2, y, _, _ = book_rows(t)
        np.testing.assert_array_equal(x2, x)
        self.assertEqual(y.tolist(), [1, 0, 0, 1])
        t["exact"][3:] = 1
        self.assertEqual(book_rows(t)[1].tolist(), [0, 1])

    def test_mirror_and_exported_rust_fixtures(self):
        m = json.loads((MODEL / "v.json").read_text("utf8"))
        x = book_x(100, 102, 25, 75, 100, 1)
        np.testing.assert_allclose(x, book_x(100, 102, 75, 25, 102, -1))
        self.assertAlmostEqual(
            float(sigmoid(x @ m["book"]["weights"])[0]), 0.2823695, places=6
        )
        z = close_x(np.array([1.0]), np.array([0.5]), np.array([-0.25]), 3)
        self.assertAlmostEqual(
            float(sigmoid(z @ m["close"]["weights"])[0]), 0.47126094, places=6
        )

    def test_only_clean_single_lot_events(self):
        t = tape(7)
        t["vol"][:] = [0, 1, 2, 3, 5, 6, 7]
        t["oi"][:] = [50, 49, 50, 50, 48, 47, 46]
        t["px"][[2, 5]] = [102, 101]
        t["seg"][6] = 1
        long, short = single_lots(t)
        self.assertEqual((long[1].tolist(), long[2].tolist()), ([1], [True]))
        self.assertEqual((short[1].tolist(), short[2].tolist()), ([2], [False]))

    def test_future_print_cannot_change_cost_or_enter_other_session(self):
        t = tape(18 * 120)
        i = 17 * 120
        t["vol"][i:] = 1
        t["oi"][i:] -= 1
        x, y, w, _ = close_rows(t, 4)
        self.assertEqual(y.tolist(), [1, 1, 1])
        self.assertAlmostEqual(w.sum(), 1.0)
        t["oi"][i:] += 2
        t["px"][-1] = 150
        other, y, _, _ = close_rows(t, 4)
        np.testing.assert_array_equal(other, x)
        self.assertFalse(y.any())
        t["seg"][i:] = 1
        self.assertEqual(len(close_rows(t, 4)[0]), 0)

    def test_test_labels_do_not_change_fitted_parameters(self):
        ids = np.arange(80)
        x = np.column_stack([np.ones(len(ids)), ids % 5])
        y = (ids % 3 == 0).astype(float)
        args = (x, y, np.ones(len(ids)), np.where(ids < 60, 20260901, 20261008))
        before, _ = train(args, 1)
        y[60:] = 1 - y[60:]
        after, _ = train(args, 1)
        self.assertEqual(before, after)

    def test_paired_interval_resamples_seeds_across_products(self):
        d = np.tile(np.array([-1.0, 3.0])[:, None], (4, 5))
        v = paired_interval(d, np.ones_like(d, dtype=bool), 2)
        self.assertEqual(v["ci"], [-1.0, 3.0])
        self.assertEqual(v["mean"], 1.0)
        self.assertEqual(v["clusters"], 2)
        self.assertIsNone(paired_interval(d, d < -1, 2))


if __name__ == "__main__":
    unittest.main()
