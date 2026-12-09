"""Matched third-wave distributions and post-stop retail counterfactuals."""

import gzip
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from waves_run import BIN, CODES, OUT, PANEL, ROOT, build, job

SEEDS = [*range(92401, 92405), *range(92501, 92513), *range(92601, 92609)]
REGIMES = ["base", "responsive", "profit", "combined", "late_profit", "pure_profit"]


def variants(seed):
    return range(len(REGIMES) if seed >= 92601 else 2)


DEST = ROOT / "docs/retail-distribution"


def verify(data, old):
    q = data["job"]["acceptance"]["distribution"]["dose"]
    prefix = data["prefix"]
    assert len(prefix) == len(data["idle_prefix"]) == 160
    assert data["idle_prefix"][:60] == prefix[:60]
    assert not any(b[9] for b in data["idle_prefix"])
    initial = sum(b[9] for b in prefix)
    rules = ["hold", "push", "sell", "passive", "mixed", "heavy"]
    assert [a["rule"] for a in data["cases"]] == rules
    for a in [data["idle"], *data["cases"]]:
        bs = a["bars"]
        assert len(bs) == 30 and a["held"] == sum(b[9] for b in bs) + (
            0 if a is data["idle"] else initial
        )
        assert all(
            0 <= f[14] <= min(f[8], f[9]) and max(f[8], f[9]) <= f[1] <= f[0]
            for arm in (a, a["normal"], a["defer"], a["early"])
            for f in arm["flow"]
        )
        assert all(
            0 <= abs(b[9]) <= b[4]
            and b[2] <= min(b[0], b[3]) <= max(b[0], b[3]) <= b[1]
            for b in bs
        )
        buy_cap, sell_cap = {
            "hold": (0, 0),
            "push": (q, 0),
            "sell": (0, q // 2),
            "passive": (q // 2, q),
            "mixed": (q // 2, q),
            "heavy": (q // 2, 2 * q),
        }[a["rule"]]
        assert sum(max(0, b[9]) for b in bs) <= buy_cap
        assert sum(max(0, -b[9]) for b in bs) <= sell_cap
        for arm in ("normal", "defer"):
            assert len(a[arm]["bars"]) == len(a[arm]["flow"]) == 120
            assert a[arm]["bars"][0][0] == bs[-1][3]
            assert all(
                b[9] == 0 and b[2] <= min(b[0], b[3]) <= max(b[0], b[3]) <= b[1]
                for b in a[arm]["bars"]
            )
        assert len(a["early"]["bars"]) == 20 and all(
            b[9] == 0 for b in a["early"]["bars"]
        )
        assert a["early"]["bars"][0][0] == bs[-1][3]
        if a["rule"] == "passive":
            assert sum(f[11] for f in a["flow"]) == sum(max(-b[9], 0) for b in bs)
        else:
            assert all(f[11] == 0 for f in a["flow"])
    if old:
        assert prefix == old["cases"][1]["bars"][:160]
        assert (
            data["cases"][1]["bars"] + data["cases"][1]["normal"]["bars"]
            == old["cases"][1]["bars"][160:310]
        )
        assert (
            data["idle_prefix"] + data["idle"]["bars"] + data["idle"]["normal"]["bars"]
            == old["cases"][0]["bars"][:310]
        )


def product(code, folder, late_only=False):
    scale = json.loads((OUT / "scale.json").read_text("utf8"))[code]
    shift = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[
        code
    ]["shift"]
    args = [
        BIN,
        ROOT / "models/retail-v5",
        code,
        ROOT / "models/retail-v3",
        "macd",
        PANEL,
    ]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as proc:
        for seed in SEEDS:
            for variant in variants(seed):
                if late_only and variant < 4:
                    continue
                spec = {
                    "dose": scale["doses"][0],
                    "responsive": variant in (1, 3),
                    "bank_gains": variant >= 2,
                    "gains_from_third": variant == 4,
                    "pure_exit_delay": variant == 5,
                }
                j = job(
                    seed,
                    population=scale["population"],
                    mixed=True,
                    allocation="diverse",
                    shift=shift,
                    acceptance={"distribution": spec},
                )
                proc.stdin.write(json.dumps(j) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"{code} {seed} {variant}: {proc.wait()}")
                d = json.loads(line)
                old_path = ROOT / "runs/retail-waves-1" / f"{code}-{seed}.json.gz"
                old = None
                if variant == 0 and old_path.exists():
                    with gzip.open(old_path) as f:
                        old = json.load(f)
                verify(d, old)
                if variant in (4, 5):
                    compare = 0 if variant == 4 else 2
                    with gzip.open(
                        folder / f"{code}-{seed}-{compare}.json.gz"
                    ) as source:
                        original = json.load(source)
                    assert d["prefix"] == original["prefix"]
                    assert d["idle_prefix"] == original["idle_prefix"]
                    if variant == 5:
                        for a, b in zip(d["cases"], original["cases"], strict=True):
                            assert a["bars"] == b["bars"] and a["normal"] == b["normal"]
                with gzip.open(
                    folder / f"{code}-{seed}-{variant}.json.gz",
                    "wt",
                    encoding="utf8",
                    compresslevel=1,
                ) as f:
                    f.write(line)
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError(f"{code} engine exited {proc.returncode}")
    print(code, flush=True)


if __name__ == "__main__":
    budget = build()
    folder = Path(sys.argv[1])
    late_only = sys.argv[2:] == ["--late-only"]
    folder.mkdir(parents=True, exist_ok=late_only)
    with ThreadPoolExecutor(min(5, budget)) as pool:
        list(pool.map(lambda c: product(c, folder, late_only), CODES))
