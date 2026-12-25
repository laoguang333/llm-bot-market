from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from dividend_cycle_replay import source_history
from dividend_five_check import centers
from dividend_market_dynamics import window_stats
from dividend_market_export import decode, encode, series
from dividend_market_results import (
    intervals,
    runs,
    seed_ranges,
    transitions,
    verify_waves,
)
from dividend_market_study import distinct_sellers, roll
from dividend_market_tapes import A, C, D, V, control_key, mark20


class FiveBooks(unittest.TestCase):
    def test_available_cash_is_weighted_by_headcount_for_all_five_stocks(self):
        from dividend_market_results import purchasing_power

        tape = np.zeros((5, 11, 10), dtype=np.int64)
        tape[:, C, -1] = [100, 200, 300, 400, 500]
        seats = {"candidate": 3, "public": 1, "ordinary": 4}
        common = {
            "tick": 49,
            "count": 1,
            "trading": 1,
            "unwind": 0,
            "vacant": 0,
            "fully_reserved": 0,
            "shares": [1, 2, 3, 4, 5],
        }
        balances = [
            dict(common, group="carry", available=3000),
            dict(
                common,
                group="rotation",
                count=2,
                vacant=1,
                available=0,
                fully_reserved=2,
            ),
            dict(common, group="maker", available=9000),
        ]

        def observations(records):
            return {
                r["group"]: r
                for r in purchasing_power(records, {"ticks": 50}, tape, seats, steps=1)
            }

        obs = observations(balances)
        self.assertEqual(obs["ordinary"]["mean_free_yuan"], 30)
        self.assertEqual(obs["ordinary"]["free_baskets"], 2)
        self.assertEqual(obs["candidate"]["no_free"], 2)
        self.assertEqual(obs["candidate"]["free_in_S1"], 10)
        self.assertEqual(obs["candidate"]["free_in_S5"], 2)
        self.assertEqual(obs["candidate"]["mean_S3"], 2)
        self.assertEqual(obs["public"]["share_of_free"], 0.75)
        self.assertEqual(obs["maker"]["mean_S5"], 5)
        with self.assertRaisesRegex(ValueError, "mandate crossed"):
            observations(balances[1:])
        with self.assertRaisesRegex(ValueError, "unexpected balance group"):
            observations([*balances, balances[0]])

    def test_same_tick_rotation_never_creates_a_transient_zero_access_gap(self):
        from dividend_market_results import coverage

        config = {"ticks": 10, "rights": {"tenure": 100}}
        events = np.asarray(
            [
                [3, 0, 0, 0],
                [3, 0, 1, 1],
                [3, 1, 0, 1],
                [3, 1, 1, 0],
                [6, 1, 0, 0],
                [6, 1, 1, 1],
                [8, 1, 0, 1],
                [8, 1, 1, 0],
            ]
        )
        seats = np.asarray(
            [[1, 2, 5, 0, 0, 0], [2, 7, 4, 0, 0, 0], [-1, 0, 0, 0, 0, 0]]
        )
        counts = list(coverage(config, seats, events))
        self.assertEqual(counts[0]["completed"], 1)
        self.assertEqual(counts[0]["median_duration"], 2)
        self.assertEqual(counts[0]["initially_eligible_with_complete"], 1)
        self.assertAlmostEqual(counts[0]["mean_accounts"], 2 / 9)
        self.assertEqual(counts[1]["completed"], 0)
        self.assertEqual(counts[1]["initial"], 2)
        seats[0, 1] += 1
        with self.assertRaisesRegex(ValueError, "duration mismatch"):
            list(coverage(config, seats, events))
        config["rights"]["tenure"] = 0
        seats[:2, 1:3] = [[9, 0], [0, 9]]
        self.assertEqual(next(coverage(config, seats, events))["ever"], 0)

    def test_incomplete_stock_entitlements_never_fall_back_to_all_candidates(self):
        from dividend_market_export import prepare

        with (
            patch(
                "dividend_market_export.take",
                return_value=(
                    {"ticks": 5, "rights": {"pct": 60}},
                    np.ones((5, 11, 1), dtype=np.int64),
                ),
            ),
            self.assertRaisesRegex(ValueError, "stock-specific entitlement"),
        ):
            prepare(Path("."), "unpublished", 5)

    def test_no_profit_filter_does_not_relabel_later_sales(self):
        from dividend_market_book import follow_receipts

        phases = [
            {"stage": "fall", "start": 10, "end": 39, "active_sell": 7},
            {"stage": "recovery", "start": 40, "end": 89, "active_sell": 12},
        ]
        rows = [
            {
                "tick": t,
                "account": 27,
                "strategy": "shield",
                "filled": q,
                "offered": 7,
                "trailing": True,
                "floor_cents": 5 * q,
            }
            for t, q in [(39, 0), (40, 4), (41, 6)]
        ]
        stats = [r for r in follow_receipts(rows, phases) if r["group"] == "all"]
        self.assertEqual(
            (stats[0]["attempts"], stats[0]["taken"], stats[0]["seller_count"]),
            (1, 0, 0),
        )
        self.assertEqual(
            (stats[1]["attempts"], stats[1]["taken"], stats[1]["seller_count"]),
            (2, 10, 1),
        )
        self.assertEqual(stats[-1]["stage"], "fall_39")
        cohorts = {
            (r["stage"], r["group"]): r for r in follow_receipts(rows, phases, {27})
        }
        self.assertEqual(cohorts["next200", "original_sellers"]["seller_count"], 1)
        cohorts = {
            (r["stage"], r["group"]): r for r in follow_receipts(rows, phases, {24})
        }
        self.assertEqual(cohorts["next200", "original_sellers"]["taken"], 0)
        self.assertEqual(cohorts["overall", "all"]["taken"], 10)
        phases[1]["active_sell"] = 8
        with self.assertRaisesRegex(ValueError, "tagged sales"):
            list(follow_receipts(rows, phases))

    def test_counterfactual_uses_same_price_base_and_respects_first_changed_order(self):
        from dividend_market_impact import branches

        cases = []
        tape = []
        for arm, taken, change in [("replay", 7, ""), ("remove", 0, 90)]:
            cents = 870 if arm == "replay" else 980
            cases.append(
                {
                    "case": "mass",
                    "arm": arm,
                    "tick": 100,
                    "stock": "S4",
                    "first_change": change,
                    "active": 50,
                    "taken": taken,
                    "trailing": taken,
                    "changed": int(bool(change)),
                    "start": 10,
                    "trigger": cents / 100,
                    "next50": cents / 100,
                    "next200": cents / 100,
                }
            )
            for t in range(11, 301):
                tape.append(
                    {
                        "case": "mass",
                        "arm": arm,
                        "end_tick": 100,
                        "tick": t,
                        "stock": "S4",
                        "last": 1000 if t < 90 else cents,
                        "taken": taken if t == 90 else 0,
                        "bid_5c": 7,
                    }
                )

        def compare():
            with patch("dividend_market_impact.read", side_effect=[cases, tape]):
                return branches(Path("."), "mass").comparison("remove", "book-trailing")

        self.assertAlmostEqual(compare()["trigger_gap_pp"], 11)
        # Even a single price disagreement just before the first changed order fails.
        tape[-212]["last"] += 1
        self.assertEqual(tape[-212]["tick"], 89)
        with self.assertRaisesRegex(ValueError, "diverged earlier"):
            compare()
        tape[-212]["last"] -= 1
        tape[-211]["taken"] += 1
        with self.assertRaisesRegex(ValueError, "lost tagged sales"):
            compare()

    def test_growth_ratios_are_equal_weighted_across_distinct_openings(self):
        rows = [
            {"seed": 1, "stock": "S5", "ratio": 2.25, "trades": 1},
            {"seed": 2, "stock": "S5", "ratio": 1.5, "trades": 10},
        ]
        (x,) = seed_ranges(rows, ("stock",), ("ratio",))
        self.assertEqual(
            (x["openings"], x["mean"], x["min"], x["max"]), (2, 1.875, 1.5, 2.25)
        )
        with self.assertRaisesRegex(ValueError, "duplicate opening"):
            list(seed_ranges(rows + rows, ("stock",), ("ratio",)))

    def test_terminal_trade_and_account_mark_are_distinct(self):
        bars = np.zeros((D + 1, 5), dtype=np.int64)
        bars[C] = [1000, 2001, 2001, 2001, 2300]
        bars[V] = [100, 1, 1, 2, 1]
        bars[A] = bars[C] * bars[V]
        self.assertEqual(mark20(bars), 2060)
        self.assertEqual(bars[C, -1], 2300)

    def test_hidden_centers_use_active_contracts_on_a_prefix_calendar(self):
        # The first 8 ticks only. The tenfold growth window has not begun.
        # Seven candidates, 60 percent rounded to four contracts. One step
        # from 25 toward 31 moves the total from 100 to 102.
        settings = {
            "centers": [25] * 5,
            "five": {
                "rights": {"pct": 60},
                "growth": {"stock": 4, "multiple": 10},
                "growth_ticks": 100,
                "regimes": {
                    "min_move": 2,
                    "duration": [10, 10],
                    "amplitude": 6,
                    "min_moving": 2,
                },
            },
        }
        j = {
            "settings": settings,
            "accounts": 8,
            "earners": 7,
            "ticks": 8,
            "book_study": {},
            "audited_account_ticks": 64,
            "calendar_ticks": 100,
        }
        path = {
            "segments": [
                {"stock": s, "start": 0, "end": 10, "from": 25, "to": 31}
                for s in range(5)
            ]
        }
        bars = [[{"end": 1, "mean_center": 25.5}] for _ in range(5)]
        for waves in (False, True):
            settings["five"]["growth_waves"] = waves
            values, _ = centers(j, path, bars)
            self.assertTrue((values[:, 1] == 25.5).all())
        bars[4][0]["mean_center"] = 25 + 4 / 7
        with self.assertRaisesRegex(ValueError, "mean center"):
            centers(j, path, bars)

    def test_market_flows_keep_daily_styles_separate(self):
        from dividend_cycle_check import CLASSIC_ROLES, ROLES
        from dividend_market_study import flows

        order = ROLES + CLASSIC_ROLES
        summary = {"population": {"role_order": order}, "ticks": 5}
        row = {
            "net_roles": [0] * len(ROLES) + [1, 2, -3, -1],
            "net_chart": 0,
            "net_oracle": 1,
            "volume": 4,
        }
        tape = np.zeros((5, 11, 1), dtype=np.int64)
        tape[:, V] = 4
        with patch("dividend_market_study.load", return_value={"bars": [[row]] * 5}):
            result = flows(Path("."), summary, tape)
        self.assertEqual(list(result), order)
        self.assertEqual(result["pairs"][4, 0], -1)
        self.assertEqual(result["trend"][0, 0], 0)

    def test_replay_reconciles_extra_attribution_without_losing_volume_checks(self):
        slots = list(range(8))
        slots[6] += 8
        tape = [[{"net_slots": slots, "volume": 59}] for _ in range(5)]
        roster = {
            "changes": [{"tick": 0, "trading": 400}],
            "events": [{"tick": 4, "cash": 105}],
        }

        def compare():
            ref = {
                "bars": [
                    [{"net_slots": slots, "net_roles": list(range(9)), "volume": 59}]
                    for _ in range(5)
                ]
            }
            log = {
                "changes": roster["changes"],
                "events": [{"tick": 4, "cash": 105, "statement": {"cost": 1}}],
            }
            with patch("dividend_cycle_replay.read", side_effect=[ref, log]):
                source_history(Path("."), tape, roster, 5, True)

        compare()
        roster["events"][0]["cash"] = 106
        with self.assertRaisesRegex(ValueError, "event history"):
            compare()
        roster["events"][0]["cash"] = 105
        tape[2][0]["volume"] -= 1
        with self.assertRaisesRegex(ValueError, "replay differs"):
            compare()

    def test_lossless_local_price_ranges_and_negative_centers(self):
        rng = np.random.default_rng(901)
        close = rng.integers(210, 90000, size=(5, 720))
        opening = rng.integers(110, 18000, size=close.shape)
        fields = {
            "close": close,
            "open": opening,
            "high": np.maximum(close, opening) + 2,
            "low": np.minimum(close, opening) - 1,
            "center": rng.integers(-300000, 25000001, size=close.shape),
            "volume": rng.integers(0, 500000, size=close.shape),
            "netTrend": rng.integers(-22, 22, size=close.shape),
            "rights_held": rng.integers(0, 402001, size=close.shape),
            "net_floor_cents": rng.integers(0, 2**35, size=close.shape),
        }
        restored = decode(*encode(fields), 720)
        for field, v in fields.items():
            np.testing.assert_array_equal(v, restored[field])
        self.assertEqual(series(close, 30, "last")[2, 0], close[2, 5])
        self.assertEqual(series(close, 30, "first")[3, 1], close[3, 6])
        self.assertEqual(
            series(fields["low"], 30, "low")[1, 1], min(fields["low"][1, 6:12])
        )
        self.assertEqual(
            series(fields["high"], 30, "high")[2, 0], max(fields["high"][2, :6])
        )
        self.assertEqual(
            series(fields["volume"], 30, "sum")[0, 0], sum(fields["volume"][0, :6])
        )

    def test_resting_maker_receipts_and_close_boundary_count_unique_accounts(self):
        bins = {
            (0, 1): [0, 3, 3, 4, 12, 12, 9, 8],
            (0, 2): [2, 8, 10, 12],
            (1, 2): [10, 8, 4, 6, 7, 12],
        }
        actual = distinct_sellers(bins, 13)
        single = distinct_sellers(bins, 13, 1)
        for i in range(13):
            for s in range(5):
                direct = sum(
                    stock == s and any(i - 6 < j <= i for j in v)
                    for (stock, _), v in bins.items()
                )
                self.assertEqual(actual[s, i], direct)
                self.assertEqual(
                    single[s, i],
                    sum(stock == s and i in v for (stock, _), v in bins.items()),
                )
        self.assertEqual(roll(np.arange(10))[1], sum(range(1, 7)))

    def test_one_fifth_of_aggressive_sales_and_five_distinct_sellers(self):
        prices = np.array([1000, 1000, 1000, 1000, 1000, 1000, 900, 950, 999])
        n = len(prices)
        raw = {
            k: np.zeros((5, n), dtype=np.int64)
            for k in [
                "active",
                "taken",
                "active_gain",
                "sold",
                "trailing",
                "sellers_30",
            ]
        }
        raw["sellers_30"][1, 6:] = [5, 5, 4]
        raw["active"][1] = 100
        raw["taken"][1] = 20
        s = intervals(prices, raw, 1)
        self.assertEqual(
            (s["mass"], s["mass_runs"], s["mass_loss5"], s["mass_loss10"]), (2, 1, 2, 1)
        )
        self.assertEqual(s["peak_tick"], 4)
        self.assertEqual(
            [
                s["worst_mass_" + k]
                for k in (
                    "tick",
                    "p0",
                    "p1",
                    "sellers",
                    "tagged",
                    "trailing",
                    "active",
                    "after200",
                )
            ],
            [4, 1000, 900, 5, 120, 0, 600, None],
        )
        s = intervals(np.r_[prices, np.arange(100, 151)], raw, 1, lo=1, hi=9)
        self.assertEqual((s["worst_mass_tick"], s["worst_mass_after200"]), (9, 138))
        self.assertIsNone(intervals(prices, raw, 0)["worst_mass_tick"])
        raw["taken"][1, 1] -= 1
        s = intervals(prices, raw, 1)
        self.assertEqual((s["mass"], s["mass_loss10"]), (1, 0))
        self.assertEqual(
            runs(np.array([True, True, False, True, False, True, True])), 3
        )

    def test_segmented_lift_matches_an_equal_duration_center_with_the_same_background(
        self,
    ):
        self.assertEqual(control_key("waves-10x-601501"), "rolling-1x-601501")
        m = {"calendar": 600000, "earners": 2000, "rights": {"pct": 60}, "multiple": 10}
        base = np.zeros((5, D + 1, 120000), dtype=np.int64)
        waves = base.copy()
        x = 5 * np.arange(120000) + 4
        knots = np.array([0, 6, 6, 2, 9, 16, 12, 12, 18])
        # Each integer offset is pooled over 1200 eligible desks.
        delta = 270000 * np.clip(x - 60000, 0, 480000) // 480000
        alt = np.interp(x, np.arange(1, 10) * 60000, knots * 15000)
        warmup = np.arange(120000) % 3167
        base[4, D] = warmup + np.rint(delta * 1e5 / 1200)
        waves[4, D] = warmup + np.rint(np.floor(alt + 1e-8) * 1e5 / 1200)
        verify_waves(m, base, waves)
        waves[4, D, 87001] += 100
        with self.assertRaisesRegex(ValueError, "unexpected S5 dividend lift"):
            verify_waves(m, base, waves)

    def test_next_bar_is_measured_after_the_profit_burst(self):
        # Price rises 1% as the sales print, then falls 6% in the next bar.
        a = np.zeros((5, D + 1, 12), dtype=np.int64)
        a[:, C, :] = 10000
        a[4, C, 2] = 10100
        a[4, C, 3] = 9494
        raw = {
            name: np.zeros((5, 12), dtype=np.int64)
            for name in ("taken", "active", "sellers_5")
        }
        raw["taken"][4, 2] = 25
        raw["active"][4, :] = 125
        raw["sellers_5"][4, 2] = 5
        (row,) = [
            item
            for item in window_stats(a, raw, 1)
            if item["stock"] == "S5" and item["min_share_pct"] == 20
        ]
        self.assertEqual((row["selected"], row["down5"], row["next5_fall5"]), (1, 0, 1))
        self.assertEqual(row["peak_start"], 9)
        self.assertAlmostEqual(row["peak_follow5"], -0.06)

    def test_rolling_and_fixed_keep_identical_event_boundaries(self):
        rows = np.zeros((6, 21), dtype=np.int32)
        rows[:, 0] = [199, 200, 1000, 1001, 300, 900]
        rows[:, 2] = [0, 1, 2, 3, 4, 4]
        rows[:, 4] = 100
        rows[:, 5:] = [1, 2, 1, 1, 3, 2, 1, 0, 5, 7, 2, 1, 7, 9, 6, 2]
        records = list(transitions({"ticks": 2000}, rows))
        # Account 4 changes again inside its first 1000 ticks. Its later
        # switch has no other switch within the measured [-200,+1000) window.
        self.assertEqual([r["events"] for r in records], [3] * 4)
        self.assertEqual([r["net"] for r in records], [-1.0, 1.0, -1.0, -3.0])
        self.assertEqual([r["active_sales"] for r in records], [1.0, 1.0, 3.0, 9.0])


if __name__ == "__main__":
    unittest.main()
