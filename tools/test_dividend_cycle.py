import copy
import unittest

import numpy as np
from dividend_book_study import count_flows, phase_stats
from dividend_cycle import growth_calendar, jobs
from dividend_cycle_check import ROLES, check_statements, probabilities, verify_choice
from dividend_cycle_dynamics import attribution, dynamics, timeline
from dividend_cycle_economy import (
    budget,
    closing_roles,
    distribution,
    first_assessments,
    operator_accounts,
)
from dividend_cycle_effects import estimates, quote_effects, split_trading_net
from dividend_cycle_events import SLOTS, by_phase, detect
from dividend_cycle_funding import bridge, matching_pair, quantity_path, verify_cash
from dividend_cycle_horizons import horizon, late_periods
from dividend_cycle_prices import drawdown
from dividend_cycle_publish import append_book_event
from dividend_cycle_replay import contrasts, first_event, first_low, plan, same_history
from dividend_cycle_report import compare, tagged_row
from dividend_cycle_resources import backing, desk_balances, endowment_groups
from dividend_selloff_inventory import reconstruct


class CycleTest(unittest.TestCase):
    def test_retired_role_is_neither_an_initial_operator_nor_a_successor(self):
        result = {
            "settings": {"five": {"capital": {}}, "pool": {"retire_shield": True}},
            "population": {
                "role_order": ROLES,
                "retired_roles": ["shield"],
                "succession": "merit",
            },
        }
        person = {
            "id": 0,
            "group": "shield",
            "policy": {},
            "eligible": True,
            "initial": 10,
            "initial_cash": 10,
            "opening_shares": [0] * 5,
        }
        with self.assertRaisesRegex(ValueError, "retired opening strategy"):
            check_statements(result, {"events": []}, [person])
        result["population"]["retired_roles"] = []
        with self.assertRaisesRegex(ValueError, "retired roles disagree with pool"):
            check_statements(result, {"events": []}, [person])
        result["population"]["retired_roles"] = ["shield"]
        person["group"] = "carry"
        event = {
            "account": 0,
            "group": "shield",
            "kind": "entry",
            "tick": 100,
            "marks": [1] * 5,
            "statement": {},
        }
        with self.assertRaisesRegex(ValueError, "qualification change"):
            check_statements(result, {"events": [event]}, [person])

    def test_last_strategy_does_not_count_as_an_incumbent_during_vacancy(self):
        table = {
            "hiring": [{"role": "trend", "initial": 6, "hires": 1, "closing": 6}],
            "operators": [
                {
                    "role": "trend",
                    "open_n": 6,
                    "entry": 1,
                    "exit": 2,
                    "close_n": 5,
                    "trading_n": 4,
                },
                {"role": "vacancy", "close_n": 1},
            ],
        }
        (row,) = closing_roles(table)
        self.assertEqual(
            [row[k] for k in ("last_assigned", "vacant", "closing", "trading")],
            [6, 1, 5, 4],
        )
        self.assertEqual(table["hiring"][0]["closing"], 6)
        table["operators"][1]["close_n"] = 0
        with self.assertRaises(ValueError):
            closing_roles(table)

    def test_strategy_growth_uses_two_markets_and_fixed_ticket_hiring_uses_one(self):
        from dividend_cycle_figures import role_changes

        lottery = {
            "table": {"operators": [{"role": "spread", "open_n": 375, "close_n": 600}]}
        }
        merit = {
            "table": {
                "operators": [
                    {
                        "role": "spread",
                        "open_n": 375,
                        "entry": 240,
                        "close_n": 611,
                        "trading_n": 609,
                        "trading_net_per_1k": -24.5,
                    }
                ],
                "hiring": [
                    {
                        "role": "spread",
                        "initial": 375,
                        "closing": 611,
                        "hires": 240,
                        "lottery_same_tickets": 220,
                    }
                ],
            }
        }
        self.assertEqual(role_changes(lottery, merit, "spread"), (225, 236, 20, -24.5))
        merit["table"]["hiring"][0]["closing"] = 609
        with self.assertRaises(ValueError):
            role_changes(lottery, merit, "spread")

    def test_merge_of_independent_order_replays_requires_unchanged_shared_branches(
        self,
    ):
        def study(treatment):
            arms = ["replay", "keep", treatment]
            return (
                {
                    "source": {"seed": 100},
                    "event": {"tick": 1514},
                    "original": {"bars.json": "A"},
                    "scenario_sha256": "B",
                    "checksums": {arm: {"book.json": arm} for arm in arms},
                    "commands": {arm: ["--audit", arm] for arm in arms},
                },
                {
                    "cases": [{"arm": arm} for arm in arms],
                    "points": {arm: arm for arm in arms},
                    "tick": 1514,
                    "stock": "S1",
                    "stages": [],
                    "inventory": [],
                    "flow": [],
                },
            )

        for first, second in (("post", "skip"), ("skip", "post")):
            books, roots = {}, {}
            append_book_event(books, roots, "a", *study(first))
            meta, entry = study(second)
            meta["checksums"]["keep"]["book.json"] = "changed"
            with self.assertRaises(ValueError):
                append_book_event(books, roots, "a", meta, entry)
            meta, entry = study(second)
            entry["points"]["replay"] = "different"
            with self.assertRaises(ValueError):
                append_book_event(books, roots, "a", meta, entry)
            append_book_event(books, roots, "a", *study(second))
            self.assertEqual(
                {r["arm"] for r in books["a"]["cases"]},
                {"replay", "post", "keep", "skip"},
            )
            with self.assertRaises(ValueError):
                append_book_event(books, roots, "a", *study(second))

    def test_quote_effects_split_changing_turnover_and_price_and_fee_rates(self):
        a = {
            "group": "maker",
            "n": 125,
            "notional_per_account": 20000,
            "gross_bps": -12,
            "cost_bps": 3,
            "trading_net": -30,
        }
        b = {
            **a,
            "notional_per_account": 10000,
            "gross_bps": -10,
            "cost_bps": 4,
            "trading_net": -14,
        }
        r = split_trading_net(a, b)
        self.assertEqual(r["turnover_effect"], 14.5)
        self.assertEqual(r["gross_bps_effect"], 3)
        self.assertEqual(r["cost_bps_effect"], -1.5)
        self.assertEqual(r["net_change"], 16)
        self.assertEqual(split_trading_net(b, a)["turnover_effect"], -14.5)
        self.assertIsNone(split_trading_net(a, {**b, "notional_per_account": None}))
        with self.assertRaises(ValueError):
            split_trading_net(a, {**b, "trading_net": 0})

        def sample(policy, seed, group, rule="inherit"):
            return {
                "ident": {
                    "ticks": 240000,
                    "learners": 4000,
                    "policy": policy,
                    "seed": seed,
                    "multiple": 10,
                },
                "table": {"markets": [{"policy_rule": rule}], "mandates": [group]},
            }

        cases = [
            sample("baseline", 601001, a),
            sample("maker", 601001, b),
            sample("merit", 601001, b, "merit"),
            sample("reserve", 601002, b),
        ]
        out = quote_effects(cases)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["policy"], out[0]["net_change"]), ("maker", 16))

    def test_late_period_counts_crossing_triggers_once_and_reuses_boundary_price(self):
        from dividend_cycle_figures import retention_path
        from dividend_cycle_prices import FIELDS
        from dividend_five_report import packed

        events = [
            {
                "tick": t,
                "stock": s,
                "complete": 1,
                "back_ticks": 32 if t == 999 else None,
            }
            for t, s in [(999, "S5"), (1004, "S5"), (1504, "S4")]
        ]
        windows = [
            {
                "start": t,
                "end": t + 999,
                "active_pct": 100,
                "trades": 200,
                "volume": 200,
            }
            for t in (0, 1000)
        ]
        view = {"begin": 1000}
        rec = {
            "ident": {"ticks": 2000},
            "view": view,
            "table": {
                "selloffs": events,
                "markets": [{"focus": "S5"}],
                "windows": windows,
            },
        }
        self.assertFalse(late_periods(rec))
        for size in [5, 50]:
            tape = []
            for end in range(size - 1, 2000, size):
                p = (1000, 1200, 900, 1300)[end // 500]
                block = {
                    "end": end,
                    "close": p,
                    "trades": size // 5,
                    "volume": size // 5,
                    "turnover": p * (size // 5),
                }
                tape.append([block.get(k, 0) for k in FIELDS])
            view.update(width=size, candles=packed(tape))
            a, b = late_periods(rec, 1000)
            path, triggered = retention_path(rec)
            np.testing.assert_allclose(path, [10, 12, 9, 13])
            self.assertEqual(triggered, [1000, 1005])
            self.assertEqual([a["last_trigger"], b["last_trigger"]], [999, 1004])
            self.assertEqual([a["events"], b["events"]], [1, 1])
            self.assertEqual([a["recovered"], b["recovered"]], [1, 0])
            self.assertAlmostEqual(b["worst_500_pct"], -25)
            self.assertAlmostEqual(b["vwap"], 11)
            self.assertAlmostEqual(b["vol_500_yuan"], np.std([-3, 4], ddof=1))
            self.assertAlmostEqual(
                b["vol_500_pct"], np.std(np.diff(np.log([12, 9, 13])) * 100, ddof=1)
            )
        windows[-1]["active_pct"] = 99
        a, b = late_periods(rec, 1000)
        self.assertIsNotNone(a["vol_500_pct"])
        self.assertIsNone(b["vol_500_pct"])
        self.assertEqual(b["active_pct"], 99)
        view.update(candles=packed(tape[:-1]))
        with self.assertRaises(ValueError):
            late_periods(rec, 1000)

    def test_fixed_plateau_example_uses_only_complete_matched_fills(self):
        from copy import deepcopy

        from dividend_cycle_plateau import details, select

        sample = {
            "tick": 199,
            "stock": "S5",
            "complete": 1,
            "worst_pct": 20,
            "price_start": 10,
            "price_trigger": 8,
            "price_200": 10,
            "price_low": 8,
            "low_at": 199,
        }
        data = {
            "dynamics": [{"phase": "tail", "start": 100, "end": 399}],
            "selloffs": [
                sample,
                {**sample, "tick": 189, "worst_pct": 40},
                {**sample, "stock": "S1", "worst_pct": 50},
                {**sample, "tick": 204, "worst_pct": 30},
            ],
        }
        self.assertEqual(select(data), sample)
        bars = [
            {
                "end": t,
                "net_roles": [-1, 1] + [0] * 7,
                "net_chart": 0,
                "net_oracle": 0,
                "low": 780,
                "high": 1020,
                "close": 800 if t == 199 else 1000,
                "volume": 3,
                "mean_center": 250,
            }
            for t in range(4, 400, 5)
        ]
        tape = {
            "width": 5,
            "stocks": ["S1", "S2", "S3", "S4", "S5"],
            "bars": [deepcopy(bars) for _ in range(5)],
        }
        rows = details(tape, sample)
        self.assertEqual(len(rows), 5 * 59)
        self.assertEqual(
            [r["close"] for r in rows if r["stock"] == "S5" and r["relative"] == 0], [8]
        )
        for error in ({"net_chart": 1}, {"mean_center": 245}, {"close": 820}):
            wrong = deepcopy(tape)
            wrong["bars"][4][39].update(error)
            with self.assertRaises(ValueError):
                details(wrong, sample)

    def test_market_duration_and_seat_time_do_not_overwrite_each_other(self):
        trade = {"ticks": 120000000, "role": "carry"}
        case = {"ticks": 240000, "seed": 12}
        tagged = tagged_row(case, "operators", trade)
        self.assertEqual(tagged["ticks"], case["ticks"])
        self.assertEqual(tagged["seat_ticks"], 120000000)
        self.assertEqual(trade["ticks"], 120000000)
        with self.assertRaises(ValueError):
            tagged_row(case, "stocks", {"seed": 3})

    def test_funding_figure_uses_settled_cash_and_compares_like_windows(self):
        from copy import deepcopy

        from dividend_cycle_figures import entry_traces

        window = {"end": 4, "vwap": 12, "others_vwap": 11}
        sample = {
            "end": 4,
            "fraction_pct": 50,
            "sample_tick": 4,
            "deposited": 0,
            "paid_base": 100,
            "paid_combo": 5,
            "cash": 1000,
            "fees": 0,
        }
        a = {
            "markets": [
                {
                    "closing_cash": 1000,
                    "subscriptions": 0,
                    "fees": 2,
                    "opening_cash": 800,
                    "dividends": 202,
                }
            ],
            "timeline": [
                sample,
                {**sample, "end": 9, "fraction_pct": 100, "sample_tick": 9},
            ],
            "windows": [window, {**window, "end": 9}],
        }
        b = deepcopy(a)
        b["timeline"][0].update(cash=3000, deposited=3000, paid_combo=3, fees=4)
        b["windows"][0]["vwap"] = 13
        b["markets"][0].update(
            closing_cash=3900, subscriptions=3000, dividends=112, fees=12
        )
        self.assertTrue(
            np.allclose(
                entry_traces(a, b),
                [
                    [50, 0.2, 0.3, -0.0002, -0.0004, 1, 0],
                    [100, 0.29, 0.3, -0.009, -0.001, 0, 0],
                ],
            )
        )
        b["timeline"][0]["sample_tick"] = 3
        with self.assertRaises(ValueError):
            entry_traces(a, b)

    def test_funding_requires_the_right_counterpart_and_signals(self):
        from dividend_cycle_report import SCHEMA

        ident = {"learners": 4000, "seed": 7, "ticks": 240000, "multiple": 10}
        left = {
            "schema": SCHEMA,
            "ident": {**ident, "policy": "baseline"},
            "matching": dict.fromkeys(
                [
                    "mandates",
                    "segments",
                    "background",
                    "samples",
                    "hold",
                    "pre_lift_bars",
                    "pre_lift_roster",
                ],
                "same",
            ),
            "table": {"markets": [{}]},
        }
        right = {
            **left,
            "ident": {**ident, "policy": "funded"},
            "matching": {**left["matching"], "pre_lift_bars": "different"},
        }
        matching_pair(left, right, ident, "baseline", "funded")
        for edited in (
            {"ident": {**right["ident"], "seed": 9}},
            {"matching": {**right["matching"], "samples": "different"}},
        ):
            with self.assertRaises(ValueError):
                matching_pair(left, {**right, **edited}, ident, "baseline", "funded")

    def test_funding_quantity_is_valued_on_the_original_calendar(self):
        seats = [
            {
                "eligible": True,
                "policy": {},
                "opening_shares": [10],
                "closing_shares": [7],
            },
            {
                "eligible": False,
                "policy": {},
                "opening_shares": [10],
                "closing_shares": [12],
            },
            {"eligible": False, "opening_shares": [10], "closing_shares": [11]},
        ]
        path = quantity_path(
            [
                {
                    "net_public": 2,
                    "net_oracle": 0,
                    "net_chart": 1,
                    "net_slots": [-1, -2, 0, 0],
                },
                {
                    "net_public": 0,
                    "net_oracle": 0,
                    "net_chart": 0,
                    "net_slots": [0] * 4,
                },
            ],
            seats,
            0,
        )
        blank = {
            "dividends": 0,
            "subscriptions": 0,
            "fees": 0,
            "rebates": 0,
            "distributions": 0,
            "bad_debt": 0,
            "closing_cash": 100,
            "opening_cash": 100,
        }
        a = {
            "rates": np.array([[1.0, 2.0]]),
            "stock": ["X"],
            "paths": [path * 0 + 10],
            "combo": 0,
            "account": blank,
        }
        b = {
            **a,
            "paths": [path],
            "combo": -1,
            "account": {
                **blank,
                "dividends": -9,
                "subscriptions": 10,
                "fees": 0.25,
                "closing_cash": 100.75,
            },
        }
        delta, _ = bridge(a, b)
        self.assertEqual(delta["public_component"], -5)
        self.assertEqual(delta["seats_component"], -2.5)
        self.assertEqual(delta["residual"], -0.5)
        self.assertEqual((delta["at_start"], delta["at_end"]), (-6, -9))
        self.assertEqual(delta["closing_cash"], 0.75)
        with self.assertRaises(ValueError):
            verify_cash(blank, {**blank, "closing_cash": 100.01})
        with self.assertRaises(ValueError):
            bridge(a, {**b, "rates": np.array([[1.0, 3.0]])})

    def test_endowment_budget_counts_fee_shortfalls_and_replacements(self):
        a = {
            "group": "maker",
            "eligible": False,
            "policy": {"tenure": {"generation": 0}},
            "initial_cash": 100,
            "initial": 200,
            "cash": 195,
            "cash_change": 95,
            "opening_shares": [1],
            "closing_shares": [0],
            "fees": 6,
            "marked": 195,
            "passive": 300,
            "residual_mark": -200,
            "dividends": 0,
            "passive_dividends": 0,
            "combo_dividends": 0,
            "bad_debt": 0,
            "excess": -105,
        }
        b = {
            **a,
            "policy": {"tenure": {"generation": 2}},
            "cash": 200,
            "cash_change": 100,
            "marked": 200,
            "statement": {"deposited": 5},
        }
        report = endowment_groups([a, b], [200], 0)
        pair = next(
            row
            for row in report
            if row["group"] == "maker" and row["replacements"] == "all"
        )
        self.assertEqual(
            (
                pair["n"],
                pair["entries"],
                pair["below_basket"],
                pair["below_before_cost"],
            ),
            (2, 2, 1, 0),
        )
        self.assertEqual(pair["margin"], -0.025)
        self.assertEqual(pair["shortfall"], 0.025)
        self.assertEqual(pair["excess"], -1.05)
        with self.assertRaises(ValueError):
            backing(a, [300], 0)

    def test_desk_balances_are_local_in_time_and_zero_close_has_no_capacity_estimate(
        self,
    ):
        row = {
            "group": "maker",
            "count": 2,
            "trading": 1,
            "vacant": 1,
            "unwind": 0,
            "cash": 1200,
            "available": 600,
            "fully_reserved": 1,
            "fees": 4,
            "rebates": 2,
            "received": 0,
            "combos": 0,
            "shares": [2, 4],
        }
        prices = [{"end": i * 5 + 4, "close": 0 if i == 19 else 150} for i in range(20)]
        data = desk_balances(
            [dict(row, tick=49), dict(row, tick=99)],
            prices,
            1,
            [
                {"start": 0, "end": 49, "fraction_pct": 5},
                {"start": 50, "end": 99, "fraction_pct": 10},
            ],
        )
        self.assertEqual([r["tick"] for r in data], [49, 99])
        self.assertEqual(data[0]["net_cost"], 0.01)
        self.assertEqual(data[0]["zero_free_pct"], 50)
        self.assertEqual(data[0]["mean_focus"], 2)
        self.assertEqual(data[0]["free_in_focus_shares"], 2)
        self.assertIsNone(data[1]["free_in_focus_shares"])

    def test_overlapping_price_windows_check_every_nonoverlapping_origin(self):
        prices = np.array([100, 108, 90, 108, 99, 81, 100, 127, 85, 115, 100, 120])
        for w in (1, 2, 3, 4):
            data, offsets = horizon(prices, w)
            raw = 100 * np.log(prices[w:] / prices[:-w])
            self.assertAlmostEqual(data["vol_pct"], np.std(raw, ddof=1))
            for i in range(w):
                self.assertAlmostEqual(offsets[i], np.std(raw[i::w], ddof=1))
            self.assertAlmostEqual(data["origin_vol_pct"], offsets[0])
            self.assertAlmostEqual(
                data["adjacent_corr"], np.corrcoef(raw[:-w], raw[w:])[0, 1]
            )
        # Three of ten changes are at least 10% down, including 100 -> 90.
        row, _ = horizon(prices, 2)
        self.assertEqual(row["down10_pct"], 30)
        self.assertEqual(row["adjacent_pairs"], 8)

    def test_volatility_ignores_missing_prices_without_compressing_the_clock(self):
        prices = np.array([100, 100, 0, 90, 120, 100, 105, 100, 115])
        data, sigmas = horizon(prices, 2)
        self.assertEqual(data["usable"], 5)
        self.assertAlmostEqual(
            sigmas[0], np.std(100 * np.log([105 / 120, 115 / 105]), ddof=1)
        )
        self.assertEqual(data["adjacent_pairs"], 3)
        self.assertEqual(horizon(np.array([100, 0, 100, 0]), 1), None)

    def test_hire_followup_stops_at_first_review_and_counts_early_exits(self):
        def draw(t, p):
            return {
                "tick": t,
                "role": "trend",
                "pool": "public",
                "lottery": 0.5,
                "merit": p,
                "actual": 0.5,
                "cutoff": 5000 if t >= 5064 else 0,
            }

        def result(i, t, score, kind="review"):
            return {
                "tick": t,
                "account": i,
                "generation": 1,
                "group": "trend",
                "kind": kind,
                "assessment": {
                    "from": 6000,
                    "adjusted": 100 + score,
                    "beginning": 100,
                    "bps": score,
                },
            }

        hires = {
            (1, 1): draw(6000, 0.75),
            (2, 1): draw(6000, 0.25),
            (3, 1): draw(5063, 0.5),
            (4, 1): draw(35000, 0.5),
            (5, 1): draw(6000, 0.75),
        }
        events = [
            result(2, 6310, -100, "exit"),
            result(1, 7900, 100),
            result(1, 9800, -200),
            result(5, 11001, 150),
            result(5, 15000, 170),
        ]
        a, early = first_assessments(40000, hires, events)
        self.assertEqual(a["period"], "all")
        self.assertEqual(early["period"], "first_fifth")
        self.assertEqual((a["eligible"], a["observed"], a["censored"]), (3, 2, 1))
        self.assertEqual(a["lottery_score_bps"], 0)
        self.assertEqual(a["merit_score_bps"], 50)
        self.assertEqual(a["merit_exit_pct"], 25)
        self.assertEqual(a["merit_gain_pct"], 75)
        self.assertAlmostEqual(a["merit_effective_n"], 1.6)
        self.assertEqual(
            first_assessments(40000, hires, [])[0]["merit_score_bps"], None
        )

    def test_first_crash_is_chosen_by_time_and_stock_before_looking_at_recovery(self):
        ident = {
            "policy": "baseline",
            "multiple": 1,
            "learners": 4000,
            "seed": 601001,
            "ticks": 240000,
        }
        x = {"tick": 1514, "stock": "S1", "worst_pct": 11}
        events = [
            {"tick": 1514, "stock": "S2", "worst_pct": 90},
            {"tick": 64, "stock": "S2"},
            x,
        ]
        self.assertEqual(
            first_event({"ident": ident, "table": {"selloffs": events}}), x
        )
        with self.assertRaises(ValueError):
            plan(ident, x, True)
        commands = plan(ident, x)
        bids = plan(ident, x, bid_controls=True)
        self.assertEqual(set(bids), {"replay", "keep", "skip"})
        self.assertEqual(bids["keep"], commands["keep"])
        self.assertEqual(bids["skip"][-1], "skip-replace:all:1485:1514")
        self.assertEqual(commands["post"][-1], "post-sell:all:1485:1514")
        self.assertEqual(commands["rebound"][-1], "no-buy:carry,discount:1515:1564")
        self.assertEqual(commands["replay"][-1], "S1:1425:1714")
        same_history([[1, 2, 3]], [[1, 2, 9]], 10)
        with self.assertRaises((ValueError, AssertionError)):
            same_history([[1, 2, 3]], [[1, 2, 9]], 15)

    def test_earliest_intraday_low_is_a_real_fill_within_the_observation_window(self):
        events = [
            {"tick": t, "kind": k, "price": p}
            for t, k, p in [
                (70, "hit", 1),
                (71, "hit", 90),
                (101, "cancel", 2),
                (104, "hit", 40),
                (105, "hit", 95),
                (300, "hit", 40),
                (301, "hit", 3),
            ]
        ]
        self.assertEqual(first_low(events, 100), (40, 104))
        self.assertEqual(first_low(events, 500), (None, None))

    def test_quote_control_distinguishes_retaining_the_bid_from_skipping_replacement(
        self,
    ):
        cases = [
            {
                "seed": seed,
                "cohort": "development",
                "arm": arm,
                "trigger_pct": x,
                "worst_pct": None,
                "after50_pct": x,
                "after200_pct": x,
            }
            for seed in [601001, 601002]
            for arm, x in [("replay", -10), ("skip", -7), ("keep", -3)]
        ]
        rows = [
            r
            for r in contrasts(cases)
            if r["cohort"] == "all" and r["metric"] == "trigger_pct"
        ]
        self.assertEqual(
            {r["arm"]: r["change"] for r in rows},
            {"skip": 3, "keep": 7, "keep_vs_skip": 4},
        )
        with self.assertRaises(ValueError):
            contrasts(cases + cases[:1])

    def test_ramp_replay_requires_the_whole_s5_window_in_the_lift(self):
        j = {
            "policy": "baseline",
            "multiple": 10,
            "learners": 4000,
            "ticks": 240000,
            "seed": 601001,
        }
        candidates = [
            {"stock": k, "tick": t}
            for k, t in [
                ("S5", 23999),
                ("S4", 24204),
                ("S5", 24084),
                ("S5", 25014),
                ("S5", 215804),
            ]
        ]
        event = first_event({"ident": j, "table": {"selloffs": candidates}})
        self.assertEqual(event, candidates[3])
        with self.assertRaises(ValueError):
            plan(j, event, bid_controls=True)
        extra = plan(j, event, True)
        self.assertEqual(extra["trend"][-1], "no-sell:trend:24985:25014")
        self.assertEqual(extra["shield"][-1], "no-sell:shield:24985:25014")
        self.assertEqual({k: extra[k] for k in plan(j, event)}, plan(j, event))
        for cmd in plan(j, event).values():
            self.assertEqual(cmd[cmd.index("--growth") + 1], "S5=10")
            self.assertEqual(cmd[cmd.index("--growth-ticks") + 1], "240000")
            self.assertEqual(cmd[cmd.index("--calendar-ticks") + 1], "240000")
            self.assertLess(int(cmd[cmd.index("--ticks") + 1]), 240000)
        self.assertIsNone(
            first_event({"ident": j, "table": {"selloffs": candidates[4:]}})
        )

    def test_timeline_keeps_events_at_the_right_boundary_without_future_cash(self):
        summary = {
            "ticks": 20,
            "roster": {
                "initial": 5,
                "end_trading": 5,
                "stops": 1,
                "exits": 1,
                "entries": 1,
            },
        }
        log = {
            "events": [
                {"kind": "stop", "tick": 8},
                {"kind": "exit", "tick": 9},
                {"kind": "entry", "tick": 10},
            ],
            "changes": [
                {"tick": 0, "trading": 5},
                {"tick": 8, "trading": 4},
                {"tick": 10, "trading": 5},
            ],
        }
        common = {"vwap": 1, "volume": 4, "trades": 1, "public_pct": 25}
        windows = [
            {"start": t, "end": t + 9, "fraction_pct": 50 + t * 5, **common}
            for t in (0, 10)
        ]
        sample = [19] + [0] * 19
        sample[10] = 410
        a, b = timeline(summary, log, windows, [sample], [{"tick": 9}])
        self.assertEqual(
            (a["selloffs"], a["exits"], a["entries"], a["end_trading"]), (1, 1, 0, 4)
        )
        self.assertEqual(
            (b["selloffs"], b["exits"], b["entries"], b["min_trading"]), (0, 0, 1, 5)
        )
        self.assertIsNone(a["cash"])
        self.assertEqual(b["cash"], 4.1)
        self.assertEqual(a["mean_trading"], 4.8)

    def test_one_difference_per_seed_with_equal_weight(self):
        row = estimates([12, 100, 8], [16, 102, 3])
        self.assertEqual(row["n"], 3)
        self.assertAlmostEqual(row["change"], 1 / 3)
        self.assertEqual(row["median_change"], 2)
        self.assertEqual((row["increased"], row["decreased"]), (2, 1))

    def test_prior_inventory_contributes_only_to_subsequent_changes(self):
        # At the first close, reallocate one share from stock 1 to stock 2.
        price = np.array([[100, 100], [90, 110], [100, 140], [80, 150]])
        q = np.array([[2, 2], [1, 3], [2, 2]])
        row = attribution(price, q, q[0], gross=17, cost=2, focus=1, n=1)
        self.assertAlmostEqual(row["focus_carry"], 0.30)
        self.assertAlmostEqual(row["other_carry"], -0.10)
        self.assertAlmostEqual(row["carry"], 0.20)
        self.assertAlmostEqual(row["drift"] + row["timing"], row["carry"])
        self.assertAlmostEqual(row["within"], -0.03)
        self.assertAlmostEqual(row["net"], 0.15)

    def test_price_change_excludes_neighbours_of_missing_endpoint(self):
        tape = [{"end": 5 * i + 4, "close": 1200 + i} for i in range(2000)]
        tape[599]["close"] = None
        center = np.arange(10000, dtype=float)
        center[9500:] = 9500
        pre, ramp, tail = dynamics(
            {"ticks": 10000},
            np.array([center]),
            [tape],
            0,
            {"open_price": 12, "peak_at": -1, "trough_at": -1},
        )
        self.assertEqual((pre["windows"], ramp["windows"], ramp["usable"]), (2, 16, 14))
        self.assertIsNone(tail["corr_now"])
        self.assertEqual((tail["rise"], tail["fall"]), (0, 0))
        self.assertEqual(tail["fall_500_pct"], 0)
        self.assertIsNone(ramp["global_first_close_10x"])
        self.assertEqual(ramp["rise"], 14)

    def test_falls_belong_to_trigger_phase_and_recovery_requires_full_followup(self):
        base = {
            **{"fall_" + k: 0 for k in SLOTS},
            "stock": "S5",
            "complete": 1,
            "back_ticks": 40,
            "center_delta": 1,
            "worst_pct": 21,
            "fall_volume": 10,
            "pre_volume": 3,
            "fall_trend": -4,
            "fall_discount": 4,
        }
        record = {
            "ident": {"ticks": 240000},
            "table": {
                "markets": [{"focus": "S5"}],
                "selloffs": [
                    {**base, "tick": 5999},
                    {**base, "tick": 6000},
                    {**base, "tick": 6500, "stock": "S4"},
                    {**base, "tick": 239999, "complete": 0},
                ],
            },
        }
        phases = by_phase(record, 60000)
        self.assertEqual([r["events"] for r in phases], [1, 1, 0, 1])
        self.assertEqual([r["n_recovered"] for r in phases], [1, 1, 0, 0])
        self.assertEqual(phases[1]["fall_trend_net"], -4)
        self.assertEqual(phases[1]["fall_trend_selling"], 1)
        self.assertIsNone(phases[-1]["median_worst_pct"])

    def test_growth_calendar_preserves_long_run_and_measures_full_plateau(self):
        self.assertEqual(growth_calendar(240000, "early"), 60000)
        self.assertEqual(growth_calendar(240000, "baseline"), 240000)
        with self.assertRaises(ValueError):
            growth_calendar(399, "early")
        _, cmd = next(jobs(240000, 117, "S5", 400, ["early"], [10]))
        self.assertEqual(cmd[cmd.index("--ticks") + 1], "240000")
        self.assertEqual(cmd[cmd.index("--growth-ticks") + 1], "60000")
        tape = [{"end": 5 * i + 4, "close": 1200 + i} for i in range(8000)]
        center = np.minimum(np.arange(40000, dtype=float), 9500)
        pre, ramp, tail = dynamics(
            {"ticks": 40000, "settings": {"five": {"growth_ticks": 10000}}},
            np.array([center]),
            [tape],
            0,
            {"open_price": 12, "peak_at": -1, "trough_at": -1},
        )
        self.assertEqual(
            (pre["windows"], ramp["windows"], tail["windows"]), (2, 16, 61)
        )
        self.assertEqual((tail["start"], tail["end"]), (9500, 39999))
        self.assertIsNone(tail["corr_now"])

    def test_matched_opportunities_require_common_noise_and_prelift_tape(self):
        sig = dict.fromkeys(
            (
                "mandates",
                "segments",
                "background",
                "samples",
                "hold",
                "pre_lift_bars",
                "pre_lift_roster",
            ),
            "match",
        )
        record = {
            "ident": {
                "seed": 1,
                "ticks": 100,
                "learners": 40,
                "policy": "baseline",
                "multiple": 1,
            },
            "matching": sig,
            "table": {
                "markets": [
                    {
                        "focus_tail": 10,
                        "other_tail": 5,
                        "focus_relative": 2,
                        "focus_last": 9,
                        "focus_vol_pct": 2,
                        "focus_dd_pct": 10,
                        "trades": 400,
                        "exits": 5,
                    }
                ]
            },
        }
        growth = copy.deepcopy(record)
        growth["ident"]["multiple"] = 10
        growth["table"]["markets"][0]["focus_tail"] = 21
        growth["matching"]["samples"] = "treatment"
        self.assertAlmostEqual(compare([record, growth])[0]["tail_ratio"], 2.1)
        longer = copy.deepcopy(growth)
        longer["ident"]["ticks"] = 240000
        early = copy.deepcopy(longer)
        early["ident"]["policy"] = "early"
        early["matching"].update(samples="earlier", hold="more")
        self.assertEqual(compare([longer, early]), [])
        early["matching"]["background"] = "different stock"
        with self.assertRaisesRegex(ValueError, "unmatched"):
            compare([longer, early])
        for key in ("mandates", "background", "pre_lift_bars", "pre_lift_roster"):
            false = copy.deepcopy(growth)
            false["matching"][key] = "altered"
            with self.assertRaisesRegex(ValueError, "unmatched"):
                compare([record, false])

    def test_selection_is_delayed_and_never_crosses_eligibility(self):
        prior = {k: 100 for k in ROLES}
        stats = {("carry", 0): (10000, 100), ("trend", 1): (-10000, 100)}
        cutoff, early = probabilities(prior, stats, 5063, False, True)
        self.assertEqual(cutoff, 0)
        self.assertEqual(early, dict.fromkeys(ROLES[:4], 0.25))
        cutoff, p = probabilities(prior, stats, 5064, False, True)
        self.assertEqual(cutoff, 5000)
        self.assertGreater(p["carry"], 0.45)
        self.assertAlmostEqual(sum(p.values()), 1)
        self.assertNotIn("trend", p)
        _, expired = probabilities(prior, stats, 15064, False, True)
        _, lottery = probabilities(prior, stats, 5064, False, False)
        self.assertEqual(expired, lottery)
        draw = {"cutoff": 5000, "ticket": 0, "probability": p["carry"]}
        verify_choice(draw, "carry", prior, stats, 5064, False, True)
        with self.assertRaisesRegex(ValueError, "probability"):
            verify_choice(draw, "rotation", prior, stats, 5064, False, True)
        with self.assertRaisesRegex(ValueError, "unfinished"):
            verify_choice(draw, "carry", prior, stats, 5063, False, True)

    def test_vacant_period_has_no_trading_profit(self):
        # Shares are worth 100 at opening, 110 at exit, 120 at re-entry,
        # and 130 at the end. Old and new operator earn 10 from price alone.
        def s(paid, capital=0):
            return {
                "paid": paid,
                "combo": 0,
                "fees": 0,
                "rebates": 0,
                "trades": 0,
                "notional": 0,
                "bad_debt": 0,
                "deposited": capital,
                "withdrawn": 0,
            }

        a = {
            "id": 0,
            "group": "carry",
            "policy": {
                "style": "rotation",
                "tenure": {"state": "trading", "generation": 1},
            },
            "opening_shares": [1],
            "closing_shares": [1],
            "initial": 200,
            "initial_cash": 100,
            "cash": 170,
            "marked": 300,
            "initial_equity": 200,
            "cash_change": 70,
            "dividends": 20,
            "passive_dividends": 20,
            "excess": 0,
            "passive": 250,
            "residual_mark": 0,
            "bad_debt": 0,
            "fees": 0,
            "trades": 0,
            "combo_dividends": 0,
            "notional": 0,
            "statement": s(20, 50),
        }
        ev = [
            {
                "group": "carry",
                "kind": "exit",
                "tick": 10,
                "shares": [1],
                "cash": 105,
                "equity": 215,
                "marks": [110],
                "account": 0,
                "statement": s(5),
            },
            {
                "group": "rotation",
                "kind": "entry",
                "tick": 20,
                "shares": [1],
                "cash": 160,
                "equity": 280,
                "marks": [120],
                "account": 0,
                "statement": s(10, 50),
            },
        ]
        out = operator_accounts(
            {
                "ticks": 30,
                "settings": {"five": {"capital": {}}},
                "stocks": [{"mark": 130}],
            },
            {},
            [a],
            {"events": ev},
        )
        self.assertEqual(budget(a)["investor_gain"], 50)
        self.assertEqual(backing(a, [130], 0)["margin"], 170)
        self.assertEqual([x["pnl"] for x in out if x["spells"]], [0.15, 0.2, 0.15])
        self.assertTrue(all(x["trading_net"] == 0 for x in out))
        ev[1]["statement"]["trades"] = 1
        with self.assertRaisesRegex(ValueError, "vacancy"):
            operator_accounts(
                {
                    "ticks": 30,
                    "settings": {"five": {"capital": {}}},
                    "stocks": [{"mark": 130}],
                },
                {},
                [a],
                {"events": ev},
            )

    def test_withdrawals_and_rebates_have_opposite_treasury_effects(self):
        a = {
            "initial": 1000,
            "marked": 1360,
            "cash_change": 350,
            "cash": 850,
            "dividends": 100,
            "passive_dividends": 80,
            "passive": 1080,
            "excess": 30,
            "residual_mark": 10,
            "bad_debt": 0,
            "fees": 20,
            "combo_dividends": 0,
            "statement": {"deposited": 300, "withdrawn": 50, "rebates": 10},
        }
        b = budget(a)
        self.assertEqual(
            (b["trading_gross"], b["net_cost"], b["investor_gain"]), (20, 10, 110)
        )
        self.assertEqual(distribution([100] * 10)["top10_pct"], 10)
        self.assertEqual(distribution([0, 100])["gini"], 0.5)
        a["excess"] += 1
        with self.assertRaisesRegex(ValueError, "decomposition"):
            budget(a)

    def test_crashes_skip_missing_closes_censor_recovery_and_do_not_overlap(self):
        def rows(prices):
            return [{"close": p, "end": 5 * i + 4} for i, p in enumerate(prices)]

        full = rows([100] * 12 + [90, 88, 70, 95, 99] + [100] * 41)
        events, count = detect(full)
        self.assertEqual(events, [(6, 12, 14, 52, 16)])
        self.assertEqual(count, len(full) - 6)
        self.assertEqual(detect(full[:15])[0], [(6, 12, 14, 14, None)])
        draw = drawdown(full, 100)
        self.assertAlmostEqual(draw["drawdown_pct"], 30)
        self.assertEqual(draw["recovery_at"], 89)
        full[10]["close"] = None
        self.assertFalse(detect(full)[0])

    def test_sweeps_use_one_pretrade_snapshot_and_passive_fills_reach_the_maker(self):
        first = {
            "kind": "hit",
            "tick": 15,
            "account": 0,
            "side": "Buy",
            "maker": 1,
            "qty": 5,
            "held": 10,
        }
        second = {**first, "qty": 2}
        passive = {"kind": "post", "tick": 16, "account": 1, "side": "Sell", "held": 27}
        seller = {"kind": "post", "tick": 17, "account": 0, "side": "Buy", "held": 3}
        seen, counts = reconstruct([first, second, passive, seller])
        self.assertEqual(seen, {0: 10, 1: 20})
        self.assertEqual(counts[0], 3)
        with self.assertRaisesRegex(ValueError, "anchor"):
            reconstruct([first, second, passive, {**seller, "held": 2}])

    def test_book_flow_is_signed_and_spread_ignores_missing_bids(self):
        hit = {
            "tick": 1,
            "kind": "hit",
            "side": "Buy",
            "qty": 2,
            "account": 0,
            "maker": 1,
            "phase": "trading",
            "defensive": True,
            "before": 1200,
            "after": 0,
            "price": 1200,
        }
        post = {
            "tick": 1,
            "kind": "post",
            "side": "Sell",
            "qty": 3,
            "account": 0,
            "defensive": True,
            "before": 1205,
            "after": 1201,
            "price": 1201,
        }
        labels = ["shield", "carry"]
        desk = count_flows([hit, post], labels)
        self.assertEqual(desk["shield"]["net"], -2)
        self.assertEqual(desk["carry"]["net"], 2)
        self.assertEqual(desk["shield"]["risk_offer"], 3)
        self.assertEqual(desk["shield"]["bid_empty_hit"], 1)
        self.assertEqual(desk["shield"]["undercuts"], 1)
        self.assertEqual(desk["shield"]["bid_lower_fill_events"], 0)
        steps = [
            {**hit, "after": 1193},
            {**hit, "kind": "pull", "before": 1193, "after": 1192},
            {**hit, "kind": "cancel", "before": 1192, "after": 1186},
            {**hit, "kind": "cancel", "before": 1186, "after": 1186},
        ]
        totals = count_flows(steps, labels)["shield"]
        self.assertEqual(
            (totals["bid_lower_fill_events"], totals["bid_lower_fill"]), (1, 7)
        )
        self.assertEqual(
            (totals["bid_lower_cancel_events"], totals["bid_lower_cancel"]), (2, 7)
        )

        def point(t, bid):
            return {
                "tick": t,
                "bid": bid,
                "ask": 1201,
                "bid_5c": 0,
                "ask_5c": 4,
                "bid_2pct": 0,
                "ask_2pct": 5,
                "last": 1200,
            }

        book = {"events": [hit, post], "points": [point(1, 0), point(2, 1199)]}
        sums, _ = phase_stats(book, labels, "fall", 1, 2)
        self.assertEqual(sums["missing_bids"], 1)
        self.assertEqual(sums["spread"], 2)


if __name__ == "__main__":
    unittest.main()
