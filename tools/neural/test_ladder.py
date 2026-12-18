"""Fast unit tests for the history, order labels, integer budgets and scoring."""

import unittest

import numpy as np
from ladder_budget import decode, encode, mask
from ladder_data import activity_profile, capture, visible_layers
from ladder_features import SPANS, WARM, distances, inputs
from ladder_replay import reconstruct
from ladder_report import activity, chart_hours, corr10
from ladder_score import energy, predict, quarters
from plan_data import measured, samples


def series(length):
    n = np.arange(length)
    close = 10000 + n * 13 % 37 + n // 5 - (n % 13 > 9) * 8
    op = np.r_[10000, close[:-1]]
    high = np.maximum(op, close) + n % 5
    low = np.minimum(op, close) - n % 4
    return np.column_stack([op, high, low, close, (n * 7 % 19) ** 2])


class ClosedHistory(unittest.TestCase):
    def test_rust_rolling_window_fixture(self):
        x, atr = inputs(series(202), 1, [155, 201])
        self.assertEqual(sum(SPANS), 120)
        self.assertEqual(x.shape, (2, 176))
        np.testing.assert_allclose(20 * atr, [401, 415])
        np.testing.assert_allclose(
            x @ np.arange(1, 177),
            [44970.529893524945, 48028.39042206481],
            atol=1e-5,
            rtol=0,
        )
        np.testing.assert_allclose(
            np.square(x.astype(float)).sum(1),
            [8000.00864563866, 6087.665731269299],
            atol=1e-5,
            rtol=0,
        )

    def test_volume_is_native_and_future_is_invisible(self):
        for step in [1, 6, 30, 180]:
            with self.subTest(step=step):
                spot = WARM * step + 1
                history = series(spot + 4)
                with self.assertRaises(ValueError):
                    inputs(history, step, [WARM * step - 2])
                baseline, atr = inputs(history, step, [spot])
                self.assertAlmostEqual(
                    baseline[0, 3],
                    np.log1p(history[spot - step + 1 : spot + 1, 4].sum()),
                    places=5,
                )
                history[spot + 1 :] += 100000
                after, other = inputs(history, step, [spot])
                np.testing.assert_array_equal(after, baseline)
                np.testing.assert_array_equal(atr, other)
                history[spot - 85 * step, 4] += 99999
                changed, _ = inputs(history, step, [spot])
                np.testing.assert_array_equal(
                    changed[:, mask("no_volume")], baseline[:, mask("no_volume")]
                )
                self.assertEqual(np.count_nonzero(changed != baseline), 1)

    def test_phase_matches_nonoverlapping_bars(self):
        step = 6
        tape = series(1200)
        folded = tape.reshape(-1, step, 5)
        bars = np.column_stack(
            [
                folded[:, 0, 0],
                folded[:, :, 1].max(1),
                folded[:, :, 2].min(1),
                folded[:, -1, 3],
                folded[:, :, 4].sum(1),
            ]
        )
        ix = np.arange(WARM, len(bars))
        x, a = inputs(tape, step, (ix + 1) * step - 1)
        y, b = inputs(bars, 1, ix)
        np.testing.assert_allclose(x, y, atol=1e-6)
        np.testing.assert_allclose(a, b)

    def test_masks(self):
        self.assertEqual(mask("recent").sum(), 60)
        self.assertEqual(mask("no_volume").sum(), 176 - 16)
        self.assertEqual(mask("ohlcv").sum(), 16 * 5 + 8)
        self.assertFalse(mask("ohlcv")[4:160:10].any())
        self.assertTrue(mask("full").all())


class NaturalMarkets(unittest.TestCase):
    def test_each_display_hour_has_its_own_anchor_and_unscaled_volume(self):
        raw = series(120).reshape(2, 60, 5)
        bars = raw.copy()
        bars[:, :, :4] *= 5
        hours = chart_hours(bars, tick=5)
        for hour, actual in zip(hours, raw, strict=True):
            self.assertEqual(hour[0], actual[0, 0])
            levels = np.array(hour[1:]).reshape(60, 4)
            levels[:, :3] += hour[0]
            np.testing.assert_array_equal(levels, actual[:, 1:])
        with self.assertRaises(AssertionError):
            chart_hours(bars, tick=3)
        bars[1, 2, 0] += 5
        with self.assertRaises(AssertionError):
            chart_hours(bars, tick=5)

    def test_autocorrelation_does_not_connect_distinct_hours(self):
        alternating = np.tile([-1, 1], 180)
        self.assertAlmostEqual(corr10(alternating), -1)
        self.assertAlmostEqual(corr10(np.r_[alternating, np.zeros(360)]), -0.5)

    def test_opposite_flow_can_hide_changing_demand(self):
        rows = []
        for t in range(60):
            a = t % 2
            rows.append(
                {
                    "flow": [a, 1 - a, 0, 0, 0, 0, 0],
                    "bar": [1, 1, 1, 1, 1],
                    "plans": {"starts": [[0, 0, 1, a, 0], [1, 0, 1, 0, 1 - a]]},
                }
            )
        actual = activity(rows)
        self.assertAlmostEqual(actual["cv_uncorrelated"], 2**-0.5)
        self.assertEqual(actual["cv_aligned_upper"], 1)
        self.assertEqual(actual["cv_budget_10s"], 1)
        self.assertEqual(actual["cv_filled_maker"], 0)


class OrderLabels(unittest.TestCase):
    def test_short_slices_have_the_same_totals_as_the_quarter_label(self):
        rng = np.random.default_rng(187)
        sums = np.cumsum(rng.integers(14, size=(4000, 2)), axis=0)
        at = np.array([0, 80, 320])
        for h, n in [(20, 4), (120, 12), (600, 60), (3600, 180)]:
            profile = activity_profile(sums, at, h)
            self.assertEqual(profile.shape, (len(at), n, 2))
            ix = at[:, None] + np.arange(5) * (h // 4)
            np.testing.assert_array_equal(
                profile.reshape(len(at), 4, -1, 2).sum(2), np.diff(sums[ix], axis=1)
            )

    def test_six_short_plans_and_an_unfinished_long_plan(self):
        starts, plans = [], []
        for slot in range(6):
            for clock, length in enumerate([20, 120, 600, 3600]):
                if slot and clock:
                    continue
                starts.append([clock, slot, 100, 1, 0, 0, 2, 102, 98, 100, 101])
                plans.append(
                    {
                        "total": [1, 0, 0, 2],
                        "atr20": 101,
                        "radius20": 101,
                        "limit": [102, 98],
                        "prices": [100, 101, 98, 102, 95, 105],
                        "display": [6, 5],
                        "slow": [[0, 0, 0, 0, 0, 2]] + [[0] * 6] * 3,
                        "fast": [[1, 0]] + [[0, 0]] * 3,
                        "ioc": [[0, 0, 1], [length - 1, 0, 1]],
                        "release": [
                            [k * length // 4 + leg // 2 for leg in range(6)]
                            for k in range(4)
                        ],
                    }
                )
        slots = np.zeros((6, 4, 8), dtype="i8")
        slots[:, 0, 0] = 1
        slots[3, 1, 7] = 1
        slots[-1, 3, 7] = 2
        trace = {
            "starts": starts,
            "signals": [[0.0] * 4] * 9,
            "ladder": {"schedules": plans, "by_slot": slots.tolist()},
            "fills": [[6, 0, 0, 0], [0, 0, 0, 1], [0] * 4, [0, 0, 0, 2]],
            "expired": [[0, 0, 0, 12], [1, 0, 0, 1], [0] * 4, [0] * 4],
        }
        rebuilt = reconstruct([{"plans": trace}])
        self.assertEqual([len(x) for x in rebuilt], [6, 1, 1, 1])
        self.assertEqual(rebuilt[3][0]["slots"], 6)
        self.assertEqual(rebuilt[1][0]["fills"][7], 1)
        trace["expired"][3][0] = 1
        with self.assertRaises(AssertionError):
            reconstruct([{"plans": trace}])

    def test_gap_no_double_count_and_all_layers_balanced(self):
        n = np.arange(301)
        px = 100 + n // 6 % 11
        t = {
            "b": px - 1,
            "a": px + 1,
            "px": px,
            "bq": 10 + n % 5,
            "aq": 12 + n % 3,
            "vol": n * 3 + 100,
        }
        raw = measured(t, n, 1, np.random.default_rng(77))
        bars, book = capture(raw, 3, 75)
        self.assertEqual(bars[0, 0], 75)
        self.assertEqual(bars[0, 2], 75)
        np.testing.assert_array_equal(bars[:, 4], 60)
        _, plans, _ = samples(raw, 20, 6)
        at = 120 + 20 * np.arange(len(plans))
        result = visible_layers(book, at, px[at], np.full(len(at), 3.0), 20)
        np.testing.assert_array_equal(
            result.sum(2), plans[:, :16].reshape(-1, 4, 4)[:, :, 2:]
        )
        self.assertTrue((result.sum((0, 1, 3)) > 0).all())

    def test_levels_use_signed_offsets_and_integer_half_up(self):
        mid, far = distances([1.0, 2.0, 10.0, 90.0, 19.5])
        np.testing.assert_array_equal(mid, [1, 1, 4, 32, 7])
        np.testing.assert_array_equal(far, [2, 2, 10, 90, 20])
        q = np.zeros((21, 6), int)
        q[:, :2] = [100, 101]
        q[0, 2:4] = [5, 7]
        q[1] = [96, 110, 0, 0, 2, 3]
        q[12] = [90, 104, 0, 0, 4, 11]
        z = visible_layers(q, np.array([0]), np.array([100]), np.array([10.0]), 20)
        np.testing.assert_array_equal(z[0, 0], [[5, 7], [2, 0], [0, 3]])
        np.testing.assert_array_equal(z[0, 2], [[0, 0], [0, 11], [4, 0]])

    def test_integer_budgets_signed_skew_and_zero_weights(self):
        qty = np.array([[0, 0, 0, 0], [1, 0, 0, 1], [5, 15, 7, 23], [1, 1, 1, 1]])
        np.testing.assert_array_equal(decode(encode(qty), [20, 30]), qty)
        np.testing.assert_array_equal(
            decode(np.array([[100, -2, -50, 2]]), [11, 8]), [[0, 11, 0, 0]]
        )
        raw = np.zeros((4, 24), dtype="i8")
        raw[:, 8:10] = 3
        split = quarters(raw, qty)
        np.testing.assert_array_equal(split.sum(1), qty)
        np.testing.assert_array_equal(split[:, 2, :2], qty[:, :2])
        self.assertTrue((split >= 0).all())

    def test_energy_zero_and_rank(self):
        truth = np.array([[2, 8, 14, 66], [10, 0, 100, 23]])
        exact = np.repeat(truth[:, None, :], 4, axis=1)
        np.testing.assert_array_equal(energy(truth, exact, np.ones(4)), 0.0)
        self.assertTrue((energy(truth, exact + 2, np.ones(4)) > 0).all())

    def test_mirror_preserves_volume_and_reverses_pressure(self):
        rng = np.random.default_rng(1)

        def layer(n, m):
            return {
                "bias": rng.normal(size=m).tolist(),
                "weight": rng.normal(size=n * m).tolist(),
            }

        h = {
            "center": np.zeros(176),
            "scale": np.ones(176),
            "input": layer(176, 32),
            "output": layer(32, 8),
        }
        x = rng.normal(size=(3, 176))
        y, sd = predict(h, x)
        x[:, ::2] *= -1
        mirror, msd = predict(h, x)
        np.testing.assert_allclose(y, mirror * [1, -1, 1, -1])
        np.testing.assert_allclose(sd, msd)


if __name__ == "__main__":
    unittest.main()
