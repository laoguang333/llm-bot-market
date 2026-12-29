"""Public-seat integration checks. Never depend on a profitable price path."""

import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

EXE = os.environ.get("DIVIDEND_TEST_EXE")


@unittest.skipUnless(EXE and find_spec("pyarrow") and find_spec("numpy"), "release integrations")
class A1(unittest.TestCase):
    def test_real_taker_fills_and_fixed_roles(self):
        from script.dividend.experiment.evolution import compare, evaluate, load

        with tempfile.TemporaryDirectory() as work:
            def run(name, strategy, *flags):
                path = Path(work) / name
                subprocess.run(
                    [EXE, "--evolution", "--ticks", "2400", "--learners", "800",
                     "--seed", "552001", "--threads", "1", "--out", path,
                     "--cohort", strategy + ":40", *flags],
                    check=True, stdout=subprocess.PIPE,
                )
                return path

            arm = run("arm", "a1", "--audit")
            twin = run("twin", "a1")
            passive = run("passive", "hold", "--audit")
            for file in ("accounts.jsonl", "bars.parquet", "balances.json", "rights.json"):
                self.assertEqual((arm / file).read_bytes(), (twin / file).read_bytes())
            self.assertEqual(len(compare(arm, passive, "a1")), 5)
            self.assertEqual(evaluate(passive)["groups"]["hold"]["traded"], 0)
            report = evaluate(arm)
            a = report["groups"]["a1"]
            self.assertEqual(a["accounts"], 40)
            self.assertGreater(a["taker"], 0)
            self.assertEqual(a["involved"], a["sides"])
            self.assertEqual(a["taker"], a["sides"])
            self.assertGreater(a["fees"], 0)
            self.assertEqual(a["payments"], 0)
            self.assertEqual(a["net_inflow"], 0)
            self.assertEqual(set(a["versus_groups"]), {"dividend"})
            summary, rows, _ = load(arm)
            self.assertEqual(summary["groups"]["a1"]["rejects"], 0)
            for r in rows:
                if r["group"] == "a1":
                    self.assertFalse(r["eligible"])
                    self.assertFalse(any(r["eligible_ticks"]))
                    self.assertTrue(all(0 <= q <= 2*q0 for q, q0 in
                                        zip(r["closing_shares"], r["opening_shares"], strict=True)))
