"""Deterministic tests for analogue selection, continuation integrity and case scores."""

import argparse
import unittest
from unittest.mock import patch

import numpy as np
from historical import (
    AFTER,
    ANCHOR_WEIGHT,
    LEVELS,
    LOOK,
    SPLIT,
    K,
    Library,
    Tape,
    TooFewDates,
    TooFewPatterns,
    channels,
    clock,
    continuous,
    describe,
    eligible,
    event_codes,
    events,
    observed_grid,
    rollout,
    trading_date,
)
from historical_lab import respond
from historical_report import loss, verify_copies
from retrieval_book import cluster, distance2, project, search
from retrieval_score import exact_energy


def fixture():
    # Two short contracts per date. Four later days are unavailable to the index.
    days = np.r_[np.arange(20260901, 20260921), np.arange(20261008, 20261012)]
    n = 2 * 38
    day = np.repeat(days, n)
    minute = np.tile(180 + np.arange(n), len(days))
    contract = np.where(minute < 218, "p2609", "p2701")
    segment = np.arange(len(day)) // 38
    rng = np.random.default_rng(811)
    c = 9300 + rng.integers(-9, 10, len(day)).cumsum()
    o = np.roll(c, 1) + rng.integers(-2, 3, len(c))
    o[0] = 9301
    bars = np.column_stack(
        [o, np.maximum(o, c) + 2, np.minimum(o, c) - 1, c, rng.integers(0, 501, len(c))]
    )
    return Tape("p", day, minute, contract, segment, bars, "fixture")


class Search(unittest.TestCase):
    def test_earliest_cut_and_leap_days(self):
        self.assertEqual(trading_date("20240229"), 20240229)
        for invalid in ("20230229", "2026109", "20261305", "2026-10-03"):
            with self.assertRaises(argparse.ArgumentTypeError):
                trading_date(invalid)
        t = fixture()
        lib = Library(t, 20260909)
        q = t.past(np.array([len(t.day) - 5]))
        rollout(lib, q, 5, 5, "shape", 20)
        with self.assertRaises(TooFewDates):
            rollout(lib, q, 5, 6, "shape", 20)

    def test_opening_term_matches_explicit_distance_and_preserves_first_draw(self):
        tape = fixture()
        lib = Library(tape)
        q = tape.past(np.array([len(tape.day) - 5, len(tape.day) - 7]))
        opening = tape.past(np.array([len(tape.day) - 43, len(tape.day) - 45]))
        ids, cost, _ = lib.find(q, anchor=opening)
        for query, initial, ix, components in zip(
            lib.transform(channels(q)),
            lib.transform(channels(opening)),
            ids,
            cost,
            strict=True,
        ):
            d = ((lib.x - query) ** 2).sum(1)
            d += ANCHOR_WEIGHT * ((lib.x - initial)[:, LEVELS] ** 2).sum(1)
            self.assertEqual(ix[0], lib.ix[d.argmin()])
            np.testing.assert_allclose(
                d[np.searchsorted(lib.ix, ix)], components.sum(1)
            )
        a, _ = rollout(lib, q, 5, 60, "shape", 18)
        b, _ = rollout(lib, q, 5, 60, "shape", 18, anchor=True)
        np.testing.assert_array_equal(a[:, :5], b[:, :5])

    def test_local_queries_clip_truth_at_session_and_never_use_it_for_search(self):
        t = fixture()
        req = {
            "code": ["p"],
            "day": ["2026-10-08"],
            "time": ["21:24"],
            "steps": ["15"],
            "anchor": ["on"],
        }
        with patch("historical_lab.tape_for", return_value=t):
            first = respond(req)
            self.assertEqual(len(first["actual"]), 13)
            t.raw[t.query(20261008, "21:24") :, 3] += 3
            again = respond(req)
            self.assertNotEqual(first.pop("actual"), again.pop("actual"))
            self.assertEqual(first, again)
            for invalid in (
                {"code": ["other"]},
                {"day": ["2026-05-01"]},
                {"width": ["6"]},
                {"steps": ["0"]},
            ):
                with self.assertRaises(ValueError):
                    respond({**req, **invalid})

    def test_boundaries_and_prior_dates(self):
        t = fixture()
        ix = eligible(t.segment, AFTER)
        self.assertEqual(len(ix), 48 * (38 - LOOK - AFTER + 1))
        self.assertTrue((t.segment[ix - LOOK] == t.segment[ix + AFTER - 1]).all())
        self.assertEqual(clock(180), "21:00")
        self.assertEqual(clock(901), "09:01")
        self.assertEqual(t.query(20260901, "21:23"), 24)
        with self.assertRaises(ValueError):
            t.query(20260901, "21:40")
        lib = Library(t, 20260914)
        self.assertTrue((t.day[lib.ix + AFTER - 1] < 20260914).all())
        self.assertEqual(len(lib.days), 13)
        self.assertLess(Library(t, 20261220).days.max(), SPLIT)
        with self.assertRaises(ValueError):
            Library(t, 20260904)

    def test_selected_ids_match_independent_full_scan(self):
        t = fixture()
        lib = Library(t)
        q = t.past(np.array([len(t.day) - 5, len(t.day) - 7]))
        ids, cost, dates = lib.find(q)
        for x, chosen, d in zip(lib.transform(channels(q)), ids, cost, strict=True):
            delta = ((lib.x - x) ** 2).sum(1)
            ordered = []
            for j in np.argsort(delta):
                s = lib.ix[j]
                if t.day[s] not in t.day[ordered]:
                    ordered.append(s)
            np.testing.assert_array_equal(ordered[:K], chosen)
            np.testing.assert_allclose(delta[np.searchsorted(lib.ix, chosen)], d.sum(1))
        _, _, other = lib.find(q, used=dates[:, :3])
        self.assertFalse((other[:, :, None] == dates[:, None, :3]).any())

    def test_future_mutation_cannot_change_ranking_or_path(self):
        t = fixture()
        q0 = len(t.day) - 7
        q = t.past(np.array([q0]))
        lib = Library(t)
        z, draws = rollout(lib, q, 5, 20, "shape", 9901)
        t.raw[q0:, :4] += 200
        t.raw[q0:, 4] *= 50
        rebuilt = Library(t)
        again, new = rollout(rebuilt, t.past(np.array([q0])), 5, 20, "shape", 9901)
        np.testing.assert_array_equal(z, again)
        for a, b in zip(draws, new, strict=True):
            for left, right in zip(a, b, strict=True):
                np.testing.assert_array_equal(left, right)
        # Changing one continuation after indexing never changes its key.
        old = lib.find(q)[0]
        t.raw[old[0, 0], 4] += 100
        np.testing.assert_array_equal(old, lib.find(q)[0])

    def test_one_source_per_piece_preserves_price_gaps_and_volumes(self):
        t = fixture()
        lib = Library(t)
        q = t.past(np.array([len(t.day) - 5, len(t.day) - 6]))
        for mode in ("shape", "random", "activity"):
            z, draws = rollout(lib, q, 5, 60, mode, 104)
            fields = {
                mode + "5": z,
                "support": lib.ix,
                mode + "5_matches": np.stack([d[2] for d in draws], axis=1),
                mode + "5_ranks": np.stack([d[4] for d in draws], axis=1),
            }
            ids = verify_copies(t, fields, mode + "5", q[:, -1, 3])
            self.assertEqual(len(set(t.day[ids[0]])), 12)
            np.testing.assert_array_equal(
                z[:, 0, 0] - q[:, -1, 3], t.raw[ids[:, 0], 0] - t.raw[ids[:, 0] - 1, 3]
            )
            info = describe(lib, q, z, draws)
            self.assertEqual(len(info["decisions"][0]["matches"]), K)
            z[0, 10, 4] += 1
            with self.assertRaises(AssertionError):
                verify_copies(t, fields, mode + "5", q[:, -1, 3])

    def test_price_translation_and_grid(self):
        t = fixture()
        x = t.past(np.array([len(t.day) - 5]))
        y = x.copy()
        y[:, :, :4] += 5000
        np.testing.assert_allclose(channels(x), channels(y), atol=1e-8)
        np.testing.assert_array_equal(observed_grid(x), observed_grid(y))
        t.raw[:, :4] *= 2
        lib = Library(t, grid=2)
        self.assertTrue((observed_grid(t.past(lib.ix)) == 2).all())
        with self.assertRaises(ValueError):
            rollout(lib, x, 1, 1, "shape", 1)
        z, draws = rollout(lib, 2 * x, 5, 7, "shape", 1, True)
        self.assertEqual(z.shape, (1, 7, 5))
        self.assertEqual([d[1] for d in draws], [5, 2])
        self.assertTrue(all(d[4][0] == 0 for d in draws))
        before = z.copy()
        bars = continuous(z, 2 * x[:, -1, 3])
        np.testing.assert_array_equal(z, before)
        np.testing.assert_array_equal(bars[:, 1:, 0], bars[:, :-1, 3])

    def test_past_only_events_and_constants(self):
        z = np.full((1, LOOK, 5), 100)
        self.assertTrue(np.isfinite(channels(z)).all())
        self.assertFalse(events(z)["run"][0])
        z[0, -3:, 3] = [105, 110, 116]
        z[0, -3:, 1] = [105, 110, 116]
        z[0, -3:, 2] = [100, 105, 110]
        z[0, -3:, 4] = [10, 13, 25]
        self.assertTrue(events(z)["run"][0] and events(z)["surge"][0])
        self.assertEqual(event_codes(z)[0], 5)
        z[0, -1, 3] = 102
        self.assertTrue(events(z)["turn"][0])
        self.assertEqual(event_codes(z)[0], 20)

    def test_strict_search_checks_direction_and_simultaneous_surge_before_ranking(self):
        t = fixture()
        q = np.full((1, LOOK, 5), 100)
        q[0, -3:] = [
            [100, 104, 100, 104, 10],
            [104, 110, 104, 110, 16],
            [110, 117, 110, 117, 28],
        ]
        # The last eligible index in every date's first contract.
        for start in range(0, len(t.day), 76):
            t.raw[start + 9 : start + 33] = q[0]
        lib = Library(t)
        ids, costs, slots = lib.find(q, strict=True)
        self.assertTrue((event_codes(t.past(ids[0])) == 5).all())
        self.assertEqual(len(set(slots[0])), K)
        np.testing.assert_allclose(costs, 0)
        flat = np.full_like(q, 100)
        np.testing.assert_array_equal(lib.find(flat, strict=True)[0], lib.find(flat)[0])
        with self.assertRaises(ValueError):
            lib.find(q, "random", strict=True)
        q[0, -1] = [110, 110, 99, 99, 28]
        with self.assertRaises(TooFewPatterns):
            lib.find(q, strict=True)


class IndexedPlans(unittest.TestCase):
    def test_cross_language_projection(self):
        np.testing.assert_array_equal(
            project(np.arange(176)[None])[0],
            [
                3,
                28,
                78,
                1,
                26,
                76,
                0,
                10,
                20,
                160,
                162,
                164,
                166,
                2,
                12,
                22,
                -10,
                -10,
                -50,
                4,
                8,
                38,
                88,
                2,
            ],
        )

    def test_coarse_index_unique_day_and_exhaustive_fallback(self):
        bank = np.repeat(np.arange(32)[:, None], 24, axis=1).astype("i4")
        days = np.arange(32) // 3
        label = np.repeat([0, 1, 2, 3], 8)
        q = bank[[2, 3, 27]]
        centers = bank[[4, 12, 20, 28]]
        ix, d2 = search(q, bank, days, centers, label)
        brute = distance2(q, bank)
        self.assertTrue((np.diff(d2, axis=1) >= 0).all())
        for r, i, d in zip(brute, ix, d2, strict=True):
            self.assertEqual(len(set(days[i])), K)
            best = sorted((r[days == v].min(), v) for v in np.unique(days))
            np.testing.assert_array_equal(d, [x for x, _ in best[:K]])
            np.testing.assert_array_equal(
                i, [np.flatnonzero((r == x) & (days == v))[0] for x, v in best[:K]]
            )
        a, b = cluster(bank, np.random.default_rng(5))
        np.testing.assert_array_equal(distance2(bank, a).argmin(1), b)

    def test_exact_scores_against_pair_enumeration(self):
        rng = np.random.default_rng(40)
        y = rng.normal(size=(16, 3))
        z = rng.normal(size=(16, K, 3))
        scalar = loss(y, z)
        dif = z[:, :, None] - z[:, None, :]
        expected = abs(z - y[:, None]).mean(1) - 0.5 * abs(dif).mean((1, 2))
        np.testing.assert_allclose(scalar[:, :3], expected)
        target = np.sqrt(((z - y[:, None]) ** 2).mean(-1)).mean(1)
        penalty = 0.5 * np.sqrt((dif * dif).mean(-1)).mean((1, 2))
        np.testing.assert_allclose(exact_energy(y, z), target - penalty)
        same = np.repeat(y[:, None], K, axis=1)
        np.testing.assert_array_equal(loss(y, same), 0)
        np.testing.assert_array_equal(exact_energy(y, same), 0)


if __name__ == "__main__":
    unittest.main()
