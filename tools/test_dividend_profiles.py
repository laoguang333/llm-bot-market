"""Offline checks of the population study. No simulation or saved runs needed."""

import unittest

from dividend_profile_metrics import (
    RANGES,
    cohort,
    divergence,
    preference_slices,
    stage_flows,
)
from dividend_profile_report import event_pairs
from dividend_profiles import EVALUATION, Market, plan


def account(i):
    return {
        "policy": {
            **dict.fromkeys(RANGES, i // 2 + 1),
            "source": ("mark", "last", "mid", "recent_vwap")[i % 4],
            "worst_drawdown_bps": 125,
            "risk_events": i % 2,
            "defensive_ticks": i % 2,
            "updates": 200 - i,
            "bid_ticks": 5,
            "ask_ticks": 4,
        },
        "trades": i,
        "excess": 100 * (6 - i),
        "initial": 10000,
        "marked": 10000 - 100 * i,
        "residual_abs_shares": 3,
        "residual_mark": 800,
        "fees": 15,
        "notional": 1000,
        "cash_change": -200 - 100 * i,
        "dividends": 0,
        "passive_dividends": 0,
    }


class StatisticalTests(unittest.TestCase):
    def test_opposite_and_flat_windows_use_inclusive_endpoints(self):
        series = []
        for i in range(10):
            # 199 -> 299, one window per name. S5 contributes to levels only.
            col = [{"close": 100, "mean_center": 20.4}] * 59
            center = 30.4 if i < 7 else 22.4
            series.append(col + [{"close": 90, "mean_center": center}])
        result = divergence(series)
        self.assertEqual(result["flat_n"], 3)
        self.assertEqual(result["flat_move_pct"], 100)
        self.assertEqual(result["opposite_n"], 6)
        self.assertEqual(result["opposite_pct"], 100)
        self.assertEqual(result["over10_pct"], 100)
        self.assertEqual(result["untreated_move_pct"], 10)
        self.assertAlmostEqual(result["level_corr"], -1)
        self.assertIsNone(result["change_corr"])
        series[0][-1] = {"close": None, "mean_center": 30.4}
        self.assertEqual(divergence(series)["opposite_n"], 5)

    def test_realized_relative_and_absolute_gains_are_distinct(self):
        result = cohort("trend", [account(i) for i in range(1, 6)])
        self.assertEqual(result["net"], 3)
        self.assertEqual(result["absolute"], -3)
        self.assertEqual(result["wins_pct"], 100)
        self.assertEqual(result["absolute_wins_pct"], 0)
        self.assertEqual(result["dd_pct"], 1.25)
        self.assertEqual(result["triggered_pct"], 60)

    def test_preference_slices_keep_ties_and_group_by_parameter(self):
        group = [account(i) for i in reversed(range(12))]
        results = {
            (x["parameter"], x["band"]): x for x in preference_slices({"trend": group})
        }
        self.assertEqual(len(results), 2 * len(RANGES) + 4)
        self.assertEqual(results["source", "mark"]["n"], 3)
        self.assertEqual(results["price_memory", "low"]["n"], 4)
        self.assertEqual(results["price_memory", "high"]["fills"], 9.5)
        self.assertEqual(results["price_memory", "low"]["net"], 4.5)
        for r in group:
            r["policy"]["price_memory"] = 1
        with self.assertRaises(ValueError):
            list(preference_slices({"trend": group}))

    def test_s3_groups_use_nonoverlapping_actual_trade_intervals(self):
        col = []
        for b in range(400):
            delta = {159: 50, 160: 1, 171: 2, 172: 4, 219: 8, 220: 16, 399: 32}.get(
                b, 0
            )
            col.append(
                {
                    "net_early": -delta,
                    "net_late": 0,
                    "net_resilient": 0,
                    "net_chart": 0,
                    "net_oracle": 0,
                    "net_public": delta,
                    "net_slots": [-delta, 0, 0, 0, delta, 0, 0, 0],
                }
            )
        result = stage_flows(col)
        for part, n in (("first", 3), ("ramp", 12), ("after", 48)):
            self.assertEqual(result[part + "_early"], -n)
            self.assertEqual(result[part + "_slot4"], n)
            self.assertEqual(result[part + "_public"], n)

    def test_event_premiums_compare_to_same_seed_without_s3(self):
        rows = []
        for i, seed in enumerate(EVALUATION[:2], start=1):
            for case, premium in zip(
                ("instant", "base", "absent"), (10, 5, 0), strict=True
            ):
                baseline = 100 * i
                rows.append(
                    {
                        "seed": seed,
                        "mode": "mix40",
                        "case": case,
                        **{
                            f"s3_p{t}": baseline + (premium if t > 799 else 0)
                            for t in (
                                799,
                                804,
                                819,
                                839,
                                859,
                                899,
                                999,
                                1099,
                                1199,
                                1499,
                                1999,
                            )
                        },
                    }
                )
        pairs = list(event_pairs(rows))
        self.assertEqual([p["premium_pct_859"] for p in pairs], [5, 10, 2.5, 5])
        self.assertTrue(all(p["premium_pct_799"] == 0 for p in pairs))

    def test_matrices_are_unique_and_s3_variants_preserve_other_events(self):
        for name, n in {
            "smoke": 1,
            "development": 66,
            "evaluation": 176,
            "events": 64,
            "long": 15,
            "cost": 18,
        }.items():
            self.assertEqual(len({m.name() for m in plan(name)}), n)
        self.assertEqual(len(list(plan("smoke", audit=True))), 3)

        def other(case):
            return [
                line
                for line in Market(0, case, "mix40").source().splitlines()
                if 'stock="S3"' not in line
            ]

        self.assertEqual(other("absent"), other("base"))
        self.assertEqual(other("instant"), other("base"))


if __name__ == "__main__":
    unittest.main()
