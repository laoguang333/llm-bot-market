"""Audit changes in cash, price impact and recovery accounting."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from script.dividend.experiment.buoyancy import cash_flow, effect, experiment, marks


class BuoyancyTest(unittest.TestCase):
    def test_campaign_holds_calendar_and_targets_all_five(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("script.dividend.experiment.buoyancy.subprocess.run") as run,
            patch("script.dividend.experiment.buoyancy.compare") as compare,
        ):
            directory = Path(tmp) / "experiment"
            for invalid in [-1, 0, 2599, 3300, 594000]:
                with self.assertRaises(ValueError):
                    experiment(directory, invalid, 7, Path(__file__))
            experiment(directory, 2600, 7, Path(__file__))
            self.assertEqual(run.call_count, 17)
            calls = [c.args[0] for c in run.call_args_list[:-1]]
            self.assertEqual(calls[0][-3], "hold")
            self.assertEqual(
                {c[-3].split(":")[1] for c in calls[1:]}, {f"S{i}" for i in range(1, 6)}
            )
            for cmd in calls:
                self.assertEqual(cmd[cmd.index("--seed") + 1], "7")
                self.assertEqual(cmd[cmd.index("--ticks") + 1], "4800")
                self.assertEqual(cmd[cmd.index("--growth-ticks") + 1], "600000")
                self.assertEqual(cmd[cmd.index("--calendar-ticks") + 1], "600000")
            compare.assert_called_once()
            with self.assertRaises(FileExistsError):
                experiment(directory, 2600, 7, Path(__file__))

    def test_twenty_tick_mark_uses_trade_weight_and_expires(self):
        bars = [
            {"end": 5 * i + 4, "volume": q, "close": p, "turnover_cents": q * (p or 0)}
            for i, (p, q) in enumerate(
                [
                    (None, 0),
                    (100, 2),
                    (107, 1),
                    (None, 0),
                    (None, 0),
                    (None, 0),
                    (None, 0),
                    (102, 3),
                ]
            )
        ]
        self.assertEqual(
            list(marks(bars, 99).values()), [99, 100, 102, 102, 102, 107, 107, 102]
        )
        with self.assertRaisesRegex(ValueError, "incomplete"):
            marks(bars[1:], 100)

    def test_follow_the_unstressed_market_and_keep_overshoots(self):
        control = {0: 100, 50: 120, 200: 90, 1200: 80}
        stressed = {0: 95, 50: 117, 200: 81, 1200: 82}
        stats = effect(control, stressed, 0, [50, 200, 1200])
        self.assertAlmostEqual(stats["impact"], -0.05)
        self.assertAlmostEqual(stats["after"]["50"]["recovered"], 0.5)
        self.assertAlmostEqual(stats["after"]["200"]["recovered"], -1.0)
        self.assertAlmostEqual(stats["after"]["1200"]["recovered"], 1.5)
        self.assertIsNone(effect(control, control, 0, [50])["after"]["50"]["recovered"])
        self.assertIsNone(
            effect(stressed, control, 0, [50])["after"]["50"]["recovered"]
        )
        with self.assertRaisesRegex(ValueError, "short recovery"):
            effect(control, stressed, 0, [10])

    def test_no_double_counting_new_money_fees_or_pair_payments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            summary = {
                "seed": 10,
                "ticks": 1200,
                "outside": {"net_cash": 125},
                "stocks": [
                    {"stock": f"S{i + 1}", "initial_shares": 10, "issued": 1}
                    for i in range(5)
                ],
            }
            (p / "summary.json").write_text(json.dumps(summary))
            (p / "regimes.json").write_text(json.dumps({"opening": [20] * 5}))
            a = {
                "initial_cash": 1000,
                "cash": 1137,
                "dividends": 15,
                "fees": 3,
                "stock_dividends": 17,
                "combo_dividends": -2,
                "dividends_by_stock": [10, -2, 9, 0, 0],
            }
            (p / "accounts.jsonl").write_text(json.dumps(a))
            result = cash_flow(p)
            self.assertEqual(result["cash_growth"], 137)
            self.assertAlmostEqual(result["stocks"]["S1"]["cash_to_cap"], 0.05)
            self.assertEqual(result["stocks"]["S2"]["dividends"], -2)
            self.assertEqual(result["combo"], -2)
            self.assertEqual(result["issuance_at_open"], 100)
            self.assertAlmostEqual(result["cash_per_basket_change"], 1.137 / 1.1 - 1)
            a["cash"] += 1
            (p / "accounts.jsonl").write_text(json.dumps(a))
            with self.assertRaisesRegex(ValueError, "unexplained cash"):
                cash_flow(p)
