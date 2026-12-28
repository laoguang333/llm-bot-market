"""Check the portable S1 overlap study without starting a match or reading local audit logs."""

import csv
import unittest

import numpy as np

from script.dividend.analysis.episodes.s1_centers import (
    BOTH,
    DEST,
    OPEN0,
    ROT,
    TICK_TYPE,
    candidates,
    candles,
    pivots,
    reload_tapes,
    select,
    verify,
)


class Centers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tapes = reload_tapes()
        cls.zones = {z.name: z for z in select(cls.tapes)}
        cls.rows = {(r["zone"], r["phase"]): r for r in verify(cls.tapes)}

    def test_original_clock_and_pivots(self):
        self.assertEqual(self.zones["fall"].band, (2410, 2448))
        self.assertEqual(self.zones["rebound"].band, (2407, 2423))
        self.assertEqual(self.rows["fall", "overlap"]["elapsed"], "150")
        self.assertEqual(self.rows["fall", "overlap"]["volume_inside"], "3404")
        self.assertEqual(self.rows["rebound", "overlap"]["funds"], "1230")
        self.assertEqual(self.rows["rebound", "overlap"]["rotation"], "-1253")

    def test_only_complete_strokes_at_the_right_resolution(self):
        r, b = self.zones["rotation"], self.zones["joint"]
        self.assertEqual((r.width, r.prices, r.band), (5, (2233, 2202, 2247, 2203), (2203, 2233)))
        self.assertEqual((b.width, b.prices, b.band), (1, (2772, 2816, 2798, 2825), (2798, 2816)))
        self.assertFalse(list(candidates(BOTH, self.tapes[BOTH], 5, OPEN0, OPEN0 + 960)))
        self.assertLess(len([p for p in pivots(self.tapes[BOTH], 5) if p[0] > OPEN0]), 4)
        self.assertEqual([v - OPEN0 for v in r.ends], [35, 85, 110, 205])
        self.assertEqual([v - OPEN0 for v in b.ends], [627, 650, 662, 693])

    def test_same_windows_and_actual_volume(self):
        for key, n, inside, vol, post in (
            ("rotation", 170, 3668, 5016, 8705),
            ("joint", 66, 1785, 3151, 2155),
        ):
            a, b = self.rows[key, "overlap"], self.rows[key, "next"]
            self.assertEqual(int(a["elapsed"]), n)
            self.assertEqual(int(b["elapsed"]), n)
            self.assertEqual(int(a["volume_inside"]), inside)
            self.assertEqual((int(a["volume"]), int(b["volume"])), (vol, post))
            for k in ("volume", "active_buy", "active_sell", "funds", "rotation", "volume_inside"):
                self.assertEqual(sum(int(self.rows[key, f"leg{i}"][k]) for i in (1, 2, 3)), int(a[k]))
            old, new = self.rows[key, "to_confirmation"], self.rows[key, "after_confirmation"]
            self.assertGreater(int(old["end"]), int(a["end"]))
            self.assertEqual(int(old["volume"]) > int(new["volume"]), vol > post)
        self.assertEqual(self.rows["rotation", "retests"]["end"], str(OPEN0 + 264))
        self.assertEqual(self.rows["rotation", "same_time_joint"]["volume_inside"], "0")
        self.assertEqual(self.rows["joint", "next"]["low"], "2818")

    def test_net_and_aggressive_trades(self):
        a, b = self.rows["rotation", "overlap"], self.rows["rotation", "next"]
        self.assertEqual([int(r["discount_carry_hit_rotation"]) for r in (a, b)], [381, 1929])
        self.assertEqual([int(r["rotation"]) for r in (a, b)], [1393, 4680])
        a, b = self.rows["joint", "overlap"], self.rows["joint", "next"]
        self.assertEqual(int(a["active_sell"]) - int(b["active_sell"]), 880)
        self.assertEqual((int(a["funds"]), int(b["funds"])), (1076, 1054))
        with (DEST / "center-orders.csv").open(encoding="utf-8") as f:
            records = list(csv.DictReader(f))
        self.assertEqual(
            [(r["aggressor"], int(r["posted"]), int(r["qty"])) for r in records],
            [("buy", 2202, 8), ("sell", 2247, 7)],
        )
        for r in records:
            bar = self.tapes[ROT][self.tapes[ROT]["tick"] == int(r["tick"])][0]
            self.assertEqual(bar["low" if r["side"] == "ask" else "high"], int(r["posted"]))

    def test_candles_keep_empty_time(self):
        a = np.zeros(10, dtype=TICK_TYPE)
        a["tick"] = np.arange(10)
        for k in ("open", "high", "low", "close"):
            a[k][[1, 3]] = [11, 14]
        a["volume"][[1, 3]] = [2, 4]
        out = candles(a, 5)
        self.assertEqual(
            tuple(out[0][k] for k in ("tick", "open", "high", "low", "close", "volume")),
            (4, 11, 14, 11, 14, 6),
        )
        self.assertEqual((out[1]["tick"], out[1]["low"], out[1]["volume"]), (9, 0, 0))


if __name__ == "__main__":
    unittest.main()
