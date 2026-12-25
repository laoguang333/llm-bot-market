"""Synthetic edge cases for the independent five-stock offline reconciler."""

import copy
import unittest

import numpy as np
from dividend_five import OPTIONS, jobs
from dividend_five_cases import casebook, handoffs, liquidity
from dividend_five_check import (
    accounts,
    centers,
    div0,
    matched,
    roster,
    samples,
    unwind_orders,
)
from dividend_five_episode import inspect_bar
from dividend_five_history import PROVIDERS, QUOTE_ARMS, history, quote_paths
from dividend_five_publish import continuity, quarters


class FiveStudy(unittest.TestCase):
    def test_strategy_ledger_removes_funding_and_counts_successors_with_their_cohort(
        self,
    ):
        from dividend_five_report import style_rows

        desk = {
            "id": 7,
            "group": "flow",
            "cash_change": 3_400,
            "initial": 10_000,
            "marked": 14_500,
            "excess": 325,
            "dividends": 240,
            "passive_dividends": 200,
            "combo_dividends": 15,
            "stock_dividends": 225,
            "fees": 30,
            "statement": {"rebates": 5, "deposited": 3_000},
            "outside": {"issue_gain": 10},
            "bad_debt": 0,
            "trades": 8,
        }
        log = {
            "events": [
                {"account": 7, "group": g, "kind": "exit"} for g in ("flow", "turtle")
            ]
        }
        (row,) = style_rows({}, [desk], log)
        self.assertEqual((row["exits"], row["ever_left"]), (2, 1))
        self.assertEqual(row["gross_trading"], 3)
        self.assertEqual((row["marked_gain"], row["cash_gain"]), (45, 34))

    def test_post_trade_distinguishes_daily_desks_even_if_the_family_net_is_zero(self):
        from dividend_cycle_check import CLASSIC_ROLES, ROLES
        from dividend_five_report import post_trade

        order = ROLES + CLASSIC_ROLES
        signed = [0] * len(order)
        signed[order.index("trend")] = -3
        signed[order.index("turtle")] = 3
        bars = [
            [
                {
                    "volume": 3,
                    "turnover_cents": price * 3,
                    "net_roles": signed,
                    "net_slots": [0] * 8,
                }
                for price in [101, 104]
            ]
        ]
        moves = list(post_trade({}, bars, order))
        self.assertEqual(
            [(r["group"], r["weight"], r["move_cents"]) for r in moves],
            [("trend", 3, -3), ("turtle", 3, 3)],
        )
        with self.assertRaisesRegex(ValueError, "strategy flow width"):
            list(post_trade({}, bars, ROLES))
        for bar in bars[0]:
            del bar["net_roles"]
            bar["net_slots"][6] = 3
        self.assertEqual(next(post_trade({}, bars))["group"], "spread+maker")

    def test_inspection_splits_market_makers_and_checks_unwind_aggressors(self):
        tape = [
            {
                "net": [0] * 6 + [-1, 0, -1, 2],
                "sell_taker": 1,
                "volume": 2,
                "cents": 200,
                "open": 100,
                "close": 100,
                "high": 100,
                "low": 100,
            }
        ]
        bar = dict(
            tape[0],
            net_slots=[0] * 6 + [1, 0],
            net_chart=1,
            net_oracle=-2,
            end=4,
            turnover_cents=200,
            mean_center=25,
            trades=2,
        )
        row = inspect_bar(bar, tape, [{"filled": 1}])
        self.assertEqual((row["spread"], row["maker"], row["seats"]), (-1, 2, -1))
        with self.assertRaisesRegex(ValueError, "volume"):
            inspect_bar(bar, tape, [{"filled": 2}])
        with self.assertRaisesRegex(ValueError, "inventory"):
            inspect_bar(dict(bar, net_chart=2), tape, [])

    def test_unwind_audit_matches_sells_by_time_stock_and_operator(self):
        result = {"ticks": 30, "groups": {"trend": {"liquidations": 0}}, "threads": 1}
        who = {"account": 7, "generation": 0, "group": "trend"}
        start = dict(who, kind="stop", tick=7, deadline=11, shares=[109] * 5)
        end = dict(
            who,
            kind="exit",
            tick=12,
            shares=[109] * 4 + [107],
            offered=6,
            sold=2,
            fees=2,
        )
        pending = dict(start, generation=1, tick=26, deadline=32)
        log = {"events": [start, end, pending]}
        order = dict(
            who,
            tick=8,
            stock=4,
            limit=100,
            offered=4,
            filled=2,
            turnover_cents=204,
            fees=2,
        )
        unfilled = dict(order, tick=10, offered=2, filled=0, fees=0, turnover_cents=0)
        tail = dict(order, tick=29, generation=1)
        unwind_orders(result, log, [order, unfilled, tail])
        for change, error in [
            ({"stock": 0}, "sale stock"),
            ({"generation": 2}, "without stop"),
            ({"turnover_cents": 199}, "invalid sale"),
            ({"filled": 1}, "sale totals"),
            ({"tick": 7}, "out-of-window"),
        ]:
            with self.assertRaisesRegex(ValueError, error):
                unwind_orders(result, log, [dict(order, **change), unfilled, tail])
        for bad in (
            dict(unfilled, tick=11),
            dict(unfilled, tick=8),
            dict(unfilled, fees=1),
        ):
            with self.assertRaises(ValueError):
                unwind_orders(result, log, [order, bad])

    def test_continuity_cannot_switch_stock_half_way_or_combine_two_stocks(self):
        # Every tick has a positive center. Only the second window has
        # one stock that stays positive, and that one is flat.
        levels = np.array([[1, 2, 0, 1], [0, 2, 2, 2], [-4, -3, -2, -1]])
        stat = continuity(levels, 3)
        self.assertEqual(stat["windows"], 2)
        self.assertEqual(stat["positive"], 1)
        self.assertEqual(stat["monotone"], 2)
        self.assertEqual(stat["positive_monotone"], 0)
        levels[1] = [0, 3, 2, 1]
        self.assertEqual(continuity(levels, 3)["positive_monotone"], 1)

    def test_quote_paths_require_the_same_seeds_at_every_observation(self):
        observations = [
            {
                "seed": seed,
                "through": tick,
                "group": group,
                "arm": arm,
                "excess": seed * 10 + tick,
            }
            for group in PROVIDERS
            for arm in QUOTE_ARMS
            for seed in (1, 2)
            for tick in (10, 20)
        ]
        n, points, paths = quote_paths(reversed(observations))
        self.assertEqual((n, points), (2, [10, 20]))
        self.assertEqual(paths["maker", "learn-spread"], [25, 35])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            quote_paths(observations[1:])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            quote_paths([*observations, observations[0]])

    def test_sales_use_the_starting_inventory_and_only_completed_exits(self):
        result = {
            "ticks": 24,
            "settings": {
                "five": {
                    "turnover": {
                        "retain_core": True,
                        "unwind_pct": 20,
                        "vacancy_ticks": [3, 5],
                    }
                }
            },
            "stocks": [
                {"two_sided": n, "mean_spread_cents": sp, "mean_thinner_depth": shares}
                for n, sp, shares in [(1, 3, 6), (3, 1, 2), (0, None, None)]
            ],
        }
        people = [{"id": 3, "opening_shares": [100] * 5}]
        log = {
            "events": [
                {
                    "account": 3,
                    "tick": 2,
                    "kind": "stop",
                    "shares": [111, 108, 80, 100, 104],
                },
                {
                    "account": 3,
                    "tick": 7,
                    "kind": "exit",
                    "sold": 2,
                    "cash": 500,
                    "deadline": 12,
                },
                {"account": 3, "tick": 15, "kind": "entry", "cash": 700},
                {"account": 3, "tick": 23, "kind": "stop", "shares": [300] * 5},
            ]
        }
        row = liquidity({}, result, people, log)
        self.assertEqual(row["planned_sale"], 3)
        self.assertEqual(row["incomplete"], 1)
        self.assertEqual(row["processing_ticks"], 5)
        self.assertEqual(row["pending"], 1)
        self.assertEqual(row["vacancy_ticks"], 8)
        self.assertEqual(row["scheduled_ticks"], 5)
        self.assertEqual(row["wait_for_decision"], 3)
        self.assertEqual(row["beyond_wait_limit"], 1)
        self.assertEqual(row["mean_spread_cents"], 1.5)
        self.assertEqual(row["mean_thinner_depth"], 3)

    def test_only_completed_handoffs_link_successive_generations(self):
        log = {"events": [], "changes": [{"tick": 2, "trading": 3}]}
        path = {"opening": [1000] * 5, "pairs": [{"a": 0, "b": 4, "bonus": 7}]}
        common = {"account": 5, "group": "trend", "generation": 0}
        log["events"].extend(
            [
                {**common, "tick": 1, "kind": "stop"},
                {**common, "tick": 2, "kind": "exit", "deadline": 5},
            ]
        )
        book = casebook(log, path)
        self.assertEqual(book["pairs"], [[0, 4, 7]])
        self.assertEqual(book["examples"], [])
        log["events"].append({**common, "tick": 7, "kind": "entry", "generation": 1})
        self.assertEqual(next(handoffs(log))[1]["tick"], 2)
        log["events"][-1]["generation"] = 2
        with self.assertRaisesRegex(ValueError, "unmatched"):
            list(handoffs(log))
        log["events"][-1].update(tick=4, generation=1)
        with self.assertRaisesRegex(ValueError, "invalid handoff"):
            list(handoffs(log))

    def test_matched_controls_keep_the_same_people_and_private_shocks(self):
        p = {
            "id": 0,
            "eligible": True,
            "group": "carry",
            "initial_cash": 80,
            "opening_shares": [1] * 5,
            "passive_stock_dividends": 7,
        }
        b = {"mean_center": 21, "mean_sample": 22}
        reference = {}
        matched(reference, "base", [p], [[b]])
        matched(reference, "none", [p], [[b]])
        changed = {**p, "passive_stock_dividends": 9}
        matched(reference, "flat", [changed], [[b]])
        with self.assertRaisesRegex(ValueError, "passive stock"):
            matched(reference, "fixed", [changed], [[b]])
        with self.assertRaisesRegex(ValueError, "mandates"):
            matched(reference, "flat", [{**p, "eligible": False}], [[b]])
        with self.assertRaisesRegex(ValueError, "private panels"):
            matched(reference, "blind", [p], [[{**b, "mean_sample": 23}]])

    def test_provider_path_uses_local_snapshots_and_cleared_close(self):
        market = {"row": {"seed": "7", "arm": "base", "ticks": 9, "bad_debt": 0}}
        actors = [
            {
                "group": g,
                "eligible": g == "carry",
                "policy": {},
                "opening_shares": [2] * 5,
                "initial_cash": 1000,
                "excess": 8,
                "fees": 4,
            }
            for g in ("maker", "spread", "carry")
        ]
        bars = {"series": [[[None, 100], [None, 105]]] * 5}
        # Midpoint: spent 96 cents for one additional share. Terminal:
        # the local balance still does not include a cleared receipt.
        snapshots = [
            {
                "group": a["group"],
                "tick": t,
                "cash": 904,
                "available": 900,
                "count": 1,
                "s1": 3,
                "s2": 2,
                "s3": 2,
                "s4": 2,
                "s5": 2,
                "fees": 2,
                "received": 0,
                "combos": 0,
            }
            for t in (4, 8)
            for a in actors
        ]
        result, cash = history(market, bars, actors, snapshots, step=5)
        self.assertEqual([r["through"] for r in result], [5, 5, 9, 9])
        self.assertEqual([r["excess"] for r in result], [0.04, 0.04, 0.08, 0.08])
        self.assertEqual(
            [r["source"] for r in result], ["sample"] * 2 + ["closing"] * 2
        )
        self.assertAlmostEqual(result[-1]["gross_trading"], 0.12)
        self.assertAlmostEqual(result[-1]["closing_estimate_error"], 0.01)
        self.assertEqual(cash[-1]["public_free"], 9)
        with self.assertRaisesRegex(ValueError, "balances"):
            history(market, bars, actors, snapshots[1:], step=5)

    def test_quarters_use_true_departure_times_and_partial_final_bars(self):
        m = {"row": {"seed": "9", "arm": "base", "ticks": 19}}
        b = [1, 1, 1, 1, 2, 2, 1]
        tape = {
            "series": [[b] * 4] * 5,
            "people": [
                [3, 1, 0, 0, 0, 3, 1],
                [3, 0, 1, 1, 0, 3, 2],
                [4, 0, 0, 0, 1, 3, 0],
                [4, 0, 0, 0, 0, 4, 0],
            ],
        }
        events = [
            {
                "kind": "stop",
                "tick": 1,
                "entry_equity": 1000,
                "equity": 900,
                "loss_bps": 1000,
            },
            {
                "kind": "exit",
                "tick": 5,
                "sold": 8,
                "generation": 1,
                "entry_equity": 1000,
                "equity": 910,
                "review_equity": 1100,
            },
            {"kind": "entry", "tick": 12},
        ]
        q = list(quarters(m, tape, events, []))
        self.assertEqual([x["end"] for x in q], [4, 9, 14, 18])
        self.assertEqual([x["successor_exits"] for x in q], [0, 1, 0, 0])
        self.assertEqual(q[0]["hard_stops"], 1)
        self.assertEqual(q[1]["exit_below_entry"], 1)
        self.assertEqual(q[1]["sold_shares"], 8)
        self.assertEqual(sum(x["trades"] for x in q), 20)
        with self.assertRaisesRegex(ValueError, "chart turnover"):
            list(quarters(m, tape, events[:2], []))

    def test_sampled_pairs_exclude_public_and_keep_partial_final_intervals(self):
        cfg = {"ticks": 51, "balances_every": 50}
        path = {"pairs": [{"a": 0, "b": 1}]}
        people = [
            {"group": g, "eligible": g == "carry", "policy": {}}
            for g in ["carry", "flow"]
        ]
        rows = [
            {
                "tick": t,
                "group": a["group"],
                "count": 1,
                "trading": 1,
                "unwind": 0,
                "vacant": 0,
                "fully_reserved": 0,
                "available": 21,
                "shares": [2, 3, 0, 0, 0],
                "sets": [2 if a["eligible"] else 0],
            }
            for t in [49, 50]
            for a in people
        ]
        samples(cfg, path, people, rows)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            samples(cfg, path, people, rows[:2])
        for index, bad in [(0, 3), (1, 1)]:
            damaged = copy.deepcopy(rows)
            damaged[index]["sets"] = [bad]
            with self.assertRaisesRegex(ValueError, "impossible sampled pairs"):
                samples(cfg, path, people, damaged)

    def test_holdout_experiments(self):
        primary = jobs("study")
        self.assertEqual(len(primary), 78)
        self.assertNotIn("learn", {arm for _, arm in primary})
        self.assertEqual(OPTIONS["learn"], ("--learn-quotes", "both"))
        self.assertEqual(
            jobs("long", [5], ["base", "learn"]), [(5, "base"), (5, "learn")]
        )
        self.assertEqual(len(primary), len(set(primary)))
        self.assertFalse({s for s, _ in primary} & {s for s, _ in jobs("long")})
        for seed in {s for s, _ in primary}:
            for k in (
                "base",
                "fixed",
                "flat",
                "entry",
                "blind",
                "none",
                "quotes",
                "custody",
                "trim",
            ):
                self.assertIn((seed, k), primary)
        self.assertEqual(jobs("single"), [(552001, "base")])

    def test_hidden_center_prefix_rounds_signed_changes_in_the_sum(self):
        self.assertEqual([div0(x, 10) for x in (-11, -9, 0, 9, 11)], [-1, 0, 0, 0, 1])
        spec = {"duration": [5, 10], "amplitude": 2, "min_move": 1, "min_moving": 2}
        result = {
            "ticks": 5,
            "earners": 3,
            "settings": {"centers": [0] * 5, "five": {"regimes": spec}},
        }
        targets = (1, -1, 0, 0, 0)
        path = {
            "segments": [
                {"stock": i, "start": 0, "end": 6, "from": 0, "to": v}
                for i, v in enumerate(targets)
            ]
        }
        bars = [[{"end": 4, "mean_center": 2 * v / 3}] for v in targets]
        levels, slopes = centers(result, path, bars)
        np.testing.assert_array_equal(slopes[:, 0], targets)
        np.testing.assert_array_equal(levels[0], -levels[1])
        self.assertEqual(levels[0].tolist(), [0, 0, 1 / 3, 1 / 3, 2 / 3])
        bars[0][0]["mean_center"] = 1
        with self.assertRaisesRegex(ValueError, "mean center"):
            centers(result, path, bars)
        spec["min_moving"] = 3
        with self.assertRaisesRegex(ValueError, "gap"):
            centers(result, path, bars)

    def test_unequal_signed_pairs_and_passive_counterfactual(self):
        run = {
            "ticks": 5,
            "accounts": 2,
            "scale": 1000,
            "earners": 1,
            "treasury": -3,
            "trades": 0,
            "stocks": [{"mark": 100, "initial_shares": q} for q in (55, 65, 15, 15, 5)],
        }
        meta = {
            "scale": 1000,
            "opening": [100] * 5,
            "pairs": [{"a": 0, "b": 1, "bonus": 24}, {"a": 2, "b": 3, "bonus": -24}],
        }
        bar = {
            "trades": 0,
            "close": None,
            "end": 4,
            "volume": 0,
            "net_slots": [0] * 8,
            "net_oracle": 0,
            "net_chart": 0,
            "net_public": 0,
            "net_early": 0,
            "net_late": 0,
            "net_resilient": 0,
        }
        rows = []
        for i, q in enumerate(([50, 60, 10, 10, 0], [5] * 5)):
            # 200*24=4800 and -40*24=-960. Each side carries separately.
            income = 3 if i == 0 else 0
            pairs = (
                [
                    {"set_ticks": 200, "paid": 4, "remainder": 800},
                    {"set_ticks": 40, "paid": 0, "remainder": -960},
                ]
                if i == 0
                else []
            )
            initial = 1000 + 100 * sum(q)
            r = {
                "id": i,
                "group": "carry" if not i else "flow",
                "policy": {"trading_only": bool(i)},
                "slot": i * 7,
                "eligible": not i,
                "opening_shares": q,
                "closing_shares": q,
                "inventory_change": [0] * 5,
                "residual_mark": 0,
                "initial_cash": 1000,
                "initial": initial,
                "cash": 1000 + income,
                "cash_change": income,
                "trades": 0,
                "fees": 0,
                "bad_debt": 0,
                "excess": 0,
                "marked": initial + income,
                "passive": initial + income,
            }
            for k in ["", "passive_"]:
                r[k + "stock_dividends"] = -1 if not i else 0
                r[k + "combo_dividends"] = 4 if not i else 0
                r[k + "dividends"] = income
                r[k + "pairs"] = copy.deepcopy(pairs)
            rows.append(r)
        bars = [[bar]] * 5
        accounts(run, meta, rows, bars)
        rows[0]["pairs"][1]["remainder"] = 40
        with self.assertRaisesRegex(ValueError, "signed pair"):
            accounts(run, meta, rows, bars)
        rows[0]["pairs"][1]["remainder"] = -960
        rows[1]["pairs"] = [{"paid": 0, "remainder": 2, "set_ticks": 3}]
        with self.assertRaisesRegex(ValueError, "ineligible"):
            accounts(run, meta, rows, bars)

    def test_successors_keep_cash_and_staggered_reviews_do_not_add_people(self):
        rule = {
            "floor_pct": 50,
            "loss_bps": [1000, 1000],
            "active_loss_bps": [200, 200],
            "review_ticks": [8, 8],
            "min_tenure": 3,
            "confirm_ticks": 2,
            "vacancy_ticks": [2, 2],
            "unwind_ticks": 10,
            "retain_core": True,
            "unwind_pct": 20,
        }
        result = {
            "ticks": 18,
            "threads": 1,
            "settings": {"five": {"turnover": rule}},
            "groups": {"trend": {"liquidations": 0}},
            "activity": {
                "ordinary": {
                    "vacant": 1,
                    "rested": 0,
                    "skipped": 0,
                    "vacant_decisions": 1,
                    "callbacks": 35,
                    "planned": 36,
                    "active": 35,
                }
            },
            "roster": {
                "initial": 2,
                "floor": 1,
                "min_trading": 1,
                "min_present": 1,
                "stops": 1,
                "exits": 1,
                "entries": 1,
                "reviews": 1,
                "recent_only": 1,
            },
        }
        seats = [
            {
                "id": i,
                "group": "trend",
                "initial": 1000,
                "eligible": False,
                "opening_shares": [1] * 5,
                "policy": {
                    "tenure": {
                        "generation": int(i == 0),
                        "reviewed": 16 if not i else 0,
                        "review_equity": 1100 if not i else 1000,
                        "vacant": int(i == 0),
                        "state": "trading",
                    }
                },
            }
            for i in range(2)
        ]

        def event(t, kind, generation, deadline):
            return {
                "tick": t,
                "account": 0,
                "group": "trend",
                "kind": kind,
                "entered": 16 if generation else 0,
                "entry_equity": 1100 if generation else 1000,
                "generation": generation,
                "shares": [1] * 5,
                "breached": 11 if kind in ("stop", "exit") else None,
                "deadline": deadline,
                "fees": 0,
                "sold": 0,
                "offered": 0,
                "cash": 600,
                "equity": 1200 if t == 8 else 1100,
                "reference": 1200,
                "reviewed": 16 if generation else 8,
                "review_equity": 1100 if generation else 1200,
                "active_loss_bps": 200,
                "loss_bps": 1000,
            }

        log = {
            "events": [
                event(8, "review", 0, 16),
                event(13, "stop", 0, 23),
                event(14, "exit", 0, 16),
                event(16, "entry", 1, 24),
            ],
            "changes": [
                {"tick": t, "trading": v, "unwinding": w, "vacant": 2 - v - w}
                for t, v, w in [(0, 2, 0), (13, 1, 1), (14, 1, 0), (16, 2, 0)]
            ],
        }
        roster(result, log, seats)
        for i, key, value, message in [
            (1, "breached", 12, "early stop"),
            (1, "equity", 1200, "premature"),
            (3, "cash", 700, "received cash"),
            (3, "shares", [0] * 5, "changed holdings"),
            (3, "tick", 15, "early replacement"),
        ]:
            damaged = copy.deepcopy(log)
            damaged["events"][i][key] = value
            with self.assertRaisesRegex(ValueError, message):
                roster(result, damaged, seats)
