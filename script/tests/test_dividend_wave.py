"""Checks for the 1080-open-tick matched wave study."""

import base64
import gzip
import json
import unittest
from unittest.mock import patch

import numpy as np

from script.dividend.analysis.macd import Point
from script.dividend.experiment.wave.board import Board, from_prints
from script.dividend.experiment.wave.measure import (
    curve,
    economics,
    marked,
    path,
    shape,
)
from script.dividend.experiment.wave.select import candles, choose, thirds, tick


class WaveTests(unittest.TestCase):
    def test_paired_candle_clock_and_print_order(self):
        # Age 11 is the next open. Same-tick executions retain tape order.
        tape = np.array(
            [
                [1, 980, -4],
                [2, 990, 6],
                [2, 968, 3],
                [10, 980, -1],
                [11, 1002, -7],
                [31, 1010, 9],
            ]
        )
        bars = from_prints(tape, 1069)
        self.assertEqual(
            bars[:, :7].tolist(),
            [
                [1079, 980, 990, 968, 980, 14, 4],
                [1209, 1002, 1002, 1002, 1002, 7, 1],
                [1229, 1010, 1010, 1010, 1010, 9, 1],
            ],
        )
        with self.assertRaisesRegex(ValueError, "misaligned"):
            from_prints(tape, 1068)
        with self.assertRaisesRegex(ValueError, "closed"):
            from_prints(np.array([[1080, 900, 1]]))
        with self.assertRaisesRegex(ValueError, "unordered"):
            from_prints(tape[::-1])

    def test_board_uses_prefix_for_spanning_candles_and_averages(self):
        board = Board()
        # Last natural close is T249. T239 and T249 contribute to MA5.
        ref = np.array([[t, 1000 + t // 10, -1] for t in range(9, 1080, 10)])
        blank = ref[25:67].copy()
        blank[:, 0] -= 249
        a = {"case": [249, 1, 1024], "arm": [0, 0]}
        board.add(3, a, ref, blank, 120)
        self.assertEqual(list(board.chunks), ["3-1"])
        other = blank.copy()
        other[0, 1:] = [980, 7]
        with self.assertRaisesRegex(ValueError, "control candle"):
            board.add(3, a, ref, other, 120)
        a["arm"] = [-1800, 0]
        with self.assertRaisesRegex(ValueError, "unequal traded"):
            board.add(3, a, ref, other[1:], 120)
        board.add(3, a, ref, other, 120)
        packed = board.chunks["3-1-249--1800-0"]
        data = json.loads(gzip.decompress(base64.b64decode(packed)))
        self.assertEqual(
            [c[0] for c in data["60"][:7]], [299, 1024, 1029, 980, 1029, 12, 6]
        )
        self.assertEqual(data["360"][0], [359])  # T719 has not closed yet.
        self.assertEqual(data["10"][0][-1], 669)
        self.assertEqual(
            data["10"][-2][0], 100 * (1021 + 1022 + 1023 + 1024 + 980) // 5
        )
        self.assertIsNotNone(data["10"][-1][0])
        self.assertNotEqual(data["10"][7][0], 0)

    def test_clock_and_empty_intervals(self):
        self.assertEqual(tick(1079), 1079)
        self.assertEqual(tick(1080), 1200)
        raw = np.array([[1079, 987, 2], [1200, 1000, -1], [1209, 1008, 3]])
        x = candles(raw, 2)
        self.assertEqual(x[107].tolist(), [987] * 4 + [2])
        self.assertEqual(x[108].tolist(), [1000, 1008, 1000, 1008, 4])
        self.assertEqual(x[109].tolist(), [1008] * 4 + [0])
        self.assertEqual(marked(raw, 1209), 1006)

    def test_even_progress_and_one_jump(self):
        self.assertTrue(shape(np.arange(13) / 4)["smooth"])
        self.assertFalse(shape(np.array([0] * 12 + [5]))["smooth"])
        self.assertFalse(shape(np.r_[np.arange(11) * 0.1, 0, 4])["smooth"])
        t = np.array([[1, 101, 1], [11, 102, -2], [20, 104, 2]])
        np.testing.assert_allclose(curve(t, 100, 30), [0, 1, 3, 3])

    def test_only_first_confirmation_and_whole_retest_must_hold(self):
        prices = [104, 98, 105, 100, 110, 106, 107]
        pts = [
            Point(i * 4, i * 4, i * 4 + 1, (1 if i % 2 == 0 else -1), p, p)
            for i, p in enumerate(prices)
        ]
        pts[-1] = Point(21, 21, 22, -1, 107, 107)
        stream = [(4, pts[:4]), (5, pts[1:5]), (6, pts[2:6]), (6, pts[3:])]
        x = np.full((30, 4), 106)
        with patch(
            "script.dividend.experiment.wave.select.snapshots", return_value=stream
        ):
            (row,) = thirds(x)
            self.assertEqual(row[:2], (21, "thirdUp"))
            self.assertEqual(row[2]["edge"], 104)
            x[21, 2] = 103
            self.assertEqual(next(iter(thirds(x)))[1], "insideUp")
            x[21, 2] = 99
            self.assertEqual(list(thirds(x)), [])

    def test_same_stock_cannot_overlap_across_a_close(self):
        rows = [
            {"stock": s, "at": t, "kind": "range"}
            for s, t in [(0, 950), (0, 1205), (1, 1205)]
        ]
        self.assertEqual(len(choose(rows, 2, 10, 600)), 2)

    def test_exit_is_excluded_and_inventory_valued(self):
        tape = [
            [1, 1000, 1, 1, 2],
            [120, 1040, 10, 807, 2],
            [121, 1020, 10, 804, 2],
            [240, 1010, -3, 1, 2],
            [420, 900, -8, 807, 2],
        ]
        a = {
            "case": [239, 0, 1000],
            "arm": [100, 500],
            "tape": tape,
            "inventory": 100,
            "net": 2,
            "fees": 18,
            "cash": 7200 - 10400 - 18,
            "orders": [1, 2],
        }
        z, _, t = path(a, 807, 1, 120)
        self.assertAlmostEqual(z["stop"], 4)
        self.assertAlmostEqual(z["native"], 0)
        self.assertEqual(z["funds"], 10)
        self.assertEqual(z["flow"], 7)
        self.assertAlmostEqual(z["early"], 2)
        r = economics(a, t, 807, 1, 120, 1000)
        self.assertAlmostEqual(r["cash"], -32.18)
        self.assertAlmostEqual(r["excess"], -14.18)
        self.assertAlmostEqual(r["absolute"], -114.18)
        self.assertFalse(r["flat"])
        a["fees"] = 0
        with self.assertRaises(ValueError):
            economics(a, t, 807, 1, 120, 1000)

    def test_recovery_is_distinct_from_keeping_the_level(self):
        # A sell wave gives up the whole drop, recovers by +600,
        # then returns above the start by day two.
        a = {
            "case": [239, 0, 1000],
            "tape": [
                [120, 960, -1, 807, 2],
                [121, 1010, 4, 804, 2],
                [601, 970, -4, 1, 2],
                [2161, 1020, 1, 2, 3],
            ],
        }
        z, _, _ = path(a, 807, -1, 2160)
        self.assertEqual(z["reverse1"], 1)
        self.assertEqual(z["half600"], 1)
        self.assertEqual(z["continuous600"], 0)
        self.assertEqual(z["recover600"], 1)
        self.assertEqual(z["half2160"], 0)
        self.assertAlmostEqual(z["late"], -2)
        self.assertAlmostEqual(z["level600"], 3)
