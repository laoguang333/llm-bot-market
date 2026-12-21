import copy
import unittest

from dividend_reversal_report import risks, seed_interval
from dividend_reversals import HOLDOUT, REPLICATION, SEEDS, Run, jobs, triggers, vwap
from dividend_turn_metrics import (
    anatomy,
    outcome,
    pricing,
    rolling_recovery,
    swing_phases,
    verify_prefix,
)


def series(price=1200, length=400):
    return [
        {
            "volume": 1,
            "open": price,
            "close": price,
            "high": price,
            "low": price,
            "turnover_cents": price,
            "end": i * 5 + 4,
            "net_slots": [0] * 8,
            "net_chart": 0,
            "net_oracle": 0,
            "mean_center": 26,
        }
        for i in range(length)
    ]


def price_at(col, i, p, length=4):
    for b in col[i + 1 - length : i + 1]:
        b.update(open=p, high=p, low=p, close=p, turnover_cents=p * b["volume"])


class EventMeasures(unittest.TestCase):
    def test_bootstrap_preserves_whole_market_denominators(self):
        paired = seed_interval([(20, 2), (50, 10)], draws=200)
        self.assertAlmostEqual(paired["estimate"], 70 / 12)
        self.assertEqual((paired["p025"], paired["p975"]), (5, 10))
        empty = seed_interval([(0, 0)], draws=10)
        self.assertEqual(empty["valid"], 0)
        self.assertIsNone(empty["estimate"])
        self.assertIsNone(empty["p025"])

    def test_new_seeds_are_distinct_and_eligible_for_the_same_paired_control(self):
        self.assertTrue(set(SEEDS).isdisjoint(HOLDOUT))
        self.assertEqual(len(set(SEEDS + HOLDOUT + REPLICATION)), 52)
        replication = list(jobs("replication"))
        self.assertEqual(len(replication), 64)
        self.assertEqual({r.arm for r in replication}, {"60t65on", "60t65off"})
        arms = list(jobs("holdout"))
        self.assertEqual(len(arms), len(HOLDOUT) * 6)
        self.assertEqual(len({r.name for r in arms}), len(arms))
        self.assertEqual({m.arm for m in arms if not m.profit}, {"60t65off"})
        self.assertEqual(len({r.source() for r in arms}), 1)

    def test_vwap_is_trailing_and_weighted(self):
        bars = series()
        bars[38]["volume"] = 3
        price_at(bars, 38, 1210, 1)
        self.assertEqual(vwap(bars, 39), 1205)
        bars[40]["turnover_cents"] = 999999
        self.assertEqual(vwap(bars, 39), 1205)
        self.assertIsNone(vwap(bars, 2))
        for b in bars[:4]:
            b["volume"] = 0
        self.assertIsNone(vwap(bars, 3))

    def test_a_window_low_requires_two_later_prices_above_the_updated_trough(self):
        col = series(1250)
        for j in range(119, 200, 4):
            price_at(col, j, 1140)
        price_at(col, 119, 1200)
        price_at(col, 127, 1200)  # only one rebound, followed by a lower low
        price_at(col, 131, 1100)
        price_at(col, 135, 1110)
        price_at(col, 139, 1140)
        self.assertEqual(
            rolling_recovery(col, 39, 400),
            {
                "fell": 1,
                "confirmed": 0,
                "complete": 1,
                "peak_tick": 199,
                "fall_tick": 599,
                "peak_cents": 1250,
            },
        )
        r = rolling_recovery(col, 39)
        self.assertEqual((r["low_tick"], r["confirm_tick"]), (659, 719))
        price_at(col, 147, 700)
        self.assertEqual(rolling_recovery(col, 39), r)
        self.assertFalse(rolling_recovery(col[:144], 39)["complete"])
        self.assertFalse(rolling_recovery(series(1250), 39)["fell"])

    def test_entry_known_without_future_prices_and_initial_level_filters_rebounds(self):
        b = series(1000)
        price_at(b, 39, 1199)
        self.assertFalse(triggers([b]))
        price_at(b, 39, 1236)
        self.assertEqual(triggers([b]), [(39, 0)])
        price_at(b, 43, 1400)
        self.assertEqual(triggers([b]), [(39, 0)])
        self.assertEqual(triggers([series() for _ in range(4)] + [b]), [])
        self.assertEqual(triggers([b[:119]]), [])  # incomplete 400-tick follow-up

    def test_no_low_wick_or_peak_selection_in_reversal_definition(self):
        b = series(1240)
        price_at(b, 19, 1200)
        price_at(b, 47, 1600)
        b[79]["low"] = 1
        price_at(b, 79, 1100)
        target = outcome(b, [], 39, 0)
        self.assertEqual((target["reverse200"], target["reverse400"]), (0, 0))
        self.assertLess(target["from_peak_pct"], -20)
        price_at(b, 75, 1199)
        target = outcome(b, [], 39, 0)
        self.assertEqual((target["reverse200"], target["reverse400"]), (1, 0))
        self.assertEqual(target["reverse_ever"], 1)
        price_at(b, 115, 1220)
        price_at(b, 119, 1220)
        self.assertEqual(outcome(b, [], 39, 0)["reverse400"], 1)

    def test_a_swing_uses_real_executed_flow_and_separate_down_and_low_windows(self):
        b = series()
        price_at(b, 43, 1330)
        price_at(b, 83, 1100)
        b[50]["net_slots"] = [6, 0, 0, 0, -6, 0, 0, 0]
        b[71]["net_slots"] = [0, 0, 5, 0, -7, 2, 0, 0]
        # Using an empty flow stream here isolates net positions.
        f = [
            {
                "profit_filled": 0,
                "profit_to_earner": 0,
                "profit_to_maker": 0,
                "profit_to_spread": 0,
                "profit_to_flow": 0,
                "profit_to_trend": 0,
                "profit_to_fade": 0,
                "profit_to_seats": 0,
                "outsider_to_earner": max(0, sum(r["net_slots"][:4])),
                "earner_to_outsider": 0,
                "maker_net": 0,
            }
            for r in b
        ]
        rows = {x["phase"]: x for x in swing_phases(b, f, 39)}
        self.assertEqual(rows["down"]["income_net"], 11)
        self.assertEqual(rows["low"]["income_net"], 5)
        self.assertEqual(rows["low"]["top_net_buyer"], "income_net")
        self.assertEqual(rows["down"]["trend"], -13)
        self.assertEqual(rows["after_low"]["earner_change_since_open"], 11)

    def test_prefix_includes_counterparties(self):
        b = series()
        price_at(b, 39, 1240)
        start = Run(1, "fixed", "fork", start=200)
        a = ([b], [[{"trades": 0} for _ in b]])
        other = copy.deepcopy(a)
        other[1][0][40]["trades"] = 1
        self.assertEqual(verify_prefix(start, a, other), (39, 0))
        other[1][0][39]["trades"] = 1
        with self.assertRaises(ValueError):
            verify_prefix(start, a, other)

    def test_empty_intervals_do_not_turn_into_flat_candles(self):
        b = series(length=8)
        for x in b[:4]:
            x.update(
                open=None, high=None, low=None, close=None, volume=0, turnover_cents=0
            )
        b[5]["high"] = 1204
        b[6]["low"] = 1197
        s = anatomy([b], 4)
        self.assertEqual(
            (s["range20"], s["doji_pct20"], s["flat_pct20"], s["traded_pct20"]),
            (7, 100, 0, 50),
        )

    def test_no_signal_does_not_mean_a_reversal_failed(self):
        zero = {
            k: 0
            for k in (
                "events",
                "tp_qty",
                "tp_to_income",
                "reverse200",
                "reverse400",
                "reverse_ever",
                "half_retraced",
                "below_open",
                "quick_rallies",
            )
        }
        zero.update(exposed=9)
        x = next(iter(risks([zero], ())))
        self.assertIsNone(x["pct_reverse400"])
        self.assertEqual(x["pct_fired"], 0)

    def test_positive_step_remains_and_aligned_premium_uses_unchanged_reference(self):
        import tomllib

        for case, n in (("step", 1), ("flat", 0), ("instant", 1)):
            r = Run(1, case, "example")
            config = tomllib.loads(r.source())["dividend_lab"]
            self.assertEqual(len(config["shocks"]), n)
            self.assertEqual(
                (r.variant, config["noise"], config["freeze_personal"]),
                ("chart-only", 0, True),
            )
        b = series()
        price_at(b, 159, 1320)
        price_at(b, 399, 1260)
        pair = pricing(b, series())
        self.assertAlmostEqual(pair["premium799"], 10)
        self.assertAlmostEqual(pair["premium1999"], 5)
        self.assertLess(pair["after_pct"], 0)
        price_at(b, 239, 900)
        price_at(b, 399, 1400)
        bounce = pricing(b, series())
        self.assertGreater(bounce["after_pct"], 0)
        self.assertEqual(bounce["drawdown10_after799"], 1)
        self.assertAlmostEqual(bounce["max_drawdown_after799"], 100 * (900 / 1320 - 1))

    def test_s5_control_only_changes_one_center_vs_flat(self):
        import tomllib

        run = Run(1, "neutral", "example", drawdown=False)
        fixed = tomllib.loads(Run(1, "flat", "example").source())
        fixed["dividend_lab"]["centers"][4] = 26
        self.assertEqual(fixed, tomllib.loads(run.source()))
        self.assertEqual(run.variant, "chart-only")
        self.assertIn("--no-drawdown", run.args())


if __name__ == "__main__":
    unittest.main()
