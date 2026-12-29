"""Round two keeps the original A1 seats and only replaces the last cohort."""

import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

EXE = os.environ.get("DIVIDEND_TEST_EXE")


@unittest.skipUnless(EXE and find_spec("pyarrow") and find_spec("numpy"), "release integrations")
class A2(unittest.TestCase):
    def test_same_roster_real_trades_no_private_income(self):
        from script.dividend.experiment.evolution import compare, evaluate, load

        with tempfile.TemporaryDirectory() as work:
            def run(name, *flags):
                path = Path(work) / name
                subprocess.run(
                    [EXE, "--evolution", "--threads", "1", "--learners", "800",
                     "--ticks", "2400", "--seed", "552001", "--out", path,
                     "--cohort", "a1:40", *flags],
                    check=True, stdout=subprocess.PIPE,
                )
                return path

            prior = run("prior")
            arm = run("arm", "--cohort", "a2:40", "--audit")
            repeat = run("repeat", "--cohort", "a2:40")
            control = run("control", "--cohort", "hold:40", "--audit")
            for file in ("accounts.jsonl", "bars.parquet", "balances.json", "rights.json"):
                self.assertEqual((arm / file).read_bytes(), (repeat / file).read_bytes())
            self.assertEqual(len(compare(arm, control, "a2")), 5)
            self.assertEqual(evaluate(control)["groups"]["hold"]["traded"], 0)
            report = evaluate(arm)
            self.assertEqual(report["ranking_metric"], "mean_total_net_return")
            self.assertEqual({k: g["accounts"] for k, g in report["groups"].items()},
                             {"dividend": 720, "a1": 40, "a2": 40})
            a = report["groups"]["a2"]
            self.assertEqual(set(a["versus_groups"]), {"dividend", "a1"})
            for group, delta in a["versus_groups"].items():
                self.assertAlmostEqual(delta, a["mean_total_net_return"]
                                       - report["groups"][group]["mean_total_net_return"])
            self.assertGreater(a["fees"], 0)
            self.assertGreater(a["taker"], 0)
            self.assertEqual(a["taker"], 2 * a["involved"] - a["sides"])
            self.assertEqual(a["involved"], a["sides"])
            self.assertEqual(a["net_inflow"], 0)
            summary, rows, _ = load(arm)
            old, _, _ = load(prior)
            self.assertEqual(summary["groups"]["a2"]["rejects"], 0)
            self.assertEqual(summary["evolution"]["priority"], old["evolution"]["priority"])
            for r, label in zip(rows, old["evolution"]["labels"], strict=True):
                self.assertEqual(r["group"] == "a1", label == "a1")
                if r["group"] == "a2":
                    self.assertEqual(label, "dividend")
                    self.assertFalse(r["eligible"])
                    self.assertFalse(any(r["eligible_ticks"]))
                    self.assertEqual(r["dividends"], 0)
                    self.assertEqual(r["combo_dividends"], 0)
