"""No future information in the split point, no fabricated price on an empty bar."""

import copy
import unittest
from dataclasses import replace

from dividend_pressure import DIFFUSION, PERSISTENCE, SEEDS, jobs, main_arms
from dividend_pressure_inspect import check_timeline, episodes, shares_at
from dividend_pressure_metrics import (
    BROAD,
    MAIN,
    SEVERE,
    accelerating,
    alignment,
    confirm,
    first,
    first_anchor,
    future,
    locked,
    period,
    prices,
    sustained,
)
from dividend_pressure_report import (
    book_windows,
    depth_effects,
    effects,
    long_effects,
    long_patterns,
    response,
    segments,
)
from dividend_reversals import HOLDOUT, REPLICATION


def rise():
    return [
        1200,
        1204,
        1210,
        1215,
        1220,
        1225,
        1230,
        1235,
        1240,
        1245,
        1250,
        1290,
        1350,
    ] + [1310, 1269, 1250, 1240, 1210, 1205, 1210, 1190, 1200, 1190]


def bars():
    return [
        [
            {
                "volume": 1,
                "turnover_cents": 1200,
                "chase_passive": 0,
                "chase_filled": 0,
                "qualified": 0,
                "unqualified": 0,
                "qualified_basis_delta": 0,
            }
            for i in range(4 * 30)
        ]
        for s in range(10)
    ]


class Shape(unittest.TestCase):
    def test_extended_lead_needs_three_advancing_blocks_before_the_burst(self):
        p = [1200] * 19
        p[15:] = [1270, 1290, 1300, 1350]
        self.assertFalse(sustained(p, 18))
        p[3] = 1210
        p[6:15] = [1220] * 9
        self.assertTrue(sustained(p, 18))
        self.assertFalse(sustained(p[1:], 17))
        p[7] = None
        self.assertFalse(sustained(p, 18))

    def test_shifts_use_full_bars_and_retrace_the_last_burst(self):
        data = [{"volume": 1, "turnover_cents": p} for p in rise() for _ in range(4)]
        row = alignment(data)
        self.assertEqual((row["shift0"], row["peak_tick"]), (1, 259))
        self.assertEqual(
            (row["retraced40"], row["retraced100"], row["below_start"]), (0, 1, 0)
        )
        self.assertEqual(alignment(data, 241)["shift0"], 0)
        self.assertEqual(alignment(data[: 17 * 4])["matches"], 0)
        shifted = alignment(data[-1:] + data)
        self.assertEqual(shifted["shift5"], 1)
        for b in data[12 * 4 : 13 * 4]:
            b.update(volume=0, turnover_cents=0)
        self.assertEqual(alignment(data)["matches"], 0)

    def test_weighted_end_price_and_empty_interval(self):
        b = bars()[0]
        for x in b[4:8]:
            x["volume"] = 0
            x["turnover_cents"] = 0
        b[0].update(volume=3, turnover_cents=3630)
        self.assertEqual(prices(b)[:3], [1205, None, 1200])
        self.assertEqual(period(b, 1, 2), b[4:12])

    def test_burst_requires_a_prior_rise_multiple_up_bars_and_acceleration(self):
        p = rise()
        self.assertTrue(accelerating(p[:13], 12))
        self.assertEqual(first(p), (12, 15))
        self.assertIsNone(first(p, SEVERE))
        p[0] = 1235
        self.assertFalse(accelerating(p, 12))
        p[:10] = [1200] * 9 + [1245]
        self.assertFalse(accelerating(p, 12))
        p[:13] = [1200 + i * 20 for i in range(13)]
        self.assertFalse(accelerating(p, 12))

    def test_low_rebound_is_counted_separately(self):
        p = rise()
        p[1] = 1110
        self.assertIsNone(first(p))
        self.assertEqual(first(p, BROAD), (12, 15))

    def test_empty_vwap_new_high_and_one_bar_spike_are_not_a_crash(self):
        for i, v in [(0, None), (14, None), (16, 1360)]:
            p = rise()
            p[i] = v
            self.assertIsNone(confirm(p, 12, MAIN))
        p = rise()
        p[13:18] = [1310, 1100, 1320, 1200, 1310]
        self.assertIsNone(confirm(p, 12))
        self.assertIsNone(first(rise()[:17]))

    def test_new_rolling_high_and_equal_future_horizon(self):
        p = rise()
        result = future(p, 12, 1375)
        self.assertEqual(
            (
                result["runup200"],
                result["reach_cost"],
                result["drop6_by60"],
                result["high_a"],
            ),
            (0, 0, 1, 1),
        )
        self.assertAlmostEqual(result["drop40"], 6)
        self.assertEqual((result["retraced40"], result["retraced100"]), (0, 1))
        p[14] = p[9]
        self.assertEqual(future(p, 12)["retraced40"], 1)
        with self.assertRaises(ValueError):
            future(p[:-1], 12)


class Intervention(unittest.TestCase):
    def test_cost_trigger_uses_only_outstanding_qualified_lots(self):
        log = bars()
        p = [prices(b) for b in log]
        s = 1
        p[s][12] = 1220
        log[s][24].update(qualified=22000, qualified_basis_delta=22000 * 1230)
        log[s][30].update(unqualified=8000, qualified_basis_delta=-8000 * 1230)
        self.assertEqual(locked(log[s])[12], (14000, 1230))
        self.assertEqual(first_anchor(p, log, "hold"), (12, s))
        log[s][52].update(unqualified=14000, qualified_basis_delta=-14000 * 1230)
        p[s][13] = 900
        self.assertEqual(first_anchor(p, log, "hold"), (12, s))
        log[s][30].update(unqualified=13000, qualified_basis_delta=-13000 * 1230)
        self.assertIsNone(first_anchor(p, log, "hold"))

    def test_cutoffs_cannot_see_the_next_order_or_a_future_top(self):
        log = bars()
        p = [prices(b) for b in log]
        p[0][: len(rise())] = rise()
        p[4][: len(rise())] = rise()
        self.assertEqual(first_anchor(p, log, "original"), (12, 0))
        log[0][52]["chase_passive"] = 5000
        log[4][50]["chase_filled"] = 5000
        self.assertIsNone(first_anchor(p, log, "rotate"))
        log[0][49].update(chase_passive=700, chase_filled=300)
        self.assertEqual(first_anchor(p, log, "rotate"), (12, 0))
        p[0][13:] = [1700] * 17
        self.assertEqual(first_anchor(p, log, "rotate"), (12, 0))

    def test_high_entry_excludes_a_rebound_and_does_not_require_a_crash(self):
        log = bars()
        p = [prices(b) for b in log]
        p[0][:13] = rise()[:13]
        p[0][13:] = [1600] * 17
        log[0][50]["chase_passive"] = 1000
        self.assertEqual(first_anchor(p, log, "high"), (12, 0))
        p[0][6] = 1150
        self.assertEqual(first_anchor(p, log, "rotate"), (12, 0))
        self.assertIsNone(first_anchor(p, log, "high"))

    def test_return_to_the_known_price_has_a_fixed_clock_even_with_a_later_high(self):
        from dividend_pressure_mix import erase_from_switch

        p = rise()
        p[13:15] = [1370, 1246]
        actual = erase_from_switch(p, 12)
        self.assertEqual(actual["pre_burst_cents"], 1245)
        self.assertEqual((actual["erase40"], actual["erase100"]), (0, 1))
        self.assertEqual(future(p, 12)["retraced40"], 1)
        p[14] = 1245
        self.assertEqual(erase_from_switch(p, 12)["erase40"], 1)
        p[14] = None
        with self.assertRaises(ValueError):
            erase_from_switch(p, 12)

    def test_diffusion_entry_is_s3_and_requires_a_post_event_bar(self):
        log = bars()
        p = [[1200] * 36 for _ in log]
        for s in (0, 2):
            p[s][13:] = rise()
            log[s][102]["chase_passive"] = 1000
        self.assertEqual(first_anchor(p, log, "high_s3"), (25, 2))
        p[2] = rise() + [1200] * 13
        log[2][49]["chase_passive"] = 1000
        self.assertIsNone(first_anchor(p, log, "high_s3"))

    def test_matched_arms_use_the_same_start(self):
        log = bars()
        p = [prices(b) for b in log]
        p[4][12] = 1500
        for s in (1, 2, 3):
            p[s][16] = 1300
        self.assertEqual(first_anchor(p, log, "original"), (16, 1))
        self.assertIsNone(first_anchor([row[:26] for row in p], log, "original"))

    def test_pairs_are_not_pooled_across_stocks_or_before_histories(self):
        rows = []
        for arm in ("unlock", "premium"):
            from dividend_pressure_report import PAIR_MEASURES

            row = {
                "plan": "forks",
                "case": "fixed",
                "arm": arm,
                "parent": "hold",
                "seed": 1,
                "stock": 3,
                "tick": 1259,
            }
            row.update(
                {
                    side + "_" + key: 0
                    for side in ("before", "after")
                    for key in PAIR_MEASURES["hold"]
                }
            )
            row.update(after_clear_cost=int(arm == "premium"))
            rows.append(row)
        result = next(
            r
            for r in effects(rows, 50)
            if r["control"] == "premium" and r["measure"] == "clear_cost"
        )
        self.assertEqual((result["estimate"], result["lost"]), (-100, 1))
        altered = copy.deepcopy(rows)
        altered[0]["stock"] = 4
        with self.assertRaises(ValueError):
            list(effects(altered, 50))

    def test_studies_are_nested_and_arguments_do_not_contain_the_selected_stock(self):
        self.assertEqual(len(set(SEEDS)), 96)
        self.assertEqual(len(set(SEEDS + DIFFUSION)), 144)
        self.assertEqual(len(set(SEEDS + DIFFUSION + PERSISTENCE)), 152)
        old = list(jobs("long")) + list(jobs("participation"))
        new = list(jobs("persistence"))
        self.assertEqual(len(old), len(new))
        self.assertTrue(all(m.ticks == 6000 for m in old + new))
        self.assertEqual({m.arm for m in old}, {m.arm for m in new})
        self.assertEqual(len({m.name for m in old}), 64)
        self.assertFalse(set(SEEDS) & set(HOLDOUT + REPLICATION))
        for plan in (
            "core",
            "repeat",
            "sensitivity",
            "transfer",
            "diffusion",
            "depth",
            "long",
            "participation",
            "persistence",
            "checks",
            "timing",
        ):
            market = list(jobs(plan))
            self.assertEqual(len(market), len({m.name for m in market}))
        a = main_arms(5)
        self.assertEqual(len({m.source() for m in a.values()}), 1)
        ioc = a["ioc"].args()
        ioc.remove("--rush-ioc")
        self.assertEqual(ioc, a["breakout"].args())
        self.assertEqual(a["joint"].args(), replace(a["joint"], selected=0).args())
        self.assertNotIn("pressure", a["original"].adaptive)
        self.assertEqual(a["joint"].files[-1], "pressure.json")

    def test_book_comparisons_only_change_spread_assignment_and_order_lifetime(self):
        for m in jobs("depth"):
            self.assertIn(m.makers, (0, 100))
            base = main_arms(m.seed, "diffuse")["ioc" if m.ioc else "breakout"]
            self.assertEqual(replace(m, makers=25, arm=base.arm), base)


class Observation(unittest.TestCase):
    def test_peak_depth_uses_completed_bars_and_skips_absent_peaks(self):
        rows = [
            {"samples": 1, "ask_depth": i, "bid_depth": 2 * i, "two_sided": 1}
            for i in range(100)
        ]
        self.assertEqual(book_windows(rows, None), {})
        result = book_windows(rows, 319)
        # 64th five-tick record ends at 319, so indices 60..63 form the last 20.
        self.assertEqual(result["prior_samples"], 36)
        self.assertEqual(result["surge_samples"], 12)
        self.assertEqual(result["crest_ask_depth"], 61.5)
        self.assertEqual(result["fall_bid_depth"], 135)
        with self.assertRaisesRegex(ValueError, "unaligned"):
            book_windows(rows, 320)

    def test_quote_type_comparison_keeps_market_denominators(self):
        rows = []
        for pct, seed in [(25, 1), (100, 1), (100, 2), (25, 2)]:
            rows.append(
                {
                    "makers_pct": pct,
                    "standing": 1,
                    "seed": seed,
                    "high": int(pct == 25 and seed == 1),
                    "retraced40": 0,
                    "lead300_retraced": 0,
                    "three_grids": 0,
                    "peak_change": 2,
                    "close_change": 1,
                    "book_pct": 95,
                    "volume": 1000,
                }
            )
        results = {r["measure"]: r for r in depth_effects(rows, 50)}
        self.assertEqual(results["high"]["estimate"], -50)
        self.assertEqual(results["volume"]["estimate"], 0)
        with self.assertRaisesRegex(ValueError, "unpaired"):
            list(depth_effects(rows[:-1], 50))

    def test_late_contrast_is_independent_and_switches_after_two_complete_blocks(self):
        from dividend_pressure import LATE_SEEDS

        runs = list(jobs("late"))
        self.assertEqual(len(runs), 128)
        self.assertEqual(len({m.name for m in runs}), 128)
        previous = set(SEEDS + PERSISTENCE + DIFFUSION)
        self.assertFalse(previous.intersection(LATE_SEEDS))
        for k in range(0, len(runs), 4):
            base, protect, sell, switch = runs[k : k + 4]
            self.assertEqual((base.rush, base.holders, base.ticks), (100, 0, 6000))
            self.assertIn(base.case, ("fixed", "quiet"))
            self.assertEqual(replace(base, arm="joint", holders=50), sell)
            self.assertEqual(replace(sell, arm="protect", hold=True), protect)
            self.assertEqual(replace(sell, arm="switch", release_from=4000), switch)
            self.assertEqual(len({r.source() for r in runs[k : k + 4]}), 1)

    def test_late_holdout_counts_nine_paths_but_ratios_use_pooled_volumes(self):
        from dividend_pressure_late import COUNT_FIELDS, estimate

        data = []
        for i in (1, 2):
            for arm in ("breakout", "protect", "switch", "joint"):
                n = 2 if arm == "protect" and i == 2 else 1
                extra = 20 if arm == "protect" and i == 2 else 0
                data.append(
                    {
                        "arm": arm,
                        "seed": i,
                        **dict.fromkeys(COUNT_FIELDS, n),
                        "volume": i * 10 + extra,
                        "trades": i + extra,
                        "absolute_move20": i / 10,
                    }
                )
        effects = {
            r["measure"]: r for r in estimate(data, draws=100) if r["arm"] == "protect"
        }
        self.assertEqual(effects["high_a"]["paths"], 18)
        self.assertAlmostEqual(effects["high_a"]["estimate"], 100 / 18)
        self.assertAlmostEqual(effects["volume"]["estimate"], 2000 / 30)
        with self.assertRaisesRegex(ValueError, "unpaired"):
            list(estimate(data[:-1], 50))

    def test_late_gallery_ignores_the_following_tick_and_excludes_s5(self):
        from dividend_pressure_late import common, select_stock

        row = {"qualified": 0, "unqualified": 0, "qualified_basis_delta": 0}
        log = [[row] * 1200 for _ in range(10)]
        log[5][799] = dict(row, qualified=17, qualified_basis_delta=1700)
        log[4][799] = log[2][800] = dict(row, qualified=55, qualified_basis_delta=5500)
        self.assertEqual(select_stock(log), {"tick": 3999, "stock": 6, "held": 17})
        _, protect, _, switch = list(jobs("late"))[:4]
        book = {}
        common(book, protect, (log, log, log))
        log[0][800] = dict(row, qualified=123)
        common(book, switch, (log, log, log))
        log[0][799] = dict(row, qualified=123)
        with self.assertRaisesRegex(ValueError, "paired inputs"):
            common(book, switch, (log, log, log))

    def test_sustained_lead_and_last_surge_must_join_at_the_same_point(self):
        from dividend_pressure_late import stages

        prices_ = [1200 + 5 * i for i in range(16)]
        flat = stages(prices_ + [1275] * 84)
        self.assertEqual((flat["trend"], flat["ready"], flat["surge"]), (1, 1, 0))
        ramp = prices_ + [1290, 1310, 1360]
        no_fall = stages(ramp + [1360] * 81)
        self.assertEqual((no_fall["surge"], no_fall["lead300"]), (1, 0))
        plunge = stages(ramp + [1240] * 81)
        self.assertEqual((plunge["lead300"], plunge["lead300_retraced"]), (1, 1))

    def test_active_sales_use_shares_and_exclude_the_passive_buyer(self):
        from dividend_pressure_tables import active_sellers

        a = {
            "plan": "diffusion",
            "case": "diffuse",
            "arm": "joint",
            "seed": "3",
            "stock": "3",
            "phase": "first40",
            "volume": 100,
            "seller_taker": 80,
            "sprint_filled": 45,
            "release_filled": 6,
            "profit": 4,
            "chase_passive": 55,
        }
        b = dict(a, seed="7", seller_taker=20, sprint_filled=15, release_filled=0)
        (result,) = active_sellers([a, b, dict(a, stock="6")])
        self.assertEqual(
            (result["paths"], result["seeds"], result["with_release"]), (2, 2, 1)
        )
        self.assertEqual(
            (result["sprint_filled_pct"], result["other_sales_pct"]), (60, 26)
        )
        with self.assertRaisesRegex(ValueError, "seller attribution"):
            list(active_sellers([dict(a, seller_taker=52)]))

    def test_late_activity_excludes_s5_and_does_not_cross_segment_boundaries(self):
        from collections import defaultdict

        tape = [
            [
                {"volume": 2, "trades": 1, "turnover_cents": 2400 if k < 400 else 2600}
                for k in range(1200)
            ]
            for _ in range(10)
        ]
        tape[4][0]["trades"] = 200
        for r in tape[0][:4]:
            r.update(trades=0, volume=0, turnover_cents=0)
        keys = [
            "chase_filled",
            "chase_passive",
            "sprint_filled",
            "release_filled",
            "release_offered",
            "deferred_sells",
            "recovered",
            "expired",
            "bid_depth",
            "ask_depth",
            "samples",
            "two_sided",
            "spread_sum",
            "at_capacity",
            "rush_decisions",
            "recovered_age_qty",
            "release_floor",
            "release_basis",
        ]
        row = defaultdict(int, dict.fromkeys(keys, 0))
        data = list(segments(tape, [[row] * 1200 for _ in tape]))
        self.assertEqual([r["trades"] for r in data], [3596, 3600, 3600])
        self.assertEqual([r["missing"] for r in data], [1, 0, 0])
        self.assertTrue(
            all(r["mean_size"] == 2 and r["absolute_move20"] == 0 for r in data)
        )
        for i, value in enumerate(rise()):
            for r in tape[1][800 + i * 4 : 804 + i * 4]:
                r["turnover_cents"] = 2 * value
        events = []
        observed = list(segments(tape, [[row] * 1200 for _ in tape], events))
        self.assertEqual(observed[2]["high_a"], 1)
        self.assertEqual([(r["stock"], r["peak_tick"]) for r in events], [(2, 4259)])

    def test_pattern_effect_keeps_market_level_pairing_and_nine_stock_denominator(self):
        data = []
        for plan, seed, n in (("long", 4, 1), ("persistence", 7, 3)):
            for arm in ("breakout", "protect"):
                source = (
                    "participation" if plan == "long" and arm == "protect" else plan
                )
                data.append(
                    {
                        "plan": source,
                        "seed": seed,
                        "arm": arm,
                        "block": 3,
                        "high_a": n if arm == "protect" else 1,
                        "severe": 0,
                        "three_grids": 0,
                        "retraced40": 0,
                        "lead300_retraced": 0,
                    }
                )
        test = next(
            r
            for r in long_patterns(data, 80)
            if r["plan"] == "long_pooled" and r["measure"] == "high_a"
        )
        self.assertEqual(
            (test["paths"], test["before"], test["after"], test["higher"]),
            (18, 2, 4, 1),
        )
        self.assertAlmostEqual(test["estimate"], 100 / 9)
        with self.assertRaisesRegex(ValueError, "unpaired late"):
            list(long_patterns(data[:-1], 80))

    def test_compare_the_same_segment_of_the_same_market_by_volume(self):
        paths = [
            {"plan": plan, "arm": arm, "block": 3, "seed": seed, "volume": volume}
            for plan, arm, seed, volume in [
                ("long", "joint", 1, 40),
                ("participation", "quarter", 1, 42),
                ("persistence", "joint", 2, 60),
                ("persistence", "quarter", 2, 68),
            ]
        ]
        samples = {r["plan"]: r for r in long_effects(paths, 50)}
        self.assertEqual(samples["long"]["estimate"], 5)
        self.assertEqual(samples["long_pooled"]["estimate"], 10)
        self.assertEqual(samples["long_pooled"]["higher"], 2)
        with self.assertRaisesRegex(ValueError, "unpaired"):
            list(long_effects(paths[:-1], 50))

    def test_payout_ramp_is_isolated_from_trading_rules(self):
        worlds = [
            main_arms(12, case)["breakout"] for case in ("neutral", "jump", "diffuse")
        ]
        self.assertEqual(len({tuple(m.args()) for m in worlds}), 1)
        for m in worlds:
            self.assertEqual(m.variant, "chart-only")
            self.assertIn("freeze_personal = true", m.source())
            self.assertNotIn("-32,", m.source())
        self.assertEqual(
            worlds[1].source(), worlds[2].source().replace(",lag=60,ramp=550", "")
        )
        self.assertEqual(
            worlds[0].source(),
            worlds[1].source().replace('{stock="S3",tick=500,delta=35}', ""),
        )

    def test_pre_event_patterns_are_not_a_response(self):
        def rows(i):
            seq = [1200] * 100
            seq[i : i + len(rise())] = rise()
            return [{"turnover_cents": v, "volume": 1} for v in seq for _ in range(4)]

        self.assertFalse(response(rows(1))["high"])
        self.assertTrue(response(rows(16))["high"])
        self.assertFalse(response(rows(16))["after_start"])
        self.assertTrue(response(rows(25))["entire_ramp"])

    def test_recovery_is_not_necessarily_a_fill(self):
        def event(t, label):
            return {
                "id": 33,
                "since": 0,
                "tick": t,
                "qty": 6,
                "cost": 1250,
                "event": label,
            }

        payload = {
            "episodes": [
                event(45, "qualified"),
                event(51, "recovered"),
                event(51, "offer"),
            ],
            "sales": [],
        }
        logs = [
            {
                "qualified": 0,
                "unqualified": 0,
                "recovered": 0,
                "qualified_basis_delta": 0,
                "release_filled": 0,
            }
            for _ in range(12)
        ]
        logs[9].update(qualified=6, qualified_basis_delta=7500)
        logs[10].update(recovered=6, unqualified=6, qualified_basis_delta=-7500)
        events = episodes(payload, logs)
        self.assertEqual(shares_at(events, 50), {(33, 0): (6, 1250)})
        self.assertFalse(shares_at(events, 51))
        self.assertEqual(events[33, 0]["sold"], 0)
        payload["sales"].append(
            {"id": 33, "since": 0, "tick": 51, "qty": 3, "price": 1251, "fee": 3}
        )
        logs[10]["release_filled"] = 3
        self.assertEqual(episodes(payload, logs)[33, 0]["sold"], 3)
        for key, value in (("tick", 52), ("qty", 7), ("price", 1250)):
            bad = copy.deepcopy(payload)
            bad["sales"][0][key] = value
            with self.assertRaises(ValueError):
                episodes(bad, logs)

    def test_one_tick_inventory_and_prices_reconcile_even_across_gaps(self):
        tags = {
            "chase_passive": 0,
            "chase_filled": 0,
            "sprint_filled": 0,
            "release_filled": 0,
        }
        r = dict(
            open=None,
            close=None,
            low=None,
            high=None,
            volume=0,
            cents=0,
            sell_taker=0,
            net=[0] * 10,
            moves=[],
            **tags,
        )
        tape = [
            r,
            dict(
                r,
                open=7,
                close=9,
                low=7,
                high=9,
                volume=2,
                cents=16,
                sell_taker=2,
                moves=[{"price": p, "chase": False, "fast": False} for p in [7, 9]],
                net=[-2, 0, 0, 0, 0, 0, 0, 0, 1, 1],
            ),
            r,
            r,
            r,
        ]
        b = {
            "open": 7,
            "close": 9,
            "low": 7,
            "high": 9,
            "volume": 2,
            "turnover_cents": 16,
            "net_slots": [-2, 0, 0, 0, 0, 0, 1, 0],
            "net_chart": 1,
            "net_oracle": 0,
        }
        check_timeline([b], [dict(tags, buy_taker=0)], tape)
        for key, value in (("open", 0), ("net_chart", 0), ("turnover_cents", 17)):
            with self.assertRaises(ValueError):
                check_timeline([{**b, key: value}], [dict(tags, buy_taker=0)], tape)

    def test_record_moves_ignore_retracing_the_same_level(self):
        from dividend_pressure_inspect import records

        stream = [{"close": 100, "volume": 1}] + [
            {"moves": [{"price": p} for p in seq]}
            for seq in ((102, 98, 104), (100, 97, 103, 106))
        ]
        self.assertEqual([m["step"] for m in records(stream, 1, 2, True)], [2, 2, 2])
        self.assertEqual([m["step"] for m in records(stream, 1, 2, False)], [2, 1])


class Extensions(unittest.TestCase):
    def test_targeting_old_inventory_is_an_explicit_separate_option(self):
        from dividend_pressure_existing import Existing
        from dividend_pressure_inspect import Inspection

        base = main_arms(111)["release"]
        params = {**vars(base), "selected": 3, "release_from": 300}
        control = Inspection(**params)
        treated = Existing(**params)
        self.assertNotIn("existing_stock", control.adaptive["pressure"])
        self.assertEqual(control.args()[-2:], ["--inspect-stock", "S4"])
        self.assertEqual(treated.adaptive["pressure"]["existing_stock"], 3)
        self.assertEqual(treated.args(), control.args() + ["--release-existing", "S4"])
        self.assertEqual(treated.source(), control.source())

    def test_followup_windows_end_at_the_last_observed_bar(self):
        from dividend_pressure_existing import follow

        a, b = bars(), bars()
        b[3][44].update(turnover_cents=1160)
        tape = [{"release_filled": int(t in [219, 220, 239, 240])} for t in range(600)]
        seen = list(follow((a, b), 3, 10, tape))
        self.assertEqual([r["horizon"] for r in seen], [20, 40, 100, 200])
        self.assertEqual([r["sales"] for r in seen], [2, 3, 3, 3])
        self.assertAlmostEqual(seen[0]["after_return"], -100 / 120)
        self.assertEqual(seen[0]["after_peak"], 0)
        self.assertEqual(seen[1]["after_return"], 0)
        for i in range(48, 52):
            b[3][i].update(volume=0, turnover_cents=0)
        self.assertEqual(len(list(follow((a, b), 3, 10, tape))), 1)

    def test_fractional_exit_comparisons_keep_quotes_unchanged(self):
        from dividend_pressure_mix import LEVELS, MEASURES, effects

        base = main_arms(777)["breakout"]
        tests = [replace(base, fast_pct=p) for p in LEVELS]
        for m in tests:
            args = m.args()
            i = args.index("--rush-fast-pct")
            self.assertEqual(args[i + 1], str(m.fast_pct))
            self.assertEqual(args[:i] + args[i + 2 :], base.args())
            self.assertEqual(m.adaptive["pressure"]["fast_pct"], m.fast_pct)
        rows = [
            {
                **dict.fromkeys(MEASURES, 0),
                "plan": "core",
                "seed": s,
                "pct": p,
                "fast": 6 * p,
                "drop6_by60": int(p > 0 and s == 1),
            }
            for s in (1, 2)
            for p in (0, 25)
        ]
        result = next(
            r
            for r in effects(rows, draws=10)
            if r["measure"] == "drop6_by60" and r["pct"] == 25
        )
        self.assertEqual(result["estimate"], 50)
        with self.assertRaises(ValueError):
            list(effects(rows[:-1], draws=10))

    def test_diffusion_clock_bounds_and_reversal_windows(self):
        from dividend_pressure_report import check_diffusion

        m = main_arms(5, "diffuse")["original"]
        a = bars()
        for s, stock in enumerate(a):
            for i, r in enumerate(stock):
                center = 27 if s != 2 or i < 100 else 58.5
                r.update(
                    mean_center=center,
                    mean_sample=center,
                    positive_fraction=0.8,
                    positive_sample_fraction=0.8,
                    end=i * 5 + 4,
                )
        u = {"groups": {"chart": {"count": 4}}}
        check_diffusion(replace(m, case="jump"), u, a, a, a, {})
        with self.assertRaisesRegex(ValueError, "payout ramp"):
            check_diffusion(m, u, a, a, a, {})
        test = [{"volume": 1, "turnover_cents": 1200} for _ in range(400)]
        for b in test[54 * 4 : 55 * 4]:
            b.update(turnover_cents=1100)
        self.assertEqual(response(test)["ramp_fall6"], 1)
        for b in test[54 * 4 : 55 * 4]:
            b.update(turnover_cents=1200)
        for b in test[55 * 4 : 56 * 4]:
            b.update(turnover_cents=1100)
        self.assertEqual(response(test)["ramp_fall6"], 0)


if __name__ == "__main__":
    unittest.main()
