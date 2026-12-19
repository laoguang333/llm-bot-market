"""Exercise the comparison harness without a Rust build or any local archives."""

import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import bench
from .batches import dispatch


class BatchTests(unittest.TestCase):
    def test_finished_worker_can_help_another_product(self):
        jobs = [(code, seed) for code in ("p", "v") for seed in range(4)]
        taken = []
        first = threading.Barrier(2, timeout=5)
        helped = threading.Event()

        def batch(items):
            code, seed = next(items)
            taken.append((code, seed))
            if seed == 0:
                first.wait()
            if code == "v":
                if seed == 0:
                    self.assertTrue(helped.wait(5))
                else:
                    helped.set()
            for job in items:
                self.assertEqual(code, job[0])
                taken.append(job)

        dispatch(jobs, 2, batch)
        self.assertTrue(helped.is_set())
        self.assertCountEqual(taken, jobs)

    def test_single_worker_processes_each_product_once_and_surfaces_failures(self):
        jobs = [("p", 1), ("v", 1), ("p", 2), ("v", 2)]
        batches = []
        dispatch(jobs, 1, lambda batch: batches.append(list(batch)))
        self.assertEqual(batches, [[jobs[0], jobs[2]], [jobs[1], jobs[3]]])

        def fail(batch):
            raise RuntimeError("no archive")

        with self.assertRaisesRegex(RuntimeError, "no archive"):
            dispatch(jobs, 2, fail)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.binary = self.root / Path(sys.executable).name
        self.binary.write_bytes(b"fixture")
        self.out = self.root / "report.json"
        self.args = ["--binary", str(self.binary), "--repeat", "1"]
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_report_verifies_exact_scenario_and_protocol_subset(self):
        with patch.object(bench, "measure") as measure:
            measure.return_value = {
                "seconds": {"watch": 0.05, "matrix": 1.3},
                "sha256": {"watch": "first", "matrix": "second"},
                "peak_mib": 100,
            }
            bench.main([*self.args, "--out", str(self.out)])
            args = [*self.args, "--reference", str(self.out), "--suite", "batch"]
            measure.return_value = {
                "seconds": {"matrix": 1.5},
                "sha256": {"matrix": "second"},
                "peak_mib": None,
            }
            bench.main(args)
            with self.assertRaisesRegex(ValueError, "no reference"):
                bench.main([*args, "--seed", "14"])
            for digest in ({"matrix": "different"}, {"other": "first"}):
                measure.return_value["sha256"] = digest
                with self.assertRaisesRegex(ValueError, "output changed"):
                    bench.main(args)

    def test_reuse_compares_its_own_independent_runs_and_alternates_order(self):
        with patch.object(bench, "measure_reuse") as measure:
            measure.return_value = {
                "seconds": {"directions": 2.0},
                "sha256": {"directions": "both sides"},
                "peak_mib": None,
            }
            bench.main(
                [
                    *self.args,
                    "--suite",
                    "reuse",
                    "--repeat",
                    "2",
                    "--out",
                    str(self.out),
                ]
            )
            self.assertEqual(
                [c.kwargs["independent"] for c in measure.call_args_list],
                [True, False, False, True],
            )
            result = json.loads(self.out.read_text(encoding="utf8"))["results"][0]
            self.assertEqual(len(result["runs"]), 4)
            self.assertEqual(set(result["median"]), {"baseline", "candidate"})

    def test_repeated_runs_cannot_disagree(self):
        with patch.object(bench, "measure") as measure:
            measure.side_effect = [
                {"seconds": {"watch": 1}, "sha256": {"watch": value}, "peak_mib": None}
                for value in ("first", "second")
            ]
            with self.assertRaisesRegex(ValueError, "watch"):
                bench.main([*self.args, "--repeat", "2", "--out", str(self.out)])
            self.assertFalse(self.out.exists())
