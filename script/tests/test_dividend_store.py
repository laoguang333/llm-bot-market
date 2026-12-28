"""Catalog, archival projections and optional release integration checks."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import script.dividend.market.store as store

HAVE_DB = importlib.util.find_spec("duckdb") is not None
HAVE_ARROW = importlib.util.find_spec("pyarrow") is not None
EXE = os.environ.get("DIVIDEND_TEST_EXE")


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "experiments.duckdb"

    def put(self, name, seed=9, **kw):
        dest = self.root / name
        dest.mkdir(parents=True)
        j = {"seed": seed, "ticks": 7, "threads": 1, "trades": 1, "stocks": [{"stock": "S1"}], **kw}
        (dest / "summary.json").write_text(json.dumps(j), encoding="utf8")
        (dest / "input.toml").write_bytes(b"seed=9\n")
        return dest

    def index(self, *paths):
        with contextlib.redirect_stdout(io.StringIO()):
            return store.index(self.db, paths)

    def query(self, sql):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            store.query(self.db, sql, 10)
        return out.getvalue().strip().splitlines()


@unittest.skipUnless(HAVE_DB, "optional DuckDB dependency")
class CatalogTests(Fixture):
    def test_finished_only_duplicates_and_u64(self):
        a = self.put("a", 2**64 - 1)
        self.put("b", audit=True, args=["--audit"])
        (self.root / "partial").mkdir()
        (self.root / "partial/summary.json.partial").write_bytes(b"{}")
        (self.root / "summary.json").write_text('{"batch":"old"}', encoding="utf8")
        self.assertEqual(self.index(self.root, a), 2)
        self.assertEqual(self.index(a), 2)
        self.assertEqual(
            self.query("SELECT seed,audit FROM runs ORDER BY seed")[1:],
            ["9\tTrue", f"{2**64 - 1}\tFalse"],
        )
        self.assertEqual(self.query("SELECT count(*) FROM runs WHERE purpose='book'")[-1], "0")

    def test_missing_market_never_indexed(self):
        path = self.put("missing", storage={"level": "market"})
        with self.assertRaises(FileNotFoundError):
            self.index(path)
        self.assertFalse(self.db.exists())

    @unittest.skipUnless(HAVE_ARROW, "optional PyArrow dependency")
    def test_projection_order_partial_candle_and_source_binding(self):
        from script.dividend.market.cache import project

        source = self.put("局's", population={"role_order": ["rotation"]})
        cache = self.root / "cache's"
        closes = [None, 2299]
        bars = [
            {
                "end": t,
                "open": c,
                "high": c,
                "low": c,
                "close": c,
                "volume": qty,
                "trades": int(bool(qty)),
                "turnover_cents": (c or 0) * qty,
                "net_roles": [qty],
            }
            for t, c, qty in zip([4, 6], closes, [0, 12], strict=True)
        ]
        payload = json.dumps(
            {"bars": [bars], "width": 5, "stocks": ["S1"]}, separators=(",", ":")
        ).encode()
        (source / "bars.json").write_bytes(payload)
        with contextlib.redirect_stdout(io.StringIO()):
            project(source, cache)
        self.assertEqual((source / "bars.json").read_bytes(), payload)
        self.assertEqual(self.index(self.root), 1)
        self.assertEqual(
            self.query("SELECT end_tick,close,net_rotation FROM bars ORDER BY end_tick")[1:],
            ["4\t\t0", "6\t2299\t12"],
        )
        with self.assertRaises(FileExistsError):
            project(source, cache)
        (source / "summary.json").write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.index(self.root)

    @unittest.skipUnless(HAVE_ARROW, "optional PyArrow dependency")
    def test_corrupt_cache_never_published(self):
        from script.dividend.market.cache import project

        source = self.put("run")
        (source / "bars.json").write_bytes(b'{"bars":[[{"end":3}]],"stocks":["S1"],"width":5}')
        with self.assertRaisesRegex(ValueError, "Tick mismatch"):
            project(source, self.root / "copy")
        self.assertFalse((self.root / "copy/projection.json").exists())


@unittest.skipUnless(
    EXE and HAVE_DB and HAVE_ARROW, "set DIVIDEND_TEST_EXE to run release integrations"
)
class ReleaseTests(Fixture):
    def game(self, folder, *extra, ticks=1200, learners=80):
        dest = self.root / folder
        env = os.environ.copy()
        env.pop("DIVIDEND_LAB_OUTPUT", None)
        args = [
            EXE,
            "--five-world",
            "--learners",
            str(learners),
            "--ticks",
            str(ticks),
            "--threads",
            "1",
            "--seed",
            "569999045",
            "--out",
            dest,
            *extra,
        ]
        subprocess.run(args, cwd=store.ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
        self.assertFalse(any(dest.glob("*.partial")))
        return json.loads((dest / "summary.json").read_bytes())

    def assert_economy(self, baseline, trial):
        for name in (
            "accounts",
            "roster",
            "activity",
            "funds",
            "stocks",
            "treasury",
            "seats",
            "outside",
            "settings",
            "population",
            "trades",
            "ticks",
            "sessions",
            "seed",
        ):
            self.assertEqual(baseline.get(name), trial.get(name), name)
        for group, data in baseline["groups"].items():
            for name, value in data.items():
                if name != "over_budget":  # wall clock, deliberately excluded
                    self.assertEqual(value, trial["groups"][group][name], (group, name))

    def test_folded_timing_and_reviews(self):
        summary = self.game("short", "--output", "summary", ticks=9600)
        legacy = self.game("original", "--output", "legacy", ticks=9600)
        self.assertGreater(summary["roster"]["reviews"], 0)
        self.assert_economy(legacy, summary)
        self.assertEqual(
            {p.name for p in (self.root / "short").iterdir()}, {"input.toml", "summary.json"}
        )

    def test_output_modes_and_all_passive_identities(self):
        import pyarrow.parquet as pq

        legacy = self.game("legacy", "--audit", "--liquidity-audit")
        self.assertNotIn("storage", legacy)
        self.assertEqual(
            json.loads((self.root / "legacy/storage.json").read_bytes())["level"], "legacy"
        )
        short = self.game(
            "summary", "--output", "summary", "--record-book", "--compression", "none"
        )
        market = self.game("market")
        audit = self.game("audit", "--audit")
        research = self.game("research", "--output", "research")
        full = self.game("full", "--output", "full", "--audit")
        for run in (short, market, audit, research, full):
            self.assert_economy(legacy, run)
            self.assertTrue(run["storage"]["revision"])
            self.assertEqual(
                run["audited_account_ticks"],
                run["ticks"] * run["accounts"] if run["storage"]["audit"] else 0,
            )
        for folder in ("market", "audit"):
            self.assertEqual(
                {p.name for p in (self.root / folder).iterdir()},
                {"bars.parquet", "input.toml", "summary.json"},
            )
        self.assertEqual(
            {p.name for p in (self.root / "summary").iterdir()},
            {"book.parquet", "input.toml", "summary.json"},
        )
        self.assertTrue((self.root / "research/accounts.jsonl.zst").exists())
        self.assertFalse((self.root / "research/book.parquet").exists())
        self.assertFalse((self.root / "full/learning.csv").exists())
        # The archive includes all research rows even if the costly correctness
        # audit was disabled. Compare the raw UTF-8 output of each stream.
        if sys.version_info >= (3, 14):
            from compression import zstd

            for sidecar in (self.root / "research").glob("*.zst"):
                with zstd.open(sidecar, "rb") as source:
                    self.assertEqual(
                        source.read(),
                        (self.root / "legacy" / sidecar.stem).read_bytes(),
                        sidecar.name,
                    )
        self.assertEqual(
            (self.root / "market/bars.parquet").read_bytes(),
            (self.root / "audit/bars.parquet").read_bytes(),
        )
        data = json.loads((self.root / "legacy/bars.json").read_bytes())
        rows = pq.read_table(self.root / "market/bars.parquet", use_threads=False).to_pylist()
        it = iter(rows)
        for stock, series in zip(data["stocks"], data["bars"], strict=True):
            for old in series:
                row = next(it)
                self.assertEqual((row["stock"], row["end_tick"]), (stock, old["end"]))
                for k in ("open", "high", "low", "close", "trades", "volume", "turnover_cents"):
                    self.assertEqual(row[k], old[k])
                for name, q in zip(
                    market["population"]["role_order"], old["net_roles"], strict=True
                ):
                    self.assertEqual(row["net_" + name], q)
                for name, q in zip(
                    market["funds"]["flow_order"], old.get("net_funds", [0] * 3), strict=True
                ):
                    self.assertEqual(row["net_" + name], q)
        self.assertIsNone(next(it, None))
        for folder, codec in [("full", "ZSTD"), ("summary", "UNCOMPRESSED")]:
            book = pq.ParquetFile(self.root / folder / "book.parquet")
            self.assertEqual(book.metadata.row_group(0).column(1).compression, codec)
            rows = iter(book.read(use_threads=False).to_pylist())
            for stock in data["stocks"]:
                makers = struct.iter_unpack(
                    "<I", (self.root / "legacy" / f"makers-{stock}.bin").read_bytes()
                )
                events = struct.iter_unpack(
                    "<IIqIIII", (self.root / "legacy" / f"events-{stock}.bin").read_bytes()
                )
                for seq, (t, a, signed, p, before, after, tag) in enumerate(events):
                    row = next(rows)
                    actual = tuple(
                        row[k]
                        for k in (
                            "stock",
                            "seq",
                            "tick",
                            "actor",
                            "resting_side",
                            "qty",
                            "price",
                            "best_before",
                            "best_after",
                            "age",
                            "event",
                            "maker",
                        )
                    )
                    expected = (
                        stock,
                        seq,
                        t,
                        a,
                        "bid" if signed > 0 else "ask",
                        abs(signed),
                        p,
                        before,
                        after,
                        tag & 0xFFFFFF,
                        ("post", "cancel", "pull", "hit")[tag >> 24],
                        next(makers)[0] if tag >> 24 == 3 else None,
                    )
                    if actual != expected:
                        self.fail(f"{actual!r} != {expected!r}")
                self.assertIsNone(next(makers, None))
            self.assertIsNone(next(rows, None))
        self.assertEqual(self.index(self.root), 6)
        self.assertEqual(
            self.query("SELECT count(DISTINCT run_dir),sum(trades) FROM bars")[-1],
            f"4\t{4 * legacy['trades']}",
        )
        self.assertEqual(
            self.query("SELECT count(*) FROM book WHERE event='hit'")[-1], str(2 * legacy["trades"])
        )

    def test_independent_forecasts_and_legacy_override(self):
        run = self.game("intent", "--fund-intent", "--output", "research", "--balances")
        self.assertEqual(run["audited_account_ticks"], 0)
        self.assertTrue((self.root / "intent/fund_forecasts.json.zst").is_file())
        self.assertFalse((self.root / "intent/fund_days.json").exists())
        raw = self.game("plain", "--output", "research", "--compression", "none", "--fund-intent")
        self.assert_economy(run, raw)
        self.assertTrue((self.root / "plain/fund_forecasts.json").is_file())
        self.assertFalse(any((self.root / "plain").glob("*.zst")))

    def test_batch_new_directory_and_real_query(self):
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "script.dividend.market.store",
            "--db",
            self.db,
            "run",
            "--exe",
            EXE,
            "--out",
            self.root / "batch",
            "--seeds",
            "101",
            "102",
            "--purpose",
            "小周期样本",
            "--record-book",
            "--",
            "--learners",
            "80",
            "--ticks",
            "1200",
        ]
        subprocess.run(cmd, check=True, cwd=store.ROOT, stdout=subprocess.DEVNULL)
        self.assertTrue((self.root / "batch" / "101" / "book.parquet").is_file())
        self.assertEqual(
            self.query("SELECT DISTINCT seed FROM bars WHERE purpose='小周期样本' ORDER BY seed")[
                1:
            ],
            ["101", "102"],
        )
        second = subprocess.run(
            cmd, cwd=store.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False
        )
        self.assertNotEqual(second.returncode, 0)
        self.assertIn(b"FileExistsError", second.stderr)

    def test_mistakes_fail_before_run(self):
        for flags in [
            ["--output", "bad"],
            ["--output", "summary", "--balances"],
            ["--output", "full", "--threads", "2"],
            ["--compression", "bad"],
        ]:
            dest = self.root / "reject"
            p = subprocess.run(
                [EXE, "--five-world", "--out", dest, *flags],
                cwd=store.ROOT,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
