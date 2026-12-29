"""Round ten keeps all original public cohorts and only replaces the last cohort."""

import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

EXE = os.environ.get("DIVIDEND_TEST_EXE")


@unittest.skipUnless(EXE and find_spec("pyarrow") and find_spec("numpy"), "release integrations")
class A10(unittest.TestCase):
    def test_same_roster_real_trades_no_private_income(self):
        from script.dividend.experiment.evolution import compare, evaluate, load

        with tempfile.TemporaryDirectory() as work:
            def run(name, *flags):
                path = Path(work) / name
                subprocess.run(
                    [EXE, "--evolution", "--threads", "1", "--learners", "800",
                     "--ticks", "2400", "--seed", "552001", "--out", path,
                     "--cohort", "a1:40", "--cohort", "a2:40", "--cohort", "a3:40",
                     "--cohort", "a4:40", "--cohort", "a5:40", "--cohort", "a6:40",
                     "--cohort", "a7:40", "--cohort", "a8:40", "--cohort", "a9:40", *flags],
                    check=True, stdout=subprocess.PIPE,
                )
                return path

            prior = run("prior")
            arm = run("arm", "--cohort", "a10:40", "--audit")
            repeat = run("repeat", "--cohort", "a10:40")
            control = run("control", "--cohort", "hold:40", "--audit")
            for file in ("accounts.jsonl", "bars.parquet", "balances.json", "rights.json"):
                self.assertEqual((arm / file).read_bytes(), (repeat / file).read_bytes())
            self.assertEqual(len(compare(arm, control, "a10")), 5)
            self.assertEqual(evaluate(control)["groups"]["hold"]["traded"], 0)
            report = evaluate(arm)
            self.assertEqual(report["ranking_metric"], "mean_total_net_return")
            self.assertEqual({k: g["accounts"] for k, g in report["groups"].items()},
                             {"dividend": 400, "a1": 40, "a2": 40, "a3": 40, "a4": 40, "a5": 40, "a6": 40, "a7": 40, "a8": 40, "a9": 40, "a10": 40})
            a = report["groups"]["a10"]
            self.assertEqual(set(a["versus_groups"]), {"dividend", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "a9"})
            for group, delta in a["versus_groups"].items():
                self.assertAlmostEqual(delta, a["mean_total_net_return"]
                                       - report["groups"][group]["mean_total_net_return"])
            self.assertAlmostEqual(a["versus_market"],
                                   a["mean_total_net_return"] - report["market"]["mean_total_net_return"])
            self.assertGreater(a["fees"], 0)
            self.assertEqual(a["taker"], a["involved"])
            self.assertGreater(a["involved"], 0)
            self.assertEqual(a["traded"], 40)
            self.assertEqual(a["involved"], a["sides"])
            self.assertEqual(a["net_inflow"], 0)
            from script.dividend.experiment.evolution_risk import diagnostics

            risk = diagnostics(arm)["a10"]
            self.assertEqual(risk["sessions"], 2)
            self.assertAlmostEqual(risk["terminal_net_return"], a["mean_total_net_return"])
            summary, rows, _ = load(arm)
            old, _, _ = load(prior)
            self.assertEqual(summary["groups"]["a10"]["rejects"], 0)
            self.assertEqual(summary["evolution"]["priority"], old["evolution"]["priority"])
            for r, label in zip(rows, old["evolution"]["labels"], strict=True):
                for public in ("a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "a9"):
                    self.assertEqual(r["group"] == public, label == public)
                if r["group"] == "a10":
                    self.assertEqual(label, "dividend")
                    self.assertFalse(r["eligible"])
                    self.assertFalse(any(r["eligible_ticks"]))
                    self.assertEqual(r["dividends"], 0)
                    self.assertEqual(r["combo_dividends"], 0)
                    self.assertTrue(all(0 <= q <= 210 for q in r["closing_shares"]))
