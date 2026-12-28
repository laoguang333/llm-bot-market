"""Check level accounting and identity tracking without a local V4 run."""

import unittest

from script.dividend.experiment.sell.cascade import cohort, interval, trace_book, wall


class Cascade(unittest.TestCase):
    def setUp(self):
        self.roles = {0: "rotation", 1: "discount", 2: "carry", 804: "fund_tide", 807: "external"}
        self.row = {
            "support": {
                "book": {
                    "changes": [
                        [0, -1, 100, 7],
                        [0, -1, -103, 10],
                        [1, 0, 100, -5],
                        [1, 1, 100, 3],
                        [1, 2, 100, -1],
                        [2, 0, 100, -4],
                        [2, 804, 98, 12],
                        [2, 804, -103, -5],
                        [3, 0, 98, -12],
                        [4, 2, 97, 9],
                    ]
                }
            },
            "prints": [
                [1, 100, -5, 0, 1],
                [2, 100, -4, 0, 1],
                [2, 103, 5, 804, 1],
                [3, 98, -12, 0, 804],
            ],
            "bids": [],
            "mute": None,
        }

    def test_depletion_and_replenishment_at_one_price(self):
        trace = trace_book(self.row, self.roles)
        q = wall(self.row, trace, 100, 1, 2)
        self.assertEqual(
            (q["opening"], q["posted"], q["withdrawn"], q["hit"], q["end_qty"]), (7, 3, 1, 9, 0)
        )
        s = interval(self.row, trace, 1, 4)
        self.assertEqual((s["sell"], s["buy"], s["absorbed"]), (21, 5, 5))
        self.assertEqual((s["no_bid_funds"], s["no_bid_end"]), (2, 1))
        self.assertEqual(s["near"], 4 + 12 + 0 + 9)

    def test_still_a_bid_if_passive_fill_during_pause(self):
        self.row["mute"] = {"styles": ["discount"], "start": 2, "end": 3, "side": "Buy"}
        trace_book(self.row, self.roles)
        self.row["mute"]["start"] = 1
        with self.assertRaisesRegex(ValueError, "cohort restriction"):
            trace_book(self.row, self.roles)

    def test_unobserved_fill_rejected(self):
        self.row["prints"][0][2] = -8
        with self.assertRaisesRegex(ValueError, "trade beyond"):
            trace_book(self.row, self.roles)

    def test_tracks_the_same_sellers_after_the_low(self):
        row = {
            "prints": [[66, 100, 6, 1, 0], [81, 98, -3, 0, 2], [83, 97, 1, 0, 2], [85, 98, -5, 1, 2]],
            "support": {"book": {"opening": [15, 15, 10]}},
        }
        before, after = cohort(row, self.roles, "all")[:2]
        self.assertEqual((before["slots"], before["sold"], before["end_inventory"]), (1, 6, 9))
        self.assertEqual(
            (after["selling"], after["sold"], after["bought"], after["end_inventory"]), (1, 3, 1, 7)
        )


if __name__ == "__main__":
    unittest.main()
