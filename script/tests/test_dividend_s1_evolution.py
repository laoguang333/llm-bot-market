"""Small audits for the S1 rebound experiment, independent of local V4 binaries."""

import csv
import unittest
from collections import defaultdict

import numpy as np

from script.dividend.analysis.reentry import later
from script.dividend.analysis.episodes.s1_episode import DEST
from script.dividend.analysis.episodes.s1_evolution import (
    ANCHOR,
    CASE,
    CLOSE,
    FIRST,
    HORIZON,
    NEXT,
    PREFIX,
    SECOND,
    TRACE,
    bid_support,
    floor,
    four,
    interventions,
    restarts,
    rotation_flow,
    same_prefix,
    turns,
)
from script.dividend.experiment.sell.cascade import inventory, trace_book
from script.dividend.experiment.sell.detail import aggregate


def table(filename):
    with (DEST / filename).open(encoding="utf8") as f:
        return list(csv.DictReader(f))


class Evolution(unittest.TestCase):
    def test_clock(self):
        self.assertEqual((ANCHOR, ANCHOR + CLOSE, later(CASE["at"], HORIZON)), (438477, 438959, 439349))
        p = interventions()
        self.assertTrue(all(r["sell_ticks"] == 0 for r in p.values()))
        self.assertEqual(p["both_9"]["pause"]["start"], 4)
        self.assertEqual(p["both_9"]["mute"]["end"], 12)
        self.assertEqual(p["both_482"]["mute"]["end"], TRACE)
        self.assertEqual((p["both_second"]["pause"]["start"], p["both_second"]["mute"]["end"]), (54, 67))
        self.assertEqual(p["funds_resume_9"]["pause"]["end"], 12)
        self.assertEqual(p["rotation_resume_9"]["mute"]["end"], 12)
        self.assertFalse(any(r.get("pause", {}).get("clear") for r in p.values()))

    def test_no_zero_lows_or_stale_close_breakouts(self):
        b = np.zeros((7, 5), int)
        self.assertIsNone(floor(b))
        b[:, 2:4] = 2449
        b[:, 4] = 16
        b[2, 4] = 0
        b[2, 2] = 0
        self.assertEqual(floor(b), 2449)
        self.assertEqual(four(b, 2448), 32)
        b[-1, 3] = 2448
        self.assertIsNone(four(b, 2448))

    def test_admission_and_pending_inventory(self):
        row = {
            "support": {
                "book": {
                    "entries": [[2, 0, "rotation", 3, 6]],
                    "opening": [10, 30],
                    "changes": [[0, -1, -100, 8], [1, 0, -100, -3], [2, 0, -100, -4]],
                }
            },
            "prints": [[1, 100, 3, 0, 1], [2, 100, 4, 0, 1]],
            "mute": None,
            "bids": [],
        }
        roles = {0: "carry", 1: "maker"}
        self.assertEqual(inventory(row, 1).tolist(), [13, 27])
        self.assertEqual(inventory(row, 2).tolist(), [23, 23])
        self.assertEqual(rotation_flow(row, roles, {0: 2, 1: 0})[:2].tolist(), [0, 4])
        trace_book(row, roles, 2)
        self.assertEqual(roles[0], "carry")
        row["mute"] = {"start": 2, "end": 2, "side": "Buy", "styles": ["rotation"]}
        with self.assertRaisesRegex(ValueError, "restriction"):
            trace_book(row, roles, 2)

    def test_restarts_and_session_end(self):
        p = restarts()
        self.assertEqual(later(ANCHOR, NEXT), 440159)
        self.assertEqual(later(ANCHOR, CLOSE + 1), 439200)
        for delay, end in ((50, CLOSE), (CLOSE, NEXT)):
            for who, first, second in (("funds", "pause", "mute"), ("rotation", "mute", "pause")):
                plan = p[f"{who}_back_{delay}"]
                self.assertEqual(plan[first]["end"], PREFIX + delay)
                self.assertEqual(plan[second]["end"], PREFIX + end)
        self.assertEqual(p["both_50"], interventions()["both_50"])
        self.assertEqual(p["both_1442"]["mute"]["end"], NEXT + PREFIX)

    def test_new_occupant_is_not_a_returning_seller(self):
        roles, gen = {0: "rotation", 1: "discount"}, {0: 0, 1: 0}
        through = PREFIX + NEXT
        row = {
            "support": {"book": {"entries": [[PREFIX + 101, 0, "rotation", 1, 0]]}},
            "prints": [
                [t + PREFIX, 2400, q, 0, 1]
                for t, q in ((1, -4), (50, 2), (51, -7), (101, 10), (201, 1), (483, 1), (633, -2))
            ],
        }
        tape = aggregate(row["prints"], 1, through)
        rotation = rotation_flow(row, roles, gen, through)
        stages = list(turns("test", row, roles, gen, through, tape, rotation))
        self.assertEqual(stages[1]["returned_buyers"], 1)
        self.assertEqual(stages[3]["prior_net_sellers"], 1)
        self.assertEqual(stages[3]["returned_buyers"], 0)
        self.assertEqual(stages[3]["rotation"], 10)

    def test_exported_pullbacks(self):
        rows = table("pullbacks.csv")
        self.assertEqual(len(rows), 180)
        for names, lo, hi, lows in [
            (FIRST, 1, 9, [2426, 2413, 2418, 2396]),
            (SECOND, 51, 64, [2468, 2458, 2452, 2419]),
        ]:
            for label, price in zip(names, lows, strict=True):
                tape = [r for r in rows if r["path"] == label and lo <= int(r["offset"]) <= hi]
                self.assertEqual(len(tape), hi - lo + 1)
                self.assertEqual(min(int(r["low"]) for r in tape if int(r["volume"])), price)
                self.assertTrue(
                    all(int(r["active_buy"]) + int(r["active_sell"]) == int(r["volume"]) for r in tape)
                )
        empty = [
            int(r["offset"])
            for r in rows
            if r["path"] == "both_9" and int(r["offset"]) <= 9 and not int(r["near_bid"])
        ]
        self.assertEqual(empty, [6, 8])
        summary = {r["name"]: r for r in table("evolution.csv")}
        self.assertEqual(len(summary), 1 + len(interventions()))
        self.assertEqual(int(summary["both_50"]["low_50"]), 2324)
        self.assertEqual(int(summary["both_50"]["four_2607"]), 292)
        self.assertEqual(int(summary["both_482"]["close_day"]), 2192)

    def test_exported_restarts(self):
        paths = {"base", *restarts()}
        bars = defaultdict(list)
        for r in table("restart-bars.csv"):
            bars[r["path"]].append(r)
        self.assertEqual(set(bars), paths)
        for r in table("restart.csv"):
            data = bars[r["name"]]
            self.assertEqual([int(b["offset"]) for b in data], list(range(2, NEXT + 1, 5)))
            self.assertEqual(data[TRACE // 5 - 1]["close"], r["close_day"])
            self.assertEqual(data[-1]["close"], r["close_next"])
            self.assertTrue(all(int(b["tick"]) == later(ANCHOR, int(b["offset"])) for b in data))
            self.assertTrue(
                all(int(b["active_buy"]) + int(b["active_sell"]) == int(b["volume"]) for b in data)
            )
            lookup = np.asarray(
                [[int(b[k]) for k in ("open", "high", "low", "close", "volume")] for b in data]
            )
            self.assertEqual(str(four(lookup, 2607) or ""), r["four_2607"])
        for label in ("funds_back_482", "rotation_back_482", "both_1442"):
            self.assertEqual(
                [(b["close"], b["volume"]) for b in bars[label][: TRACE // 5]],
                [(b["close"], b["volume"]) for b in bars["both_482"][: TRACE // 5]],
            )
        after = [r for r in table("turns.csv") if r["name"] == "both_50" and int(r["from"]) == 101]
        self.assertEqual(len(after), 1)
        self.assertEqual(
            [int(after[0][k]) for k in ("prior_net_sellers", "returned_buyers", "returned_net_after")],
            [58, 43, 1503],
        )

    def test_better_bid_counts_only_actual_improvements_once_per_tick(self):
        people = {0: "rotation", 1: "fund_north"}
        start = TRACE + 1
        events = [
            (start, 0, "rotation", 100, 101, {}, {101: 4}, {}),
            (start, 1, "fund_north", 101, 102, {}, {102: 4}, {}),
            (start + 1, 0, "rotation", None, 101, {}, {101: 4}, {}),
            (start + 2, 1, "fund_north", 102, 102, {}, {102: 8}, {}),
        ]
        row = {"prints": [[start, 102, -3, 0, 1], [start + 2, 103, 1, 0, 1]], "support": {"book": {}}}
        day, late = bid_support("test", events, row, people, {0: 0, 1: 0})
        self.assertEqual(day["lift_ticks_any"], 1)
        self.assertEqual(day["funds_lift_ticks"] + day["rotation_lift_ticks"], 2)
        self.assertEqual((day["funds_passive_buy"], day["funds_net"], day["rotation_net"]), (3, 2, -2))
        self.assertEqual(late["lift_ticks_any"], 0)

    def test_paired_close_and_order_flow(self):
        prices = {r["name"]: r for r in table("restart.csv")}
        names = ["both_482", "funds_back_482", "rotation_back_482", "both_1442"]
        for col, want in [
            ("close_day", [2192] * 4),
            ("open_483_1442", [2191] * 4),
            ("close_next", [3015, 2387, 2386, 1998]),
        ]:
            self.assertEqual([int(prices[n][col]) for n in names], want)
        bids = {r["name"]: r for r in table("bids.csv") if int(r["from"]) == CLOSE + 1}
        self.assertEqual([int(bids[n]["lift_ticks_any"]) for n in names], [501, 218, 311, 0])
        for name, row in bids.items():
            for who in ("funds", "rotation"):
                buy = int(row[f"{who}_active_buy"]) + int(row[f"{who}_passive_buy"])
                self.assertEqual(buy - int(row[f"{who}_sell"]), int(prices[name][f"{who}_483_1442"]))

    def test_same_prefix_includes_book_and_participants(self):
        def sample(actor):
            return {"prints": [], "support": {"book": {"changes": [[3, actor, 100, 4]]}}}

        same_prefix(sample(1), sample(2), 2)
        with self.assertRaisesRegex(ValueError, "prefix"):
            same_prefix(sample(1), sample(2), 3)


if __name__ == "__main__":
    unittest.main()
