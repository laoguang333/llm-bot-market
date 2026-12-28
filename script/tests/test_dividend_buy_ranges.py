"""Small, synthetic tests for the box, price-path and linkage audit."""

import unittest
from copy import deepcopy

import numpy as np

from script.dividend.experiment.buy.box import (
    distance_match,
    label,
    later_paths,
    same_box_examples,
    split_turnover,
    transitions,
)
from script.dividend.experiment.buy.joint import BOOK, correlations, role_row, trades_outside_pair
from script.dividend.experiment.buy.peers import within_centered
from script.dividend.experiment.buy.placebo import disconnected, gaps
from script.dividend.experiment.buy.plan import MAIN, START
from script.dividend.experiment.buy.range_data import (
    observe_natural,
    peer_stats,
    public_info,
    rim_path,
    stocks,
)
from script.dividend.experiment.buy.range_stats import world_stats
from script.dividend.experiment.buy.ranges import GAP, SESSION, boxes, selected
from script.dividend.experiment.center.study import scales


def bars(c):
    x = np.zeros((len(c), 8), dtype=np.int64)
    x[:, :4] = np.asarray(c)[:, None]
    x[:, 4] = 1
    return x


def box_fixture():
    p = bars(np.tile([960, 1040, 1000, 1000], SESSION // 4))
    x = np.vstack((p, bars([1030] * (GAP + 10))))
    return x, SESSION + GAP - 1


def scenario():
    return {
        "box3": [900, 1100, True],
        "start": 1080,
        "paid": 999000,
        "max_floor": 1101,
        "base_max_floor": 1100,
        "late_price": 1100,
        "base_late_price": 1101,
        "stable": 1,
        "stable_at": 165,
        "fund_after": 2,
        "base_fund_after": -3,
        "stable_level": 100 * 20 / 1080,
        "base_stable": 0,
        "base_stable_level": None,
        "long": 100 * 21 / 1080,
        "base_long": 100 * 20 / 1080,
        "others_break": 100,
        "base_others_break": 0,
        "cross_at": 35,
        "back_at": 105,
        "base_cross_at": 0,
        "base_back_at": 0,
        "rim": True,
    }


class Ranges(unittest.TestCase):
    def test_width_and_lag_are_inclusive(self):
        x, t = box_fixture()
        actual = boxes(x, np.array([t]), 1)
        self.assertEqual([z.item() for z in actual], [960, 1040, True, True, True])
        # Extreme wicks in the approach do not redraw the boundary.
        x[t, 1] = 1200
        x[t + 1 :, :4] = 3000
        self.assertEqual(
            [z.item() for z in boxes(x, np.array([t]), 1)],
            [960, 1040, True, True, True],
        )
        x[t - 1, :4] = 1041
        self.assertFalse(boxes(x, np.array([t]), 1)[2][0])

    def test_trend_or_one_excursion_is_not_a_box(self):
        x, t = box_fixture()
        x[: SESSION // 2, :4] = 1000
        self.assertFalse(boxes(x, np.array([t]), 1)[2][0])
        # With a single touch of each edge in each half the means can still drift.
        x[: SESSION // 2, :4] = 960
        x[0, :4] = 1040
        x[SESSION // 2 : SESSION, :4] = 1040
        x[SESSION - 1, :4] = 960
        self.assertFalse(boxes(x, np.array([t]), 1)[2][0])
        x[:, :4] = 1000
        self.assertFalse(boxes(x, np.array([t]), 1)[2][0])

    def test_batched_extrema_match_scalar_windows(self):
        rng = np.random.default_rng(37)
        x = bars(rng.integers(900, 1101, size=1300))
        ts = np.arange(1000, 1280, 7)
        for d in (1, 3, 5):
            y = boxes(x, ts, d)
            for i, t in enumerate(ts):
                p = x[t - GAP + 1 - d * SESSION : t - GAP + 1, 3]
                lo, hi = p.min(), p.max()
                self.assertEqual((lo, hi), (y[0][i], y[1][i]))
                a, b = np.split(p, 2)
                valid = all(
                    4 * (r.min() - lo) <= hi - lo and 4 * (hi - r.max()) <= hi - lo
                    for r in (a, b)
                )
                valid &= 5 * abs(int(a.sum() - b.sum())) <= len(a) * (hi - lo)
                valid &= all(lo <= z <= hi for z in x[t - GAP + 1 : t + 1, 3])
                self.assertEqual(valid, y[2][i])

    def test_pre_order_selection(self):
        row = {"state": 0, "box1": None, "box3": None, "box5": None}
        self.assertFalse(selected(row))
        self.assertTrue(selected(dict(row, state=1)))
        self.assertFalse(selected(dict(row, box1=[990, 1010, False])))
        self.assertTrue(selected(dict(row, box3=[990, 1010, False])))
        self.assertTrue(selected(dict(row, box5=[900, 1100, True])))

    def test_breakout_and_retention_use_different_clocks(self):
        a = label(scenario(), 3)
        self.assertEqual((a["break80"], a["base_break80"], a["outside"]), (100, 0, 0))
        self.assertEqual((a["change_outside"], a["change_outside960"]), (-100, 100))
        self.assertEqual((a["flat_above"], a["still_out"]), (0, 0))
        b = label(
            dict(
                scenario(),
                max_floor=1100,
                base_max_floor=1101,
                cross_at=0,
                back_at=0,
                base_cross_at=20,
            ),
            3,
        )
        c = label(dict(scenario(), late_price=1101, base_long=3), 3)
        v = transitions([a, b, c], True)
        self.assertEqual(
            (v["new"], v["prevented"], v["outside_lost"], v["outside_both"]),
            (2, 1, 1, 1),
        )
        self.assertEqual((v["outside960_only"], v["outside960_both"]), (1, 1))
        d = {(r["breaks"], r["at"]): r for r in later_paths([a, b, c])}
        self.assertEqual(d["all", 320]["net"], -2)
        self.assertEqual(d["new_return", 960]["net"], 1)
        self.assertEqual(d["new", 320]["control_only"], 1)
        self.assertEqual(
            (v["new_back80"], v["new_back160"], v["new_held960"]), (0, 2, 0)
        )

    def test_rim_first_return_and_other_players_prints(self):
        x = np.zeros((192, 13), dtype=np.int64)
        x[:, 3] = x[:, 11] = 1100
        x[:, 12] = 1
        x[12:, 3] = 1101
        x[19:22, 3] = x[60:64, 3] = 1100
        z = rim_path({"bars": x}, 1090, 1100)
        self.assertEqual(z, {"cross_at": 80, "back_at": 320, "others_break": 0})
        x[12:16, 11] = 1101
        x[12, 3] = 1100
        z = rim_path({"bars": x}, 1090, 1100)
        self.assertEqual(z, {"cross_at": 0, "back_at": 0, "others_break": 100})
        x[12, 3] = 1101
        x[60:64, 3] = 1101
        x[12, 11:13] = 0
        self.assertEqual(
            rim_path({"bars": x}, 1090, 1100),
            {"cross_at": 80, "back_at": 0, "others_break": 0},
        )

    def test_matching_does_not_reuse_an_unrelated_opportunity(self):
        a = {"seed": 2, "stock": 1, "dist": 0.4, "start": 1000, "state": 1}
        b = dict(a, dist=0.49)
        matched = distance_match(
            [a, dict(a, dist=0.35)],
            [b, dict(b, stock=4), dict(b, state=0), dict(b, dist=1)],
        )
        self.assertEqual(matched, ([a], [b]))

    def test_turnover_at_cutoff_and_overlapping_samples(self):
        a = label(
            dict(
                scenario(),
                seed=21,
                day=60,
                stock=0,
                state=0,
                peers=0,
                same_day=True,
                fill=1,
                r80=1,
                clock=True,
                turnover=100,
                extra_end=1,
                extra_late=0,
                extra_long=2,
                extra_at_stable=1,
                continued=0,
                base_continued=0,
                delta_continue=0,
            ),
            3,
        )
        table, gaps = split_turnover(
            [a, dict(a, rim=False, turnover=101, extra_end=0)], 100
        )
        rows = {
            (r["panel"], r["turnover_group"]): r for r in table if r["group"] == "all"
        }
        self.assertEqual(set(rows), {("wide", "low"), ("wide", "high"), ("rim", "low")})
        self.assertEqual(rows["rim", "low"]["extra_long"], 2)
        self.assertIsNone(rows["wide", "low"]["extra_long"])
        self.assertEqual(
            [
                r["gap"]
                for r in gaps
                if r["group"] == "all" and r["metric"] == "extra_end"
            ],
            [1],
        )

    def test_same_box_example_requires_same_stock_time_order_and_edges(self):
        a = dict(
            scenario(),
            seed=18,
            stock=1,
            t=3000,
            at=18524,
            day=16,
            start=910,
            clock=True,
            rim=False,
            end=2,
            base_end=1,
            position240=0.4,
        )
        b = dict(a, start=1090, t=3010, at=18574, clock=False, rim=True)
        wrong = [
            dict(b, seed=19),
            dict(b, stock=0),
            dict(b, t=2900),
            dict(b, t=3400),
            dict(b, box3=[901, 1100, True]),
        ]
        rows = same_box_examples([b, a, *wrong])
        self.assertEqual([r["moment"] for r in rows], ["low", "near"])
        self.assertEqual(rows[0]["rank_pct"], 5)
        self.assertEqual((rows[0]["long"], rows[1]["back_at"]), (None, 105))
        self.assertEqual((rows[0]["fund_after"], rows[1]["base_fund_after"]), (2, -3))


class Peers(unittest.TestCase):
    def test_per_desk_orders_use_the_focal_stock_and_exclude_s5(self):
        x = np.zeros((5, 80, 8), dtype=np.int64)
        x[0, 15, 5] = 3
        x[0, 16, 6] = -2
        x[0, 32, 7] = 1
        a = {
            "t": 15,
            "stock": 0,
            "outside": 1,
            "prior_funds": 3,
            "base_fund_during": -2,
            "base_fund_after": 1,
        }
        out = list(
            trades_outside_pair(43, x, [a, dict(a, stock=4), dict(a, outside=0)])
        )
        self.assertEqual([r["all"] for r in out], [3, -2, 1] * 2)
        self.assertEqual(
            (out[0]["fund_tide"], out[1]["fund_north"], out[2]["fund_south"]),
            (3, -2, 1),
        )
        self.assertTrue(all(r["n"] == 1 for r in out))

    def test_placebo_uses_only_distinct_other_worlds(self):
        assignments = disconnected(8)
        self.assertEqual(assignments.shape, (14833, 8))
        self.assertTrue((assignments != np.arange(8)).all())
        self.assertTrue((np.sort(assignments, axis=1) == np.arange(8)).all())
        # One and two positive signals respectively. Preserve their actual denominators.
        totals = np.array(
            [[[1, 3, 10, 6], [2, 3, 8, 8]], [[1, 4, 4, 9], [2, 4, 12, 6]]]
        )
        self.assertAlmostEqual(gaps(totals, np.array([[0, 1]]))[0, 0], 22 / 3 - 12 / 4)
        self.assertAlmostEqual(gaps(totals, disconnected(2))[0, 0], 12 / 3 - 17 / 4)

    def test_fixed_mates_and_independent_fifth(self):
        for s in range(4):
            x = stocks(s)
            self.assertEqual(x["mate"], (s ^ 1,))
            self.assertEqual(sorted(x["outside"]), sorted({0, 1, 2, 3, 4} - {s, s ^ 1}))
            self.assertEqual(len(x["other"]), 2)
            for members in x.values():
                self.assertNotIn(s, members)
        self.assertNotIn("mate", stocks(4))
        self.assertEqual(stocks(4)["peers"], (0, 1, 2, 3))

    def test_positive_average_does_not_imply_four_advances(self):
        t = START * SESSION
        v = np.stack([bars([1000] * (t + 321)) for _ in range(5)])
        v[:, t, 3] = [1000, 991, 995, 1000, 1020]
        row = {"stock": 0, "t": t, "price": 1000}
        z = public_info(5, row, v)
        self.assertEqual(z["count_positive"], 1)
        self.assertGreater(z["peers"], 0)
        self.assertLess(z["mate"], 0)
        self.assertGreater(z["outside"], 0)
        self.assertLess(z["other"], 0)
        y = observe_natural(v, 0, t)
        v[:, t + 1 : t + 17, 3] = 1010
        v[:, t + 17 :, 3] = 1030
        self.assertEqual(z, public_info(5, row, v))
        self.assertEqual(
            (y["base_continued"], observe_natural(v, 0, t)["base_continued"]), (0, 1)
        )

    def test_peer_control_and_untraded_instrument(self):
        t = 199
        x = np.stack([bars([1000] * 300) for _ in range(5)])
        y = {"case": {"stock": 2, "at": 1239}, "paths": []}
        for budget in [MAIN, 0]:
            by = [
                [[1000, 1, 1, 0] for _ in range(64)] if s != 2 else None
                for s in range(5)
            ]
            y["paths"].append({"budget": budget, "bars": [[]] * 64, "peers": by})
        for row in y["paths"][0]["peers"][0][12:16]:
            row[0] = 1010
        levels = [scales(q) for q in x]
        rows = []
        peer_stats(y, t, x, x, np.ones(x.shape[:2]), levels, rows)
        self.assertEqual([r["peer"] for r in rows], [0, 1, 3, 4])
        self.assertEqual([r["extra_end"] for r in rows], [1, 0, 0, 0])
        self.assertEqual([r["extra_next80"] for r in rows], [-1, 0, 0, 0])
        for s in (0, 2):
            bad = deepcopy(y)
            bad["paths"][1]["peers"][s] = [[999, 1, 1, 0] for _ in range(64)]
            with self.assertRaises(ValueError):
                peer_stats(bad, t, x, x, np.ones(x.shape[:2]), levels, [])

    def test_aggregation_and_group_centering(self):
        a = np.arange(len(BOOK) * 2).reshape((len(BOOK), 2))
        q = role_row(a, ["maker", "fund_tide"], "funds")
        self.assertEqual(q["net"], q["taker"] + q["rest"])
        x = np.array([[3, 5], [7, 5], [8, 1], [8, 1]])
        ids = [[1, 0], [2, 0], [1, 0], [1, 1]]
        np.testing.assert_allclose(
            within_centered(x, ids), [[-2.5, 2], [0, 0], [2.5, -2], [0, 0]]
        )
        self.assertIsNone(world_stats([3, 4])["world_low"])
        self.assertEqual(world_stats([2] * 8)["world_low"], 2)
        self.assertIsNone(correlations(np.zeros((5, 20)))["other"])
        r = np.arange(12)
        self.assertEqual(
            correlations(np.stack([r, r, -r, -r, r])), {"same": 1, "other": -1, "s5": 0}
        )


if __name__ == "__main__":
    unittest.main()
