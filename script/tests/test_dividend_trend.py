"""Algebra and isolation checks for the three-way simulated trend comparison."""

import unittest

from script.dividend.experiment.trend.analysis import (
    aligned,
    contrast,
    direction_gaps,
    enriched,
    estimate,
    joint,
    phase,
)
from script.dividend.experiment.trend.plan import arms
from script.dividend.experiment.trend.report import EXPECTED, FIELDS, RESULT, pack


def fixture(side=1, kind="longDown", baseline=-1, late=2, **overrides):
    x = {
        "seed": 1,
        "accounts": 807,
        "at": 14009,
        "stock": 2,
        "price": 1200,
        "kind": kind,
        "cap": 3600,
        "slope": 500,
        "side": side,
        "recent": -0.01,
        "ret": -0.06,
        "recent_flow": 0.15,
        "volume": 5400,
        "base_flow": -10 * side,
        "flow": 14,
        "delta_flow": 14 + 10 * side,
        "stop": 4,
        "base_stop": -side,
        "delta_stop": 4 + side,
        "late": late,
        "base_late": baseline * side,
        "delta_late": late - baseline * side,
        "base_early": 0,
        "base_mid60": -side,
        "smooth": 1,
        "continuous600": 0,
        "carry": 0,
        "half": int(late >= 2),
        "both": int(late >= 2),
        "net": 0,
        "excess": -20,
    }
    x.update(overrides)
    return enriched(x)


class TrendStudyTests(unittest.TestCase):
    def test_distinguish_retrace_from_recent_acceleration(self):
        self.assertEqual(phase(-0.1), "retracing")
        self.assertEqual(phase(0), "quiet")
        self.assertEqual(phase(0.999999999999999), "steady")
        self.assertEqual(fixture(recent=-0.02)["phase"], "burst")

    def test_midpoint_only_sees_released_volume(self):
        self.assertEqual(fixture(qty=3500, qty60=900)["effort"], "low")
        self.assertEqual(fixture(qty=1000, qty60=901)["effort"], "high")
        self.assertIsNone(fixture()["effort"])
        with self.assertRaisesRegex(ValueError, "Midpoint"):
            fixture(qty=3500, qty60=1801)
        with self.assertRaisesRegex(ValueError, "Midpoint"):
            fixture(qty=100, qty60=101)

    def test_price_and_aggressor_signs_are_mirrored(self):
        up = fixture(-1, kind="longUp", recent=0.01, recent_flow=-0.15, baseline=1)
        down = fixture()
        for row in (up, down):
            self.assertEqual(row["direction"], "against")
            self.assertEqual(row["tail"], "fast")
            self.assertEqual(row["pressure"], "opposed")
            self.assertEqual(row["turn"], 1)
            self.assertEqual(row["rescue"], 1)
            self.assertEqual(row["natural_half"], 0)
            self.assertEqual(row["impact_half"], 1)
            self.assertEqual(row["smooth2"], 1)
        self.assertEqual(fixture(-1)["direction"], "with")
        self.assertEqual(fixture(recent=0.01)["tail"], "slowed")
        self.assertEqual(fixture(recent_flow=0.149)["pressure"], "other")

    def test_fixed_threshold_avoids_moving_goalpost(self):
        hit = fixture(late=2.2, stop=6, delta_stop=7, half=0, both=0)
        self.assertTrue(hit["turn"] and hit["smooth2"] and not hit["both"])
        natural = fixture(baseline=3, late=3.5)
        self.assertTrue(natural["natural_half"])
        self.assertFalse(natural["rescue"] or natural["turn"])
        self.assertFalse(fixture(smooth=0, both=0)["turn"])
        self.assertFalse(fixture(late=1.99)["turn"])
        self.assertTrue(fixture(late=1.99)["cross"])
        self.assertTrue(fixture(baseline=0)["turn"])

    def test_exact_opportunities_and_idle_results(self):
        trials = [
            fixture(side=1 if q > 0 else -1, cap=abs(q), slope=s) for q, s in arms(800)
        ]
        aligned(trials, EXPECTED)
        self.assertEqual(len(FIELDS), len(set(FIELDS)))
        self.assertEqual(len(arms(4000)), 8)
        with self.assertRaisesRegex(ValueError, "Missing"):
            aligned(trials[:-1], EXPECTED)
        with self.assertRaisesRegex(ValueError, "Different reference"):
            aligned([*trials[1:], dict(trials[0], base_late=0)], EXPECTED)
        with self.assertRaisesRegex(ValueError, "Different prefixes"):
            aligned([*trials[1:], dict(trials[0], recent=-0.5)], EXPECTED)
        for r in trials:
            for key in RESULT:
                r.setdefault(key, 0)
        (case,) = pack(trials)
        self.assertEqual(case["base"], [-1, 0, -1])
        self.assertEqual(case["results"]["large-pause"]["against"]["turn"], 1)
        self.assertEqual(case["results"]["large-pause"]["with"]["turn"], 0)
        self.assertEqual(len(case["results"]), 4)

    def test_seed_means_not_repeated_observations(self):
        rows = [
            fixture(seed=1, at=t, side=side, late=3 if side == 1 else 2)
            for side in [1, -1]
            for t in [22009, 26009]
        ]
        rows.extend(
            fixture(seed=2, side=side, late=2 if side == 1 else 3) for side in [1, -1]
        )

        def measure(sub):
            return next(
                iter(
                    contrast(
                        sub,
                        "long",
                        "direction",
                        "direction",
                        "against",
                        "with",
                        metrics=["late"],
                    )
                )
            )

        c = measure(rows)
        self.assertAlmostEqual(c["diff"], 0)
        self.assertEqual((c["seeds"], c["above"], c["below"]), (2, 1, 1))
        self.assertEqual(estimate([1.5]), (1.5, None, None))
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            measure(rows[1:])
        res = next(
            m for m in joint(rows) if m["metric"] == "both" and m["stratum"] == "all"
        )
        self.assertEqual(res["both"], 3)
        self.assertEqual(res["with_only"] + res["against_only"] + res["neither"], 0)

    def test_relative_advantage_on_short_versus_long(self):
        trials = [
            fixture(at=at, kind=kind, side=d, late=d * delta)
            for at, kind, delta in [(12009, "longDown", -2), (14409, "shortUp", -4)]
            for d in (1, -1)
        ]
        rows = list(direction_gaps(trials, ["late"]))
        self.assertEqual([r["late"] for r in rows], [-4, 8])
        diff = next(
            contrast(
                rows,
                "all",
                "direction_gap",
                "horizon",
                "short",
                "long",
                matched=False,
                metrics=["late"],
            )
        )
        self.assertEqual(diff["diff"], 12)
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            list(direction_gaps(trials[:-1], ["late"]))
