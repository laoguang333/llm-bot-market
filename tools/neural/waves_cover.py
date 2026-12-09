"""Paired diagnostic: delay only over-limit shorts' compulsory purchases during the fifth pause."""

import gzip
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from waves_report import stop
from waves_run import BIN, CODES, DEST, FRESH, PANEL, ROOT, build


def product(code, folder):
    rows = []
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
    ) as engine:
        for seed in FRESH:
            with gzip.open(folder / f"{code}-{seed}.json.gz") as f:
                world = json.load(f)
            base = world["cases"][3]
            params = world["job"] | {"acceptance": {"delay_short_cover": base["dose"]}}
            engine.stdin.write(json.dumps(params) + "\n")
            engine.stdin.flush()
            line = engine.stdout.readline()
            if not line:
                raise RuntimeError(f"{code}/{seed}: no response, exit {engine.wait()}")
            delayed = json.loads(line)
            assert delayed["bars"][:290] == base["bars"][:290]
            assert delayed["episode"][:230] == base["episode"][:230]
            assert delayed["held"] == base["held"] and not any(
                r[9] for r in delayed["bars"][290:]
            )
            assert not any(r[8] for r in delayed["episode"][230:250])
            record = {"seed": seed, "code": code}
            for label, case in [("base", base), ("delay", delayed)]:
                result = stop(np.asarray(case["bars"]), 260)
                record[label] = {h: result[h] for h in ("20", "50", "120", "190")}
                record[label]["forced_in_pause"] = sum(
                    r[8] for r in case["episode"][230:250]
                )
                record[label]["forced_next30"] = sum(
                    r[8] for r in case["episode"][250:280]
                )
            rows.append(record)
            with gzip.open(
                folder / f"cover-{code}-{seed}.json.gz",
                "wt",
                encoding="utf8",
                compresslevel=1,
            ) as f:
                f.write(line)
        engine.stdin.close()
        if engine.wait():
            raise RuntimeError(f"{code} engine exited {engine.returncode}")
    print(code, flush=True)
    return rows


def main(folder):
    budget = build()
    with ThreadPoolExecutor(min(5, budget)) as pool:
        rows = [
            r for group in pool.map(lambda c: product(c, folder), CODES) for r in group
        ]
    sections = {}
    for code in [*CODES, "all"]:
        sample = [r for r in rows if code == "all" or r["code"] == code]
        stats = {}
        for h in ["20", "50", "120", "190"]:
            paired = [
                (r["base"][h]["change_pct"], r["delay"][h]["change_pct"])
                for r in sample
            ]
            x = np.asarray(paired)
            seed_effects = [
                np.mean(
                    [
                        r["delay"][h]["change_pct"] - r["base"][h]["change_pct"]
                        for r in sample
                        if r["seed"] == seed
                    ]
                )
                for seed in FRESH
            ]
            rng = np.random.default_rng(92499)
            interval = np.quantile(
                rng.choice(seed_effects, (4000, len(seed_effects))).mean(1),
                [0.025, 0.975],
            )
            stats[h] = {
                "base_mean_pct": float(x[:, 0].mean()),
                "delay_mean_pct": float(x[:, 1].mean()),
                "lower_with_delay": int((x[:, 1] < x[:, 0]).sum()),
                "effect_pp": float((x[:, 1] - x[:, 0]).mean()),
                "pair_ci": interval.tolist(),
                "base_reverse": sum(r["base"][h]["reverse"] is True for r in sample),
                "delay_reverse": sum(r["delay"][h]["reverse"] is True for r in sample),
                "n": len(sample),
            }
        sections[code] = stats
    (DEST / "cover.json").write_text(
        json.dumps({"groups": sections, "paths": rows}, indent=2, allow_nan=False)
        + "\n",
        "utf8",
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
