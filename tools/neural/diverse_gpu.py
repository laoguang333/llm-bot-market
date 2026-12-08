"""Benchmark identical whole-panel predictions, including host/device transfers."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from diverse_run import PANEL, ROOT, build, save
from retail_run import BIN


def main(folder):
    build()
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    import numpy as np

    with tempfile.TemporaryDirectory(dir=ROOT / "target") as tmp:
        work = Path(tmp)
        exe = work / ("panel.exe" if os.name == "nt" else "panel")
        src = Path(__file__).with_name("diverse_cuda.cu").resolve()
        subprocess.run(
            [
                "nvcc",
                *(["-Xcompiler", "/wd4819"] if os.name == "nt" else []),
                "-std=c++17",
                "-O3",
                "-arch=native",
                src,
                "-o",
                exe,
            ],
            cwd=work,
            check=True,
        )
        info = json.loads((PANEL / "v.json").read_text("utf8"))
        with np.load(folder / "v.npz") as f:
            start = np.searchsorted(f["day"], 20260701)
            inputs = f["x"][start : start + 512].reshape(-1, 48)
        np.asarray([info["mean"], info["std"]], dtype="<f4").tofile(work / "norm.bin")
        inputs.astype("<f4").tofile(work / "x.bin")
        cpu = json.loads(
            subprocess.check_output(
                [BIN, "panel-bench", PANEL, "v", str(info["unit"]), work / "x.bin"],
                text=True,
            )
        )
        lines = subprocess.check_output(
            [exe, "norm.bin", PANEL / "v.bin", "x.bin", "result.bin"],
            cwd=work,
            text=True,
        )
        gpu = np.fromfile(work / "result.bin", dtype="<f4").reshape(-1, 2)
        reference = np.array(cpu["pred"])
        np.testing.assert_allclose(gpu, reference, atol=2e-5, rtol=0)
        a = np.array([line.split() for line in lines.splitlines()], float)
        timings = {n: a[a[:, 0] == n, 1].tolist() for n in [1, 5, 32, 128, 512]}
        assert all(len(v) == 3 for v in timings.values())
        data = {
            "cpu_us": cpu["cpu_us"],
            "gpu_us": timings,
            "max_error": float(abs(gpu - reference).max()),
            "gpu": subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,driver_version",
                    "--format=csv,noheader",
                ],
                text=True,
            ).strip(),
        }
        save("gpu.json", data)
        print(data, flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
