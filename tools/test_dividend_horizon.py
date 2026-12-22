"""No simulation jobs are started in these tests."""

import argparse
import io
import json
import sys
import tomllib
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import dividend_lab as classic
import dividend_pressure as research
import dividend_profiles as profiles
import dividend_reversals as turns
import dividend_windows as windows
import numpy as np
from dividend_horizon_diagnostics import (
    follow_path,
    follow_summary,
    lag_profile,
    macd,
    match,
    persistence,
)
from dividend_horizon_metrics import KINDS, STAGE, blocks, classify, overview, reordered
from dividend_pressure_metrics import UNIVERSE


class ModeTests(unittest.TestCase):
    def test_normal_mode_accepts_final_check_but_rejects_audit_evidence(self):
        group = {
            "decisions": 10,
            "skipped": 0,
            "fees": 0,
            "paid": 0,
            "passive_paid": 0,
            "bad_debt": 0,
            "marked": 0,
            "hold_marked": 0,
        }
        normal = {
            "earners": 10,
            "accounts": 10,
            "ticks": 1,
            "audits": 1,
            "groups": {"sample": group},
            "seats": [],
            "treasury": 0,
            "stocks": [{"min_positive": 1}] * 10,
            "audited_account_ticks": 0,
        }
        for change, extra in [
            ({}, None),
            ({"args": ["--audit"]}, None),
            ({"audited_account_ticks": 10}, None),
            ({}, "session.json"),
            ({}, "learning.csv"),
        ]:
            with self.subTest(change=change, extra=extra), TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / "summary.json").write_text(
                    json.dumps(normal | change), encoding="utf8"
                )
                if extra:
                    (folder / extra).touch()
                if change or extra:
                    with self.assertRaisesRegex(
                        ValueError, "unexpected detailed audit"
                    ):
                        classic.validate(folder, 10, False)
                else:
                    self.assertEqual(classic.validate(folder, 10, False), normal)

    def test_no_implicit_audits_including_smoke_study_and_checks(self):
        for name in ("smoke", "all", "study"):
            self.assertFalse(any(x[-1] for x in classic.jobs(name)))
            self.assertTrue(any(x[-1] for x in classic.jobs(name, audit=True)))
        for generator, plan in (
            (windows.jobs, "study"),
            (windows.jobs, "smoke"),
            (profiles.plan, "smoke"),
            (research.jobs, "checks"),
            (turns.jobs, "checks"),
        ):
            normal = list(generator(plan))
            self.assertTrue(normal)
            self.assertTrue(
                all(not j.audit and "--audit" not in j.args() for j in normal)
            )
            full = list(generator(plan, audit=True))
            self.assertTrue(any(j.audit for j in full))
            self.assertTrue(all(j.audit == ("--audit" in j.args()) for j in full))

    def test_only_explicit_audit_switch_in_supported_plan(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--plan", default="checks")
        with patch.object(sys, "argv", ["runner"]):
            self.assertFalse(classic.batch_options(parser, ("checks",)).audit)
        with patch.object(sys, "argv", ["runner", "--audit", "--plan", "checks"]):
            self.assertTrue(
                classic.batch_options(self.parser_for_plan(), ("checks",)).audit
            )
        with (
            patch.object(sys, "argv", ["runner", "--audit", "--plan", "horizon"]),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            classic.batch_options(self.parser_for_plan(), ("checks",))

    @staticmethod
    def parser_for_plan():
        p = argparse.ArgumentParser()
        p.add_argument("--plan")
        return p

    def test_horizon_is_ten_different_replayable_markets(self):
        markets = list(research.jobs("horizon"))
        self.assertEqual(len(markets), 10)
        keys = {m.seed for m in markets}
        self.assertEqual(len(keys), 10)
        self.assertFalse(
            keys.intersection(research.LATE_SEEDS + research.SEEDS + research.DIFFUSION)
        )
        for m in markets:
            args = m.args()
            self.assertEqual((m.threads, m.variant, m.ticks), (1, "quiet", 15000))
            self.assertEqual((m.holders, m.hold, m.rush), (50, True, 100))
            self.assertNotIn("--audit", args)
            self.assertIn("--attribution", args)
            self.assertIn("--pressure-log", args)
            self.assertNotIn("learning.csv", m.files)
            self.assertNotIn("session.json", m.files)
            self.assertEqual(tomllib.loads(m.source())["schedule"]["check_interval"], 0)


class DiagnosticTests(unittest.TestCase):
    def test_full_horizon_only_and_level_excludes_current_candle(self):
        path = [100.0] * 25 + [110.0, 95.0] + [110.0] * 49
        shot = follow_path(path, 519)
        self.assertAlmostEqual(shot["above500"], 10)
        self.assertAlmostEqual(shot["ret1000"], 0)
        self.assertAlmostEqual(shot["min1000"], 100 * (95 / 110 - 1))
        short = follow_path(path, 539)
        self.assertIsNone(short["ret1000"])
        self.assertIsNone(follow_path(path, 499)["above500"])
        stats = list(
            follow_summary([dict(row, seed=1, share=25) for row in [shot, short]])
        )
        self.assertEqual({r["n"] for r in stats}, {1})
        self.assertEqual(stats[-1]["drop_at_end"], 0)
        self.assertEqual(stats[-1]["ever_dropped"], 1)

    def test_greedy_matching_does_not_use_future(self):
        def shot(t, share, surge, distance, seed=1, stage=2):
            return {
                "stock": 1,
                "seed": seed,
                "stage": stage,
                "tick": t,
                "share": share,
                "surge": surge,
                "above500": distance,
                "ret40": 0,
                "ret100": -10,
                "drop": 1,
            }

        rows = [
            shot(1, 25, 6, 11),
            shot(2, 15, 6, 10, seed=2),
            shot(3, 10, 6, 11, stage=1),
            shot(4, 13, 6.1, 9),
            shot(5, 12, 6.4, 10.5),
            shot(6, 24, 6.05, None),
        ]
        self.assertEqual([m["low_tick"] for m in match(rows)], [6])
        self.assertEqual([m["low_tick"] for m in match(rows, True)], [5])
        rows[4].update(ret100=50, drop=0)
        self.assertEqual([m["low_tick"] for m in match(rows, True)], [5])
        self.assertEqual(list(match(rows[:-2], True)), [])

    def test_macd_prefix_and_sign_pairs(self):
        history = np.array([8.0, 9.0, 10.0, 9.0, 8.0, 7.0])
        d = macd(history)
        self.assertEqual(d[0].tolist(), [0, 0, 0])
        self.assertAlmostEqual(d[1, 0], 2 / 13 - 2 / 27)
        self.assertAlmostEqual(d[1, 1], d[1, 0] / 5)
        np.testing.assert_array_equal(d, macd(np.append(history, [150, 10]))[:-2])
        pairs = persistence([1] * 999 + [1, 2, 2, 1, 2, 3], 5, 0)
        self.assertEqual((pairs["live"], pairs["same"]), (2, 1))
        self.assertAlmostEqual(pairs["expected"], 1)

    def test_lag_is_measured_in_ticks_within_each_stage(self):
        tape = np.tile([100.0, 105.0], 375)
        x = list(
            lag_profile(
                {"vwap": [tape] * (len(research.HORIZON_SEEDS) * len(UNIVERSE))}
            )
        )
        self.assertEqual(len(x), 100)
        self.assertEqual(
            (x[0]["stage"], x[0]["lag"], x[0]["pairs_per_path"]), (2, 20, 249)
        )
        self.assertEqual(
            (x[-1]["stage"], x[-1]["lag"], x[-1]["pairs_per_path"]), (3, 1000, 200)
        )
        self.assertAlmostEqual(x[0]["median"], -1)
        self.assertAlmostEqual(x[-1]["median"], 1)


class ShapeTests(unittest.TestCase):
    def test_path_taxonomy(self):
        times = np.arange(51)
        names = []
        for middle, end in (
            (100, 102),
            (105, 110),
            (95, 90),
            (114, 101),
            (88, 101),
            (103, 105),
        ):
            path = np.interp(times, [0, 25, 50], [100, middle, end])
            names.append(KINDS[int(classify(path))])
        self.assertEqual(names, list(KINDS))

    def test_block_resampling_preserves_market_moves_and_endpoint(self):
        rng = np.random.default_rng(11)
        paths = np.exp(
            np.cumsum(rng.normal(0, 0.01, (len(UNIVERSE), STAGE + 1)), axis=1)
        )
        shuffled = reordered(paths, 5, 1234, draws=8)
        np.testing.assert_array_equal(shuffled, reordered(paths, 5, 1234, draws=8))

        def bundles(x):
            returns = np.round(np.diff(np.log(x), axis=-1), 10)
            return sorted(
                map(tuple, returns.reshape(9, -1, 5).transpose(1, 0, 2).reshape(-1, 45))
            )

        for x in shuffled:
            self.assertEqual(bundles(paths), bundles(x))
            np.testing.assert_allclose(x[:, [0, -1]], paths[:, [0, -1]])
        self.assertEqual(blocks(shuffled).shape, (8, 9, 5, 51))
        results = overview(shuffled, 6)
        np.testing.assert_array_equal(sum(results[k] for k in KINDS), np.full(8, 45))
        with self.assertRaises(ValueError):
            reordered(paths, 0, 1234)


if __name__ == "__main__":
    unittest.main()
