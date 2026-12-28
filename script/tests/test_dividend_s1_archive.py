"""The S1 kit must still work after runs/ is pruned or the live viewer changes."""

import base64
import csv
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from script import PROJECT_ROOT

KIT = PROJECT_ROOT / "archive" / "dividend-lab-v4-s1-438209"
SPEC = spec_from_file_location("s1_archive", KIT / "reproduce.py")
archive = module_from_spec(SPEC)
SPEC.loader.exec_module(archive)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths, self.ids = set(), set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("href", "src"):
                self.paths.add(value)
            if key == "id":
                self.ids.add(value)


class ArchivedEpisode(unittest.TestCase):
    def test_standalone_check_needs_no_third_party_packages(self):
        with tempfile.TemporaryDirectory() as cwd:
            subprocess.run(
                [sys.executable, "-B", "-I", "-S", "-X", "utf8", KIT / "reproduce.py", "check"],
                check=True,
                cwd=cwd,
                stdout=subprocess.PIPE,
            )
            self.assertEqual(list(Path(cwd).iterdir()), [])

    def test_navigation_and_the_embedded_image(self):
        reader = Links()
        reader.feed((KIT / "index.html").read_text(encoding="utf8"))
        reader.paths.update(
            re.findall(r"\]\(([^)]+)\)", (KIT / "README.md").read_text(encoding="utf8"))
        )
        for ref in reader.paths:
            if ref.startswith("#"):
                self.assertIn(ref[1:], reader.ids)
            else:
                path = (KIT / ref).resolve()
                self.assertTrue(path.is_relative_to(KIT) and path.is_file(), ref)
        html = (KIT / "replay.html").read_text(encoding="utf8")
        data = json.loads(
            html.split('<script id="ledger" type="application/json">')[1].split("</script>")[0]
        )
        self.assertTrue(data["cases"][0]["scene"])
        self.assertEqual(
            base64.b64decode(data["scene"]["image"]), (KIT / "rebound.png").read_bytes()
        )

    def test_single_tick_orders_are_plain_csv(self):
        cmd = [sys.executable, "-B", "-I", "-S", "-X", "utf8", KIT / "reproduce.py", "orders"]
        rows = subprocess.check_output([*cmd, "T438402"], encoding="utf8")
        selected = list(csv.DictReader(rows.splitlines()))
        with (KIT / "data/touches.csv").open(encoding="utf8", newline="") as f:
            known = [r for r in csv.DictReader(f) if r["tick"] == "438402"]
        self.assertEqual(selected, known)
        self.assertEqual(selected[62]["role"], "fund_north")
        self.assertEqual(selected[62]["qty"], "10")
        closed = subprocess.run([*cmd, "437999"], check=False, capture_output=True)
        self.assertNotEqual(closed.returncode, 0)
        self.assertFalse(closed.stdout)

    def test_source_and_sealed_configuration(self):
        draw = json.loads((KIT / "data/draw.json").read_bytes())
        with ZipFile(KIT / "sources.zip") as src:
            for mode in ("official", "audit"):
                self.assertEqual(
                    src.read(f"{mode}/scenarios/dividend-five.toml"),
                    (KIT / "data/dividend-five.toml").read_bytes(),
                )
                for path, expected in {
                    **draw["sha256"],
                    "Cargo.lock": archive.MANIFEST["cargo_lock_sha256"],
                }.items():
                    self.assertEqual(
                        hashlib.sha256(src.read(f"{mode}/{path}")).hexdigest(), expected
                    )
                self.assertIn(f"{mode}/crates/cli/src/bin/dividend-lab.rs", src.namelist())
            self.assertIn("analysis/tools/dividend_s1_episode_plot.py", src.namelist())
            self.assertIn("analysis/tools/dividend_swing.py", src.namelist())
            self.assertNotIn("--liquidity-audit", archive.MANIFEST["args"]["official"])
            self.assertIn("--liquidity-audit", archive.MANIFEST["args"]["audit"])

    def test_five_stock_tape_against_all_s1_ticks(self):
        with np.load(KIT / "five.npz", allow_pickle=False) as f:
            tape = f["bars"]
        self.assertEqual(tape.shape, (5, 96000, 8))
        with (KIT / "data/ticks.csv").open(encoding="utf8", newline="") as f:
            rows = [{k: int(v) for k, v in r.items()} for r in csv.DictReader(f)]
        self.assertEqual(len(rows), 259 * 5)
        for j in range(0, len(rows), 5):
            block = rows[j : j + 5]
            t = block[-1]["tick"]
            self.assertEqual(t % 5, 4)
            pos = (t // 1200 * 960 + t % 1200) // 5
            trades = [r for r in block if r["volume"]]
            self.assertEqual(
                tape[0, pos].tolist(),
                [
                    trades[0]["open"],
                    max(r["high"] for r in trades),
                    min(r["low"] for r in trades),
                    trades[-1]["close"],
                    *(
                        sum(r[k] for r in block)
                        for k in ("volume", "fund_tide", "fund_north", "fund_south")
                    ),
                ],
            )

    def test_run_check_does_not_accept_the_wrong_market(self):
        case = json.loads((KIT / "data/official-summary.json").read_bytes())
        expected = archive.normalized(case)
        case["args"][-1] = "new-folder"
        case["args"][1:5] = case["args"][3:5] + case["args"][1:3]
        case["engine_seconds"] += 5
        case["groups"]["fund_tide"]["over_budget"] += 1
        self.assertEqual(archive.normalized(case), expected)
        case["args"][case["args"].index("--seed") + 1] = "552001"
        self.assertNotEqual(archive.normalized(case), expected)
        case["args"].extend(["--seed", "569999045"])
        with self.assertRaises(ValueError):
            archive.normalized(case)

    def test_old_output_and_nonmatching_binary_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(FileExistsError):
                archive.run("audit", root, None, True)
            with self.assertRaises(ValueError):
                archive.run("audit", root / "new", KIT / "manifest.json", True)
            self.assertEqual(list(root.iterdir()), [])
