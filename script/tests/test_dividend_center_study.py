"""Boundary and ledger tests for the offline V4 center investigation."""

import csv
import unittest

import numpy as np

from script.dividend.experiment.center.study import DEST, SESSION, paths, regime, setups, triples


class CenterTests(unittest.TestCase):
    def test_branch_pairs(self):
        with (DEST / "branches.csv").open(encoding="utf8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 36)
        for stage in (1, 2):
            original = [
                r for r in rows if r["rule"] == "original" and int(r["stage"]) == stage
            ]
            self.assertEqual(len(original), 6)
            self.assertTrue(all(r["dense"] == "1" for r in original))
            for aligned in (True, False):

                def matching(r, stage=stage, aligned=aligned):
                    direction = int(r["side"]) * (-1 if stage == 1 else 1)
                    return r["rule"] == (
                        "no-buy" if (direction == 1) == aligned else "no-sell"
                    )

                group = [r for r in rows if int(r["stage"]) == stage and matching(r)]
                self.assertEqual(len(group), 6)
                self.assertTrue(all(int(r["changed"]) > 0 for r in group))
                self.assertEqual(
                    sum(r["dense"] == "1" for r in group),
                    {1: (6, 2), 2: (6, 5)}[stage][aligned],
                )

    def test_boundary_and_time_windows(self):
        x = np.tile([100, 101, 99, 100, 1], (SESSION + 1, 1))
        r = {"t": 0, "lo": 98, "hi": 102, "low": 90, "high": 110}
        x[1:4, 3] = 111
        x[4, 3] = 110
        x[5:9, 3] = 89
        x[16, 3] = 88
        x[49:57, 3] = 111
        x[-8:, 3] = 110
        z = paths(x, r)
        self.assertEqual(
            (z["first"], z["delay"], z["back"], z["later"]), (-1, 40, 1, -1)
        )
        self.assertEqual((z["revisit"], z["core960"], z["outer960"]), (1, 1, 0))
        x[8, 3] = 90
        self.assertEqual(paths(x, r)["first"], 0)

    def test_regime_only_uses_prior_closes(self):
        x = np.zeros((8, 4), int)
        x[:, 3] = [100, 105, 100, 106, 101, 106, 102, 300]
        levels = {120: (x, np.arange(8), None)}
        self.assertEqual(regime(levels, 7), 0)
        self.assertEqual(regime(levels, 8), 1)
        x[7, 3] = 1
        self.assertEqual(regime(levels, 7), 0)
        self.assertEqual(regime(levels, 8), -1)

    def test_revision_and_timeout(self):
        x = np.tile([100, 110, 90, 100, 1], (100, 1))
        ledger = {k: np.zeros(101) for k in ("active", "rotation")}
        levels = {120: (x, np.arange(100), None)}
        prev = {"a": 10, "b": 15, "c": 20, "d": 25, "t": 26, "side": -1}
        new = {"a": 15, "b": 20, "c": 30, "d": 65, "t": 66, "side": 1, "dense": 1}

        def first():
            return next(setups("S1", x, levels, ledger, [prev, new]))

        self.assertEqual(first()["success"], 1)
        new["t"] = 67
        self.assertEqual(first()["success"], 0)

    def test_mirror_and_first_confirmation(self):
        x = np.tile([100, 101, 99, 100, 1], (300, 1))
        x[:, :4] += np.round(10 * np.sin(np.arange(300) * 0.3)).astype(int)[:, None]
        mirrored = x.copy()
        mirrored[:, :4] = 200 - x[:, [0, 2, 1, 3]]
        rows = list(triples(x))
        self.assertGreater(len(rows), 2)
        for r, m in zip(rows, triples(mirrored), strict=True):
            self.assertEqual(
                (r["t"], r["dense"], r["side"], r["hi"]),
                (m["t"], m["dense"], -m["side"], 200 - m["lo"]),
            )
            self.assertEqual(list(triples(x[: r["t"] + 1]))[-1], r)

    def test_published_windows(self):
        with (DEST / "centers.csv").open(encoding="utf8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2168)
        last = {}
        for r in rows:
            t = int(r["t"])
            self.assertGreaterEqual(t - last.get(r["stock"], 0), 40)
            last[r["stock"]] = t
            self.assertTrue(
                int(r["low"]) <= int(r["lo"]) < int(r["hi"]) <= int(r["high"])
            )
            self.assertGreaterEqual(2 * int(r["hits"]), t - int(r["a"]))
            self.assertEqual(int(r["first"]) == 0, int(r["delay"]) == 0)
        self.assertEqual(sum(r["outer200"] == "0" for r in rows), 1760)
