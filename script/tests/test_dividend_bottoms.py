"""No engine or local audit required. Exercise timing, lot bounds, and the portable ledgers."""

import csv
import unittest
from collections import Counter
from unittest.mock import patch

import numpy as np

from script.dividend.analysis.episodes.bottom_accounts import groups, previous_lot, rates, retained, transfer
from script.dividend.analysis.episodes.bottoms import (
    AHEAD,
    DEST,
    MODELS,
    SESSION,
    auc,
    candidates,
    early_features,
    features,
    load_events,
    outcome,
    predictions,
)
from script.dividend.analysis.macd import Point
from script.dividend.analysis.reentry import clock
from script.dividend.analysis.episodes.s1_rotation import audit_restriction


def read(name):
    with (DEST / name).open(encoding="utf8") as f:
        return list(csv.DictReader(f))


class Timing(unittest.TestCase):
    def test_first_confirmation_not_last_equal_low(self):
        x = np.tile([100, 101, 99, 100, 9], (300, 1))
        x[200, 1] = 108
        x[206, 2] = 90
        x[212, 1] = 104
        x[218, 2] = x[224, 2] = 92

        def points(d):
            return tuple(
                Point(k, i, i + 1, s, int(x[i, 1]), int(x[i, 2]))
                for k, (i, s) in enumerate(((200, 1), (206, -1), (212, 1), (d, -1)))
            )

        with patch(
            "script.dividend.analysis.episodes.bottoms.snapshots", return_value=[(6, points(218)), (6, points(224))]
        ):
            self.assertEqual(list(candidates(x)), [(200, 206, 212, 218, 219)])
        args = (200, 206, 212, 218, 219)
        info = features(x, args)
        w = early_features(info, x)
        x[228:] = [90, 91, 80, 84, 400]
        self.assertEqual(features(x, args), info)
        self.assertEqual(early_features(info, x), w)
        x[227, 2] = 89
        self.assertFalse(early_features(info, x))

    def test_one_excursion_does_not_decide_the_label(self):
        limits = {"r": 105, "floor": 95}
        x = np.tile([100, 101, 99, 100, 13], (AHEAD, 1))
        x[1, 1] = 123
        x[4, 2] = 89
        r = outcome(limits, x)
        self.assertEqual((r["over"], r["under"], r["result"]), (1, 1, "range"))
        x[-5:, 3] = 106
        self.assertEqual(outcome(limits, x)["result"], "up")
        x[-5:, 3] = 91
        self.assertEqual(outcome(limits, x)["result"], "down")
        with self.assertRaises(ValueError):
            outcome(limits, x[:-1])

    def test_held_out_response_never_in_fit(self):
        train = [{"result": "up" if j % 3 else "down", "x": j} for j in range(10)]
        first = [{"x": 3, "result": "up"}]
        second = [{"x": 3, "result": "down", "kept": 9000}, {"x": -1e9}]
        self.assertAlmostEqual(predictions(train, first, ["x"])[0], predictions(train, second, ["x"])[0])
        for fields in MODELS.values():
            self.assertFalse(
                any(
                    k.startswith(("early_", "future_")) or k in ("median", "kept", "result")
                    for k in fields
                )
            )


class Accounts(unittest.TestCase):
    def test_incumbent_risk_and_net_weights(self):
        score = rates(
            np.array([0, 1, 2]), np.array([0, 1, 3]), np.array([20, 80, 30]), np.array([80, 20, 5, 100])
        )
        self.assertTrue(np.isnan(score[3]))
        r = transfer(np.array([-15, 10, 0, 5]), score)
        self.assertAlmostEqual(r["transfer"], 0.6)
        self.assertEqual((r["known_out"], r["known_in"], r["moved"]), (15, 10, 15))
        self.assertEqual(
            groups(np.array([-15, 10, 0, 5]), np.array([9, -1, -2, -6]), np.array([1, 1, 1, 0], bool)),
            (-1, 9, -2),
        )

    def test_sales_charged_to_new_lot_before_old_inventory(self):
        net = np.array([15, -24, 3, 6])
        r = retained(net, np.array([4, 5, 0, 0]), np.array([True, True, True, False]))
        self.assertEqual(r, {"kept": 14, "no_sale": 3, "replaced": 6})
        start = (None, [0, 1], [2, 2], [20, 5])
        tail = (None, [2, 2], [0, 1], [10, 8])
        score = previous_lot((start, tail), 3)
        np.testing.assert_allclose(score, [0.5, 1.0, np.nan])

    def test_a_new_incumbent_is_not_the_former_buyer(self):
        row = {
            "mute": {"follow": {"members": [[3, 1]], "except": False, "start": 8, "end": 11}},
            "support": {"book": {"entries": [[9, 3, "rotation", 2, 0]]}},
        }

        def event(t):
            return (t, 3, "rotation", 100, 101, {}, {101: 4}, {})

        audit_restriction(row, [event(9)], {3: 1})
        with self.assertRaises(ValueError):
            audit_restriction(row, [event(8)], {3: 1})
        row["mute"]["follow"]["mode"] = "PassiveBuy"
        audit_restriction(row, [event(8)], {3: 1})
        row["mute"]["follow"]["mode"] = "JoinBid"
        with self.assertRaises(ValueError):
            audit_restriction(row, [event(8)], {3: 1})


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = load_events()

    def test_temporal_holdout_and_counts(self):
        self.assertEqual(
            Counter(r["result"] for r in self.records), {"up": 270, "down": 142, "range": 1343}
        )
        last = {}
        for r in self.records:
            t = clock(r["at"]) // 5
            self.assertGreaterEqual(t, 330 * SESSION)
            self.assertLess(t + AHEAD, 495 * SESSION)
            self.assertGreaterEqual(t - last.get(r["stock"], 0), AHEAD)
            last[r["stock"]] = t
            self.assertTrue(0 <= r["no_sale"] <= r["kept"] <= r["moved"] <= r["volume"])
            self.assertAlmostEqual(
                r["future_rot"], r["future_flip"] + r["future_add"] + r["future_flat"]
            )
        self.assertEqual(sum(r["exact"] for r in self.records), 617)
        self.assertEqual(sum("change40" in r for r in self.records), 1031)
        self.assertEqual(sum(r["inside"] >= 0.5 for r in self.records), 926)

    def test_direction_comparison_includes_ties(self):
        self.assertEqual(auc([{"result": k, "x": 1} for k in ["up", "down"]], "x"), 0.5)
        resolved = [r for r in self.records if r["result"] != "range"]
        for k, x in [("dir_kv", 0.5972), ("dir_with_transfer", 0.5971), ("dir_with_orders", 0.6864)]:
            self.assertAlmostEqual(auc(resolved, k), x, 4)
        self.assertAlmostEqual(
            auc([r for r in resolved if "change40" in r], "wait_dir_tape40"), 0.6608, 4
        )

    def test_two_tapes_equal_horizon(self):
        data = read("bottom-bars.csv")
        for name, at, before, after in [("S1", 439369, 1083, 4625), ("S2", 578594, 1650, -2066)]:
            group = [r for r in data if r["stock"] == name]
            self.assertEqual([int(r["offset"]) for r in group], list(range(-195, 201, 5)))
            self.assertEqual(
                [clock(int(r["tick"])) for r in group], [clock(at) + int(r["offset"]) for r in group]
            )
            a = next(i for i, r in enumerate(group) if r["pivot"] == "a")
            self.assertEqual(sum(int(r["rotation"]) for r in group[a + 1 : 40]), before)
            self.assertEqual(sum(int(r["rotation"]) for r in group[40:]), after)

    def test_interventions_keep_a_common_history(self):
        paths = read("rotation-paths.csv")
        summary = {r["path"]: r for r in read("rotation-pause.csv")}
        self.assertEqual(len(paths), 8 * 192)

        def candles(name):
            return [{k: int(v) for k, v in r.items() if k != "path"} for r in paths if r["path"] == name]

        ref = candles("restored")
        for name, stat in summary.items():
            data = candles(name)
            self.assertEqual([r["end"] for r in data], list(range(5, 961, 5)))
            same = 52 if name == "two_ticks" else 41
            self.assertEqual(data[:same], ref[:same])
            during = data[41:75]
            self.assertEqual(min(r["low"] for r in during if r["volume"]), int(stat["low"]))
            self.assertEqual(max(r["high"] for r in during), int(stat["high"]))
            self.assertEqual(during[-1]["close"], int(stat["close375"]))
            self.assertEqual(data[-1]["close"], int(stat["close960"]))
            for k in ("rotation_active", "rotation_passive", "active_buy", "volume"):
                self.assertEqual(sum(r[k] for r in during), int(stat[k]))
            net = sum(r["rotation_net"] for r in during)
            self.assertEqual(net, int(stat["others_net"]) + int(stat["old_net"]))
            self.assertEqual(
                net,
                int(stat["rotation_active"])
                + int(stat["rotation_passive"])
                - int(stat["rotation_sold"]),
            )
        for name in ("passive", "join_bid", "stop_all"):
            self.assertEqual(int(summary[name]["rotation_active"]), 0)
        self.assertEqual(int(summary["join_bid"]["rotation_lift"]), 0)
        self.assertEqual(int(summary["restored"]["close375"]), 2340)
        self.assertEqual(int(summary["stop_others"]["high"]), 2248)
        self.assertEqual(int(summary["two_ticks"]["bid265"]), 2231)
        self.assertEqual(int(summary["stop_all"]["close375"]), 2144)

    def test_passive_breakout_handoff(self):
        data = read("join-bid.csv")
        self.assertEqual([int(r["session_tick"]) for r in data], list(range(206, 376)))

        def totals(first, last):
            rows = [r for r in data if first <= int(r["session_tick"]) <= last]
            return tuple(
                sum(int(r[k]) for r in rows)
                for k in ("flow_net", "rotation_net", "raises", "flow_raises", "rotation_caught")
            )

        self.assertEqual(totals(206, 375), (-770, 2871, 108, 61, 4232))
        self.assertEqual(totals(334, 345), (286, 40, 51, 35, 90))
        self.assertEqual(totals(346, 375), (-326, 1596, 3, 1, 1625))
        self.assertEqual([int(data[t - 206]["bid"]) for t in (333, 345, 375)], [2224, 2294, 2283])

    def test_cohort_ledger_and_raising_bids(self):
        rows = read("rotation-cohorts.csv")
        for stop in (263, 265, 370, 375, 960):
            rr = {r["group"]: r for r in rows if int(r["through"]) == stop}
            for k in ("bought", "sold", "net", "moved", "kept", "untouched"):
                self.assertEqual(
                    int(rr["rotation"][k]),
                    sum(int(rr[key][k]) for key in ("net_buy", "net_sell", "silent", "even")),
                )
                self.assertEqual(int(rr["rotation"][k]) + int(rr["other"][k]), int(rr["all"][k]))
        orders = read("breakout.csv")
        moves = [r for r in orders if r["bid_before"] != r["bid_after"]]
        self.assertEqual(
            [int(r["bid_after"]) for r in moves],
            [2233, 2234, 2235, 2236, 2237, 2238, 2239, 2238, 2239, 2240],
        )
        self.assertEqual(
            (moves[0]["slot"], moves[0]["center_sell"], moves[0]["hits"]), ("100", "17", "-2233:3")
        )


class BuyerFollowup(unittest.TestCase):
    def test_replacement_is_not_an_old_buyer(self):
        from script.dividend.analysis.episodes.bottom_flow import label, split

        old, replacement = ("rotation", 9, 1), ("rotation", 9, 2)
        other = ("flow", 1, 0)
        before, after = split([(1, 4, old, other), (2, 3, other, replacement)], 1)
        self.assertEqual(label(old, before), "buyers")
        self.assertEqual(label(replacement, before), "new")
        self.assertEqual(after[replacement], {"sell": 3})

    def test_two_independent_ledgers(self):
        buyers = {
            (r["slot"], r["generation"]): r for r in read("bottom-traders.csv")
            if r["stock"] == "S2" and r["cohort"] == "buyers"
        }
        self.assertEqual(len(buyers), 59)
        early = switches = 0
        legs = read("bottom-switch.csv")
        for key, buyer in buyers.items():
            part = [r for r in legs if (r["slot"], r["generation"]) == key]
            self.assertEqual([int(r["end"]) for r in part], [0, 15, 20, 40, 200])
            self.assertEqual(part[0]["shares_s2"], buyer["initial_net"])
            self.assertEqual(part[1]["shares_s2"], buyer["first15"])
            self.assertEqual(sum(int(r["shares_s2"]) for r in part[1:]), int(buyer["net"]))
            if int(buyer["first15"]) < 0:
                early += int(part[1]["shares_s3"]) > 0
            if int(buyer["net"]) < 0:
                switches += sum(int(r["shares_s3"]) for r in part[1:]) > 0
        self.assertEqual((early, switches), (11, 34))

    def test_two_clocks_and_dense_subset(self):
        ledger = read("bottom-flow.csv")
        for stock, expected in (("S1", (120, 203)), ("S2", (-5, -289))):
            rows = [r for r in ledger if r["stock"] == stock]
            self.assertEqual([int(r["offset"]) for r in rows], list(range(5, 201, 5)))
            for r in rows:
                self.assertEqual(int(r["buyers"]), int(r["buy"]) - int(r["sell"]))
                self.assertEqual(int(r["rotation"]), sum(int(r[k]) for k in ("buyers", "sellers", "flat", "new")))
            self.assertEqual(tuple(sum(int(r["buyers"]) for r in w) for w in (rows[:3], rows[4:8])), expected)
        old = {(r["stock"], r["at"]): r for r in load_events()}
        test = [r for r in read("bottom-first15.csv") if r["split"] == "test"]
        self.assertEqual(len(test), 1406)
        dense = Counter()
        for r in test:
            prior = old[r["stock"], int(r["at"])]
            self.assertEqual(r["result"], prior["result"])
            if prior["inside"] >= .5 and prior["rot_net"] > 0:
                dense[int(r["close_change"]) > 0, r["result"]] += 1
        self.assertEqual(sum(dense.values()), 302)
        self.assertEqual([dense[v, k] for v in (True, False) for k in ("up", "down")], [8, 4, 10, 9])


if __name__ == "__main__":
    unittest.main()
