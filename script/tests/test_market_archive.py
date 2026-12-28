"""Archive the test fixture only. Never operate on any real experiment."""

import hashlib
import json
import os
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory

import script.common.market_archive as archive


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.root = self.parent / "runs"
        self.batch = self.root / "old"
        self.batch.mkdir(parents=True)
        self.file = self.batch / "bars.json"
        self.file.write_bytes(b'{"a":0}\n' * 65536)
        self.summary = self.batch / "summary.json"
        self.summary.write_text("{}", encoding="utf8")

    def test_scope(self):
        for name in [
            "",
            ".",
            "..",
            "../other",
            "old/*.json",
            "old/../old",
            "old/.git",
            "old/target",
            "frozen",
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                archive.checked_path(self.root, name)
        inner = self.batch / "partial"
        inner.mkdir()
        (inner / "events.bin").write_bytes(b"!" * 300000)
        (self.batch / "code.exe").write_bytes(b"!" * 300000)
        with self.assertRaises(ValueError):
            list(archive.candidates(self.root, ["old", "old/partial"], 1))
        self.assertEqual(
            [r["path"] for r in archive.candidates(self.root, ["old"], 262144, True)],
            ["old/bars.json"],
        )

    def test_checksum_and_changed_file_protection(self):
        row = next(archive.candidates(self.root, ["old"], 262144))
        sha, n = archive.inspect_file(self.root, row)
        self.assertEqual(sha, hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.assertEqual(n, row["before"])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.inspect_file(self.root, {**row, "sha256": "0" * 64})
        self.file.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Changed"):
            archive.inspect_file(self.root, row)

    def test_manifest_checks(self):
        args = Namespace(
            root=self.root, action="check", manifest=self.parent, out=self.parent / "check", jobs=1
        )
        row = next(archive.candidates(self.root, ["old"], 262144))
        row["sha256"] = archive.inspect_file(self.root, row)[0]
        before = self.parent / "before.jsonl"
        before.write_text((json.dumps(row) + "\n") * 2, encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            archive.run(args)
        before.write_text(json.dumps(row) + "\n", encoding="utf8")
        (self.parent / "complete.json").write_text(
            json.dumps({"action": "pack", "files": 2, "verified": 2}), encoding="utf8"
        )
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            archive.run(args)
        self.assertFalse(args.out.exists())

    @unittest.skipUnless(os.name == "nt", "Windows NTFS only")
    def test_pack_check_restore(self):
        content = self.file.read_bytes()
        modified = self.file.stat().st_mtime_ns
        for action in ["pack", "check", "restore"]:
            args = Namespace(
                root=self.root,
                batches=["old"],
                action=action,
                manifest=self.parent / "pack",
                out=self.parent / action,
                min_bytes=262144,
                completed_only=True,
                jobs=1,
            )
            archive.run(args)
            report = json.loads((args.out / "complete.json").read_bytes())
            self.assertEqual(report["verified"], 1)
            self.assertEqual(self.file.read_bytes(), content)
            self.assertEqual(self.file.stat().st_mtime_ns, modified)
            if action == "pack":
                self.assertLess(report["after"], report["before"])
            elif action == "restore":
                self.assertGreaterEqual(report["after"], len(content))
            with self.assertRaises(FileExistsError):
                archive.run(args)


if __name__ == "__main__":
    unittest.main()
