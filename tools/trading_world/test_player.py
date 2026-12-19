"""Unit tests plus opt-in release validation against the archived 480-minute runs."""

import gzip
import http.client
import itertools
import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import player


class BridgeTests(unittest.TestCase):
    def test_live_presets_match_batch_jobs(self):
        from tools.neural import horizon_run
        from tools.trading_world import scenario

        # The CLI checks file presence. This test never opens the archive.
        book = Path(self.enterContext(TemporaryDirectory()))
        for code in scenario.CODES:
            for suffix in ("json", "sessions.json"):
                (book / f"{code}.{suffix}").touch()
        presets = []

        for mode, execution in itertools.product(scenario.MODES, scenario.EXECUTIONS):
            args = horizon_run.parse(
                [
                    "unused",
                    "--plans",
                    "--cases",
                    str(book),
                    "--warm",
                    "4680",
                    "--arms",
                    "private",
                    "--idle-only",
                    "--policy",
                    "retrieval",
                    *map(str, scenario.flags(scenario.preset(mode, execution))),
                ]
            )
            if execution == "tasks":
                presets.append(args)
            for code in scenario.CODES:
                scene = player.Scenario(code, 111001, mode, execution)
                self.assertEqual(
                    scene.job(), horizon_run.spec(code, "private", scene.seed, 1, args)
                )
                self.assertEqual(scene.job(audit=True), {**scene.job(), "audit": True})

        trials = horizon_run.requested_trials("p", "private", 111001, (1, -1), presets)
        self.assertEqual(
            [(o.volume_clock, j["direction"], j["volume_clock"]) for o, j in trials],
            [(mode, side, mode) for side in (1, -1) for mode in scenario.MODES],
        )

    def test_full_snapshot_wire_response_matches_decoded_json(self):
        worker = player.Worker.__new__(player.Worker)
        desk = player.Desk(None, player.Scenario())
        desk.worker = worker
        desk.version = "sample"
        state = {"account": {"net": -0.5}, "step": 0, "warm": [[1, 2, 1, 2, 80]]}
        wire = json.dumps(state, separators=(",", ":")).encode() + b"\n"
        with patch.object(worker, "_line", return_value=wire):
            status, encoded = desk.handle(raw=True)
            self.assertEqual(status, 200)
            self.assertIs(encoded["state"], wire)
            self.assertEqual(json.loads(player.encode_reply(encoded)), desk.handle()[1])
        for error in (b'{"error":"bad"}\n', b'{"account":{}}\n', b'{"warm":[1,2,3'):
            with (
                self.subTest(error=error),
                patch.object(worker, "_line", return_value=error),
                self.assertRaises(RuntimeError),
            ):
                desk.handle(raw=True)
        self.assertEqual(desk.version, "sample")
        rejected = {"error": "余额不足"}
        self.assertEqual(json.loads(player.encode_reply(rejected)), rejected)

    def test_opening_changes_are_versioned_and_product_scoped(self):
        with patch.object(player, "Worker") as spawn:
            original = player.Scenario()
            initial = spawn.return_value
            initial.snapshot.return_value = b'{"warm":[]}\n'
            desk = player.Desk("lab", original)
            _, start = desk.handle()

            update = {"op": "new", "code": "p", "seed": 2, "mode": "quantile"}
            change = {"version": start["version"], "cmd": update}
            status, result = desk.handle(change)
            self.assertEqual(status, 200)
            self.assertNotEqual(start["version"], result["version"])
            initial.snapshot.assert_called_with(
                {"op": "restart", "seed": 2, "mode": "quantile", "execution": "tasks"}
            )
            self.assertEqual(desk.handle(change)[0], 409)
            self.assertEqual(desk.scenario, player.Scenario("p", 2, "quantile"))
            spawn.assert_called_once_with("lab", original)

            def switch(**values):
                return desk.handle(
                    {"version": result["version"], "cmd": dict(update, **values)}
                )

            with self.assertRaises(ValueError):
                switch(mode="sampled")
            with self.assertRaises(ValueError):
                switch(op="restart")
            initial.snapshot.side_effect = RuntimeError("rejected")
            with self.assertRaises(RuntimeError):
                switch(seed=3)
            replacement = spawn.return_value = unittest.mock.Mock()
            replacement.snapshot.side_effect = RuntimeError("missing data")
            with self.assertRaises(RuntimeError):
                switch(code="v")
            replacement.close.assert_called_once()
            initial.close.assert_not_called()
            self.assertIs(desk.worker, initial)
            self.assertEqual(desk.version, result["version"])
            self.assertEqual(desk.scenario, player.Scenario("p", 2, "quantile"))

            fresh = spawn.return_value = unittest.mock.Mock()
            fresh.snapshot.return_value = b'{"warm":[]}\n'
            self.assertEqual(switch(code="v")[0], 200)
            # Reset failed on the original child. Never cache a live game.
            initial.snapshot.assert_called_with({"op": "reset"})
            initial.close.assert_called_once()
            self.assertIsNone(desk.previous)
            self.assertIs(desk.worker, fresh)
            self.assertEqual(desk.scenario, player.Scenario("v", 2, "quantile"))
            desk.close()
            fresh.close.assert_called_once()

    def test_only_previous_product_is_kept_and_always_restarted(self):
        def worker():
            item = unittest.mock.Mock()
            item.snapshot.return_value = b'{"warm":[]}\n'
            return item

        p, v, l, replacement = (worker() for _ in range(4))
        with patch.object(
            player, "Worker", side_effect=[p, v, l, replacement]
        ) as spawn:
            desk = player.Desk("lab", player.Scenario(), audit=True)
            self.addCleanup(desk.close)
            _, start = desk.handle()

            def change(code, seed=111001, mode="parent"):
                cmd = {"op": "new", "code": code, "seed": seed, "mode": mode}
                self.assertEqual(
                    desk.handle({"version": desk.version, "cmd": cmd})[0], 200
                )

            change("v")
            p.snapshot.assert_called_with({"op": "reset"})
            self.assertEqual(desk.previous, ("p", p))
            change("p", 99, "rolling")
            self.assertIs(desk.worker, p)
            p.snapshot.assert_called_with(
                {"op": "restart", "seed": 99, "mode": "rolling", "execution": "tasks"}
            )
            v.snapshot.assert_called_with({"op": "reset"})
            self.assertEqual(spawn.call_count, 2)
            self.assertEqual(
                desk.handle({"version": start["version"], "cmd": {"op": "reset"}})[0],
                409,
            )
            change("l")
            v.close.assert_called_once()
            p.close.assert_not_called()
            self.assertEqual(desk.previous, ("p", p))

            # A dead idle worker falls back to a fresh copy of its product.
            p.snapshot.side_effect = RuntimeError("process exited")
            change("p")
            p.close.assert_called_once()
            self.assertIs(desk.worker, replacement)
            replacement.snapshot.assert_called_once_with(
                player.Scenario().job(audit=True)
            )
            self.assertEqual(desk.previous, ("l", l))
            desk.close()
            desk.close()
            l.close.assert_called_once()
            replacement.close.assert_called_once()

    def test_zero_percent_is_not_an_omitted_default(self):
        from tools.trading_world import scenario

        flags = scenario.flags(
            scenario.sessions("parent", timed=0, supply=0, display=0)
        )
        for name in ("--timed-pct", "--supply-pct", "--display-pct"):
            self.assertEqual(flags[flags.index(name) + 1], 0)
        self.assertNotIn("--excess-only", flags)

    def test_reject_invalid_scenarios(self):
        for values in [
            {"code": "../p"},
            {"mode": "other"},
            {"execution": "recover"},
            {"execution": None},
            {"seed": True},
            {"seed": 0},
            {"seed": 2**31},
            {"seed": 3.5},
        ]:
            with self.assertRaises(ValueError):
                player.Scenario(**values)

    def test_stale_tab_cannot_place_an_order_twice(self):
        class Worker:
            calls = 0

            def send(self, cmd):
                self.calls += 1
                return {"step": self.calls}

        desk = player.Desk(None, player.Scenario())
        desk.worker = Worker()
        desk.version = "initial"
        body = {
            "version": "initial",
            "cmd": {"op": "order", "signed": 1, "limit": 42, "rest": False},
        }
        self.assertEqual(desk.handle(body)[0], 200)
        self.assertEqual(desk.handle(body)[0], 409)
        self.assertEqual(desk.worker.calls, 1)

    def test_restrict_files_and_origins(self):
        with player.ThreadingHTTPServer((player.HOST, 0), player.Handler) as httpd:
            httpd.desk = player.Desk(None, player.Scenario())
            thread = threading.Thread(target=httpd.serve_forever)
            thread.start()
            try:
                host = f"{player.HOST}:{httpd.server_port}"

                def request(method, path, extra=None):
                    conn = http.client.HTTPConnection(host, timeout=3)
                    try:
                        headers = {
                            "Content-Type": "application/json",
                            "Origin": f"http://{host}",
                        }
                        headers.update(extra or {})
                        conn.request(method, path, body="null", headers=headers)
                        res = conn.getresponse()
                        res.read()
                        return res.status
                    finally:
                        conn.close()

                self.assertEqual(request("GET", "/health"), 200)
                self.assertEqual(
                    request("GET", "/health", {"Host": "example.org"}), 403
                )
                self.assertEqual(request("GET", "/../README.md"), 404)
                self.assertEqual(
                    request("GET", "/api/state", {"Sec-Fetch-Site": "cross-site"}), 403
                )
                self.assertEqual(
                    request("POST", "/api/action", {"Origin": "null"}), 403
                )
                self.assertEqual(
                    request("POST", "/api/action", {"Content-Type": "text/plain"}), 403
                )
                self.assertEqual(request("POST", "/api/action"), 400)
            finally:
                httpd.shutdown()
                thread.join()


def minutes(bars):
    assert len(bars) % 6 == 0
    for index in range(0, len(bars), 6):
        b = bars[index : index + 6]
        yield [
            b[0][0],
            max(row[1] for row in b),
            min(row[2] for row in b),
            b[-1][3],
            sum(row[4] for row in b),
        ]


@unittest.skipUnless(
    os.environ.get("RETAIL_PLAYER_AUDIT"),
    "requires release, local case library and lab runs",
)
class SimulationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name == "nt":
            player.windows_build_budget()

    def test_product_round_trip_cannot_resume_a_traded_market(self):
        desk = player.Desk(player.BIN, player.Scenario(), audit=True)
        self.addCleanup(desk.close)

        def send(cmd):
            status, body = desk.handle({"version": desk.version, "cmd": cmd}, raw=True)
            self.assertEqual(status, 200)
            return body["state"]

        _, first = desk.handle(raw=True)
        initial = first["state"]
        worker = desk.worker
        last = json.loads(initial)["last"]
        clean = send({"op": "advance", "steps": 1199})
        send({"op": "reset"})
        traded = send({"op": "order", "signed": 500, "limit": last + 50, "rest": False})
        self.assertGreater(traded["account"]["position"], 0)
        bid = send({"op": "order", "signed": 50, "limit": last - 60, "rest": True})
        self.assertEqual(bid["orders"][-1]["status"], "open")

        change = {"op": "new", "seed": 111001, "mode": "parent"}
        other = send(dict(change, code="bu"))
        self.assertNotEqual(initial, other)
        self.assertNotEqual(desk.worker, worker)
        self.assertEqual(worker.snapshot({"op": "state"}), initial)
        self.assertEqual(send(dict(change, code="p")), initial)
        self.assertIs(desk.worker, worker)
        self.assertNotEqual(first["version"], desk.version)
        self.assertEqual(send({"op": "advance", "steps": 1199}), clean)

    def test_curve_switch_reuses_only_the_pretrade_market(self):
        desk = player.Desk(player.BIN, player.Scenario(), audit=True)
        self.addCleanup(desk.close)

        def send(op, **kw):
            cmd = {"op": op, **kw}
            status, body = desk.handle({"version": desk.version, "cmd": cmd})
            self.assertEqual(status, 200)
            if op == "new":
                self.assertEqual(body["scenario"]["execution"], kw["execution"])
            return body["state"]

        def switch(execution, code="p"):
            return send(
                "new", code=code, seed=111001, mode="parent", execution=execution
            )

        _, first = desk.handle()
        opened = first["state"]
        base = send("advance", steps=1199)
        self.assertEqual(switch("curve"), opened)
        curve = send("advance", steps=1199)
        self.assertNotEqual(base, curve)
        self.assertEqual(send("reset"), opened)
        hit = send("order", signed=500, limit=opened["last"] + 50, rest=False)
        self.assertGreater(hit["account"]["position"], 0)
        self.assertEqual(send("reset"), opened)
        self.assertEqual(send("advance", steps=1199), curve)
        switch("curve", "bu")
        self.assertEqual(switch("tasks"), opened)
        self.assertEqual(send("advance", steps=1199), base)
        self.assertEqual(switch("curve"), opened)
        self.assertEqual(send("advance", steps=1199), curve)

    def test_shared_openings_match_four_independent_impulse_experiments(self):
        from tools.neural import horizon_run
        from tools.trading_world import scenario

        root = Path(self.enterContext(TemporaryDirectory()))
        modes = ("parent", "quantile")

        def trial(group, mode):
            args = [
                root / group / mode,
                "--plans",
                "--policy",
                "retrieval",
                "--arms",
                "private",
                "--warm",
                scenario.WARM_MINUTES,
                "--workers",
                1,
                "--codes",
                "p",
                "--count",
                1,
                "--seed",
                111001,
                "--idle-only",
                "--audit",
                "--side",
                1,
                -1,
                "--shock",
                500,
                "--cases",
                player.BOOK,
                *scenario.flags(scenario.preset(mode)),
            ]
            return horizon_run.parse(list(map(str, args)))

        horizon_run.launch(
            [trial("shared", mode) for mode in modes], share_directions=True
        )
        for mode in modes:
            horizon_run.launch([trial("independent", mode)])
            shared = root / "shared" / mode
            manifest = json.loads((shared / "run.json").read_bytes())
            self.assertEqual(manifest["jobs"], 2)
            self.assertEqual(manifest["shared_directions"], [1, -1])
            for side in ("+1", "-1"):
                name = f"p-private-111001-{side}.json.gz"
                original = (root / "independent" / mode / name).read_bytes()
                actual = (shared / name).read_bytes()
                self.assertTrue(
                    gzip.decompress(original) == gzip.decompress(actual),
                    f"{mode} {side} does not match its independent impulse experiment",
                )

    def test_against_complete_archives(self):
        for code, mode in [
            ("p", "parent"),
            ("v", "quantile"),
            ("bu", "rolling"),
            ("pp", "parent"),
            ("l", "parent"),
        ]:
            with self.subTest(code=code, mode=mode):
                scene = player.Scenario(code, 111001, mode)
                expected = self.archive(scene)
                worker = player.Worker(player.BIN, scene)
                try:
                    self.simulate(worker.send, scene, expected)
                finally:
                    worker.close()

    def archive(self, scene):
        folder = {
            "parent": "link-parent",
            "rolling": "study-rolling",
            "quantile": "rank-quantile",
        }[scene.mode]
        path = (
            player.BOOK.parent
            / folder
            / f"{scene.code}-private-{scene.seed}-+1.json.gz"
        )
        with gzip.open(path) as f:
            archive = json.load(f)
        self.assertEqual(scene.job(), archive["job"])
        return [row["bar"] for row in archive["idle"]]

    def simulate(self, send, scene, expected):
        start = send(scene.job(audit=True))
        self.assertEqual(len(start["warm"]), 4680 * 6)
        self.assertEqual(start["live"], [])
        self.assertEqual(start["last"], expected[0][0])
        bars = []
        # Include unfinished 10s bars and fractional minute boundaries.
        for steps in [1, 2, 17, 3, 59, 5, 33, 121, 322, 359, 1, 99] + [1197] * 50:
            state = send({"op": "advance", "steps": steps})
            self.assertEqual(state["live"], state["idle"])
            bars[state["bar_from"] :] = state["live"]
            self.assertEqual(len(bars), (state["step"] + 19) // 20)
            if state["step"] == state["end"]:
                break
        self.assertEqual(state["step"], 480 * 120)
        self.assertEqual(list(minutes(bars)), expected)
        self.assertIn("error", send({"op": "advance", "steps": 1}))
        self.assertEqual(send({"op": "reset"}), start)

        def order(signed, limit, rest=False):
            return send({"op": "order", "signed": signed, "limit": limit, "rest": rest})

        # Reject invalid inputs without advancing the world.
        for signed, price in [(0, start["last"]), (10, 0), (10**11, start["last"])]:
            self.assertIn("error", order(signed, price))
        self.assertEqual(start, send({"op": "state"}))
        bid = start["last"] - 60
        placed = order(100, bid, True)
        self.assertEqual(placed["orders"][-1]["status"], "open")
        self.assertIn("error", order(-1, bid))
        canceled = send({"op": "cancel"})
        self.assertEqual(canceled["step"], 1)
        self.assertEqual(canceled["orders"][-1]["status"], "canceled")
        self.assertEqual(canceled["account"]["reserved"], 0)
        send({"op": "reset"})

        action = order(500, start["last"] + 10)
        self.assertGreater(action["account"]["position"], 0)
        self.assertNotEqual(action["live"], action["idle"])
        after = send({"op": "advance", "steps": 1199})
        close = send({"op": "close", "limit": after["last"] - 50})
        self.assertGreaterEqual(close["account"]["position"], 0)
        replay = send({"op": "state"})
        self.assertEqual(list(minutes(replay["idle"][:60])), expected[:10])
        pos = sum(e["signed"] for e in replay["fills"])
        turnover = sum(abs(e["signed"]) for e in replay["fills"])
        value = sum(e["signed"] * e["price"] for e in replay["fills"])
        self.assertEqual(pos, replay["account"]["position"])
        self.assertEqual(
            pos * replay["last"] - value - 0.5 * turnover, replay["account"]["net"]
        )
        self.assertEqual(send({"op": "reset"}), start)
        self.assertEqual(order(500, start["last"] + 10), action)
        if scene == player.Scenario():
            self.check_late_fork(send)
            # The exact three clicks in the quick-start guide.
            send({"op": "reset"})
            opened = order(50, start["asks"][0][0] + 5)
            self.assertEqual(opened["account"]["position"], 50)
            later = send({"op": "advance", "steps": 20})
            flat = send({"op": "close", "limit": later["bids"][0][0] - 5})
            self.assertEqual(flat["account"]["position"], 0)
            self.assertEqual(flat["account"]["fees"], 50)
            self.assertEqual(flat["account"]["net"], -100)

            # A live maker, a partial fill while the trader is absent and an
            # unfinished order at session end must all settle on the same tape.
            send({"op": "reset"})
            entry = order(5000, start["bids"][0][0], True)
            self.assertEqual(entry["orders"][-1]["status"], "open")
            partial = send({"op": "advance", "steps": 119})
            self.assertTrue(any(fill["passive"] for fill in partial["fills"]))
            self.assertGreater(partial["account"]["position"], 0)
            self.assertLess(partial["account"]["position"], 5000)
            canceled = send({"op": "cancel"})
            self.assertEqual(canceled["account"]["reserved"], 0)
            state = canceled
            while state["step"] < state["end"] - 1:
                remaining = state["end"] - 1 - state["step"]
                state = send({"op": "advance", "steps": min(1200, remaining)})
            end = order(-1, state["last"] + 100, True)
            self.assertEqual(end["step"], end["end"])
            self.assertEqual(end["orders"][-1]["status"], "expired")
            self.assertEqual(end["account"]["position"], partial["account"]["position"])
            self.assertEqual(end["account"]["reserved"], 0)

            self.check_switches(send, start)

    def check_switches(self, send, start):
        def restart(seed, mode):
            return send({"op": "restart", "seed": seed, "mode": mode})

        # Invalid restarts cannot consume a tick or erase a live position.
        before = send({"op": "state"})
        for seed, mode in [(0, "parent"), (2**31, "parent"), (1, "sampled"), (1, "x")]:
            self.assertIn("error", restart(seed, mode))
        self.assertTrue(before == send({"op": "state"}))
        del before

        for mode in ("parent", "quantile", "rolling", "parent"):
            with self.subTest(restart=mode):
                scene = player.Scenario(mode=mode)
                self.assertTrue(start == restart(scene.seed, scene.mode))
                bars = []
                for _ in range(48):
                    state = send({"op": "advance", "steps": 1200})
                    self.assertEqual(state["idle"], state["live"])
                    bars[state["bar_from"] :] = state["live"]
                self.assertEqual(list(minutes(bars)), self.archive(scene))

        # A new seed must regenerate all history, even on the same worker.
        changed = player.Scenario(seed=111002, mode="rolling")
        different = restart(changed.seed, changed.mode)
        self.assertTrue(different["warm"] != start["warm"])
        other = player.Worker(player.BIN, changed)
        try:
            self.assertTrue(different == other.send(changed.job(audit=True)))
            for steps in (73, 119, 1200):
                cmd = {"op": "advance", "steps": steps}
                self.assertEqual(send(cmd), other.send(cmd))
            self.assertTrue(different == send({"op": "reset"}))
        finally:
            other.close()

        # A previous seed may now be resident. Change its mode on return.
        self.assertTrue(start == restart(111001, "quantile"))
        send({"op": "order", "signed": 500, "limit": start["last"] + 50, "rest": False})
        self.assertTrue(different == restart(111002, "rolling"))
        self.assertTrue(start == restart(111001, "parent"))
        state = send({"op": "advance", "steps": 1200})
        expected = self.archive(player.Scenario())
        self.assertEqual(list(minutes(state["live"])), expected[:10])
        self.assertEqual(state["account"]["position"], 0)

    def check_late_fork(self, send):
        # Force a first order on either side of ten-second, minute and
        # 30-minute boundaries. Compare every visible control candle with
        # an independently run, entirely untraded path at the same times.
        for split in [1, 19, 20, 73, 119, 120, 121, 3599, 3600, 3601]:
            with self.subTest(split=split):

                def seek(split=split):
                    state = send({"op": "reset"})
                    while state["step"] < split:
                        state = send(
                            {"op": "advance", "steps": min(1200, split - state["step"])}
                        )
                    return state

                before = seek()
                reference = [
                    send({"op": "advance", "steps": count})
                    for count in (1, 7, 119, 244)
                ]
                self.assertEqual(seek(), before)
                first = send(
                    {
                        "op": "order",
                        "signed": 500,
                        "limit": before["last"] + 50,
                        "rest": False,
                    }
                )
                self.assertGreater(first["account"]["traded"], 0)
                path = [first] + [
                    send({"op": "advance", "steps": count}) for count in (7, 119, 244)
                ]
                for live, quiet in zip(path, reference, strict=True):
                    self.assertEqual(live["step"], quiet["step"])
                    self.assertEqual(live["bar_from"], quiet["bar_from"])
                    self.assertEqual(live["baseline"], quiet["last"])
                    self.assertEqual(live["idle"], quiet["live"])
                if split == 73:
                    seek()
                    passive = send(
                        {
                            "op": "order",
                            "signed": 80,
                            "limit": before["last"] - 60,
                            "rest": True,
                        }
                    )
                    self.assertEqual(passive["account"]["traded"], 0)
                    self.assertEqual(passive["idle"], reference[0]["live"])
                    self.assertNotIn("error", send({"op": "cancel"}))
                    self.assertEqual(
                        send({"op": "advance", "steps": 7})["idle"],
                        reference[1]["live"],
                    )


if __name__ == "__main__":
    unittest.main()
