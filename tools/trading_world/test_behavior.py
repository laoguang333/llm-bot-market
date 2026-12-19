"""Behavioral policies, release identity and paired settlement checks."""

import contextlib
import io
import json
import os
import unittest

from . import player
from .behavior import main as study
from .behavior import probe_slots
from .behavior.replay import cycles
from .behavior.report import compare
from .behavior.stats import interval
from .bench import saved_signatures, worker
from .scenario import BIN, OPERATORS, Scenario


class RoleTests(unittest.TestCase):
    def test_existing_scenes_stay_identical_and_roles_are_strict(self):
        scene = Scenario()
        self.assertEqual(scene.opening(), scene.job())
        a = Scenario(crowd=True, operator="nudge")
        self.assertEqual(
            a.opening(True),
            {"job": scene.job(True), "roles": {"operator": "nudge", "crowd": True}},
        )
        for kw in [
            {"crowd": 1},
            {"crowd": "no"},
            {"operator": None},
            {"operator": "phase"},
        ]:
            with self.assertRaises(ValueError):
                Scenario(**kw)
        report = {
            "results": [
                {
                    "scene": {"code": "p", "seed": 111001, "mode": "parent"},
                    "sha256": "old",
                }
            ]
        }
        self.assertEqual(saved_signatures(report, scene), "old")
        with self.assertRaises(ValueError):
            saved_signatures(report, a)

    def test_clock_pairs_have_equal_coverage_and_room_to_exit(self):
        at = probe_slots(12, [50, 0, 50, 15])
        self.assertEqual(len(at), 36)
        self.assertEqual([t % 120 for t in at], [0, 30, 100] * 12)
        self.assertLessEqual(max(at) + 240, 480 * 120)
        self.assertEqual(probe_slots(0, [0]), [])
        self.assertLessEqual(max(probe_slots(2, [59], 5)) + 240, 600)
        with self.assertRaises(ValueError):
            probe_slots(10, [0, 5], 5)

    def test_unusable_study_combinations_stop_before_building(self):
        for args in (
            "--probe-count 1 --probes-only --trace",
            "--probe-count 1 --probes-only --pairs 1",
            "--probe-lots 100",
            "--probe-count 1 --probe-lots 501",
            "--probe-count 1 --anchor close",
            "--probe-count 1 --probes-only --alignment --handover",
            "--operators ambush ambush",
            "--operators clock",
            "--anchor shifted --pairs 1",
        ):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exit_code:
                    study(["--out", "target/unusable-behavior-request", *args.split()])
                self.assertEqual(exit_code.exception.code, 2)

    def test_intervals_keep_whole_seeds_and_realized_only(self):
        # A single seed must always contribute all of its observations.
        self.assertEqual(interval([(1, 3), (1, 11), (2, None)]), [7, 7])
        self.assertEqual(interval([]), [None, None])
        missing = {"net_flat": None, "flow10": [[0, 0]] * 7}
        row = {"pairs": [{"held": 1, "quiet": missing, "test": missing}]}
        self.assertEqual(compare([(1, row)]), {"n": 1, "flat": 0})

    def test_short_and_long_rounds_include_exit_fees(self):
        fills = [
            {"at": i + 1, "price": price, "signed": n, "passive": True}
            for i, (price, n) in enumerate(
                [(100, -3), (96, 2), (105, 1), (100, 4), (97, -4), (110, 1)]
            )
        ]
        row = {"trace": {"fills": fills}, "account": {"position": 1}}
        completed = list(cycles(row))
        self.assertEqual([(r["net"], r["fees"]) for r in completed], [(0, 3), (-16, 4)])
        row["account"]["position"] = 0
        with self.assertRaises(ValueError):
            list(cycles(row))


def roundtrips(fills):
    net = pos = 0
    for f in fills:
        if pos == 0:
            start = f["at"]
        signed = f["signed"]
        pos += signed
        net -= signed * f["price"] + 0.5 * abs(signed)
        if pos == 0:
            yield start, f["at"], net
            net = 0


@unittest.skipUnless(
    os.environ.get("RETAIL_PLAYER_AUDIT"), "requires release and the local archive"
)
class BehaviorReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name == "nt":
            player.windows_build_budget()

    def test_desk_restrictions_reset_and_full_control(self):
        scene = Scenario(execution="curve", crowd=True, operator="ambush")
        desk = player.Desk(BIN, scene, audit=True)
        self.addCleanup(desk.close)

        def action(op, status=200, **kw):
            code, body = desk.handle({"cmd": {"op": op, **kw}, "version": desk.version})
            self.assertEqual(code, status)
            return body.get("state")

        _, initial = desk.handle()
        version = desk.version
        self.assertNotIn("crowd", initial["state"])
        action("order", 422, signed=3, limit=initial["state"]["last"], rest=False)
        action("cancel", 422)
        action("close", 422, limit=initial["state"]["last"])
        self.assertEqual(version, desk.version)
        first = action("advance", steps=1199)
        self.assertNotIn("crowd", first)
        self.assertEqual(action("reset"), initial["state"])
        self.assertEqual(action("advance", steps=1199), first)
        action("finish")
        full = desk.handle()[1]["state"]
        self.assertEqual(full["step"], full["end"])
        self.assertEqual(full["account"]["position"], 0)
        self.assertGreater(full["bot"]["rounds"], 0)
        self.assertEqual(full["bot"]["closed_net"], full["account"]["net"])
        action("reset")
        replay = action("finish")
        for key in ("orders", "fills", "live", "idle", "bot", "account", "crowd"):
            self.assertEqual(full[key], replay[key], key)

        def switch(crowd, operator="manual"):
            return action(
                "new",
                code=scene.code,
                seed=scene.seed,
                mode=scene.mode,
                execution=scene.execution,
                crowd=crowd,
                operator=operator,
            )

        manual = switch(True)
        self.assertNotIn("bot", manual)
        self.assertNotIn("crowd", manual)
        self.assertEqual(manual["bids"], initial["state"]["bids"])
        control = action("finish")
        self.assertEqual(full["idle"], control["live"])
        self.assertEqual(full["crowd"]["idle"], control["crowd"]["live"])
        action("reset")
        action("order", signed=1, limit=manual["last"] - 50, rest=True)
        action("finish", 422)
        action("cancel")
        action("finish")
        vanilla = switch(False)
        self.assertNotIn("bot", vanilla)
        self.assertNotEqual(vanilla["bids"], manual["bids"])
        self.assertNotIn("crowd", action("finish"))
        self.assertEqual(switch(True, "ambush"), initial["state"])

    def test_alignment_recomputes_the_actual_quote_rule_without_leaking_futures(self):
        scene = Scenario(code="l", execution="curve", seed=350001)
        req = {
            "job": scene.job(True),
            "minutes": 480,
            "operators": [],
            "crowds": [True],
            "alignment": True,
            "probe_lots": 101,
            "probes": probe_slots(2, [0, 5, 20, 50, 55]),
        }
        with worker(BIN, "behavior", scene) as (_, send):
            result = json.loads(send(req)[0])
        # Each rebuilt aligned reference is compared in Rust to the
        # unmodified live engine on the very same partial minute.
        self.assertEqual(len(result["effects"]), 60)
        self.assertEqual(result["probe_lots"], 101)
        self.assertFalse(result["rows"])
        for mode in ("aligned", "shifted", "staggered"):
            (natural,) = [n for n in result["natural"] if n["quote"] == mode]
            self.assertEqual(len(natural["bins"]), 120)
            self.assertTrue(all(x["slots"] == 456 for x in natural["bins"]))
        groups = {}
        for e in result["effects"]:
            a = e["shock"]
            self.assertEqual(e["idle"]["side"], 0)
            self.assertEqual(e["idle"]["entered"], 0)
            self.assertLessEqual(a["entered"], 101)
            self.assertEqual(
                a["net_flat"] is not None, a["entered"] > 0 and a["residual"] == 0
            )
            group = groups.setdefault((e["at"], a["side"]), {})
            group[e["quote"]] = (e["mid"], e["start"])
        self.assertEqual(len(groups), 20)
        for g in groups.values():
            self.assertEqual(len(g), 3)
            self.assertEqual(len(set(g.values())), 1)

    def test_account_evidence_and_paired_control_match_the_unsplit_round(self):
        scene = Scenario(code="l", execution="curve", seed=310001)
        cfg = {
            "job": scene.job(True),
            "minutes": 90,
            "operators": OPERATORS,
            "crowds": [True],
            "pairs": 3,
            "trace": True,
            "probes": [17 * 120, 17 * 120 + 100],
        }
        with worker(BIN, "behavior", scene) as (_, request):
            data = json.loads(request(cfg)[0])
            aligned = json.loads(
                request(dict(cfg, pairs=0, anchor="aligned", probes=[]))[0]
            )
        for r, mirror in zip(data["rows"], aligned["rows"], strict=True):
            self.assertEqual(dict(r, pairs=[]), mirror)
        self.assertEqual(len(data["effects"]), 12)
        self.assertEqual(data["probe_lots"], 500)
        self.assertEqual(len(data["rows"]), len(OPERATORS))
        for row in data["rows"]:
            style = row["roles"]["operator"]
            examples = row["behavior"]["examples"]
            self.assertTrue(examples)
            for e in examples:
                self.assertEqual(e["after"], e["before"] + e["filled"])
                self.assertLessEqual(abs(e["filled"]), abs(e["order"]))
                self.assertGreater(e["lag"], 0)
                if e["reason"] == "chase":
                    self.assertEqual(e["before"], 0)
                    self.assertGreater(e["filled"] * e["swing"], 0)
                elif e["reason"] in {"margin", "bank", "stop", "rotate"}:
                    self.assertLess(e["filled"] * e["before"], 0)
                    self.assertLessEqual(abs(e["filled"]), abs(e["before"]))
                    if e["reason"] == "margin":
                        self.assertGreater(abs(e["before"]), e["cap"])
                    if e["reason"] == "stop":
                        self.assertLess(e["gain"], 0)
                    if e["reason"] == "bank":
                        self.assertGreater(e["gain"], 0)
            if style == "manual":
                self.assertIsNone(row["net_flat"])
                continue
            trace = row["trace"]
            cycles = list(roundtrips(trace["fills"]))
            self.assertEqual(len(cycles), row["status"]["rounds"])
            self.assertEqual(sum(x[2] for x in cycles), row["status"]["closed_net"])
            self.assertEqual(
                sum(abs(f["signed"]) for f in trace["fills"]) * 0.5,
                row["account"]["fees"],
            )
            if style in ("wait", "ambush"):
                self.assertTrue(row["pairs"])
            for pair in row["pairs"]:
                t = pair["step"]
                _, end, net = next(r for r in cycles if r[0] <= t < r[1])
                quiet = pair["quiet"]
                self.assertEqual(quiet["added"], 0)
                self.assertEqual(t + quiet["elapsed"], end)
                self.assertEqual(quiet["net_flat"], net)
                self.assertEqual(pair["test"]["residual"], 0)
        # Freshly loading the desk must yield exactly the offline live and
        # no-player paths including the time of the first order.
        regular = next(r for r in data["rows"] if r["roles"]["operator"] == "ambush")
        with worker(BIN, "player", scene) as (_, request):
            request({"job": scene.job(True), "roles": regular["roles"]})
            request({"op": "advance", "steps": 1199})
            state = json.loads(request({"op": "advance", "steps": 1137})[0])
            state = json.loads(request({"op": "state"})[0])
        cut = state["step"]
        self.assertEqual(
            state["fills"], [f for f in regular["trace"]["fills"] if f["at"] <= cut]
        )
        self.assertEqual(
            state["live"][: cut // 20], regular["trace"]["bars"][: cut // 20]
        )
        self.assertEqual(
            state["idle"][: cut // 20], data["rows"][0]["trace"]["bars"][: cut // 20]
        )
