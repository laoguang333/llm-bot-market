"""Audit recorded trials through the uninstrumented desk protocol."""

import argparse
import csv
import json
import os
from contextlib import closing
from pathlib import Path

from tools.build_release import windows_build_budget
from tools.trading_world.player import Worker
from tools.trading_world.scenario import BIN, CODES, Scenario


def replay(worker, scene, state, tape, trial, arm):
    send = worker.send
    side = trial["side"]
    start = trial["start"]
    span = arm.get("duration", 1)
    waiting = arm.get("rest", False)
    while state["step"] < start:
        state = send({"op": "advance", "steps": min(1200, start - state["step"])})
    assert state["last"] == trial["screen"]["last"]
    for sample in trial["path"]:
        while state["step"] < start + sample["elapsed"]:
            k = state["step"] - start + 1
            order = None
            if k <= span:
                q = (arm["qty"] * k + span - 1) // span
                left = side * q - state["account"]["position"]
                depth = state["asks" if side > 0 else "bids"]
                if left and depth:
                    order = {
                        "op": "order",
                        "signed": left,
                        "limit": depth[0][0] + side * arm["slip"],
                        "rest": waiting,
                    }
            state = send(
                order
                or {
                    "op": "advance",
                    "steps": 1 if k <= span else sample["elapsed"] - k + 1,
                }
            )
            assert "error" not in state, state.get("error")
        t = state["step"]
        top = sample["top"]
        assert state["last"] == top["last"] and state["baseline"] == int(
            tape[t - 1]["last"]
        ), (scene, t)
        for key, best, qty in [("asks", "ask", "aq"), ("bids", "bid", "bq")]:
            front = (state[key] or [[0, 0]])[0][:2]
            assert front == [top[best], top[qty]], (scene, t, key)
        assert state["account"]["position"] == sample["position"] * side
        assert state["account"]["net"] == sample["net"]
        if (
            sample["elapsed"] == 120
            and waiting
            and state["orders"]
            and state["orders"][-1]["status"] == "open"
        ):
            state = send({"op": "cancel"})
    return len(trial["path"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument(
        "--binary",
        type=Path,
        default=BIN,
        help="Compare an older desk with the same player protocol",
    )
    args = p.parse_args()
    if os.name == "nt":
        windows_build_budget()
    for code in CODES:
        cfg = json.loads((args.folder / f"{code}.json").read_text("utf8"))
        if cfg.get("elastic_refill"):
            raise ValueError("test-only refill arm has no equivalent in the live desk")
        run = cfg["cases"][0]
        job = run["job"]
        scene = Scenario(code, job["seed"], job["volume_clock"], job["execution"])
        assert scene.job(job["audit"]) == job
        prefix = args.folder / f"{code}-{scene.seed}"
        with prefix.with_suffix(".csv").open() as f:
            tape = list(csv.DictReader(f))
        orders = {a["name"]: a for a in cfg["arms"]}
        count = checks = 0
        with (
            closing(Worker(args.binary.resolve(), scene)) as worker,
            prefix.with_suffix(".jsonl").open() as trials,
        ):
            for line in trials:
                trial = json.loads(line)
                if trial["start"] not in run["at"][:2] or trial["arm"] not in {
                    "ioc500",
                    "wide5000",
                    "pace500",
                    "rest500",
                    "pace2000",
                }:
                    continue
                state = worker.send({"op": "reset"} if count else scene.job(True))
                checks += replay(
                    worker, scene, state, tape, trial, orders[trial["arm"]]
                )
                count += 1
        assert count > 0
        print(code, count, "trials", checks, "observations matched", flush=True)


if __name__ == "__main__":
    main()
