"""Multi-scale background, matched interventions and finite-capital round trips."""

import argparse
import gzip
import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import BIN, CODES, OUT, ROOT
from retail_run import windows_build_budget

try:
    from orjson import loads
except ImportError:
    from json import loads

ARMS = ["short", "multi", "retail", "maker", "private"]
RETRIEVAL = ("retrieval", "retrieval_random")
EXECUTIONS = ("original", "capped", "recover", "eager", "tasks")
SCALE = json.loads((OUT / "scale.json").read_text("utf8"))


def spec(code, arm, seed, side, args):
    s = SCALE[code]
    # One quarter of the old population, rounded to an integral cohort. Do
    # not subtract a test trader's future volume from its counterparties.
    retail = (
        0
        if arm in ("short", "multi")
        else 4000 * max(1, round(s["population"] / 16000))
    )
    size = s["doses"][args.dose - 1]
    return {
        "seed": seed,
        "short": arm == "short",
        "retail": retail,
        "makers": 2 if arm in ("maker", "private") else 0,
        "private": arm == "private",
        "background_bps": round(10000 * (1 - retail / s["population"])),
        "direction": side,
        "dose": size,
        "capital": round(size * 5 * 1000 * args.funding),
        "warm": args.warm,
        "audit": args.audit,
        "idle_only": args.idle_only,
        **({"frontload": True} if args.frontload else {}),
        **({"policy": args.policy} if getattr(args, "policy", None) else {}),
        **({"plan_detail": True} if getattr(args, "plan_detail", False) else {}),
        **(
            {"timed_pct": args.timed_pct}
            if getattr(args, "timed_pct", None) is not None
            else {}
        ),
        **({"execution": args.execution} if getattr(args, "execution", None) else {}),
        **(
            {"clock_weights": args.clock_weights}
            if getattr(args, "clock_weights", None)
            else {}
        ),
        **(
            {"volume_clock": args.volume_clock}
            if getattr(args, "volume_clock", None)
            else {}
        ),
        **({"rephase": True} if getattr(args, "rephase", False) else {}),
        **({"burst_pct": args.burst_pct} if getattr(args, "burst_pct", None) else {}),
        **({"excess_only": True} if getattr(args, "excess_only", False) else {}),
        **(
            {"deadline_ticks": args.deadline_ticks}
            if getattr(args, "deadline_ticks", None)
            else {}
        ),
        **(
            {"supply_pct": args.supply_pct}
            if getattr(args, "supply_pct", None) is not None
            else {}
        ),
        **(
            {"display_pct": args.display_pct}
            if getattr(args, "display_pct", None) is not None
            else {}
        ),
        **({"history": args.history} if getattr(args, "history", None) else {}),
        **({"coupling": args.coupling} if getattr(args, "coupling", None) else {}),
        **({"shock": args.shock} if getattr(args, "shock", None) else {}),
        **(
            {"participation": args.participation}
            if getattr(args, "participation", None)
            else {}
        ),
        **(
            {"retail_activity": True} if getattr(args, "retail_activity", False) else {}
        ),
        **(
            {"activity_response": args.activity_response}
            if getattr(args, "activity_response", None)
            else {}
        ),
        **({"paired": True} if getattr(args, "paired", False) else {}),
        **(
            {"quote_floor": args.quote_floor}
            if getattr(args, "quote_floor", None) is not None
            else {}
        ),
        **(
            {"live_quotes": args.live_quotes}
            if getattr(args, "live_quotes", None) is not None
            else {}
        ),
    }


def verify(w):
    j = w["job"]
    if j.get("paired"):
        assert j["idle_only"]
        base = {k: v for k, v in j.items() if k != "paired"}
        for key in ("reference", "matched"):
            verify({"job": base, "idle": w[key]})
        for a, b in zip(w["reference"], w["matched"], strict=True):
            r, s = a["plans"], b["plans"]
            assert r["signals"] == s["signals"]
            for x, y in zip(r["starts"], s["starts"], strict=True):
                assert x[:2] == y[:2] and x[3:7] == y[3:7]
            if j.get("plan_detail") and j["audit"]:
                assert r["ladder"]["cases"] == s["ladder"]["cases"]
    if j.get("plan_detail") and j["audit"]:
        from ladder_replay import audit_branches

        audit_branches(w)
    idle = w["idle"]
    assert len(idle) == 480 and all(r["whale"] == 0 for r in idle)
    if j.get("shock"):
        burst = w["shock"]
        assert len(burst) == 120 and idle[:60] == burst[:60]
        assert all(not r["flow"][6] for i, r in enumerate(burst) if i != 60)
        assert (
            0
            <= burst[60]["whale"] * j["direction"]
            == burst[60]["flow"][6]
            <= j["shock"]
        )
        # All four decisions were already made before the intervention.
        for section in ("starts", "signals"):
            assert idle[60]["plans"][section][:4] == burst[60]["plans"][section][:4]
        if j.get("plan_detail"):
            for section in ("cases", "schedules"):
                assert (
                    idle[60]["plans"]["ladder"][section][:4]
                    == burst[60]["plans"]["ladder"][section][:4]
                )
    branches = (
        ["idle"]
        if j["idle_only"]
        else ["idle", "live", "frozen", "relative", "even", "adaptive"]
    )
    if j.get("shock"):
        branches.append("shock")
    expected = {"idle": 480, "even": 480, "adaptive": 480, "shock": 120}
    for key in branches:
        finite = key in ("even", "adaptive")
        data = w[key]["bars"] if finite else w[key]
        assert len(data) == expected.get(key, 310)
        assert data[:60] == idle[:60]
        for t, r in enumerate(data):
            o, h, l, c, v = r["bar"]
            assert l > 0 and l <= min(o, c) <= max(o, c) <= h and v == sum(r["flow"])
            assert 0 <= r["quotes"] <= 120
            # A funded bot can open and be liquidated within the same minute.
            # Unlike the signed inventory change, turnover then counts both sides.
            gross, net = r["flow"][6], abs(r["whale"])
            assert sum(r["counterpart"]) == gross
            assert gross >= net and (gross - net) % 2 == 0
            assert finite or gross == net
            assert r["scalper_sides"] >= r["counterpart"][1]
            if j["makers"] == 0:
                assert r["scalper_sides"] == r["scalper_pos"] == r["scalper_mark"] == 0
            assert t == 0 or o == data[t - 1]["bar"][3]
            if key in ("frozen", "relative"):
                assert r["requested"] == idle[t]["requested"]
            if key in ("live", "frozen", "relative"):
                assert j["direction"] * r["whale"] >= 0
                if t < 60 or (t - 60) % 50 >= 30:
                    assert r["whale"] == 0
            if j["retail"] == 0:
                assert r["flow"][4:6] == [0, 0]
            if j["short"]:
                assert r["flow"][1:4] == [0, 0, 0]
        if finite:
            desk = w[key]["desk"]
            assert sum(r["whale"] for r in data) == desk["residual"]
            assert sum(r["flow"][6] for r in data) == desk["opened"] + desk["closed"]
            assert desk["opened"] <= 5 * j["dose"] and desk["closed"] <= desk["opened"]
            assert desk["fees"] == 0.5 * (desk["opened"] + desk["closed"])
            assert (
                desk["residual"] == (desk["opened"] - desk["closed"]) * j["direction"]
            )
            assert (desk["net_flat"] is not None) == (
                desk["residual"] == 0 and desk["opened"] > 0
            )
            if desk["net_flat"] is not None:
                assert (
                    desk["net_flat"]
                    == (desk["exit_value"] - desk["entry_value"]) * j["direction"]
                    - desk["fees"]
                )
    if j["idle_only"]:
        return
    if "policy" in j:
        for t, rows in zip((110, 160, 210, 260), w["isolated"], strict=True):
            assert len(rows) == 50 and rows[0][0][0] == idle[t]["bar"][0]
            assert 0 <= j["direction"] * sum(q for _, q in rows) <= j["dose"]
            for u, (bar, q) in enumerate(rows):
                assert not u or rows[u - 1][0][3] == bar[0]
                assert 0 <= j["direction"] * q <= bar[4] and (u < 30 or q == 0)
        for key in ("live", "idle", "frozen", "relative"):
            for row in w[key]:
                trace = row["plans"]
                assert len(trace["starts"]) == len(trace["signals"])
                assert all(0 <= item[3] < 15 for item in trace["signals"])
                if j["policy"] in ("indicator", "joint", "cascade"):
                    assert len(trace["trend"]) == len(trace["starts"])
                    assert all(
                        len(p) == 12 and all(0 <= v <= 10000 for v in p)
                        for p in trace["trend"]
                    )
    assert len(w["without_fifth"]) == 50 and all(
        x["whale"] == 0 for x in w["without_fifth"]
    )
    assert w["without_fifth"][0]["bar"][0] == w["live"][259]["bar"][3]


def run_batch(batch):
    # One process per batch so a large, read-only case index can be reused.
    # Each line creates one world. An optional group shares only the warm-up.
    code, _, _, _, options = batch[0]
    args = options[0]
    cmd = [
        str(args.binary),
        "plans" if args.plans else "horizons",
        str(args.models),
        code,
    ]
    if args.policy in RETRIEVAL:
        cmd.append(str(args.cases))
    with (
        tempfile.TemporaryFile() as err,
        subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err
        ) as proc,
    ):
        for c, arm, seed, side, _ in batch:
            assert c == code
            requests = [spec(code, arm, seed, side, option) for option in options]
            request = requests[0] if len(requests) == 1 else requests
            proc.stdin.write((json.dumps(request) + "\n").encode())
            proc.stdin.flush()
            for option, job in zip(options, requests, strict=True):
                line = proc.stdout.readline()
                if not line:
                    err.seek(0)
                    raise RuntimeError(
                        f"{code} {arm} {seed} {side}: {err.read().decode(errors='replace')}"
                    )
                w = loads(line)
                assert w["job"] == job
                verify(w)
                name = f"{code}-{arm}-{seed}-{side:+d}.json.gz"
                (option.dest / name).write_bytes(
                    gzip.compress(line, compresslevel=2, mtime=0)
                )
                del w, line
        proc.stdin.close()
        if proc.wait():
            err.seek(0)
            raise RuntimeError(f"{code}: {err.read().decode(errors='replace')}")


def parse(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("dest", type=Path)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--arms", nargs="+", choices=ARMS)
    p.add_argument(
        "--plans",
        action="store_true",
        help="Use separate native-bar networks and finite order plans",
    )
    p.add_argument("--side", nargs="+", type=int, choices=[1, -1], default=[1])
    p.add_argument(
        "--policy",
        choices=[
            "local",
            "history",
            "macd",
            "timing",
            "limits",
            "execution",
            "pressure",
            "indicator",
            "joint",
            "cascade",
            "ladder",
            "ladder_near",
            *RETRIEVAL,
        ],
        help="Matched long-history experiment. Requires --plans and 156 warmup half hours.",
    )
    p.add_argument(
        "--frontload",
        action="store_true",
        help="Double cumulative eligibility up to the original 5m and 30m budgets",
    )
    p.add_argument(
        "--plan-detail",
        action="store_true",
        help="Record the frozen release schedules and tier fills for ladder replay",
    )
    p.add_argument("--dose", type=int, choices=[1, 2], default=1)
    p.add_argument("--warm", type=int, default=180)
    p.add_argument("--funding", type=float, default=1.05)
    p.add_argument("--seed", type=int, default=97001)
    p.add_argument("--count", type=int, default=8)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--binary", type=Path, default=BIN)
    p.add_argument("--models", type=Path, default=ROOT / "models")
    p.add_argument(
        "--cases", type=Path, help="Case library generated by retrieval_book.py"
    )
    p.add_argument("--audit", action="store_true")
    p.add_argument("--idle-only", action="store_true")
    p.add_argument(
        "--participation",
        choices=("pulse", "relative"),
        help="Scale cohort size at each native close using only already traded volume",
    )
    p.add_argument(
        "--shock",
        type=int,
        help="Add a paired ten-second trader impulse in lots at 60:00",
    )
    p.add_argument(
        "--coupling",
        choices=("shared", "nested", "flex", "adaptive", "volume"),
        help="Use one episode (shared), fall back on divergence (adaptive), or rerank parent dates (nested, flex), or share volume only (volume)",
    )
    p.add_argument(
        "--history",
        choices=("curve", "chain", "follow"),
        help="120-bar MACD re-ranking, conditional continuation, or both",
    )
    p.add_argument(
        "--activity-response",
        type=int,
        choices=(1, 2, 3, 4),
        help="Adapt ordinary arrivals to the public range after each completed ten seconds",
    )
    p.add_argument(
        "--retail-activity",
        action="store_true",
        help="Use the existing activity model for ordinary retail arrivals only",
    )
    p.add_argument(
        "--quote-floor",
        type=int,
        help="Minimum live-quote percentage as public prices move away from recent closes",
    )
    p.add_argument(
        "--live-quotes",
        type=int,
        help="Share of ordinary retail accounts pricing limits from the latest print (0..100)",
    )
    p.add_argument(
        "--volume-clock",
        choices=("aligned", "rolling", "parent", "quantile", "sampled", "matched"),
        help="Use session volume, the selected 30m case or its train-only quantile mapping",
    )
    p.add_argument(
        "--excess-only",
        action="store_true",
        help="Keep local activity and add only the excess over twice the training median",
    )
    p.add_argument(
        "--display-pct",
        type=int,
        help="Override the activity response of each displayed slice alone (0..100)",
    )
    p.add_argument(
        "--supply-pct",
        type=int,
        help="Share of the common activity change transmitted to optional orders and displays (0..100)",
    )
    p.add_argument(
        "--burst-pct",
        type=int,
        help="Extra percentage on the portion above the training minute median (1..200)",
    )
    p.add_argument(
        "--rephase",
        action="store_true",
        help="Align 5m/30m release timing with the common activity profile",
    )
    p.add_argument(
        "--clock-weights",
        nargs=4,
        type=int,
        metavar=("10s", "1m", "5m", "30m"),
        help="Relative weights within the fixed background share",
    )
    p.add_argument(
        "--deadline-ticks",
        type=int,
        help="Last-chance crossing distance, still inside the absolute task cap (1..32)",
    )
    p.add_argument(
        "--timed-pct",
        type=int,
        help="Percentage of deadline lots assigned to the longer mandate (default 25)",
    )
    p.add_argument(
        "--execution",
        choices=EXECUTIONS,
        help="Opt-in execution experiment, the same rule on all four clocks",
    )
    p.add_argument(
        "--paired",
        action="store_true",
        help="Replay identical historical draws and compare closed-loop execution on the same warm book",
    )
    a = p.parse_args(argv)
    if a.volume_clock and (a.participation != "relative" or a.coupling == "volume"):
        p.error(
            "--volume-clock needs relative participation and cannot be combined with --coupling volume"
        )
    if a.excess_only and not a.burst_pct:
        p.error("--excess-only requires --burst-pct")
    if a.display_pct is not None and (
        not a.volume_clock or not 0 <= a.display_pct <= 100
    ):
        p.error("--display-pct requires --volume-clock and a percentage in 0..100")
    if a.supply_pct is not None and (
        not a.volume_clock or not 0 <= a.supply_pct <= 100
    ):
        p.error("--supply-pct requires --volume-clock and a percentage in 0..100")
    if a.burst_pct is not None and (not a.volume_clock or not 1 <= a.burst_pct <= 200):
        p.error("--burst-pct requires --volume-clock and a percentage in 1..200")
    if a.rephase and not a.volume_clock:
        p.error("--rephase requires --volume-clock")
    if a.clock_weights and (
        a.policy != "retrieval" or not all(0 < n < 65536 for n in a.clock_weights)
    ):
        p.error("--clock-weights needs retrieval and four positive 16-bit integers")
    if a.deadline_ticks is not None and (
        a.execution not in ("eager", "tasks") or not 1 <= a.deadline_ticks <= 32
    ):
        p.error("--deadline-ticks requires tasks or eager and 1..32")
    if a.timed_pct is not None and (
        a.execution not in ("tasks", "eager") or not 0 <= a.timed_pct <= 100
    ):
        p.error("--timed-pct requires tasks or eager and 0..100")
    if a.execution and a.policy != "retrieval":
        p.error("--execution requires --policy retrieval")
    if a.coupling == "volume" and a.participation != "relative":
        p.error("--coupling volume requires --participation relative")
    if a.coupling and a.history not in ("follow", "curve"):
        p.error("--coupling requires --history follow or curve")
    if a.history and a.policy != "retrieval":
        p.error("--history requires --policy retrieval")
    if a.participation and a.policy != "retrieval":
        p.error("--participation requires --policy retrieval")
    if a.participation == "relative" and not a.history:
        p.error("relative participation needs --history")
    if a.shock is not None and (
        a.policy != "retrieval" or not 1 <= a.shock <= 100000 or a.paired
    ):
        p.error("--shock needs retrieval without --paired and 1..100000 lots")
    if a.paired and a.execution == "eager":
        p.error("use --execution tasks --paired for an eager control")
    if a.paired and not (a.execution and a.idle_only):
        p.error("--paired requires --execution and --idle-only")
    ladder = a.policy in ("ladder", "ladder_near", *RETRIEVAL)
    if a.policy in RETRIEVAL:
        a.cases = a.cases or ROOT / (
            "runs/retail-cohorts/book"
            if a.coupling or a.volume_clock
            else "runs/retail-trajectory/book"
            if a.history
            else "runs/retail-retrieval/book"
        )
        if a.volume_clock and any(
            not (a.cases / f"{c}.sessions.json").is_file() for c in a.codes
        ):
            p.error("missing activity profiles, run tools/neural/cohort_sessions.py")
        if any(not (a.cases / f"{code}.json").is_file() for code in a.codes):
            p.error(
                "missing historical case library, run tools/neural/"
                + (
                    "cohort_book.py"
                    if a.coupling or a.volume_clock
                    else "trajectory_book.py"
                    if a.history
                    else "retrieval_book.py"
                )
            )
    elif a.cases:
        p.error("--cases requires a retrieval policy")
    if a.plan_detail and not ladder:
        p.error("--plan-detail requires a ladder policy")
    if ladder and a.frontload:
        p.error("--frontload is for the older execution calendar")
    if a.frontload and not a.plans:
        p.error("--frontload requires --plans")
    if a.policy and (not a.plans or a.warm < 4680):
        p.error("--policy requires --plans and --warm of at least 4680 minutes")
    a.arms = a.arms or (ARMS[1:] if a.plans else ARMS)
    if (a.retail_activity or a.activity_response) and (
        a.policy != "retrieval" or not set(a.arms) <= {"retail", "maker", "private"}
    ):
        p.error("activity experiments need ordinary participants and retrieval")
    if a.quote_floor is not None and (
        a.live_quotes is None or not 0 <= a.quote_floor <= a.live_quotes
    ):
        p.error(
            "--quote-floor needs --live-quotes and must lie between 0 and that share"
        )
    if a.live_quotes is not None and (
        not 0 <= a.live_quotes <= 100
        or a.policy != "retrieval"
        or not set(a.arms) <= {"maker", "private"}
    ):
        p.error(
            "--live-quotes needs retrieval, mixed retail arms, and a percentage in 0..100"
        )
    if a.plans and ("short" in a.arms or a.warm % 30):
        p.error("plans requires four clocks and whole 30-minute warmup periods")
    n = min(
        a.workers, windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    )
    if (
        n <= 0
        or a.count <= 0
        or any(len(set(v)) != len(v) for v in [a.codes, a.arms, a.side])
    ):
        p.error("invalid or duplicate jobs")
    a.workers = n
    return a


def launch(options):
    a = options[0]
    n = a.workers
    if len({x.dest.resolve() for x in options}) != len(options):
        raise ValueError("each variant needs a separate destination")
    for option in options:
        if any(
            getattr(option, k) != getattr(a, k)
            for k in (
                "seed",
                "count",
                "codes",
                "arms",
                "side",
                "models",
                "binary",
                "cases",
                "workers",
                "plans",
                "policy",
            )
        ):
            raise ValueError("incompatible comparison settings")
        option.dest.mkdir(exist_ok=True, parents=True)
    jobs = [
        (c, arm, k, s, options)
        for k in range(a.seed, a.seed + a.count)
        for c in a.codes
        for arm in a.arms
        for s in a.side
    ]
    start = time.monotonic()
    batches = []
    for c in a.codes:
        group = [j for j in jobs if j[0] == c]
        splits = min(len(group), (n + len(a.codes) - 1) // len(a.codes))
        batches.extend(group[i::splits] for i in range(splits))
    with ThreadPoolExecutor(n) as pool:
        for f in [pool.submit(run_batch, b) for b in batches]:
            f.result()
    seconds = time.monotonic() - start
    for option in options:
        manifest = {**vars(option), "seconds": seconds, "jobs": len(jobs)}
        if len(options) > 1:
            manifest["shared_trial_seconds"] = True
            manifest["shared_prefix_with"] = [
                x.dest.name for x in options if x != option
            ]
        (option.dest / "run.json").write_text(
            json.dumps(manifest, default=str, indent=2), "utf8"
        )
    print(
        len(jobs),
        "markets x",
        len(options),
        "variants",
        n,
        "workers",
        round(seconds, 2),
        "seconds",
        flush=True,
    )


def main():
    launch([parse()])


if __name__ == "__main__":
    main()
