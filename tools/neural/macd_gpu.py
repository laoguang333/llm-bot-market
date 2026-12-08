"""Compare v5 Rust scalar predictions with CUDA on the same decisions."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from macd_run import MODELS, ROOT, build, job, run, save


def main():
    build()
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    import numpy as np

    with tempfile.TemporaryDirectory(dir=ROOT / "target") as tmp:
        path = Path(tmp)
        exe = path / ("policy.exe" if os.name == "nt" else "policy")
        src = Path(__file__).with_name("macd_cuda.cu").resolve()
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
            cwd=path,
            check=True,
        )
        (d,) = run(
            "v", [job(90601, fixed=True, capture=True, benchmark=True, minutes=345)]
        )
        samples = d["trace"]
        assert len(samples) == 32768
        np.asarray([[r["head"], *r["x"]] for r in samples], dtype="<f4").tofile(
            path / "input.bin"
        )
        rows = subprocess.check_output(
            [exe, MODELS / "v.bin", "input.bin", "result.bin"], cwd=path, text=True
        )
        result = np.fromfile(path / "result.bin", dtype="<f4").reshape(-1, 3)
        ref = np.asarray([r["prob"] for r in samples])
        np.testing.assert_allclose(result, ref, atol=2e-6, rtol=0)
        a = np.array([line.split() for line in rows.splitlines()], float)
        out = {
            "gpu": subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,driver_version",
                    "--format=csv,noheader",
                ],
                text=True,
            ).strip(),
            "seed": 90601,
            "max_error": float(abs(result - ref).max()),
            "batch_reps": 256,
            "cpu_seconds_128": d["policy_seconds_128"],
            "cpu_ns": float(
                1e9 * np.median(d["policy_seconds_128"]) / (128 * len(samples))
            ),
            "gpu_us": {},
        }
        for n in [1, 32, 256, 1024, 4096, 8192, 32768]:
            batch = a[a[:, 0] == n, 1:]
            assert batch.shape == (3, 3)
            resident, roundtrip, graph = np.median(batch, axis=0).tolist()
            out["gpu_us"][n] = {
                "kernel": resident,
                "roundtrip": roundtrip,
                "graph": graph,
                "raw": batch.tolist(),
            }
        print(json.dumps(out))
        save("gpu.json", out)


if __name__ == "__main__":
    main()
