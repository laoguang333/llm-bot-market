"""Motive audit boundaries and paired replay checks."""

import csv
import unittest
from collections import Counter

import numpy as np

from script.dividend.experiment.center.study import DEST
from script.dividend.analysis.liquidity import EVENT, HIT, POST
from script.dividend.experiment.center.motive_cross import cross
from script.dividend.experiment.center.motive_forks import score
from script.dividend.experiment.center.motive_link import history, motive
from script.dividend.experiment.center.motive_models import phase, rolling
from script.dividend.experiment.center.motive_phases import attempt
from script.dividend.experiment.center.motive_trace import METRICS, ROW, aggregate


class MotiveTests(unittest.TestCase):
    def test_tenant_and_switch_clock(self):
        q = np.zeros(5, ROW)
        q["tick"] = [1, 2, 3, 4, 5]
        q["bias"] = [-1, 0, 1, -1, -1]
        q["old"] = [0, 0, 0, 1, -1]
        q["target"] = [100, 200, 300, 400, 500]
        lut = np.zeros((6, 1), int)
        lut[2:] = 1
        a = history(q, 1, 5, 0, 0, lut, -1)
        self.assertEqual(a["center_tick"], "")
        self.assertEqual(a["switch_tick"], 4)
        b = history(q, 3, 5, 0, 0, lut, 1)
        self.assertEqual(b["center_target"], 300)
        self.assertEqual(b["switch_tick"], "")

    def test_failed_first_attempt_stays_failed(self):
        x = np.zeros((45, 4), int)
        x[:, 3] = 105
        x[1:5, 3] = [110, 111, 112, 110]
        x[9:13, 3] = 99
        self.assertEqual(attempt(x, 0, 100, 110), (2, 1, 0))
        self.assertEqual(attempt(x, 5, 100, 110), (9, -1, 1))
        x[:, 3] = 100
        x[38:, 3] = 99
        self.assertIsNone(attempt(x, 0, 100, 110))
        x[37, 3] = 99
        self.assertEqual(attempt(x, 0, 100, 110), (37, -1, 1))

    def test_person_replacement_and_last_only(self):
        self.assertEqual(ROW.itemsize, 52)
        rows = np.zeros(5, ROW)
        rows["tick"] = [0, 1, 2, 3, 5]
        rows["target"] = [60, 80, 120, 0, 160]
        rows["stock"] = [0, 0, 0, 1, 0]
        rows["entry"] = 20
        rows["flags"] = 3
        rows["held"] = rows["base"] = 100
        rows["raw"] = rows["target"]
        lut = np.zeros((6, 1), np.uint16)
        lut[2:] = 1
        data, n = aggregate(rows, lut, 1)
        self.assertEqual(n, 5)
        self.assertEqual(data[0, 0, 0, 0], 2)
        self.assertEqual(data[0, 1, 0, 0], 1)
        self.assertAlmostEqual(data[0, 0, 0, METRICS.index("gap")], 0)
        self.assertAlmostEqual(data[1, 0, 0, METRICS.index("gap")], 0.6)

    def test_rotation_at_entry(self):
        q = np.zeros(1, ROW)[0]
        q["role"] = 1
        q["entry"] = 30
        q["score"] = 40
        q["no_trend"] = 30
        q["held"], q["base"], q["target"] = 20, 100, 150
        self.assertEqual(motive(q, 1), "income_alone")
        q["no_trend"] = 29
        self.assertEqual(motive(q, 1), "needs_trend")
        q["target"] = 90
        self.assertEqual(motive(q, 1), "restore")
        self.assertEqual(motive(q, -1), "other")
        q["held"], q["target"], q["score"] = 150, 60, -45
        self.assertEqual(motive(q, -1), "needs_trend")

    def test_quote_moves_and_interleaving(self):
        events = np.zeros(4, EVENT)
        events["signed"] = [-1, 1, -1, -1]
        events["before"] = [100, 97, 101, 103]
        events["after"] = [101, 98, 103, 104]
        events["kind"] = [HIT, POST, HIT, HIT]
        events["price"][-1] = 103
        events["tick"] = [20, 21, 22, 23]
        self.assertEqual(cross(events, 3, 1, 100)["tick"], 20)
        self.assertEqual(cross(events, 3, 1, 101)["tick"], 22)

    def test_post_observation_cannot_change_inputs(self):
        def features(shock):
            data = []
            for shape in ((6,), (6, 4), (6, len(METRICS))):
                x = np.ones((20, *shape))
                x[10:] = shock
                data.append(rolling(x))
            r = {}
            phase(r, data, 5, 9, -1, "now")
            return r

        self.assertEqual(features(1), features(99))

    def test_breakout_clock_and_side(self):
        bars = np.zeros((64, 5), int)
        c = {"anchor": 0, "j": 1, "side": -1, "low": 100, "upper": 120}
        bars[:4, 3] = 99
        bars[4:, 3] = 101
        bars[44:52, 3] = 98
        z = score("leave", None, c, bars)
        self.assertEqual((z["first"], z["held"], z["final"]), (1, 0, 1))
        bars[3, 3] = 100
        self.assertEqual(score("leave", None, c, bars)["first"], 0)

    def test_published_forks(self):
        baseline = None
        for mode, n in (
            ("turn", 7),
            ("leave", 13),
            ("persist", 3),
            ("peers", 5),
            ("joint", 5),
        ):
            with (DEST / f"motive-{mode}.csv").open(encoding="utf8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 36 * n)
            self.assertEqual(set(Counter(r["at"] for r in rows).values()), {n})
            self.assertEqual(
                set(Counter((r["state"], r["side"]) for r in rows).values()), {6 * n}
            )
            if mode == "leave":
                self.assertTrue(
                    all(r["first"] == "1" for r in rows if r["start"] != "1")
                )
                baseline = [r for r in rows if r["role"] == "base"]
            elif mode != "turn":
                self.assertEqual([r for r in rows if r["role"] == "base"], baseline)

    def test_crossings_are_outside(self):
        for stem, n in [("cross", 704), ("fork-cross", 36)]:
            with (DEST / f"motive-{stem}.csv").open(encoding="utf8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), n)
            for r in rows:
                side, edge = int(r["side"]), int(r["edge"])
                self.assertLessEqual(int(r["move_tick"]), int(r["hit_tick"]))
                self.assertTrue(0 <= int(r["hit_tick"]) - int(r["from_tick"]) < 5)
                self.assertGreater(side * (int(r["price"]) - edge), 0)
                self.assertGreater(side * (int(r["after"]) - edge), 0)
                if int(r["before"]):
                    self.assertLessEqual(side * (int(r["before"]) - edge), 0)

    def test_no_reselection_across_models(self):
        with (DEST / "motive-models.csv").open(encoding="utf8") as f:
            rows = list(csv.DictReader(f))
        with (DEST / "motive-touch-models.csv").open(encoding="utf8") as f:
            rows.extend(csv.DictReader(f))
        for task, n, positive in [
            ("formation", 9464, 5454),
            ("first", 4336, 704),
            ("leave", 4336, 408),
            ("hold", 704, 248),
            ("attempt", 1399, 380),
        ]:
            q = [r for r in rows if r["task"] == task]
            self.assertEqual(len(q), 5)
            self.assertEqual(
                {(int(r["test"]), int(r["positive"])) for r in q}, {(n, positive)}
            )

    def test_first_attempt_counts(self):
        with (DEST / "motive-touch.csv").open(encoding="utf8") as f:
            rows = [r for r in csv.DictReader(f) if r["split"] == "test"]
        for prefix in ("all", "side", "state"):
            group = [r for r in rows if r["group"].startswith(prefix)]
            self.assertEqual(
                [sum(int(r[k]) for r in group) for k in ("n", "success")], [1399, 380]
            )

    def test_breakout_clocks_and_members(self):
        with (DEST / "motive-people.csv").open(encoding="utf8") as f:
            people = list(csv.DictReader(f))
        with (DEST / "motive-cross.csv").open(encoding="utf8") as f:
            hits = list(csv.DictReader(f))
        for a, b in zip(people, hits, strict=True):
            self.assertTrue(all(a[k] == b[k] for k in ("at", "stock", "side", "state")))
            for kind in ("same", "opposite", "flat"):
                self.assertGreaterEqual(
                    int(a[kind + "_shares"]), int(a[kind + "_people"])
                )
            if b["center_tick"]:
                self.assertLessEqual(int(b["center_tick"]), int(b["at"]))
            if b["switch_tick"]:
                self.assertTrue(
                    int(b["at"]) < int(b["switch_tick"]) <= int(b["move_tick"])
                )
                self.assertEqual(b["switch_bias"], b["side"])
