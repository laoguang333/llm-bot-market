"""Small deterministic checks for the offline study, no local archives needed."""

import unittest

import numpy as np

from .__main__ import FOLLOW, starts
from .curves import pair_indices
from .impact import ci
from .natural import follow_quotes
from .phase import analyze


def tape():
    # Exactly one eligible event, at index 1. Its last follow-up is index 11.
    return {
        "day": np.ones(12, dtype=int),
        "ms": np.arange(12) * 500,
        "bid": np.full(12, 99),
        "ask": np.full(12, 100),
        "last": np.full(12, 100),
        "volume": np.full(12, 10),
        "bq": np.full(12, 10),
        "aq": np.full(12, 10),
    }


def events(d, gap=None):
    adjacent = np.arange(12) > 0
    if gap is not None:
        adjacent[gap] = False
    return follow_quotes(d, adjacent)


class EventTests(unittest.TestCase):
    def test_revisit_can_be_temporary_and_is_symmetric(self):
        for field, price in (("ask", 101), ("bid", 98)):
            d = tape()
            d[field][1:] = price
            d["last"][1] = price
            d[field][3] = d[field][0]
            e = events(d)
            self.assertEqual(e["sweep"].tolist(), [True])
            self.assertFalse(e["ret1"][0])
            self.assertTrue(e["ret2"][0])
            self.assertTrue(e["ret10"][0])
            self.assertFalse(e["inside10"][0])

    def test_breaks_invalidate_the_entire_event(self):
        d = tape()
        d["last"][1] = d["ask"][1] = 101
        for gap in (1, 2, 6, 11):
            self.assertEqual(events(d, gap)["observed_sides"], 0)

    def test_move_needs_volume_and_a_print_through_the_old_price(self):
        d = tape()
        d["ask"][1] = 101
        self.assertEqual(len(events(d)["jump"]), 0)
        d["last"][1] = 101
        d["volume"][1] = 9
        self.assertEqual(len(events(d)["jump"]), 0)

    def test_return_after_price_change_is_not_same_price_refill(self):
        d = tape()
        d["aq"][1:3] = 5
        e = events(d)
        self.assertTrue(e["loss"][0])
        self.assertFalse(e["fill1"][0])
        self.assertTrue(e["fill2"][0])
        d["ask"][2] += 1
        self.assertFalse(events(d)["fill10"][0])


class PairingTests(unittest.TestCase):
    def test_schedule_keeps_open_separate_and_all_paths_in_session(self):
        for count in (1, 24, 60):
            times = starts(111001, count)
            self.assertEqual(times, starts(111001, count))
            self.assertEqual(times[0], 0)
            self.assertEqual(len(set(times)), count + 1)
            self.assertLessEqual(max(times) + max(FOLLOW), 480 * 120)

    def test_curve_comparison_excludes_pilots_and_aligns_missing_sides(self):
        names = ["seed", "start", "side"]
        a = np.array(
            [(1, 10, 1), (2, 10, -1), (2, 10, 1), (2, 20, -1)],
            dtype=[(k, int) for k in names],
        )
        b = a[[3, 0, 1]]
        self.assertEqual(pair_indices(a, b, 1), ([1, 3], [2, 0]))
        with self.assertRaises(ValueError):
            pair_indices(a, b, 2)
        with self.assertRaises(AssertionError):
            pair_indices(a, b[[0, 0]], 0)

    def test_cluster_resampling_preserves_both_directions(self):
        self.assertEqual(ci(np.array([4, -4, 7, -7]), np.array([1, 1, 2, 2])), [0, 0])

    def test_only_use_common_minute_direction_pairs(self):
        names = (
            "seed start side target q20 q120 last20 last120 mid120 last140 last240 "
            "displayed allowed net120_0 net120_2"
        )
        rows = np.zeros(4, dtype=[(k, int) for k in names.split()])
        rows["seed"] = 7
        rows["start"] = [120, 220, 120, 340]
        rows["side"] = [1, 1, -1, -1]
        rows["last120"] = [10, 12, 99, 13]
        rows["target"] = 500
        rows["q120"] = [500, 499, 500, 500]
        result = analyze(rows)[100]
        self.assertEqual(result["n"], 1)
        self.assertEqual(result["diff"], 2)
        self.assertEqual(result["both_filled"]["n"], 0)
