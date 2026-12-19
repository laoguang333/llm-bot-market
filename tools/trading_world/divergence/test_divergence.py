"""No archives needed. Check event time, intervention eligibility and denominators."""

import itertools
import unittest

import numpy as np

from .events import Tape, schedule, space
from .measure import entrants, snapshot, stopped_cohorts
from .recheck import AGES, follow
from .stats import means, overlap


def rally(later=100, late_bid=0):
    c = [100] * 31 + [102, 104, 106, 106, 107, 108] + [later] * 60
    rows = []
    for i, (a, b) in enumerate(itertools.pairwise(c)):
        row = {
            "bar": [a, max(a, b), min(a, b), b, 60],
            "quote": [b - 1, b + 1, 8, 7],
            "net": [0, 0, 0, 0],
            "demand": [8, 4, 0, 0, 0, 0],
            "filled": [[0, 0] for _ in range(7)],
        }
        if i == 32:
            row["demand"] = [8, 4, 4, 4, 16, 0]
            row["filled"][0][0] = 12
        elif i == 35 and late_bid:
            row["demand"] = [8, 4, 4, 3, late_bid, 0]
        rows.append(row)
    return Tape(4, {"rows": rows, "exits": []})


class TestSignals(unittest.TestCase):
    def test_no_future_filtering_or_delayed_intervention(self):
        for price in (95, 108, 119):
            tape = rally(price)
            self.assertEqual(tape.rallies().tolist(), [36])
            self.assertEqual(tape.classify(tape.rallies()).tolist(), [0])
            first = next(iter(schedule(tape)))
            self.assertEqual((first["at"], first["duration"]), (33, 3))
            s = snapshot(tape, tape.rallies(), detailed=True)
            self.assertEqual(s["change60"][0], price - 108)
            self.assertEqual(s["half60"][0], price <= 104)
            self.assertEqual(s["path"][0, 6], 0)
            self.assertEqual(s["held"][0], 12)
        self.assertEqual(space([10, 15, 39, 40, 41, 80], 30).tolist(), [10, 40, 80])

    def test_unfilled_orders_and_thresholds(self):
        for lots, group in ((0, 0), (4, 1), (5, 2), (12, 3)):
            tape = rally(late_bid=lots)
            t = tape.rallies()
            self.assertEqual(tape.classify(t).tolist(), [group])
            self.assertEqual(tape.classify(t, fill=True).tolist(), [0])
            starts = [x["at"] for x in schedule(tape)]
            self.assertEqual(starts[0], 33)
            self.assertEqual(36 in starts, group == 0)

    def test_two_highs_require_a_pullback_and_reference_the_earlier_burst(self):
        tape = rally()
        tape.close[34:43] = [105, 104, 101, 102, 103, 103, 105, 106, 107]
        recent, prior = tape.second_highs()
        self.assertEqual((recent.tolist(), prior.tolist()), ([42], [33]))
        sample = snapshot(tape, recent, first=prior)
        self.assertEqual(sample["bids"].tolist(), [16])
        self.assertEqual(sample["kind"].tolist(), [0])
        tape.close[34:40] = 104
        self.assertEqual(len(tape.second_highs()[0]), 0)

    def test_partial_sales_exclude_unrelated_holdings(self):
        tape = rally()
        tape.exits = np.array(
            [
                [29, 34, 1, 3],
                [32, 35, 2, 1],
                [32, 36, 1, 3],
                [36, 37, 1, 4],
                [32, 41, 4, 2],
                [32, 42, 3, 6],
            ]
        )
        tape.flow["stop_sell"][[36, 37]] = [3, 4]
        tape.cum["stop_sell"] = np.r_[0, tape.flow["stop_sell"].cumsum()]
        out = entrants(tape, np.array([36]), 6)
        self.assertEqual(out[:, 0].tolist(), [1, 3, 0, 0, 2])
        s = snapshot(tape, np.array([36]), detailed=True)
        self.assertEqual(s["held"][0], 11)
        self.assertEqual(s["sold60"][0], 5)
        self.assertEqual(s["sold180"][0], 11)
        self.assertEqual(s["minute_stopped_new"][0], 4)
        self.assertEqual(s["minute_stopped_recent"][0], 3)

    def test_entry_age_bins_use_original_bar_numbers_in_a_fork(self):
        tape = rally()
        tape.exits = np.array(
            [
                [4, 199, 1, 1],
                [18, 200, 1, 2],
                [20, 200, 1, 1],
                [169, 200, 1, 4],
                [190, 201, 1, 5],
                [193, 201, 1, 3],
                [194, 201, 1, 2],
                [194, 202, 2, 4],
                [201, 203, 1, 5],
                [55, 206, 1, 8],
            ]
        )
        out = stopped_cohorts(tape, 200, 6)
        self.assertEqual(out.tolist(), [5, 2, 8, 5, 2])

    def test_review_matches_cost_exposure_and_actual_partial_exits(self):
        tape = rally(later=100)
        tape.exits = np.array([[32, 37, 1, 3], [32, 42, 2, 1]])
        orders = [[32, 37, 4], [36, 38, 6], [31, 35, 5]]
        data = []
        for age in AGES:
            held = 12 - 3 * int(age > 1) - int(age > 6)
            data.append(
                {
                    "at": 36,
                    "age": age,
                    "held": held,
                    "unseen": 12 if not age else 4,
                    "loss_unseen": 2,
                    "loss_never_seen_at_loss": 3,
                    "loss": 4,
                    "stop": 3,
                    "stop_unseen": 1,
                    "stop_never_seen_at_loss": 2,
                }
            )
        r = {(k, age): totals for _, k, age, totals in follow(tape, data, orders)}
        self.assertEqual(r["all", 1]["stop_asked"], 0)
        self.assertEqual(r["half", 6]["stop_asked"], 4)
        self.assertEqual(r["half", 6]["stop_filled"], 3)
        self.assertEqual(r["all", 6]["initial"], 12)
        self.assertEqual(r["all", 6]["held"], 9)
        self.assertEqual(r["all", 18]["held"], 8)
        with self.assertRaises(ValueError):
            list(follow(tape, data, []))
        with self.assertRaises(ValueError):
            list(follow(tape, data[1:], orders))

    def test_pooled_events_and_fractional_weights(self):
        result = means(np.array([0, 0, 1]), {"x": [1, 0, 0]})
        self.assertAlmostEqual(result["x"][0], 1 / 3)
        # Same price bands, two different phases. In each phase the
        # repeated side has twice the size of the other arm.
        x = dict.fromkeys(
            (
                "code",
                "early",
                "late",
                "bids",
                "vol",
                "last_volume",
                "last_ready",
                "last10",
                "prior_range",
            ),
            np.ones(7),
        )
        x.update(
            at=np.array([6, 6, 6, 7, 7, 7, 8]),
            seed=np.array([0, 0, 0, 1, 1, 1, 1]),
            kind=np.array([0, 0, 3, 0, 3, 3, 0]),
        )
        for k in ("down60", "half60", "change60", "down180", "change180"):
            x[k] = np.array([1, 0, 1, 1, 0, 0, 1])
        matched = overlap(x)
        self.assertEqual(matched["n"], [3, 3])
        self.assertAlmostEqual(matched["difference"]["down60"][0], 0.25)
