"""Small deterministic tests. No archive, simulation process or private data needed."""

import unittest

import numpy as np
from horizon_run import verify
from ladder_features import bars, inputs
from macd_data import macd
from retrieval_book import K, project, search
from trajectory_audit import (
    before_decisions,
    due_flow,
    projection,
    reaction_counts,
    rejection,
)
from trajectory_book import (
    WIDTH,
    extend,
    rerank,
    signatures,
    successors,
    turnover_coefficients,
)
from trajectory_impact import (
    events,
    feedback,
    feedback_contrasts,
    outcomes,
    risk,
    round_trip,
)
from trajectory_report import execution, ratios
from trajectory_scales import changes, projected, simulated, summarize
from trajectory_score import energy, follow_distribution, pulse_scale, relative_scale


def fixture(n):
    table = np.zeros((n, 11), "i8")
    table[:, 0] = 20260930
    table[:, 1] = 2701
    table[:, 2] = np.arange(n) * 10000
    table[:, 3:8] = [100, 102, 98, 100, 100]
    table[:, 8] = np.arange(n) + 200
    table[:, 9] = 1
    table[:, 10] = np.arange(n) * 20
    return table


class TrajectoryTests(unittest.TestCase):
    def test_last_thirty_minute_close_on_partial_and_exact_stops(self):
        rows = [{"bar": [100 + t, 101 + t, 100 + t, 101 + t, 3]} for t in range(310)]
        recorded = before_decisions(rows, 30)
        self.assertEqual(recorded.shape, (10, 5))
        self.assertEqual(recorded[-1].tolist(), [370, 400, 370, 400, 90])
        np.testing.assert_array_equal(recorded[:-1], before_decisions(rows[:300], 30))
        np.testing.assert_array_equal(recorded, before_decisions(rows[:301], 30))
        self.assertEqual(before_decisions(rows[:10], 30).shape, (0, 5))

    def test_shock_verification_covers_bars_after_the_trade(self):
        def minute():
            return {
                "plans": {"starts": [], "signals": []},
                "bar": [100, 100, 100, 100, 0],
                "whale": 0,
                "quotes": 120,
                "flow": [0] * 7,
                "counterpart": [0, 0],
                "scalper_sides": 0,
            }

        trial = {
            "job": {
                "idle_only": True,
                "shock": 1,
                "direction": 1,
                "retail": 4000,
                "makers": 2,
                "short": False,
            },
            "idle": [minute() for _ in range(480)],
            "shock": [minute() for _ in range(120)],
        }
        row = trial["shock"][60]
        row["flow"][6] = row["counterpart"][0] = row["bar"][4] = row["whale"] = 1
        verify(trial)
        trial["shock"][-1]["bar"][4] = 1
        with self.assertRaises(AssertionError):
            verify(trial)

    def test_past_only_phase_and_projection(self):
        rng = np.random.default_rng(17)
        for step in (1, 6, 30, 180):
            n = step * 162
            close = np.cumsum(rng.integers(-3, 4, n)) + 5000
            op = np.r_[close[0], close[:-1]]
            blocks = np.column_stack(
                [
                    op,
                    np.maximum(op, close) + 1,
                    np.minimum(op, close) - 2,
                    close,
                    rng.integers(0, 55, n),
                ]
            )
            spot = np.array([n - 1 - step])
            lines = np.column_stack(macd(close, step, np.zeros(n))).astype("f")
            prefix = np.arange(-119, 1) * step + spot
            x, _ = inputs(blocks, step, spot)
            z, curve = projection(bars(blocks, step)[prefix], lines[prefix])
            np.testing.assert_allclose(z, project(x))
            np.testing.assert_array_equal(curve, signatures(lines, spot, step))
            lines[spot[0] + 1 :] = -1e4
            np.testing.assert_array_equal(curve, signatures(lines, spot, step))
            lines[prefix[1]] += 20
            self.assertFalse(np.array_equal(curve, signatures(lines, spot, step)))

    def test_shortlist_padding_never_becomes_a_candidate(self):
        bank = np.zeros((K + 2, 24), "i4")
        dates = np.r_[np.arange(K), 2, 3]
        centers = np.zeros((2, 24), "i4")
        ids, cost = search(bank[:1], bank, dates, centers, np.arange(K + 2) % 2, WIDTH)
        self.assertEqual(ids[0, :K].tolist(), list(range(K)))
        self.assertTrue(np.all(ids[0, K:] == -1))
        curves = np.full((K + 2, 360), 128, "u1")
        curves[0, 3] = 144
        order, values, _, _ = rerank(curves[1:2], curves, ids, cost)
        self.assertEqual(order[0].tolist(), [*range(1, K), 0])
        self.assertEqual(values[0, -1], 32)

    def test_links_are_physical_and_do_not_change_roots(self):
        data = fixture(12)
        data[6:, 9] = 2
        data[6:, 10] -= data[6, 10]
        links = successors(data, 1)
        self.assertEqual(links[5], -1)
        selection, nxt = extend(np.array([0, 1, 5, 7]), links)
        self.assertEqual(selection[:4].tolist(), [0, 1, 5, 7])
        self.assertEqual(selection.tolist(), [0, 1, 5, 7, 2, 3, 4, 8, 9, 10])
        self.assertEqual(nxt[2], -1)
        self.assertEqual(nxt[0], 1)
        sparse = np.delete(data, 4, axis=0)
        self.assertEqual(successors(sparse, 1)[3], -1)

    def test_continuation_weights_and_shock_timing(self):
        n = 7
        test = fixture(n)
        source = fixture(K * 4)
        ranks = np.tile(np.arange(K), (n, 1))
        head = {"seconds": 10, "next": [*range(K, 4 * K), *([None] * K)]}

        def weights():
            ids, prob = follow_distribution(
                head,
                test,
                source,
                ranks,
                np.ones_like(ranks),
                np.full(n, 80),
                np.zeros((n, 24), "i4"),
                np.zeros((4 * K, 24), "i4"),
                np.zeros((n, 360), "u1"),
                np.zeros((4 * K, 360), "u1"),
                "follow",
            )
            self.assertTrue(np.all(ids[prob > 0] >= 0))
            return prob[:, :K].sum(1).tolist()

        self.assertEqual(weights(), [1, 0, 0, 0, 1, 0, 0])
        test[1, 7] = 500
        self.assertEqual(weights(), [1, 0, 1, 0, 0, 0, 1])
        self.assertEqual(
            rejection([100, 102, 98, 100, 100], [100, 115, 99, 114, 500], 80), "change"
        )
        self.assertEqual(
            rejection([100, 102, 98, 100, 100], [100, 102, 98, 100, 500], 80), "volume"
        )
        self.assertEqual(
            rejection([100, 102, 98, 100, 100], [100, 112, 98, 100, 100], 80), "range"
        )
        self.assertIsNone(
            rejection([100, 102, 98, 100, 100], [100, 102, 98, 101, 102], 80)
        )

    def test_pulse_sampling_ends_at_decision(self):
        v = np.ones(30, dtype="i8") * 100
        spot = np.array([14])
        self.assertEqual(pulse_scale(v, spot)[0], 10000)
        v[15:] = 100000
        self.assertEqual(pulse_scale(v, spot)[0], 10000)
        v[12:15] = 1000
        self.assertEqual(pulse_scale(v, spot)[0], 25000)
        v[12:15] = 0
        self.assertEqual(pulse_scale(v, spot)[0], 4000)

    def test_size_transfer_uses_only_preceding_volume_level(self):
        x = np.zeros((7, 176))
        x[:, 3] = np.arange(7)
        x[:, 13] = -np.arange(7)
        x[:, 23] = np.arange(7) ** 2
        x[:, 63] = np.arange(7) ** 3
        raw = np.zeros((7, 16), dtype="i8")
        raw[:, :4] = (2 ** np.arange(7) - 1)[:, None]
        coef = turnover_coefficients(x, raw, [10, 10, 10])
        self.assertTrue(np.allclose(coef, [np.log(2) / 10, 0, 0]))
        q = np.array([[10, 5, 6, 300]])
        other = np.array([[10, 5, 6, -300], [-20, 5, 6, 300], [80, 5, 6, 300]])
        self.assertEqual(relative_scale(q, other, coef).tolist(), [10000, 20000, 5000])

    def test_stress_compares_same_start_and_counts_intrabar_low(self):
        def row():
            return {
                "bar": [100, 102, 99, 100, 500],
                "depth": 960,
                "spread": 120,
                "quotes": 120,
                "whale": 0,
            }

        path = [row() for _ in range(310)]
        path[20]["bar"][2] = 1  # prior to the trader entering
        self.assertEqual(risk(path, 1)["floor"], 0)
        path[61]["bar"][2] = 1
        path[61]["whale"] = -10
        path[89]["bar"] = [100, 100, 89, 90, 500]
        self.assertEqual(risk(path, -1)["floor"], 1)
        control = [row() for _ in range(50)]
        idle = [row() for _ in range(110)]
        idle[89]["bar"][3] = 95
        result = events(
            {
                "job": {"direction": -1, "dose": 20},
                "live": path,
                "idle": idle,
                "without_middle": [[r["bar"] for r in control]] * 3,
                "without_fifth": control,
            }
        )
        self.assertEqual(len(result), 5)
        self.assertEqual(result[0]["effect"], 5)
        self.assertEqual(result[0]["depth"], 4)
        self.assertEqual(result[0]["fill"], 0.5)
        self.assertEqual(result[1]["effect"], 0)

    def test_reaction_rate_uses_only_prior_tens_and_minutes(self):
        m = np.tile([110, 114, 106, 110, 30], (21, 1))
        s = np.tile([110, 111, 109, 110, 5], (11, 1))
        first = reaction_counts(s, m, 4000, 4)
        self.assertTrue(np.all(first[:, 0] == 30))
        s[3, 1] = 1600
        after = reaction_counts(s, m, 4000, 4)
        self.assertTrue(np.array_equal(after[0, :4], first[0, :4]))
        self.assertEqual(after[0, 4:].tolist(), [120, 120])
        self.assertTrue(np.array_equal(after[1], first[1]))
        m[20, 1] = 1600
        tail = reaction_counts(s, m, 4000, 4)
        self.assertTrue(np.array_equal(after[0], tail[0]))
        self.assertTrue(np.all(tail[1, 1:] == 5))

    def test_first_wave_pairs_sign_and_catch_unmatched_fills(self):
        def branch(side, move, size):
            rows = [{"bar": [100, 100, 100, 100, 5], "whale": 0} for _ in range(110)]
            rows[60]["whale"] = side * size
            rows[89]["bar"][3] += side * move
            return rows

        samples = []
        for side in (1, -1):
            run = {
                "job": {"direction": side, "dose": 5},
                "idle": branch(side, 0, 0),
                "frozen": branch(side, 1, 4),
                "relative": branch(side, 6, 5),
                "live": branch(side, 6 + 3 * side, 5),
            }
            samples.append((side, feedback(run)))
            run["live"][50]["bar"][4] += 1
            with self.assertRaises(AssertionError):
                feedback(run)
        pairs = feedback_contrasts(samples)
        shift = pairs["frozen_to_relative"]
        self.assertEqual(shift["change"]["mean"], 5)
        self.assertEqual(shift["different_fills"]["mean"], 1)
        self.assertIsNone(shift["change_if_same_total"])
        update = pairs["relative_to_live"]
        self.assertEqual((update["amplified"], update["damped"]), (1, 1))
        self.assertEqual(update["change_if_same_total"]["count"], 2)
        self.assertEqual(update["absolute_change"]["mean"], 3)
        self.assertEqual(update["change"]["mean"], 0)

    def test_minute_release_does_not_double_count_ioc_retries(self):
        def row():
            return {"plans": {"starts": [], "ladder": {"schedules": []}}}

        rows = [row() for _ in range(5)]
        trace = rows[0]["plans"]
        trace["starts"] = [[2, 0], [0, 5]]
        trace["ladder"]["schedules"] = [
            {
                "ioc": [
                    [20, 0, 7],
                    [99, 1, 4],
                    [120, 0, 10],
                    [598, 1, 4],
                    [599, 0, 10],
                ],
                "total": [10, 4, 0, 0],
            },
            {"ioc": [[2, 1, 10], [19, 1, 10]], "total": [0, 10, 0, 0]},
        ]
        result = due_flow(rows)
        self.assertEqual(result[:, 2].tolist(), [11, 3, 0, 0, 0])
        self.assertEqual(result[:, 0].tolist(), [10, 0, 0, 0, 0])

    def test_residual_mark_is_never_a_closed_trade(self):
        closed = {
            "opened": 5,
            "closed": 5,
            "fees": 5,
            "residual": 0,
            "net_flat": -10,
            "net_mark": -10,
            "margin_events": 0,
            "capital": 100,
        }
        marked = dict(
            closed, closed=2, residual=-3, fees=3.5, net_flat=None, net_mark=40
        )
        v = outcomes([round_trip(closed), round_trip(marked)])
        self.assertEqual((v["closed"], v["positive"], v["max_residual"]), (1, 0, 3))
        self.assertEqual(v["closed_per_lot"]["mean"], -2)
        self.assertAlmostEqual(v["marked_return"]["mean"], 0.15)
        self.assertIsNone(outcomes([round_trip(marked)])["closed_per_lot"])

    def test_open_to_close_changes_exclude_gaps_and_seed_boundaries(self):
        result = changes([2, -3, 4, 1, 0], [1, 0, 1, 1])
        self.assertEqual(result["pairs"], 3)
        self.assertEqual(result["opposite"], 1 / 3)
        self.assertEqual(result["same"], 1 / 3)
        self.assertEqual(result["flat"], 0.2)
        rows = [
            {
                "bar": [100 + t * 6, 0, 0, 106 + t * 6, 1],
                "plans": {"starts": [[0, j, 100 + t * 6 + j] for j in range(6)]},
            }
            for t in range(60)
        ]
        prices = projected(rows)
        clocks = simulated([prices, 1000 - prices])
        self.assertEqual([m["n"] for m in clocks], [720, 120, 24, 4])
        self.assertEqual([m["mean"] for m in clocks], [1, 6, 30, 180])
        self.assertEqual([m["pairs"] for m in clocks], [718, 118, 22, 2])
        self.assertTrue(all(m["opposite"] == 0 for m in clocks))
        self.assertEqual(summarize({"p": clocks, "l": clocks})["all"][3]["pairs"], 4)

    def test_weighted_energy_and_directed_fill_counts(self):
        y = np.array([[2.0]])
        pred = np.array([[[1.0], [4.0], [15.0]]])
        self.assertAlmostEqual(
            energy(y, pred, np.array([[0.75, 0.25, 0.0]]))[0], 1.25 - 0.75 * 0.25 * 3
        )
        start = np.array([[10, 1, 4, 1], [1, 9, 0, 5], [6, 4, 5, 1], [0, 0, 0, 0]])
        fill = np.array([[0, 1, 0, 0], [1, 1, 0, 0], [0, 4, 2, 0], [0, 0, 0, 0]])
        counts = ratios(execution(start, fill))
        self.assertEqual(counts["strong"], 2)
        self.assertEqual(counts["flips"], 1)
        self.assertEqual(counts["flat"], 1)
        self.assertEqual(counts["reversed"], 0.5)


if __name__ == "__main__":
    unittest.main()
