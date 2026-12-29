"""The public control is a passive seat, never an entrant in the ranking."""

import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

EXE = os.environ.get("DIVIDEND_TEST_EXE")
DEPENDENCIES = find_spec("pyarrow") and find_spec("numpy")


@unittest.skipUnless(DEPENDENCIES, "research packages")
class Evolution(unittest.TestCase):
    def test_signed_adjustment_and_empty_periods(self):
        from script.dividend.experiment.evolution import (
            activity, deviations, total_net_pnl, trading_pnl_ex_payments,
        )

        row = dict(marked=101, initial=100, dividends=-2, fees=4,
                   statement=dict(deposited=5, withdrawn=1))
        self.assertEqual(total_net_pnl(row), -3)
        self.assertEqual(trading_pnl_ex_payments(row), -1)
        self.assertEqual(activity([1]*215 + [None]*27)["max_empty_open_bars"], 3)
        self.assertAlmostEqual(deviations([None, 1212], [1200, None])["mean_abs_bps"], 50)

    def test_ranking_includes_signed_private_and_pair_payments(self):
        from script.dividend.experiment.evolution import add_comparisons, metrics

        def account(stock, pair):
            # Each earned 1 after fees from trading, then received or paid cash.
            return dict(initial=100, marked=101 + stock + pair, dividends=stock + pair,
                        combo_dividends=pair, cash_change=1 + stock + pair, trades=1,
                        fees=2, notional=100, excess=1, inventory_change=[0],
                        residual_abs_shares=0)

        gain, loss, public = account(2, 3), account(1, -4), account(0, 0)
        groups = {name: metrics([row], [100]) for name, row in
                  [("dividend", gain), ("candidate", public), ("prior", public)]}
        negative = metrics([loss], [100])
        for group in [*groups.values(), negative]:
            self.assertEqual(group["mean_trading_return_ex_payments"], 0.01)
        self.assertEqual(groups["dividend"]["mean_total_net_return"], 0.06)
        self.assertEqual(negative["mean_total_net_return"], -0.02)
        self.assertEqual(negative["loss_fraction"], 1)
        add_comparisons(groups, metrics([gain, public, public], [100]))
        candidate = groups["candidate"]
        self.assertAlmostEqual(candidate["versus_market"], 0.01 - 0.08 / 3)
        self.assertAlmostEqual(candidate["versus_groups"]["dividend"], -0.05)
        self.assertEqual(candidate["versus_groups"]["prior"], 0)

    @unittest.skipUnless(EXE, "release binary")
    def test_actual_entry_and_matched_control(self):
        from script.dividend.experiment.evolution import compare, evaluate, load

        with tempfile.TemporaryDirectory() as work:
            def run(name, *options):
                folder = Path(work) / name
                subprocess.run([EXE, "--evolution", "--ticks", "1200", "--learners", "400",
                                "--out", folder, *options], check=True, stdout=subprocess.PIPE)
                return folder

            base = run("base")
            audited = run("audit", "--audit")
            public = run("public", "--cohort", "hold:100", "--audit")
            twin = run("twin", "--cohort", "hold:100")
            self.assertEqual(evaluate(base)["market"], evaluate(audited)["market"])
            for filename in ("accounts.jsonl", "rights.json", "bars.parquet", "shifts.json"):
                self.assertEqual((base / filename).read_bytes(), (audited / filename).read_bytes())
            self.assertEqual(evaluate(public)["groups"]["hold"]["accounts"], 100)
            self.assertTrue(all(d["max_abs_bps"] == 0 for d in compare(public, twin, "hold")))
            with self.assertRaisesRegex(ValueError, "unmatched"):
                compare(public, base, "hold")
            a, original, _ = load(base)
            b, changed, _ = load(public)
            self.assertEqual(a["evolution"]["priority"], b["evolution"]["priority"])
            for x, y in zip(original, changed, strict=True):
                if y["eligible"]:
                    self.assertEqual(x["group"], y["group"])
                else:
                    self.assertEqual(y["eligible_ticks"], [0]*5)

    @unittest.skipUnless(EXE, "release binary")
    def test_invalid_presets_fail_before_output(self):
        for flags in (["--cohort", "unknown"], ["--cohort", "hold:0"],
                      ["--fund-size", "30"], ["--trader-pct", "5"]):
            with tempfile.TemporaryDirectory() as work:
                folder = Path(work) / "bad"
                result = subprocess.run([EXE, "--out", folder, *flags, "--evolution"],
                                        capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(folder.exists())
