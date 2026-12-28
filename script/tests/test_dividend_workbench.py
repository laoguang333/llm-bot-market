"""Clock boundaries, isolated replay and offline five-stock payloads."""

import argparse
import base64
import csv
import gzip
import importlib.util
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from script import PROJECT_ROOT
from script.dividend.analysis.periods import (
    DEFAULT_PERIODS,
    Calendar,
    candles,
    macd,
    series,
)
from script.dividend.market import history, store
from script.dividend.replay import workbench as board

LIVE = Calendar(1200, 1080)
ARCHIVE = Calendar(1200, 960)
HAVE_DB = importlib.util.find_spec("duckdb") is not None
EXE = os.environ.get("DIVIDEND_TEST_EXE")


def options(*argv):
    parser = argparse.ArgumentParser()
    board.add_arguments(parser)
    return parser.parse_args(argv)


def candle(t, px, volume=1):
    return [t, px, px + 1, px - 1, px, volume, 1, -volume, volume, 0, 0]


def config(page):
    return json.loads(
        page.split('<script id="config" type="application/json">')[1].split(
            "</script>"
        )[0]
    )


def unpack(page, run=0, stock=0):
    packed = page.split(f'id="data-{run}-{stock}">')[1].split("</script>")[0]
    return json.loads(gzip.decompress(base64.b64decode(packed)))


class PeriodTests(unittest.TestCase):
    def test_calendar_is_per_run_and_bars_do_not_cross_a_break(self):
        source = [candle(t, t + 1) for t in range(4, 2400, 5)]
        self.assertEqual(DEFAULT_PERIODS, (10, 60, 360))
        result = series(source, LIVE, 2399)
        self.assertEqual([len(v) for v in result.values()], [216, 36, 6])
        self.assertEqual(list(result[360][:, 0]), [359, 719, 1079, 1559, 1919, 2279])
        self.assertEqual(result[360][:, 5].tolist(), [72] * 6)
        old = candles(source, ARCHIVE, 360, 2399)
        self.assertEqual(old[:, 0].tolist(), [359, 719, 959, 1559, 1919, 2159])
        self.assertEqual(old[:, 5].tolist(), [72, 72, 48] * 2)
        self.assertEqual(old[3, 1], 1205)
        self.assertEqual(LIVE.shift(1079, 1), 1200)
        self.assertEqual(ARCHIVE.shift(1200, -1), 959)
        self.assertEqual(LIVE.last_open(1123), 1079)

    def test_continuous_activity_and_custom_session_alignment(self):
        settings = {"mode": "fixed"}
        meta = {"activity": {"settings": settings}}
        clock = Calendar.from_summary(meta)
        self.assertEqual(clock, Calendar(0, 0))
        rows = [candle(t, 100) for t in range(4, 1800, 5)]
        self.assertEqual(
            series(rows, clock, 1799)[360][:, 0].tolist(), [359, 719, 1079, 1439, 1799]
        )
        settings.update(mode="clustered", sessions={"period": 900, "closed": 90})
        custom = Calendar.from_summary(meta)
        self.assertEqual(custom, Calendar(900, 810))
        self.assertEqual(
            series(rows, custom, 1799)[360][:, 0].tolist(),
            [359, 719, 809, 1259, 1619, 1709],
        )

    def test_sparse_tape_and_incomplete_run(self):
        rows = [
            candle(4, 900, 0),
            candle(9, 102),
            candle(19, 90, 0),
            candle(24, 202, 7),
            candle(29, 199),
            candle(34, 137),
            candle(36, 5000),
        ]
        got = candles(rows, LIVE, 10, 36)
        self.assertEqual(
            got.tolist(), [candle(9, 102), [29, 202, 203, 198, 199, 8, 2, -8, 8, 0, 0]]
        )
        self.assertEqual(candles(rows, LIVE, 5, 36)[-1, 0], 34)
        self.assertFalse(len(candles(rows, LIVE, 60, 58)))
        self.assertFalse(len(candles([], LIVE, 360, 900)))
        self.assertEqual(candles(rows, LIVE, 60, 59)[0, 4], 137)
        with self.assertRaises(ValueError):
            candles(rows, LIVE, 3, 59)
        with self.assertRaises(ValueError):
            Calendar.from_summary({})

    def test_indicator_prefix_not_viewport(self):
        rows = np.array([candle(i * 10 + 9, 801 + i * i) for i in range(70)])
        packed = board.pack_series(rows, 609)
        self.assertEqual(packed["prior"], rows[59, 4])
        self.assertEqual(packed["skipped"], 60)
        point = packed["rows"][0]
        for i, preset in enumerate(board.MACD_PRESETS):
            signals = macd(rows[:61, 4], *preset)
            np.testing.assert_allclose(
                point[11 + 3 * i : 14 + 3 * i], [x[-1] for x in signals], atol=1e-6
            )
        self.assertEqual(point[17:19], [rows[56:61, 4].mean(), rows[41:61, 4].mean()])
        self.assertEqual(board.pack_series(rows[:61], 609)["rows"][0], point)
        self.assertEqual(board.pack_series(rows[:0], 0)["rows"], [])

    def test_two_v4_lows_have_different_owners(self):
        path = PROJECT_ROOT / "archive/dividend-lab-v4-s1-438209/data/ticks.csv"
        with path.open(encoding="utf-8-sig") as f:
            cols = (
                "tick",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "rotation",
                "fund_tide",
                "fund_north",
                "fund_south",
            )
            rows = [
                [int(r[c]) for c in cols]
                for r in csv.DictReader(f)
                if 438300 <= int(r["tick"]) <= 438419
            ]
        bars = candles(
            np.insert(np.array(rows), 6, 0, axis=1), Calendar(1200, 960, 1), 60, 438419
        )
        self.assertEqual(
            bars[:, [0, 3, 5, 7]].tolist(),
            [[438359, 2397, 3182, 929], [438419, 2397, 2976, -512]],
        )
        self.assertEqual(bars[:, 8:].sum(axis=1).tolist(), [27, 601])
        self.assertEqual(len(candles(rows, Calendar(1200, 960, 1), 60, 438402)), 1)

    def test_role_at_fill_not_final_role(self):
        people = {8: [(0, 0, "rotation"), (170, 1, "trend")]}
        self.assertEqual(history.identity(people, 8, 169), (8, 0, "rotation"))
        self.assertEqual(history.identity(people, 8, 170), (8, 1, "trend"))
        self.assertEqual(history.identity(people, 9, 170), (9, None, None))

    def test_roster_entries_cross_compressed_block_boundaries(self):
        raw = b'{"events":[{"tick":0,"kind":"stop"},{"tick":7,"account":9,"group":"trend","generation":1,"kind":"entry","statement":{"fees":0}},{"tick":32,"account":9,"group":"carry","generation":2,"kind":"entry"}]}'
        for width in (1, 2, 17, 73, 130, 1024):
            with io.BytesIO(raw) as f:
                self.assertEqual(
                    list(history.entries(f, width)),
                    [(7, 9, 1, "trend"), (32, 9, 2, "carry")],
                )


@unittest.skipUnless(HAVE_DB, "optional DuckDB dependency")
class BoardTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def make_run(self, folder, seed=2**64 - 1):
        import duckdb

        path = self.root / folder
        path.mkdir()
        meta = {
            "activity": {"settings": {"sessions": {"period": 1200, "closed": 120}}},
            "stocks": [{"stock": "S1", "trades": 2, "close": 9999}],
            "seed": seed,
            "ticks": 1200,
            "trades": 2,
            "threads": 1,
            "accounts": 3,
            "storage": {
                "bar_ticks": 5,
                "level": "market",
                "record_book": True,
                "purpose": "</script>局",
            },
        }
        (path / "summary.json").write_text(json.dumps(meta), encoding="utf8")
        with duckdb.connect(config={"threads": 1}) as con:
            con.sql("""SELECT * FROM (VALUES ('S1',4,100,100,100,100,3,1,-3),
                ('S1',19,9999,9999,9999,9999,6,1,6))
                t(stock,end_tick,open,high,low,close,volume,trades,net_rotation)""").write_parquet(
                str(path / "bars.parquet")
            )
            con.sql("""SELECT * FROM (VALUES ('S1',1,3,'hit',100,3,'bid',1,2,100,99),
                ('S1',2,16,'hit',9999,6,'ask',1,2,9999,0))
                t(stock,seq,tick,event,price,qty,resting_side,actor,maker,best_before,best_after)""").write_parquet(
                str(path / "book.parquet")
            )
        return path

    def test_cut_really_removes_future_and_index_is_read_only(self):
        import duckdb

        path = self.make_run("a")
        db = self.root / "i.duckdb"
        with self.assertRaises(FileNotFoundError):
            history.indexed(db)
        self.assertFalse(db.exists())
        store.index(db, [path])
        src = history.indexed(db)
        self.assertEqual(src.root, path)
        with duckdb.connect(config={"threads": 1}) as con:
            rows = src.periods(con, "S1", through=9)
            self.assertEqual(list(rows), [10, 60, 360])
            self.assertEqual(rows[10][0, 7:].tolist(), [-3, None, None, None])
        page = board.render([src], options("--through", "9"))
        cfg = config(page)
        self.assertEqual(cfg["periods"], [10, 60, 360])
        self.assertEqual(cfg["runs"][0]["seed"], str(2**64 - 1))
        self.assertTrue(cfg["runs"][0]["cut"])
        payload = unpack(page)
        self.assertEqual(list(payload["book"]["events"]), ["3"])
        self.assertEqual(payload["book"]["events"]["3"][0][3], -3)
        self.assertIsNone(payload["series"]["1"]["rows"][0][7])
        self.assertEqual(
            payload["series"]["10"]["rows"][0][:11],
            [9, 100, 100, 100, 100, 3, 1, -3, None, None, None],
        )
        self.assertFalse(payload["series"]["60"]["rows"])
        self.assertNotIn("9999", json.dumps(payload))
        self.assertNotIn("<script src=", page)
        self.assertNotIn("<link rel=", page)
        self.assertNotIn("%%CONFIG%%", page)
        full = board.render([src], options("--at", "9", "--book-ticks", "0"))
        self.assertIsNone(unpack(full)["book"])
        self.assertEqual(len(unpack(full)["series"]["10"]["rows"]), 2)
        self.assertNotIn("</script>局", full)
        self.assertEqual(config(full)["runs"][0]["name"], "</script>局")
        self.assertEqual(history.indexed(db, 2**64 - 1).fingerprint, src.fingerprint)
        store.index(db, [self.make_run("b")])
        with self.assertRaisesRegex(ValueError, "多局"):
            history.indexed(db, 2**64 - 1)

    def test_no_overwrite_and_no_navigation_into_break(self):
        src = history.Source.read(self.make_run("a") / "summary.json")
        with self.assertRaises(ValueError):
            board.dataset(src, options("--at", "1080"))
        out = self.root / "note.html"
        out.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            board.export(options(str(src.root), "--html", str(out)))
        self.assertEqual(out.read_bytes(), b"keep")

    def test_entry_point_is_local_but_time_cut_applies_to_all_runs(self):
        sources = [history.Source.read(self.make_run(name)) for name in ("a", "b")]
        sources[1].clock = ARCHIVE
        page = board.render(sources, options("--at", "1079"))
        self.assertEqual([g["at"] for g in config(page)["runs"]], [1079, 959])
        page = board.render(sources, options("--at", "9", "--through", "15"))
        self.assertEqual([g["last"] for g in config(page)["runs"]], [15, 15])
        self.assertEqual([g["at"] for g in config(page)["runs"]], [9, 15])
        self.assertTrue(all(g["cut"] for g in config(page)["runs"]))
        self.assertEqual(list(unpack(page, 1)["book"]["events"]), ["3"])

    @unittest.skipUnless(EXE, "release simulation")
    def test_three_record_levels_produce_the_same_five_price_histories(self):
        sources = []
        for level in ("market", "full", "summary"):
            folder = self.root / level
            cmd = [
                EXE,
                "--learners",
                "80",
                "--ticks",
                "2400",
                "--seed",
                "569999045",
                "--threads",
                "1",
                "--out",
                str(folder),
                "--output",
                level,
            ]
            if level == "summary":
                cmd.append("--record-book")
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, cwd=PROJECT_ROOT)
            sources.append(history.Source.read(folder))
        page = board.render(sources, options())
        for stock in range(5):
            simple, complete, book = (unpack(page, k, stock) for k in range(3))
            self.assertIsNone(simple["book"])
            self.assertTrue(complete["book"]["roles"])
            self.assertFalse(book["book"]["roles"])
            self.assertEqual(
                [x[0] for x in simple["series"]["360"]["rows"]],
                [359, 719, 1079, 1559, 1919, 2279],
            )
            for width in ("10", "60", "360", "1080", "5"):
                original = simple["series"][width]
                self.assertEqual(original, complete["series"][width])
                rebuilt = candles(
                    [r[:11] for r in complete["series"]["1"]["rows"]],
                    Calendar(1200, 1080, 1),
                    int(width),
                    2399,
                )
                self.assertEqual(rebuilt.tolist(), [r[:11] for r in original["rows"]])
                for x, y in zip(
                    original["rows"], book["series"][width]["rows"], strict=True
                ):
                    self.assertEqual(x[:7] + x[8:], y[:7] + y[8:])
        self.assertTrue(all(s.summary["audited_account_ticks"] == 0 for s in sources))
        clipped = board.dataset(
            sources[2], options("--at", "1201", "--book-ticks", "5")
        )
        self.assertEqual((clipped["first"], clipped["last"]), (1078, 1202))
