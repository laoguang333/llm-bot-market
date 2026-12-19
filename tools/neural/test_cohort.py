"""Small, deterministic audit fixtures. No downloaded case library required."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
from cohort_audit import conditional
from cohort_book import children
from cohort_execution import check_outcomes
from cohort_ledger import Ledger, attribution, curve_capacity, empty, timed
from cohort_match import (
    Observations,
    Picker,
    audit_calendar,
    common_scale,
    display_sizes,
    rank_scale,
    trace_blocks,
)
from cohort_score import draws
from cohort_sessions import slices
from cohort_source import history, taking
from cohort_source import summarize as source_summary
from cohort_stability import sample_tail
from cohort_tails import segments, stats
from cohort_verify import check_ledger
from cohort_view import at_open, capacity
from plan_stats import BARS, taker_fills
from trajectory_report import summarize, volume_spikes


class CohortTests(unittest.TestCase):
    def test_aggregate_requires_same_contract_segment_and_actual_volume(self):
        parent = np.array(
            [[20260202, 2605, 86_390_000, 10, 16, 10, 16, 21, 120, 5, 2400]]
        )
        fine = np.array(
            [
                [
                    20260202,
                    2605,
                    (86_390_000 + 10000 * k) % 86_400_000,
                    10 + k,
                    11 + k,
                    10 + k,
                    11 + k,
                    1 + k,
                    120 + k,
                    5,
                    2400 + 20 * k,
                ]
                for k in range(6)
            ]
        )
        np.testing.assert_array_equal(children(parent, fine, 6, 1), np.arange(6)[None])
        for col in (0, 1, 2, 7, 9, 10):
            corrupt = fine.copy()
            corrupt[2, col] += 1
            with self.assertRaises(AssertionError):
                children(parent, corrupt, 6, 1)
        with self.assertRaises(ValueError):
            children(parent, fine[:-1], 6, 1)

    def test_shared_volume_does_not_inherit_direction(self):
        table = np.zeros((12, 64), dtype="i4")
        table[:6, 7] = [0, 40, 100, 900, 3, 20]
        table[6:, 7] = [20, 20, 0, 20, 100, 20]
        archive = SimpleNamespace(tables=[table], children=[None, np.arange(6)[None]])
        scale = np.full((6, 2), 10000)
        chosen = np.tile(np.arange(6, 12)[:, None], (1, 2))
        common = (np.zeros((1, 2), "i4"), np.full((1, 2), 10000))
        before, ref = common_scale(archive, 0, chosen, scale, common)
        np.testing.assert_array_equal(
            before[:, 0], [2500, 17500, 10000, 40000, 2725, 10000]
        )
        np.testing.assert_array_equal(ref[0][:, 0], np.arange(6))
        table[:, 3:7] = np.arange(48).reshape(-1, 4)
        table[:, 35:] = 1
        after, _ = common_scale(archive, 0, chosen, scale, common)
        np.testing.assert_array_equal(before, after)

    def test_ranks_stratified_on_each_clock(self):
        m = draws(np.random.default_rng(12), 150, 32)
        np.testing.assert_array_equal(
            np.sort(m.reshape(-1, 8)), np.tile(np.arange(8), (600, 1))
        )

    @staticmethod
    def fixture():
        p = object.__new__(Picker)
        p.i = 0
        p.table = np.zeros((20, 64), dtype="i4")
        p.table[:, 0] = np.arange(20)
        p.table[:, 3:8] = [100, 100, 100, 100, 40]
        p.table[:, 9] = -1
        p.curves = np.zeros((20, 360), "u1")
        p.obs = Observations(
            np.zeros((2, 24), "i4"),
            np.zeros((2, 360), "u1"),
            np.array([[100, 100, 100, 100, 40]] * 2),
            np.array([20, 20]),
            np.array([True, False]),
        )
        p.archive = SimpleNamespace(children=[None, np.arange(8, 20).reshape(2, 6)])
        p.cost = np.full((2, 8), 100)
        p.best = np.tile(np.arange(8), (2, 1))
        return p

    def test_large_move_reopens_at_the_next_close_only(self):
        p = self.fixture()
        ranks = np.zeros((2, 1), "i4")
        pool = [[(0,)]]

        def picks(mode):
            return p.select(mode, ranks, pool)[0][:, 0].tolist()

        self.assertEqual(picks("adaptive"), [8, 9])
        p.obs.previous[1] = [100, 130, 100, 130, 40]
        self.assertEqual(picks("adaptive"), [8, 0])
        self.assertEqual(picks("shared"), [8, 9])
        p.table[9, 3:8] = [100, 140, 10, 23, 10000]
        self.assertEqual(picks("adaptive"), [8, 0])

    def test_nested_search_only_sees_the_current_offset(self):
        p = self.fixture()
        p.table[[8, 9], 11] = 17
        p.table[[14, 15], 11] = 16
        pool = [[(0, 1)]]
        ranks = np.zeros((2, 1), "i4")
        self.assertEqual(p.select("nested", ranks, pool)[0][:, 0].tolist(), [14, 15])
        self.assertEqual(p.select("flex", ranks, pool)[0][:, 0].tolist(), [0, 0])
        p.table[14, 11] = 0
        self.assertEqual(p.select("flex", ranks, pool)[0][:, 0].tolist(), [14, 0])

    @staticmethod
    def ledger():
        terms = {
            "anchor": 100,
            "window": 10,
            "timed_pct": 25,
            "rush_penalty": [4, 3],
            "timed_penalty": [2, 2],
        }
        return Ledger(
            0,
            {
                "terms": terms,
                "total": [8, 0, 0, 0],
                "limit": [104, 97],
                "prices": [102, 98, 98, 102, 94, 106],
                "radius20": 200,
                "slow": [[0] * 6] * 4,
                "release": [[5 * k] * 6 for k in range(4)],
                "ioc": [[0, 0, 8], [18, 0, 8]],
            },
            100,
        )

    def test_curve_audit_rebuilds_the_two_queues_and_walk_away_prices(self):
        ledger = self.ledger()
        p = ledger.spec
        p["curve"] = {
            "reserve_pct": 25,
            "start_pct": 50,
            "end_pct": 100,
            "width": 4,
            "distance": 3,
        }
        p["slow"][0] = [80, 80, 0, 0, 0, 0]
        ledger.tick(0)
        for side, sign in enumerate((1, -1)):

            def capacity(leg, price, time=0, side=side):
                return curve_capacity(p, 20, time, leg + side, 80, price)

            self.assertEqual(capacity(0, 100), 30)
            self.assertEqual(capacity(0, 100 - 2 * sign), 45)
            self.assertEqual(capacity(0, 100 + 3 * sign), 0)
            self.assertEqual(capacity(0, 100, 19), 60)
            self.assertEqual(capacity(8, 100 - 2 * sign), 0)
            self.assertEqual(capacity(8, 100 - 3 * sign), 10)
            self.assertEqual(capacity(8, 100 - 7 * sign), 20)
            ledger.record(2, side, -20, 100 - 7 * sign, reserve=True)
            ledger.record(2, side, -30, 100)
        # Unused lots on the first queue cannot fund the second one.
        with self.assertRaises(AssertionError):
            ledger.record(2, 0, -1, 93, reserve=True)

    def test_exhibit_separates_past_from_realized_bar(self):
        base = {"closed": [1, 1, 1, 1, 1], "case": {"row": 4}, "after": [1, 2, 1, 2, 9]}
        moved = dict(base, after=[1, 3, 1, 3, 12])
        self.assertEqual(at_open(base), at_open(moved))
        self.assertNotEqual(at_open(base), at_open(dict(moved, case={"row": 5})))

    def test_exhibit_removes_fills_and_expiry_at_the_window_boundary(self):
        ledger = self.ledger()
        for t in range(20):
            ledger.tick(t)
            if t == 1:
                ledger.record(0, 0, 3, 101)
                ledger.record(1, 0, -1, 100)
            expected = (
                [[6, 0], [2, 0]]
                if t == 0
                else [[3 if t < 9 else 0, 0], [int(t < 19), 0]]
            )
            self.assertEqual(capacity(ledger)[:2], expected)
        self.assertEqual(ledger.counts[:2], [[6, 0], [2, 0]])

    def test_expired_short_order_cannot_borrow_from_later_slots(self):
        ledger = self.ledger()
        for t in range(11):
            ledger.tick(t)
        with self.assertRaises(AssertionError):
            ledger.record(0, 0, 1, 100)

    def test_economics_keep_late_and_passive_fills_separate(self):
        ledger = self.ledger()
        for t in range(20):
            ledger.tick(t)
            if t == 0:
                ledger.record(0, 0, 4, 101)
                ledger.record(1, 0, -1, 99)
            if t == 18:
                ledger.record(1, 0, 1, 102)
        totals = empty()
        ledger.settle(totals)
        self.assertEqual(totals[:2], [[6, 4, 0, -4, 8], [2, 1, 1, -1, 0]])
        for pct in (0, 1, 8, 25, 99, 100):
            allocations = np.array([timed(n, pct) for n in range(200)])
            self.assertTrue(np.isin(np.diff(allocations), (0, 1)).all())

    def test_taker_ledger_excludes_the_patient_maker(self):
        rows = [{"plans": {"timed_maker": [[2, 5]] * 4}}]
        fills = np.full((1, 4, 4), 5)
        np.testing.assert_array_equal(taker_fills(rows, fills), [[[3, 0]] * 4])
        with self.assertRaises(AssertionError):
            taker_fills(rows, fills - 1)

    def test_common_minute_targets_conserve_all_clock_totals(self):
        raw = [1, 8, 3, 4, 5] * 12
        adjusted = [x + max(0, x - 4) for x in raw]
        source = {
            "code": "v",
            "split": 20261001,
            "segments": [{"day": 20260101, "volume": raw}],
        }
        histories = []
        for width in BARS:
            rows = []
            for ix in range(360 // width):
                start = ix * width // 6
                end = start + max(1, width // 6)
                info = {
                    "segment": 0,
                    "offset": start,
                    "following": None,
                    "volume": sum(raw[start:end]),
                    "adjusted": sum(adjusted[start:end]),
                }
                rows.append((None, None, {"session": info}))
            histories.append(rows)
        with TemporaryDirectory() as root:
            bank = SimpleNamespace(folder=Path(root), code="v")
            (bank.folder / "v.sessions.json").write_text(
                json.dumps(source), encoding="utf8"
            )
            for clock in ("aligned", "rolling"):
                audit_calendar(histories, clock, bank, 100)
            histories[-1][-1][2]["session"]["adjusted"] -= 1
            with self.assertRaises(AssertionError):
                audit_calendar(histories, "rolling", bank, 100)

    def test_percentiles_pool_whole_paths_in_each_draw(self):
        sample = np.asarray([[1, 1, 2, 5], [3, 4, 6, 20], [3, 3, 4, 5]])
        draws = np.asarray([[0, 0, 2], [1, 0, 1]])
        row, v = sample_tail(sample, 6, draws)
        self.assertEqual(row["counts"], [0, 2, 0])
        self.assertEqual(row["p99_excluding_busiest"], 5)
        np.testing.assert_allclose(v, [np.quantile(sample[ix], 0.99) for ix in draws])

    def test_export_cannot_reuse_expired_lots_or_edit_the_score(self):
        sample = {
            "due": [[0, 0, 0, 3]],
            "events": [[39, 0, 0, 1, 101]],
            "window": 40,
            "anchor": 100,
            "goal": [[3, 0]] + [[0, 0]] * 4,
            "limits": [[101, 99]] * 5,
            "penalty": [[1, 1]] * 5,
            "remaining": [[[3 if t < 39 else 0, 0]] + [[0, 0]] * 4 for t in range(120)],
            "scores": [[3, 1, 0, -1, 2]] + [[0] * 5] * 4,
        }
        check_ledger(sample)
        sample["events"][0][0] = 40
        with self.assertRaises(AssertionError):
            check_ledger(sample)
        sample["events"][0][0] = 39
        sample["scores"][0][-1] = 0
        with self.assertRaises(AssertionError):
            check_ledger(sample)

    def test_parent_volume_ranks_use_ties_and_keep_empty_minutes(self):
        actual = rank_scale([2, 0, 4, 2], [60, 50, 40, 30, 20, 10, 70, 80])
        self.assertEqual(actual, {0: 0, 2: 50, 4: 80})
        self.assertEqual(rank_scale([3] * 16, [10, 20, 9]), {3: 10})

    def test_parent_uses_exact_order_and_match_only_needs_volume_shares(self):
        raw = np.arange(1, 31)
        table = np.zeros((30, 8), dtype=int)
        table[:, 7] = raw
        bank = SimpleNamespace(
            tables=[None, table, None, np.array([[0] * 7 + [raw.sum()]])],
            children=[
                None,
                None,
                np.arange(30).reshape(6, 5),
                np.arange(6).reshape(1, 6),
            ],
        )
        pool = [{"volume": [1] * 30 + (2 * raw).tolist()}]
        case = {
            "session": {"pool_start": 0},
            "row": 0,
            "ohlcv": [1, 1, 1, 1, raw.sum()],
        }
        groups = [[], [], [], [(None, None, case)]]
        vol, minute = history(bank, 3, groups[3])
        self.assertEqual(vol.tolist(), [465])
        np.testing.assert_array_equal(minute, raw)
        for label, expect in (
            ("parent", raw),
            ("quantile", np.concatenate([np.ones(15), np.arange(4, 61, 4)])),
            ("sampled", np.ones(30)),
            ("matched", raw * 2),
        ):
            blocks = trace_blocks(pool, groups, label, bank)
            np.testing.assert_array_equal([v[2] for v in blocks], expect)

    def test_display_keeps_local_level_even_if_extra_stock_is_large(self):
        case = {"participation_bps": 90_000, "session": {"local_bps": 10_000}}
        raw = [0] * 20 + [16, 32]
        self.assertEqual(display_sizes(raw, case, {}, 2500), [36, 72])
        self.assertEqual(display_sizes(raw, case, {"supply_pct": 50}, 2500), [20, 40])
        self.assertEqual(display_sizes(raw, case, {"display_pct": 0}, 2500), [4, 8])
        self.assertEqual(
            display_sizes(raw, case, {"display_pct": 25, "supply_pct": 50}, 2500),
            [12, 24],
        )

    def test_source_excludes_resting_fills_before_comparing_to_tape(self):
        slots = np.zeros((6, 4, 8), dtype=int)
        slots[5, 2, 0] = 15
        detail = {"by_slot": slots, "task_fills": [[110, 2, 1, 0, -3, 12]]}
        rows = [{"plans": {"ladder": detail}, "flow": [0, 0, 12, 0, 3]}]
        a = taking(rows)
        self.assertEqual(a[5, 2], 12)
        self.assertEqual(a.sum(), 12)

    def test_overlap_selects_on_reference_even_if_that_order_never_fills(self):
        a = np.zeros((4, 100, 4), dtype=np.int64)
        for i in range(4):
            a[i, i, 0] = 1
            a[i, 99, 3] = 1
        native = dict(zip(("10s", "1m", "5m", "30m"), a, strict=True))
        report = source_summary(native, a)
        self.assertEqual(report["simultaneous"], [96, 4, 0, 0, 0])
        self.assertEqual(report["minute"]["1m"]["top_means"], [1, 0, 0, 0])
        a[:, 0, 0] = 3
        self.assertEqual(source_summary(native, a)["simultaneous"], [99, 0, 0, 0, 1])

    def test_statistical_reference_never_spans_a_break(self):
        # Only the middle 61-minute session supplies an eligible hour.
        indices = np.arange(181)
        tape = SimpleNamespace(
            segment=np.repeat([0, 1, 2], [60, 61, 60]),
            day=indices * 0 + 20260511,
            minute=indices,
            contract=np.array(["p2609"] * 181),
            raw=np.column_stack([indices] * 5),
        )
        out = slices(tape)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["volume"], list(range(61, 121)))
        (block,) = segments(tape)
        self.assertEqual(block[0].tolist(), [60, 61, 60, 61, 61])
        self.assertEqual(block[-1].tolist(), [119, 120, 119, 120, 120])
        summary = stats(block[None], 120)
        self.assertEqual(summary["top_count"], 1)
        self.assertEqual(summary["early_count"], 0)
        self.assertEqual(summary["first_mean"], 63)

    def test_spike_uses_only_the_fifteen_preceding_minutes(self):
        x = np.full((2, 60), 3)
        x[0, 14:16] = [99, 9]
        x[1, 15] = 8
        spikes = volume_spikes(x)
        self.assertEqual(spikes.shape, (2, 45))
        self.assertTrue(spikes[0, 0])
        self.assertEqual(spikes.sum(), 1)

    def test_volume_funnel_does_not_select_by_simulated_fills(self):
        x = np.zeros((100, 10), dtype="i8")
        x[4] = [110, 175, 11, 1, 2, 3, 4, 5, 6, 11]
        x[5] = [100, 150, 12, 25, 25, 25, 25, 90, 0, 90]
        hot = conditional({("v", 1): {"transfer": x}})["v"]["hot"]
        self.assertEqual(hot["n"], 1)
        self.assertEqual(hot["volume"], 11)
        self.assertEqual(hot["due"], 10)

    def test_score_books_reconcile_issued_lots_maker_and_expiry(self):
        rows = []
        for t in range(30):
            starts = [
                [i, s, 100, 0, 0, 0, 0]
                for s in range(6)
                for i, width in enumerate(BARS)
                if (6 * t + s) % width == 0
            ]
            p = {
                "starts": starts,
                "fills": [[0] * 4 for _ in BARS],
                "expired": [[0] * 4 for _ in BARS],
                "outcomes": [empty() for _ in BARS],
                "timed_maker": [[0, 0] for _ in BARS],
            }
            if t == 0:
                starts[1][3] = 6
                p["fills"][1][0] = 5
                p["expired"][1][0] = 1
                p["timed_maker"][1][0] = 2
                p["outcomes"][1][0] = [4, 3, 0, 5, 2]
                p["outcomes"][1][1] = [2, 0, 2, 4, 0]
            rows.append(
                {
                    "plans": p,
                    "flow": [0, 3 if t == 0 else 0, 0, 0],
                    "requested": 6 if t == 0 else 0,
                }
            )
        self.assertEqual(check_outcomes(rows)[1, :2, 0].tolist(), [4, 2])
        rows[0]["plans"]["outcomes"][1][0][1] = 4
        with self.assertRaises(AssertionError):
            check_outcomes(rows)

    def test_fifo_tracks_late_fills_but_never_rescues_an_expired_window(self):
        spec = {
            "terms": {"timed_pct": 50, "window": 120},
            "ioc": [[0, 0, 4], [120, 0, 6]],
        }
        # One of the first two short lots expires. In minute two a new
        # short lot trades, alongside the second timed lot from minute one.
        rows = []
        for t in range(5):
            fills = (
                [[0, 2, 0, 0, 1, 100], [1, 2, 1, 0, -1, 100]]
                if t == 0
                else [[0, 2, 0, 0, 1, 100], [1, 2, 1, 0, 1, 100]]
                if t == 1
                else []
            )
            plans = {
                "starts": [[2, 0]] if t == 0 else [],
                "outcomes": [empty() for _ in BARS],
                "ladder": {"schedules": [spec] if t == 0 else [], "task_fills": fills},
            }
            rows.append({"plans": plans, "flow": [0, 0, [1, 2, 0, 0, 0][t], 0]})
        rows[-1]["plans"]["outcomes"][2][:2] = [[3, 2, 0, 0, 1], [3, 1, 1, 0, 1]]
        due = np.zeros((5, 4), dtype="i8")
        due[:2, 2] = [4, 2]
        self.assertEqual(
            attribution(rows, due)[:2].tolist(),
            [[1, 1, 1, 1, 0, 0], [1, 1, 0, 0, 0, 1]],
        )
        rows[1]["plans"]["ladder"]["task_fills"][0][4] = 2
        with self.assertRaises((AssertionError, IndexError)):
            attribution(rows, due)

    def test_volume_shares_measure_takers_against_all_minutes(self):
        rows = []
        for t in range(60):
            starts = [
                [i, s, 100, 0, 0, 0, 0]
                for s in range(6)
                for i, width in enumerate(BARS)
                if (6 * t + s) % width == 0
            ]
            starts[1][3:7] = [3, 0, 5, 0]
            p = {
                "starts": starts,
                "fills": [[0] * 4 for _ in BARS],
                "expired": [[0] * 4 for _ in BARS],
                "timed_maker": [[0, 0] for _ in BARS],
            }
            p["fills"][1][0] = 3
            p["expired"][1][2] = 5
            p["timed_maker"][1][0] = 1
            rows.append(
                {
                    "bar": [100, 103, 99, 100, 10],
                    "quotes": 1,
                    "spread": 1,
                    "depth": 5,
                    "flow": [0, 2, 0, 0, 8, 0, 0],
                    "plans": p,
                    "requested": 3,
                }
            )
        _, metrics, _ = summarize(rows)
        self.assertEqual(metrics["taker_share_1m"], 0.2)
        self.assertEqual(metrics["taker_share_others"], 0.8)
        self.assertEqual(metrics["deadline_share_1m"], 1.0)
        self.assertEqual(metrics["deadline_share_10s"], 0.0)


if __name__ == "__main__":
    unittest.main()
