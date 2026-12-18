"""Multi-scale background, matched interventions and finite-capital round trips."""

import argparse
import gzip
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from acceptance_run import BIN, CODES, OUT, ROOT
from retail_run import windows_build_budget

ARMS = ["short", "multi", "retail", "maker", "private"]
RETRIEVAL = ("retrieval", "retrieval_random")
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
    }


def verify(w):
    j = w["job"]
    if j.get("plan_detail") and j["audit"]:
        from ladder_replay import audit_branches

        audit_branches(w)
    idle = w["idle"]
    assert len(idle) == 480 and all(r["whale"] == 0 for r in idle)
    branches = (
        ["idle"]
        if j["idle_only"]
        else ["idle", "live", "frozen", "relative", "even", "adaptive"]
    )
    for key in branches:
        finite = key in ("even", "adaptive")
        data = w[key]["bars"] if finite else w[key]
        assert len(data) == (480 if finite or key == "idle" else 310)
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


def run(code, arm, seed, side, args):
    job = spec(code, arm, seed, side, args)
    cmd = [
        str(args.binary),
        "plans" if args.plans else "horizons",
        str(args.models),
        code,
    ]
    if job.get("policy") in RETRIEVAL:
        cmd.append(str(args.cases))
    p = subprocess.run(
        cmd, input=json.dumps(job) + "\n", text=True, capture_output=True, check=False
    )
    if p.returncode:
        raise RuntimeError(f"{code} {arm} {seed} {side}: {p.stderr}")
    w = json.loads(p.stdout)
    assert w["job"] == job
    verify(w)
    name = f"{code}-{arm}-{seed}-{side:+d}.json.gz"
    (args.dest / name).write_bytes(
        gzip.compress(p.stdout.encode(), compresslevel=2, mtime=0)
    )


def main():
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
    a = p.parse_args()
    ladder = a.policy in ("ladder", "ladder_near", *RETRIEVAL)
    if a.policy in RETRIEVAL:
        a.cases = a.cases or ROOT / "runs/retail-retrieval/book"
        if any(not (a.cases / f"{code}.json").is_file() for code in a.codes):
            p.error(
                "missing historical case library, run tools/neural/retrieval_book.py"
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
    a.dest.mkdir(exist_ok=True, parents=True)
    jobs = [
        (c, arm, k, s, a)
        for k in range(a.seed, a.seed + a.count)
        for c in a.codes
        for arm in a.arms
        for s in a.side
    ]
    start = time.monotonic()
    with ThreadPoolExecutor(n) as pool:
        for f in [pool.submit(run, *j) for j in jobs]:
            f.result()
    manifest = {
        **vars(a),
        "workers": n,
        "seconds": time.monotonic() - start,
        "jobs": len(jobs),
    }
    (a.dest / "run.json").write_text(
        json.dumps(manifest, default=str, indent=2), "utf8"
    )
    print(len(jobs), "markets", n, "workers", round(manifest["seconds"], 2), "seconds")


if __name__ == "__main__":
    main()
