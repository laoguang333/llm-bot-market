"""Index settled dividend-lab games or run a serial batch. No database on the match path."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from script import PROJECT_ROOT

ROOT = PROJECT_ROOT
RUNS = ROOT / "runs" / "dividend-lab"
DEFAULT = ROOT / "target" / "release" / ("dividend-lab.exe" if os.name == "nt" else "dividend-lab")
SKIP = {".git", "target", "vendor", "__pycache__", "node_modules", ".venv"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments(
    run_dir VARCHAR PRIMARY KEY, seed UBIGINT, ticks BIGINT, threads INTEGER,
    accounts INTEGER, trades BIGINT, elapsed DOUBLE, revision VARCHAR, purpose VARCHAR,
    retention VARCHAR, output_level VARCHAR, compression VARCHAR, audit BOOLEAN, record_book BOOLEAN,
    args JSON, input_sha256 VARCHAR, completed_ms BIGINT, summary_sha256 VARCHAR,
    bars_path VARCHAR, book_path VARCHAR
);
CREATE TABLE IF NOT EXISTS projections(
    run_dir VARCHAR PRIMARY KEY, summary_sha256 VARCHAR, revision VARCHAR, purpose VARCHAR,
    bars_path VARCHAR, book_path VARCHAR, book_scope VARCHAR, manifest_path VARCHAR
);
CREATE OR REPLACE VIEW runs AS
    SELECT e.* EXCLUDE(revision,purpose,bars_path,book_path),
        coalesce(e.revision,p.revision) AS revision, coalesce(nullif(e.purpose,''),p.purpose) AS purpose,
        coalesce(e.bars_path,p.bars_path) AS bars_path, coalesce(e.book_path,p.book_path) AS book_path,
        CASE WHEN e.book_path IS NOT NULL THEN 'full' ELSE p.book_scope END AS book_scope,
        p.manifest_path AS projection
    FROM experiments e LEFT JOIN projections p USING(run_dir,summary_sha256)
"""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def connect(db, readonly=False):
    try:
        import duckdb
    except ImportError:
        raise SystemExit("Install DuckDB for the index with python -m pip install duckdb") from None
    if not readonly:
        db.parent.mkdir(parents=True, exist_ok=True)
    budget = max(1, (os.cpu_count() or 1) // 2)
    return duckdb.connect(str(db), read_only=readonly, config={"threads": min(budget, 4)})


def discover(paths):
    """Visit only finished summaries and cache manifests, never read a raw tape here."""
    seen = set()

    def fail(error):
        raise error

    for root in paths:
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Expected a directory, got {root}")
        for folder, dirs, files in os.walk(root, onerror=fail):
            parent = Path(folder)
            dirs[:] = [
                d
                for d in dirs
                if d not in SKIP
                and not (parent / d).is_symlink()
                and not getattr(os.path, "isjunction", lambda _: False)(parent / d)
            ]
            for name in ("summary.json", "projection.json"):
                path = parent / name
                if name in files and path not in seen and not path.is_symlink():
                    seen.add(path)
                    yield path


def read_summary(path):
    raw = path.read_bytes()
    j = json.loads(raw)
    if not isinstance(j, dict) or not all(
        isinstance(j.get(k), int) for k in ("ticks", "seed", "trades")
    ):
        return None  # Historical batch-level reports also use summary.json.
    directory = path.parent
    meta = j.get("storage", {})
    if not meta and (directory / "storage.json").is_file():
        meta = json.loads((directory / "storage.json").read_bytes())
    args = j.get("args", [])

    def artifact(name, required):
        file = directory / name
        if file.is_file():
            return file.as_posix()
        if required:
            raise FileNotFoundError(f"Incomplete run {file}")

    modern = meta.get("level", "legacy") != "legacy"
    bars = artifact("bars.parquet", modern and meta["level"] != "summary")
    book = artifact("book.parquet", modern and meta.get("record_book"))
    scenario = directory / "input.toml"
    return (
        directory.as_posix(),
        j["seed"],
        j["ticks"],
        j.get("threads"),
        j.get("accounts"),
        j["trades"],
        j.get("through_report_seconds", j.get("engine_seconds")),
        meta.get("revision"),
        meta.get("purpose"),
        meta.get("retention"),
        meta.get("level", "legacy"),
        meta.get("compression", "none"),
        meta.get("audit", "--audit" in args or bool(j.get("audited_account_ticks"))),
        meta.get("record_book", "--liquidity-audit" in args or "liquidity_audit" in j),
        json.dumps(args, ensure_ascii=False),
        sha256(scenario) if scenario.is_file() else None,
        meta.get("completed_unix_ms", path.stat().st_mtime_ns // 1_000_000),
        hashlib.sha256(raw).hexdigest(),
        bars,
        book,
    )


def read_projection(path):
    meta = json.loads(path.read_text(encoding="utf8"))
    if meta.get("format") != "dividend-bars-cache-1":
        return None
    root = Path(meta["source"]).resolve(strict=True)
    if sha256(root / "summary.json") != meta["summary_sha256"]:
        raise ValueError(f"Source changed for {path}")
    bars = (path.parent / "bars.parquet").resolve(strict=True)
    book = (path.parent / "book.parquet").resolve(strict=True) if meta.get("book_scope") else None
    return (
        root.as_posix(),
        meta["summary_sha256"],
        meta.get("revision"),
        meta.get("purpose"),
        bars.as_posix(),
        book.as_posix() if book else None,
        meta.get("book_scope"),
        path.as_posix(),
    )


def index(db, paths):
    summaries = []
    caches = []
    skipped = 0
    for path in discover(paths):
        projection = path.name == "projection.json"
        row = read_projection(path) if projection else read_summary(path)
        if row is None:
            skipped += 1
        else:
            (caches if projection else summaries).append(row)
    with connect(db) as con:
        con.execute("BEGIN TRANSACTION")
        con.execute(SCHEMA)
        for table, rows in [("experiments", summaries), ("projections", caches)]:
            if rows:
                # Bind vectors. One prepared UPSERT per historical game makes
                # DuckDB retain thousands of tiny per-transaction updates.
                fields = ",".join("unnest(?)" for _ in rows[0])
                for first in range(0, len(rows), 1024):
                    columns = [list(c) for c in zip(*rows[first : first + 1024], strict=True)]
                    con.execute(f"INSERT OR REPLACE INTO {table} SELECT {fields}", columns)
        for table in ("bars", "book"):
            attach_data(con, table)
        con.execute("COMMIT")
        total = con.execute("SELECT count(*) FROM runs").fetchone()[0]
    print(
        f"Indexed {len(summaries)} games, {len(caches)} caches, skipped {skipped} other reports. {total} games in {db}"
    )
    return total


def attach_data(con, table):
    """Read Parquet directly. No import of event rows or mass decompression into the catalog."""
    if table not in ("bars", "book"):
        raise ValueError(table)
    paths = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT {table}_path FROM runs WHERE {table}_path IS NOT NULL ORDER BY 1"
        ).fetchall()
    ]
    if not paths:
        return

    # Quote path literals for a view definition (DuckDB DDL has no bound parameters).
    def literal(path):
        if any(s in path for s in "*?[]"):
            raise ValueError(f"Glob characters in data path {path}")
        return "'" + path.replace("'", "''") + "'"

    files = ",".join(map(literal, paths))
    con.execute(f"""
        CREATE OR REPLACE VIEW {table} AS
        SELECT r.run_dir, r.seed, r.purpose, r.output_level, r.book_scope, p.* EXCLUDE(filename)
        FROM read_parquet([{files}],filename=true,union_by_name=true,hive_partitioning=false) p
        JOIN runs r ON replace(p.filename,chr(92),'/')=r.{table}_path
    """)


def query(db, sql, limit):
    with connect(db, readonly=True) as con:
        result = con.execute(sql)
        if not result.description:
            return
        writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        writer.writerow([x[0] for x in result.description])
        for row in result.fetchmany(limit):
            writer.writerow(row)


def run_batch(args):
    extra = list(args.game)
    if extra[:1] == ["--"]:
        extra = extra[1:]
    # Keep recorded batch arguments explicit, even when the user accepts the live default.
    selectors = {"--scenario", "--five", "--five-world", "--five-world-v1", "--five-world-v2", "--five-world-legacy"}
    if selectors.isdisjoint(extra):
        extra.insert(0, "--five-world")
    if set(extra) & {
        "--out",
        "--seed",
        "--threads",
        "--purpose",
        "--retention",
        "--output",
        "--compression",
        "--record-book",
        "--audit",
    }:
        raise ValueError("Pass run, storage and audit flags before the -- separator")
    if len(set(args.seeds)) != len(args.seeds) or any(not 0 <= s < 2**64 for s in args.seeds):
        raise ValueError("Seeds must be distinct unsigned 64-bit integers")
    if args.threads < 1 or (os.name == "nt" and args.threads > max(1, (os.cpu_count() or 1) // 2)):
        raise ValueError("Thread count exceeds the available budget")
    if (args.output == "full" or args.record_book) and (
        args.threads != 1 or "--five-world" not in extra
    ):
        raise ValueError("Book recording requires --threads 1 and --five-world")
    exe = args.exe.resolve(strict=True)
    if args.out.exists():
        raise FileExistsError(args.out)
    # Fail early if this Python environment cannot maintain the catalog.
    with connect(args.db) as con:
        con.execute(SCHEMA)
    args.out.mkdir(parents=True, exist_ok=False)
    flags = [
        "--output",
        args.output,
        "--compression",
        args.compression,
        "--purpose",
        args.purpose,
        "--retention",
        args.retention,
        "--threads",
        str(args.threads),
    ]
    if args.audit:
        flags.append("--audit")
    if args.record_book:
        flags.append("--record-book")
    try:
        for seed in args.seeds:
            dest = (args.out / str(seed)).resolve()
            subprocess.run(
                [exe, *extra, *flags, "--seed", str(seed), "--out", dest], cwd=ROOT, check=True
            )
            summary = read_summary(dest / "summary.json")
            if summary is None or summary[1] != seed or summary[10] != args.output:
                raise ValueError(f"Unexpected result for {seed}")
    finally:
        # Completed games remain discoverable if another seed fails. No open
        # DuckDB connection, file lock or SQL transaction while matching.
        index(args.db, [args.out])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=RUNS / "experiments.duckdb")
    sub = p.add_subparsers(dest="action", required=True)
    idx = sub.add_parser("index", help="Add or refresh completed runs without modifying any game")
    idx.add_argument("paths", nargs="*", type=Path, default=[RUNS])
    ls = sub.add_parser("list")
    sql = sub.add_parser("sql", help="Query runs, bars and book")
    sql.add_argument("sql")
    for command in (ls, sql):
        command.add_argument("--limit", type=int, default=30)
    run = sub.add_parser("run", help="Serial batch, one new folder per seed")
    run.add_argument("--exe", type=Path, default=DEFAULT)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--seeds", nargs="+", type=int, required=True)
    run.add_argument(
        "--output", choices=["summary", "market", "research", "full"], default="market"
    )
    run.add_argument("--compression", choices=["zstd", "none"], default="zstd")
    run.add_argument("--audit", action="store_true")
    run.add_argument("--record-book", action="store_true")
    run.add_argument("--threads", type=int, default=1)
    run.add_argument("--purpose", default="")
    run.add_argument("--retention", default="keep")
    run.add_argument("game", nargs=argparse.REMAINDER)
    cache = sub.add_parser("cache", help="Project a legacy bars.json into a new Parquet directory")
    cache.add_argument("source", type=Path)
    cache.add_argument("--out", type=Path, required=True)
    cache.add_argument("--episode", type=Path, help="Optional frozen S1 case with orders.zip")
    args = p.parse_args()
    if getattr(args, "limit", 1) <= 0:
        p.error("--limit must be positive")
    if args.action == "run":
        run_batch(args)
    elif args.action == "index":
        index(args.db, args.paths)
    elif args.action == "cache":
        from script.dividend.market.cache import project
        project(args.source, args.out, args.episode)
        index(args.db, [args.source, args.out])
    else:
        query(
            args.db,
            getattr(
                args,
                "sql",
                "SELECT seed,ticks,trades,output_level,audit,record_book,purpose,run_dir FROM runs ORDER BY completed_ms DESC",
            ),
            args.limit,
        )


if __name__ == "__main__":
    main()
