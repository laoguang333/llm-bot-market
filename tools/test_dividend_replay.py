"""Validate the shipped offline replay without requiring any private audit logs."""

import json
import unittest
from collections import defaultdict

from .dividend_bottom_context import load
from .dividend_reentry import clock
from .dividend_replay import TARGET, WIDTHS, render


class OfflineReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = TARGET.read_text(encoding="utf8")
        cls.payload = json.loads(
            cls.html.split('<script id="ledger" type="application/json">')[1].split(
                "</script>"
            )[0]
        )
        cls.books = cls.payload["books"]

    def test_embedded(self):
        self.assertNotIn("<script src=", self.html)
        self.assertNotIn("<link rel=", self.html)
        self.assertEqual(self.html, render(self.payload))
        self.assertEqual(len(self.payload["cases"]), 6)
        for case in self.payload["cases"]:
            rows = self.books[case["key"]]
            self.assertEqual(tuple(map(int, rows)), WIDTHS)
            self.assertIn(case["anchor"], {r[0] for r in rows[str(case["width"])]})
            for _, t in case["marks"]:
                self.assertLessEqual(rows["1"][0][0], t)
                self.assertLessEqual(t, rows["5"][-1][0])
        self.assertEqual(self.books["rotation"]["5"][-1][0], clock(440159))

    def test_candles(self):
        for book in self.books.values():
            for width in WIDTHS[1:]:
                grouped = defaultdict(list)
                for r in book["1"]:
                    grouped[(r[0] // width + 1) * width - 1].append(r)
                by_end = {r[0]: r for r in book[str(width)]}
                for end, rows in grouped.items():
                    if end - width + 1 < book["1"][0][0]:
                        continue
                    self.assertEqual(
                        by_end[end][1:6],
                        [
                            rows[0][1],
                            max(r[2] for r in rows),
                            min(r[3] for r in rows),
                            rows[-1][4],
                            sum(r[5] for r in rows),
                        ],
                    )

    def test_published_examples(self):
        lookup = {(k, r[0]): r for k, b in self.books.items() for r in b["5"]}
        for bar in load("context-bars"):
            r = lookup[str(bar["at"]), clock(bar["tick"])]
            self.assertEqual(
                r[1:6], [bar[k] for k in ("open", "high", "low", "close", "volume")]
            )
            for v, k in zip(r[6:], ("dif", "dea", "hist"), strict=True):
                self.assertAlmostEqual(v, bar[k], places=5)
        original = self.books["429344"]["5"]
        for start, stop, volume, area in [
            (429109, 429194, 3422, 74.57),
            (429299, 429334, 982, 8.14),
        ]:
            part = [r for r in original if clock(start) <= r[0] <= clock(stop)]
            self.assertEqual(sum(r[5] for r in part), volume)
            self.assertAlmostEqual(sum(max(0, -r[8]) for r in part), area, places=2)
