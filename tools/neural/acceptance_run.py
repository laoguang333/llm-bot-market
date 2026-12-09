"""Run fixed V6 acceptance conditions. Each seed warms once, then forks the book."""

import gzip
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from diverse_run import CODES, PANEL, ROOT, build, job
from retail_run import BIN

OUT = ROOT / "docs/retail-acceptance"
# Prior V6 simulation medians at 20k used only for the population calibration.
PRIOR_VOLUME = {"v": 417.5, "l": 408.5, "pp": 414.0, "p": 347.0, "bu": 428.5}


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", "utf8"
    )


def physical_reference():
    import numpy as np
    from retail_data import SOURCE, TICK, digest, duckdb

    result = {}
    with duckdb.connect(config={"threads": 2}) as db:
        for c in CODES:
            minutes = SOURCE / f"{c}.parquet"
            ticks = TICK / f"{c}.parquet"
            fit = json.loads(
                (ROOT / f"models/retail-v2/{c}.fit.json").read_text("utf8")
            )["data"]
            tick_source = json.loads(
                (ROOT / "docs/neural-futures/summary.json").read_text("utf8")
            )["products"][c]["fit"]["source"]
            assert (
                digest(minutes) == fit["sha256"]
                and digest(ticks) == tick_source["sha256"]
            )
            (calibration,) = db.execute(
                "select median(volume_source) from read_parquet(?) where day between 20260701 and 20260831",
                [str(minutes)],
            ).fetchone()
            val, px = db.execute(
                "select median(volume_source),median(raw_close) from read_parquet(?) where day between 20260901 and 20261030",
                [str(minutes)],
            ).fetchone()
            bid, ask, spread, days, count, coverage = db.execute(
                """select median(BidVolume1) filter(valid),median(AskVolume1) filter(valid),
              median(AskPrice1-BidPrice1) filter(valid),count(distinct day),count(*),avg(valid::integer)
              from (select *, BidVolume1>0 and AskVolume1>0 and AskPrice1>BidPrice1 and BidPrice1>0 as valid from read_parquet(?))""",
                [str(ticks)],
            ).fetchone()
            low, high, matched = db.execute(
                """with a as(select day,sum(volume_source) v from read_parquet(?) group by day),
              b as(select day,max(Volume) v from read_parquet(?) group by day)
              select min(a.v/b.v),max(a.v/b.v),count(*) from a join b using(day)""",
                [str(minutes), str(ticks)],
            ).fetchone()
            assert low == high == 1 and matched == days
            n = int(
                np.clip(
                    round(20000 * calibration / PRIOR_VOLUME[c] / 10000) * 10000,
                    4000,
                    100000,
                )
            )
            doses = [
                max(3000, 1000 * round(30 * calibration * p / 1000)) for p in (0.2, 0.4)
            ]
            result[c] = {
                "calibration_volume": calibration,
                "prior_sim_volume": PRIOR_VOLUME[c],
                "population": n,
                "doses": doses,
                "reference_volume": val,
                "reference_price": px,
                "bid": bid,
                "ask": ask,
                "spread": spread,
                "days": days,
                "ticks": count,
                "two_sided": coverage,
                "minute_hash": fit["sha256"],
                "tick_hash": tick_source["sha256"],
            }
    save("scale.json", result)
    return result


def product(c, scale, folder, seeds):
    import subprocess

    config = json.loads((ROOT / "docs/retail-v5/calibration.json").read_text("utf8"))[c]
    jobs = [
        job(
            seed,
            population=n,
            shift=config["shift"],
            mixed=True,
            allocation="diverse",
            acceptance=scale["doses"],
        )
        for seed in seeds
        for n in [4000, scale["population"]]
    ]
    # Stream one world at a time; its idle, two pulses and 11 strategy accounts
    # all begin with an independent copy of the same warm portfolios and FIFO book.
    with subprocess.Popen(
        [BIN, ROOT / "models/retail-v5", c, ROOT / "models/retail-v3", "macd", PANEL],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        for j in jobs:
            proc.stdin.write(json.dumps(j) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(f"{c}: engine exited {proc.wait()}")
            d = json.loads(line)
            cases = d["cases"]
            assert len(d["rules"]) == 11 and len(cases) == 3
            assert cases[0]["dose"] == 0 and all(len(v["bars"]) == 480 for v in cases)
            for v in cases:
                b = v["bars"]
                assert b[:60] == cases[0]["bars"][:60]
                assert sum(t[9] for t in b) == v["residual"]
                for i in range(3):
                    phase = b[60 + 50 * i : 110 + 50 * i]
                    assert 0 <= sum(row[9] for row in phase[:30]) <= v["dose"]
                    assert all(row[9] == 0 for row in phase[30:])
                assert all(row[9] == 0 for row in b[210:240])
            with gzip.open(
                folder / f"{c}-{j['population']}-{j['seed']}.json.gz",
                "wt",
                encoding="utf8",
            ) as f:
                json.dump(d, f, separators=(",", ":"))
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError(f"{c} simulation failed")
    print(c, len(jobs), flush=True)


if __name__ == "__main__":
    budget = build()
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True)
    scale = physical_reference()
    with ThreadPoolExecutor(min(5, budget)) as pool:
        list(pool.map(lambda c: product(c, scale[c], dest, range(92101, 92113)), CODES))
