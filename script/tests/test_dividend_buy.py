"""Unit checks for the local fixed-budget experiment. No run directory required."""

import unittest
from copy import deepcopy

import numpy as np

from script.dividend.experiment.buy.chan import chan, structures, zone
from script.dividend.experiment.buy.diagnostics import cohort, mark_exit
from script.dividend.experiment.buy.inputs import (
    book_features,
    prices_for_windows,
    recent,
    region,
    relative_activity,
    snapshots,
)
from script.dividend.experiment.buy.match import match
from script.dividend.experiment.buy.measure import audit_orders, pair, plateau
from script.dividend.experiment.buy.models import fit, quality, rank
from script.dividend.experiment.buy.plan import LARGE, MAIN, SMALL, allowed, schedule
from script.dividend.experiment.buy.results import diff, paired_effects
from script.dividend.experiment.buy.retests import tag, worlds
from script.dividend.experiment.buy.runs import ORIGINAL
from script.dividend.experiment.buy.targets import before
from script.dividend.experiment.buy.transfer import METRICS as TRANSFER
from script.dividend.experiment.buy.transfer import describe, score, within
from script.dividend.experiment.center.study import SESSION
from script.dividend.experiment.center.motive_trace import METRICS, ROLES


def series(end, late):
    price = [1000] * 12 + [end] * 4 + [late] * 48
    return [[p, p, p, p, 1, 0, 0, 0, 0, 1, p, p, 1] for p in price]


def control(end=1000, late=1000):
    return {
        "budget": 0,
        "bars": series(end, late),
        "paid": 0,
        "fees": 0,
        "shares": 0,
        "fills": [],
        "orders": [],
    }


def bought():
    z = control(1020, 1030)
    z.update(
        budget=MAIN,
        paid=10010,
        fees=10,
        shares=10,
        orders=[[1, 0, 1000, 10, 0, 0, 12]],
        fills=[[1, 1000, 10, 10, 22]],
    )
    z["bars"][0][4] = 11
    z["bars"][0][8] = 10
    return z


class PulseTests(unittest.TestCase):
    def test_pace_and_real_cost(self):
        a = bought()
        audit_orders(a)
        for field, j, value in [
            ("fills", 3, 9),
            ("fills", 4, 807),
            ("orders", 1, 1),
            ("orders", 6, 11),
            ("orders", 0, 81),
        ]:
            z = deepcopy(a)
            z[field][0][j] = value
            with self.assertRaises(ValueError):
                audit_orders(z)

    def test_two_levels_and_fees(self):
        a = bought()
        a.update(
            orders=[[1, 0, 5000, 1, 5001, 3, 2]],
            fills=[[1, 5000, 1, 1, 4], [1, 5001, 1, 2, 804]],
            fees=3,
            paid=10004,
            shares=2,
        )
        a["bars"][0][4] = 3
        a["bars"][0][8] = 2
        audit_orders(a)

    def test_separate_market_drift_and_follow(self):
        record = {
            "case": {"price": 1000, "stock": 1, "at": 12004},
            "bid": [999, 10, 998, 20],
            "ask": [1000, 10, 0, 0],
            "paths": [bought(), control(1010, 1050)],
        }
        a = next(pair(record))
        self.assertEqual(
            [a[k] for k in ("end", "extra_end", "late", "extra_late", "continued")],
            [2, 1, 3, -2, 1],
        )
        self.assertEqual(a["extra_follow"], -3)
        self.assertEqual(a["stable_at"], 160)
        self.assertEqual(a["extra_stable"], -2)
        record["paths"][0]["bars"] = series(990, 1020)
        self.assertEqual(next(pair(record))["continued"], 0)

    def test_moving_range_is_not_stability(self):
        c = np.arange(64) * 2 + 1000
        self.assertEqual(plateau(c, 1000), (0, 0))
        c[16:32] = 1000
        c[24:32] = 1006
        self.assertFalse(plateau(c, 1000)[0])
        c[24:32] = 1005
        self.assertEqual(plateau(c, 1000), (160, 1002.5))

    def test_frozen_clock(self):
        self.assertFalse(allowed(10 * SESSION - 1))
        self.assertTrue(allowed(10 * SESSION + 174))
        self.assertFalse(allowed(10 * SESSION + 175))
        self.assertFalse(allowed(494 * SESSION))
        basic = {
            "price": 3210,
            "stock": 2,
            "at": 24004,
            "t": 20 * SESSION,
            "clock": True,
        }
        self.assertEqual(
            schedule(ORIGINAL, basic),
            schedule(ORIGINAL, dict(basic, macd={"side": 1, "kind": 4})),
        )
        self.assertIn(MAIN, schedule(ORIGINAL, basic)[2]["budgets"])

    def test_center_boundaries_and_future(self):
        r = {"lo": 90, "hi": 110, "low": 80, "high": 120}
        self.assertEqual(
            [region(r, i) for i in [79, 80, 90, 110, 120, 121]],
            ["below", "lower", "core", "core", "upper", "above"],
        )
        self.assertEqual(region(None, 100), "old")
        self.assertIsNone(recent(([r], [110]), 109))
        self.assertEqual(recent(([r, {}], [110, 170]), 150), r)
        self.assertIsNone(recent(([r], [110]), 151))

    def test_strict_outside_retest(self):
        self.assertEqual(zone([110, 100, 115, 102]), (100, 102, 110, 115))
        a = [80, 110, 100, 115, 102, 140, 130, 142, 134, 150, 144, 152]
        self.assertIn("held", structures(a))
        a[-2] = 138
        self.assertNotIn("held", structures(a))

    def test_two_sided_snapshot(self):
        x = book_features(
            {
                "start": 99,
                "ask1": 100,
                "ask2": 102,
                "bid1": 98,
                "bid2": 97,
                "askqty1": 15,
                "askqty2": 50,
                "bidqty1": 8,
                "bidqty2": 0,
            }
        )
        self.assertEqual(x["ask_value"], 66)
        self.assertEqual(x["book_last"], 0.5)
        self.assertAlmostEqual(x["book_gap"], 2 / 99)

    def test_relative_turnover_has_no_lookahead(self):
        end = 11 * SESSION
        volume = np.ones(end + 200)
        volume[end - 16 : end] = 3
        volume[end:] = 1000
        flow = np.r_[0, volume.cumsum()]
        self.assertEqual(relative_activity(flow, end - 1), 3)
        self.assertEqual(relative_activity(flow, 10 * SESSION), 1)

    def test_empty_bars_preserve_clock_without_a_false_price_drop(self):
        raw = np.zeros((1, 4, 8), np.int64)
        raw[0, 0, :5] = [110, 125, 108, 115, 9]
        raw[0, 3, :5] = [210, 225, 208, 215, 8]
        marked = prices_for_windows(raw)
        self.assertTrue(np.all(marked[0, 1:3, :4] == 115))
        self.assertFalse(marked[0, 1:3, 4:].any())
        self.assertFalse(raw[0, 1:3].any())

    def test_reprocessing_future_does_not_relabel_a_past_peak(self):
        x = np.zeros((16 * SESSION, 8), np.int64)
        rng = np.random.default_rng(37)
        close = 2000 + rng.integers(-12, 13, len(x)).cumsum()
        x[:, 0] = x[:, 3] = close
        x[:, 1] = close + 2
        x[:, 2] = close - 3
        x[:, 4] = 1
        through = 12 * SESSION + 23
        past = x[:through]
        for (a, _), (b, _) in zip(snapshots(past), snapshots(x), strict=True):
            self.assertTrue(a)
            self.assertEqual(a, [r for r in b if r["t"] < through])
        for width in (5, 20, 80):
            earlier = list(chan(past, width))
            if width == 5:
                self.assertTrue(earlier)
            self.assertEqual(
                earlier, [r for r in chan(x, width) if r["at_index"] < through]
            )

    def test_breakout_and_hold_are_distinct(self):
        r = {
            "shape_recent": 1,
            "shape_age": 0,
            "upper_edge": 1020,
            "lower_edge": 990,
            "start": 1000,
            "max_floor": 1021,
            "base_max_floor": 1020,
            "base_late_price": 1020,
            "late_price": 1020,
        }
        mark_exit(r)
        self.assertEqual((r["break"], r["base_break"], r["persist"]), (100, 0, 0))
        r["late_price"] = 1020.5
        mark_exit(r)
        self.assertEqual(r["delta_persist"], 100)
        r["shape_age"] = 0.1
        with self.assertRaises(ValueError):
            mark_exit(r)

    def test_late_rebound_does_not_count_as_staircase(self):
        data = {
            "case": {"at": 12204, "stock": 2, "price": 1000},
            "bid": [999, 1, 0, 0],
            "ask": [1000, 20, 0, 0],
            "paths": [bought(), control(1010, 1010)],
        }
        data["paths"][0]["bars"][16:32] = series(1000, 1000)[:16]
        r = next(pair(data))
        paired_effects(r)
        self.assertEqual(
            [r[k] for k in ("continued", "step_up", "continued4", "base_continued4")],
            [1, 0, 1, 0],
        )
        r["early"] = r["end"]
        paired_effects(r)
        self.assertEqual(r["step_up"], 1)

    def test_start_of_flat_window_uses_correct_control_window(self):
        test = bought()
        base = control(1010, 1030)
        for i in range(16, 32):
            base["bars"][i][3] = 1000 if i % 2 else 1062
        sample = next(
            pair(
                {
                    "case": {"at": 12204, "stock": 2, "price": 1000},
                    "bid": [999, 1, 0, 0],
                    "ask": [1000, 20, 0, 0],
                    "paths": [test, base],
                }
            )
        )
        self.assertEqual(sample["stable_at"], 160)
        self.assertGreater(sample["base_stable_at"], 160)
        self.assertAlmostEqual(sample["extra_at_stable"], -0.1)
        self.assertEqual(sample["extra_stable"], 0)
        self.assertEqual(sample["max_floor"], 1020)
        self.assertEqual(sample["impact80"], sample["extra_end"])
        self.assertEqual(sample["impact320"], 0)

    def test_audit_target_window(self):
        x = np.ones((10, 5, len(ROLES), len(METRICS)))
        a = ROLES.index("discount")
        x[3:7, 0, a, METRICS.index("gap")] = 2
        x[7:, 0, a, METRICS.index("gap")] = 100
        self.assertEqual(before(x, 6, 0)["motive_discount_gap"], 2)

    def test_pairing_without_replacement_or_forecast(self):
        a = {"seed": 17, "state": 1, "start": 100, "range80": 2, "turnover": 1500}
        b = dict(a, turnover=1650)
        pool = [dict(a, seed=20), dict(a, state=-1), dict(a, start=161), b]
        linked = match([a, dict(a, start=101)], pool, "center")
        self.assertEqual(linked, [(a, b)])
        self.assertFalse(match([a], [dict(b, turnover=3000)], "region"))
        self.assertTrue(match([a], [dict(b, turnover=3000)], "turnover"))

    def test_calendar_pairing_observes_stock_and_time(self):
        a = {
            "seed": 3,
            "stock": 1,
            "day": 11,
            "state": 1,
            "start": 100,
            "range80": 2,
            "turnover": 1500,
        }
        b = dict(a, day=40, turnover=2200)
        self.assertEqual(match([a], [b], "turnover", True), [(a, b)])
        self.assertFalse(
            match([a], [dict(b, day=41), dict(b, stock=2)], "turnover", True)
        )

    def test_budgets_need_one_common_counterfactual(self):
        sample = {
            "seed": 7,
            "stock": 0,
            "at": 12904,
            "clock": True,
            "start": 1250,
            "base_end": 1,
            "base_late": 2,
            "base_peak": 1.5,
            "base_fund_after": 5,
        }
        q = [dict(sample, budget=k) for k in (SMALL, MAIN, LARGE)]
        self.assertEqual(len(list(cohort(q))), 1)
        with self.assertRaises(ValueError):
            list(cohort(q[:2]))
        q[2]["base_late"] = 3
        with self.assertRaises(ValueError):
            list(cohort(q))

    def test_strict_same_tick_once_and_equal_worlds(self):
        ev = {"held20": {"weak": 0}, "held5": {"weak": 1}}
        self.assertEqual(tag(ev), ev["held5"])
        a = [{"seed": 1, "extra_end": 1}] * 40 + [{"seed": 2, "extra_end": 3}]
        b = [{"seed": 1, "extra_end": 1}, {"seed": 2, "extra_end": 1}]
        result = worlds(a, b, ("extra_end",))["extra_end"]
        self.assertEqual(result, (2, 1, 1.0, None, None))

    def test_public_card_excludes_hidden_or_future_fields(self):
        line = {
            "intercept": 1,
            "mean": 3,
            "std": 2,
            "beta": 3,
            "feature": "book_spread",
        }
        self.assertEqual(score([line], {"book_spread": 5}), 4)
        self.assertEqual(score([line], {"book_spread": 30}), 13)
        for k in ("motive_flow_gap", "extra_late", "role_rotation20", "paid"):
            with self.assertRaises(ValueError):
                score([dict(line, feature=k)], {k: 11})

    def test_manual_readout_on_thresholds(self):
        row = {
            "price_regime": "1",
            "turnover": "100",
            "price_market80": "0",
            "region": "core",
            "lower_edge": 1120,
            "upper_edge": 1230,
        }
        a, b = describe(row, 100)
        self.assertIn("上涨", a)
        self.assertIn("持平或下跌", a)
        self.assertIn("低于或等于", a)
        self.assertIn("核心内", b)
        self.assertIn("11.20～12.30", b)
        self.assertIn("未确认", list(describe(dict(row, region="old"), 100))[1])

    def test_period_controls_exclude_other_times_stocks_and_seeds(self):
        a = {"seed": 4, "stock": 0, "day": 11, **{k: 1 for k in TRANSFER}}
        b = dict(a, day=40, extra_end=3, continued=0)
        q = [a, b, dict(b, stock=1), dict(b, day=41), dict(b, seed=8)]
        picked = [True, False, True, True, True]
        out = within(q, picked)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["d_extra_end"], -2)
        self.assertEqual(out[0]["d_continued"], 100)
        self.assertFalse(within(q, picked, minimum=5))

    def test_resampling_is_synchronized(self):
        rows = [{"seed": 9, "day": k, "effect": float(k % 12)} for k in range(11, 495)]
        self.assertEqual(diff(rows, rows, ("effect",))["effect"], (0, 0, 0))
        peers = [dict(r, effect=r["effect"] - 2) for r in rows]
        self.assertEqual(diff(rows, peers, ("effect",))["effect"], (2, 2, 2))

    def test_midrank_binary_and_continuous(self):
        a = np.array([0, 1, 0, 1])
        np.testing.assert_equal(rank([1, 2, 2, 4]), [1, 2.5, 2.5, 4])
        self.assertEqual(quality(a, a, True), 1)
        self.assertEqual(quality(a, 1 - a, True), 0)
        self.assertEqual(quality(a, np.zeros(4), True), 0.5)
        self.assertAlmostEqual(quality(a, 1 - a, False), -1)

    def test_forecast_excludes_test_observations_and_post_order_columns(self):
        q = [
            {
                "seed": ORIGINAL,
                "clock": True,
                "price_move": i,
                "book_buy": i % 3,
                "shape_above": 1,
                "role_rotation": i,
                "motive_gap": 2,
                "extra_end": i % 3,
                "late": i * 0.1,
                "extra_late": i * 0.02,
                "continued": i % 2,
                "strong": i % 4 == 1,
                "helped_flat": i % 2,
                "paid": 2500,
            }
            for i in range(30)
        ]
        model = fit(q, "book")
        self.assertEqual(model.fields, ["book_buy", "price_move"])
        a = q[0]
        b = dict(
            a, late=100, continued=1, paid=200000, motive_gap=1000, role_rotation=9000
        )
        np.testing.assert_allclose(model.predict([a]), model.predict([b]))
        with self.assertRaises(ValueError):
            fit([dict(a, seed=ORIGINAL + 1)], "book")
