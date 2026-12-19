"""Create an offline exhibit from completed runs, without querying a live exchange."""

import argparse
import os
import shutil
from pathlib import Path

import numpy as np
from cohort_audit import transfer
from cohort_book import BOOK, OUT
from cohort_ledger import Ledger, empty
from cohort_match import Archive, parent_scale
from cohort_score import MODES
from horizon_run import ROOT, loads, verify, windows_build_budget
from ladder_features import bars
from plan_stats import BARS
from trajectory_audit import aggregate, closed, group
from trajectory_book import CACHE, HISTORY, signatures
from trajectory_report import TIMES, reference
from trajectory_view import load_run, publish, read

HOME = ROOT / "docs/retail-cohorts"
VENDOR = ROOT / "tools/debugger/vendor"


def capacity(state):
    """Released, unused demand just after a half-step and its expirations."""
    left = np.asarray(state.counts) - np.asarray(state.position)
    left[0] -= state.expired
    assert (left >= 0).all()
    if (state.time + 1) % state.window == 0:
        left[0] = 0
    if state.time + 1 == state.length:
        left[:] = 0
    return left.tolist()


def ledger(row, spec):
    """The original 1m decision is identical at t=0 in all three forks."""
    detail = row["plans"]["ladder"]
    events = [
        [t, k, s, qty, price]
        for t, i, k, s, qty, price in detail.get("task_fills", [])
        if i == 1
    ]
    state = Ledger(1, spec, row["bar"][0])
    due = []
    remaining = []
    nxt = 0
    for t in range(120):
        before = np.array(state.counts)
        state.tick(t)
        for k, s in zip(*np.nonzero(state.counts - before), strict=True):
            due.append([t, int(k), int(s), state.counts[k][s]])
        while nxt < len(events) and events[nxt][0] == t:
            state.record(*events[nxt][1:])
            nxt += 1
        remaining.append(capacity(state))
    assert nxt == len(events)
    result = empty()
    state.settle(result)
    assert result == row["plans"]["outcomes"][1]
    return {
        "anchor": state.anchor,
        "window": state.window,
        "display": spec["display"],
        "pct": state.pct,
        "penalty": state.penalty,
        "limits": state.limit,
        "goal": state.counts,
        "bar": row["bar"],
        "due": due,
        "remaining": remaining,
        "events": events,
        "scores": result,
    }


def decision(i, j, records, lines, bank, archive):
    obs, spec, case = records[j]
    index = case["row"]
    encoded = bank.curves[i][index].astype("i4").ravel()
    current = signatures(lines, np.array([j + HISTORY - 1]), 1)[0].astype("i4")
    assert ((encoded - current) ** 2).sum() == case["search"]["macd2"]
    archive[str(index)] = (encoded - 128).tolist()
    return {
        "closed": obs[-1][0],
        "total": spec["total"],
        "case": case,
        "signature": (current - 128).tolist(),
    }


def pack(history):
    """The opening tick plus HLC relative to the origin and absolute lots."""
    assert history.shape == (HISTORY, 5)
    assert np.array_equal(history[1:, 0], history[:-1, 3])
    origin = int(history[0, 0])
    tail = history[:, 1:].astype("i8")
    tail[:, :3] -= origin
    return [origin, *tail.ravel().tolist()]


def historical_windows(cache, code, archive, bank):
    """Load the past, with the last close expressed in the selected contract's ticks."""
    blocks = np.load(cache / f"{code}-blocks.npy", mmap_mode="r")
    out = []
    for i, n in enumerate(BARS):
        native = bars(blocks, n)
        matches = {}
        with np.load(cache / f"{code}-{20 * n}.npz") as source:
            rows = source["rows"]
            for key in archive[i]:
                j = int(key)
                assert np.array_equal(rows[j, :8], bank.tables[i][j, :8])
                end = rows[j, 8]
                idx = end + np.arange(1 - HISTORY, 1) * n
                assert idx[0] >= 0
                hist = native[idx].copy()
                hist[:, :4] += rows[j, 3] - hist[-1, 3]
                assert np.array_equal(np.rint(hist), hist)
                matches[key] = pack(hist)
        out.append(matches)
    return out


def choices(rows, groups, bank, archive):
    decisions = []
    for i, n in enumerate(BARS):
        j = 360 // n
        tape, lines = closed(groups[i])
        decisions.append(
            [decision(i, t, groups[i], lines, bank, archive[i]) for t in (j, j + 1)]
        )
        for u in (0, 1):
            point = decisions[-1][u]
            # Keep only the new close when the window advances one bar.
            history = tape[j + u : j + u + HISTORY]
            if not u:
                point["past"] = pack(history)
            else:
                assert history[-1].tolist() == point["closed"]
            at = j + u + HISTORY
            if at < len(tape):
                future = tape[at]
            else:
                width = n // 6
                assert width == 30 and (j + u + 1) * width == len(rows)
                future = aggregate(rows[-width:], width)[0]
            assert future[0] == history[-1, 3]
            point["after"] = future.tolist()
        assert decisions[-1][0]["after"] == decisions[-1][1]["closed"]
    return decisions


def at_open(record):
    """Only the realized bar is unknown when the branch is taken."""
    return {key: value for key, value in record.items() if key != "after"}


def fork(rows, bank, archive):
    groups = group(rows)
    decisions = choices(rows, groups, bank, archive)
    px = closed(groups[0])[0]
    start = HISTORY + 360
    bars = px[start : start + 180]
    assert bars.shape == (180, 5) and bars[:, 4].sum() == sum(
        r["bar"][4] for r in rows[60:90]
    )
    return {
        "decisions": decisions,
        "bars": bars.tolist(),
        "player": rows[60]["whale"],
        "ledger": ledger(rows[60], groups[1][60][1]),
    }


def example(folder, book, code, seed):
    bank = Archive(book, code)
    archive = [{} for _ in BARS]
    sessions = loads((book / f"{code}.sessions.json").read_bytes())["segments"]
    out = {"archive": archive, "searches": {}}
    for mode in MODES:
        alternatives = {}
        for side, key in ((1, "buy"), (-1, "sell")):
            probe = read(folder.parent / ("probe-" + mode), code, "private", seed, side)
            job = probe["job"]
            assert job["seed"] == seed and job["direction"] == side
            assert (
                job.get("coupling", "free") == mode
                and job["audit"]
                and job["plan_detail"]
            )
            alternatives[key] = choices(
                probe["shock"], group(probe["shock"]), bank, archive
            )
            del probe
        assert all(
            at_open(x[0]) == at_open(y[0])
            for x, y in zip(alternatives["buy"], alternatives["sell"], strict=True)
        )
        out["searches"][mode] = alternatives
    main = folder.name.removeprefix("probe-")
    modes = dict.fromkeys((main, "rolling", "parent", "quantile", "matched", "slice25"))
    out["forks"] = {
        key: trace_example(
            folder.parent / ("probe-" + key), sessions, bank, archive, code, seed
        )
        for key in modes
    }
    out["history"] = historical_windows(CACHE, code, archive, bank)
    return out


def trace_example(folder, sessions, bank, archive, code, seed):
    out = {}
    for side, key in [(1, "buy"), (-1, "sell")]:
        w = read(folder, code, "private", seed, side)
        verify(w)
        assert w["job"]["seed"] == seed and w["job"]["direction"] == side
        if side == 1:
            out["size"] = w["job"]["shock"]
            out["idle"] = fork(w["idle"], bank, archive)
            base = group(w["idle"])
            stages = transfer(w["idle"], base)
            if stages is None or stages.shape != (480, 16):
                raise ValueError("exhibit needs a task run with a volume clock")
            out["minutes"] = stages[:, [2, 0, 1, *range(3, 16)]].tolist()
            out["calendar"] = []
            clock = w["job"]["volume_clock"]
            scale = parent_scale(sessions, bank) if clock == "quantile" else None
            for minute, (_, _, c) in enumerate(base[1]):
                index = c["session"]
                if clock in ("parent", "quantile"):
                    row = index["segment"]
                    assert row == base[3][minute // 30][2]["row"]
                    m = index["offset"]
                    assert m == minute % 30
                    child = bank.children[3][row, m // 5]
                    idx = bank.children[2][child, m % 5]
                    candle = bank.tables[1][idx]
                    original = int(candle[7])
                    assert index["volume"] == (
                        original if scale is None else scale[original]
                    )
                    out["calendar"].append(
                        [
                            f"{code}{candle[1]:04d}",
                            int(candle[0]),
                            int(candle[2]),
                            original,
                        ]
                    )
                    continue
                t = sessions[index["segment"]]
                assert index["volume"] == t["volume"][index["offset"]]
                out["calendar"].append(
                    [
                        t["contract"],
                        t["day"],
                        (1080 + t["minute"] + index["offset"]) % 1440 * 60_000,
                    ]
                )
        else:
            assert out["idle"] == fork(w["idle"], bank, archive)
        out[key] = fork(w["shock"], bank, archive)
        a, b = out["idle"], out[key]
        assert all(
            at_open(x[0]) == at_open(y[0])
            for x, y in zip(a["decisions"], b["decisions"], strict=True)
        )
        for field in ("anchor", "penalty", "goal", "due", "limits", "display"):
            assert a["ledger"][field] == b["ledger"][field]
    return out


def charts(root, book, choice):
    def report(name):
        return loads((root / f"{name}.json").read_bytes())

    scores = report("study")
    study = scores["arms"]["private"].copy()
    for name in ("linked", "display", "quantile"):
        for key, entry in report(name)["arms"]["private"].items():
            if key in study:
                assert entry["metrics"] == study[key]["metrics"]
            else:
                assert key.startswith(("link-", "view-", "rank-"))
                study[key] = entry
    first = load_run(root / "study-free")
    ref = reference()
    raw = loads(
        (ROOT / "docs/retail-retrieval/markets.js")
        .read_text("utf8")
        .split("=", 1)[1]
        .strip()
        .rstrip(";")
    )["real"]
    probes = {
        **report("probe"),
        **report("parent_probe"),
        **report("slice_probe"),
        **report("rank_probe"),
    }
    folder = root / f"probe-{choice}"
    spec = load_run(folder)
    assert spec["arms"] == ["private"] and set(spec["side"]) == {-1, 1}
    sample = spec["seed"]
    codes = first["codes"]
    paths = {}
    settings = {}
    for label, scored in study.items():
        cfg = load_run(root / label)
        assert all(
            cfg[k] == first[k]
            for k in ("codes", "arms", "side", "count", "seed", "warm")
        )
        points = {}
        for code in codes:
            w = read(root / label, code, "private", cfg["seed"], 1)
            assert w["job"]["seed"] == cfg["seed"]
            assert scored["by_code"][code]["hours"] == cfg["count"] * 8
            points[code] = [r["bar"] for r in w["idle"]]
        key = label.split("-", 1)[1]
        assert key not in paths
        paths[key] = points
        settings[key] = {
            k: cfg.get(k)
            for k in (
                "coupling",
                "execution",
                "timed_pct",
                "deadline_ticks",
                "clock_weights",
                "volume_clock",
                "burst_pct",
                "excess_only",
                "supply_pct",
                "display_pct",
                "rephase",
                "activity_response",
            )
        }
    hold = report("holdout")
    task = report("execution")
    return {
        "main": choice,
        "stability": report("stability")["sample"],
        "codes": codes,
        "clocks": TIMES,
        "count": first["count"],
        "seed": first["seed"],
        "sample": sample,
        "paths": paths,
        "settings": settings,
        "real": {k: ref[k].tolist() for k in codes},
        "days": {k: raw[k]["dates"] for k in codes},
        "metrics": {
            "real": scores["real"],
            **{k.split("-", 1)[1]: v["metrics"] for k, v in study.items()},
        },
        "sources": {k.removeprefix("probe-"): v for k, v in report("sources").items()},
        "holdout": hold["scores"],
        "n": hold["n"],
        "probes": {
            k.removeprefix("probe-"): {n: m for n, m in v.items() if n != "details"}
            for k, v in probes.items()
        },
        "scores": task["total"],
        "markets": task["markets"],
        "examples": {code: example(folder, book, code, sample) for code in codes},
    }


def build(root, book, dest, choice):
    data = charts(root, book, choice)
    dest.mkdir(parents=True, exist_ok=True)
    publish(dest / "study.js", "cohort", data)
    supporting_files(root, dest)


def supporting_files(root, dest):
    for name in (
        "study",
        "holdout",
        "tails",
        "probe",
        "pressure",
        "execution",
        "routing",
        "check",
        "fixed",
        "linked",
        "parent_probe",
        "sources",
        "coverage",
        "display",
        "slice_probe",
        "slice_pressure",
        "validate",
        "quantile",
        "rank_probe",
        "rank_check",
        "stability",
    ):
        src = root / f"{name}.json"
        if dest.resolve() != root.resolve():
            shutil.copyfile(src, dest / src.name)
    if dest.resolve() != HOME.resolve():
        text = (
            (HOME / "index.html")
            .read_text("utf8")
            .replace("../../tools/debugger/vendor/", "vendor/")
        )
        (dest / "index.html").write_text(text, encoding="utf8", newline="\n")
        for f in ("viewer.css", "viewer.js", "results.md", "results.html"):
            shutil.copyfile(HOME / f, dest / f)
        (dest / "vendor").mkdir(exist_ok=True)
        for f in ("echarts-5.6.0.min.js", "ECHARTS-LICENSE", "ECHARTS-NOTICE"):
            shutil.copyfile(VENDOR / f, dest / "vendor" / f)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=OUT)
    p.add_argument("--book", type=Path, default=BOOK)
    p.add_argument("--choice", required=True)
    p.add_argument("--dest", type=Path, default=HOME)
    args = p.parse_args()
    build(args.root, args.book, args.dest, args.choice)
