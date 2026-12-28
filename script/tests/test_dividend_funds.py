"""Receipt and ranking edge cases for the five-stock fund desks."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from script.dividend.audit.five import FUND_NAMES, check_funds
from script.dividend.replay.funds import performance, replay, session_tape, verify_opening


class FundCup(unittest.TestCase):
    def test_tape_closes_on_open_ticks_and_does_not_fill_empty_sessions(self):
        symbols = [f"S{i + 1}" for i in range(5)]
        result = {
            "stocks": [{"stock": s} for s in symbols],
            "ticks": 9,
            "scale": 10000,
            "trades": 5,
            "earners": 10,
            "settings": {
                "centers": [25] * 5,
                "five": {
                    "regimes": {
                        "duration": [10, 10],
                        "amplitude": 25,
                        "min_move": 1,
                        "min_moving": 1,
                    }
                },
            },
        }
        path = {
            "opening": [1200] * 5,
            "segments": [
                {"start": 0, "end": 10, "from": 25, "to": 45, "stock": i}
                for i in range(5)
            ],
        }
        bars = [
            {
                "start": 0,
                "end": 4,
                "open": 1190,
                "high": 1220,
                "low": 1180,
                "close": 1210,
                "volume": 40,
            },
            {
                "start": 6,
                "end": 9,
                "open": None,
                "high": None,
                "low": None,
                "close": None,
                "volume": 0,
            },
        ]
        sessions = {
            "stocks": symbols,
            "period": 6,
            "closed": 2,
            "bars": [copy.deepcopy(bars) for _ in symbols],
        }
        data = session_tape(result, sessions, path)
        self.assertEqual(data["rows"][0][0], [1190, 1210, 1180, 1220, 40, 31.0])
        self.assertEqual(data["rows"][4][1], [None, None, None, None, 0, 41.0])
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "chart.html"
            replay([{"tape": data}], target)
            page = target.read_text("utf8")
            self.assertIn("Apache ECharts", page)
            self.assertIn("function createFundKline", page)
            self.assertNotIn("<script src=", page)
        for idx, key, value, message in [
            (0, "high", 1200, "invalid daily candle"),
            (1, "open", 1210, "empty candle"),
            (1, "end", 10, "session clock"),
        ]:
            invalid = copy.deepcopy(sessions)
            invalid["bars"][0][idx][key] = value
            with self.assertRaisesRegex(ValueError, message):
                session_tape(result, invalid, path)

    def test_reference_checks_inputs_without_matching_the_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            new, old = Path(tmp) / "new", Path(tmp) / "old"
            for folder in (new, old):
                folder.mkdir()
                summary = {
                    "seed": 100,
                    "ticks": 1000,
                    "threads": 1,
                    "variant": "base",
                    "population": "mixed",
                    "settings": {},
                    "activity": {"settings": {"sessions": {"closed": 20}}},
                    "funds": {"multiple": 30, "rotation": 2, "exit_open_ticks": 200},
                    "trades": 456 if folder == new else 123,
                }
                person = {
                    "id": 0,
                    "group": "public",
                    "initial_cash": 500,
                    "opening_shares": [2] * 5,
                    "rights_open": 3,
                    "policy": {"opening_style": "value"},
                    "cash": 120 if folder == new else 350,
                }
                for name in (
                    "input.toml",
                    "regimes.json",
                    "rights.json",
                    "shifts.json",
                ):
                    (folder / name).write_bytes(b"same")
                (folder / "summary.json").write_text(json.dumps(summary))
                (folder / "accounts.jsonl").write_text(json.dumps(person))
            verify_opening(new, old)
            with self.assertRaisesRegex(ValueError, "distinct"):
                verify_opening(old, old)
            (new / "rights.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "rights"):
                verify_opening(new, old)
            person["opening_shares"][0] += 1
            (new / "accounts.jsonl").write_text(json.dumps(person))
            with self.assertRaisesRegex(ValueError, "accounts"):
                verify_opening(new, old)
            summary["funds"]["rotation"] = 1
            (new / "summary.json").write_text(json.dumps(summary))
            with self.assertRaisesRegex(ValueError, "seats"):
                verify_opening(new, old)

    def test_closed_basket_counts_fees_and_open_inventory_only_once(self):
        def trade(qty, amount):
            return {
                "buy_qty": max(qty, 0),
                "sell_qty": max(-qty, 0),
                "bought": max(amount, 0),
                "sold": max(-amount, 0),
                "maker_qty": 0,
                "vs_funds_qty": 0,
                "fees": abs(qty),
            }

        a = {
            "group": "fund_tide",
            "initial": 3000,
            "marked": 3026,
            "inventory_change": [0, 0],
            "opening_shares": [10, 10],
            "excess": 26,
        }
        receipts = [[trade(2, 200), trade(-2, -200)], [trade(-2, -220), trade(2, 190)]]
        result = performance(a, receipts, [[100, 100], [95, 110], [400, 5]], 50)
        self.assertEqual(result["pnl"], [0, -32, 26])
        self.assertEqual(result["drawdown"], 32)
        self.assertEqual(result["stocks"][-1], [16, 6])
        self.assertEqual(result["position"], [[0, 0], [2, -2], [0, 0]])
        self.assertEqual(result["fees"], 8)
        receipts[1][1]["bought"] += 1
        with self.assertRaisesRegex(ValueError, "unreconciled"):
            performance(a, receipts, [[100, 100], [95, 110], [400, 5]], 50)

    def test_replays_are_standalone_with_optional_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "game.html"
            for games, variable in (
                ([{"seed": 5}], "games"),
                ([{"edition": "new"}, {"edition": "old"}], "rematch"),
                (
                    [
                        {"edition": "new", "public_seed": True},
                        {"edition": "old", "public_seed": True},
                    ],
                    "openSeed",
                ),
            ):
                replay(games, target)
                page = target.read_text("utf8")
                self.assertNotIn("<script src=", page)
                self.assertIn(f"<script>const {variable}=[", page)

    def test_unfinished_position_cannot_win_and_ties_share_first(self):
        names = list(FUND_NAMES)
        people = [
            {
                "group": "public",
                "initial_cash": 500,
                "opening_shares": [2] * 5,
                "policy": {},
            }
        ]
        for i, name in enumerate(names):
            people.append(
                {
                    "group": name,
                    "initial_cash": 15000,
                    "opening_shares": [60] * 5,
                    "eligible": False,
                    "dividends": 0,
                    "passive_dividends": 0,
                    "statement": {"withdrawn": 0, "deposited": 0},
                    "cash_change": 10000 if i == 0 else -10,
                    "residual_abs_shares": int(i == 0),
                    "inventory_change": [-int(i == 0), 0, 0, 0, 0],
                    "bad_debt": 0,
                }
            )
        board = [
            {"group": name, "rank": 1, "complete": True, "score": -10}
            for name in names[1:]
        ]
        board.append({"group": names[0], "complete": False, "score": None})
        summary = {
            "groups": {name: {"liquidations": 0} for name in names},
            "ticks": 6000,
            "funds": {
                "flow_order": names,
                "accounts": people[1:],
                "rotation": 0,
                "multiple": 30,
                "standings": board,
            },
        }
        check_funds(None, summary, people)
        tampered = copy.deepcopy(summary)
        tampered["funds"]["standings"][-1].update(rank=1, complete=True, score=10000)
        with self.assertRaisesRegex(ValueError, "unsettled"):
            check_funds(None, tampered, people)
        people[2]["rights_open"] = 1
        with self.assertRaisesRegex(ValueError, "access"):
            check_funds(None, summary, people)
