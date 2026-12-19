"""Offline checks of native closes, search, continuation, execution and short shocks."""

import argparse
import gzip
import os
from collections import Counter, defaultdict
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from historical_report import write
from horizon_run import loads, verify, windows_build_budget
from ladder_features import SPANS
from ladder_replay import reconstruct, roles
from plan_stats import BARS
from retrieval_book import K, keys, project, search
from trajectory_book import HISTORY, LIBRARY, MAX_CHAIN, OUT, WIDTH, rerank, signatures
from trajectory_report import TIMES, execution, ratios
from trajectory_score import d2, pulse_scale, relative_scale


def group(rows):
    result = [[] for _ in BARS]
    for t, row in enumerate(rows):
        p = row["plans"]
        detail = p["ladder"]
        for start, obs, spec, source in zip(
            p["starts"],
            detail["closed"],
            detail["schedules"],
            detail["cases"],
            strict=True,
        ):
            i, slot = start[:2]
            assert t * 6 + slot == len(result[i]) * BARS[i]
            assert len(obs) == (1 if result[i] else HISTORY)
            assert obs[-1][0][3] == start[2]
            result[i].append((obs, spec, source))
    return result


def closed(records):
    tape = [item for obs, _, _ in records for item in obs]
    bars = np.array([x for x, _ in tape], dtype="i8")
    lines = np.array([s for _, s in tape], dtype="f")
    o, h, l, c, v = bars.T
    assert (o[1:] == c[:-1]).all() and (v >= 0).all()
    assert (h >= np.maximum(o, c)).all() and (l <= np.minimum(o, c)).all()
    assert np.allclose(lines[:, 2], 2 * (lines[:, 0] - lines[:, 1]), atol=1e-4)
    return bars, lines


def projection(bars, lines):
    """Independently recover the input columns used in retrieval from recorded closes."""
    spot = np.arange(HISTORY - 1, len(bars))
    o, h, l, c, v = bars.T
    x = np.zeros((len(spot), 176), dtype="f")
    end = spot
    for j, length in enumerate(SPANS):
        ix = end[:, None] - np.arange(length)
        width = h[ix] - l[ix]
        x[:, j * 10] = c[end] - o[end - length + 1]
        x[:, j * 10 + 1] = np.log1p(width.mean(1))
        x[:, j * 10 + 2] = ((2 * c[ix] - h[ix] - l[ix]) / np.maximum(1, width)).mean(1)
        x[:, j * 10 + 3] = np.log1p(v[ix].mean(1))
        x[:, j * 10 + 4 : j * 10 + 9 : 2] = lines[end]
        end = end - length
    for j, lag in enumerate((6, 24, 52, 120)):
        x[:, 160 + j * 2] = c[spot] - o[spot - lag + 1]
    return project(x), signatures(lines, spot, 1)


def rejection(previous, observed, atr20):
    o, h, l, c, v = previous
    a, b, d, e, q = observed
    if abs((e - a) - (c - o)) * 40 > 40 + atr20:
        return "change"
    if abs((b - d) - (h - l)) * 20 > 20 + atr20:
        return "range"
    if max(q, v) + 1 > 2 * (min(q, v) + 1):
        return "volume"
    return None


def validate_envelope(obs, spec, case, source_atr20):
    """Independent reproduction of the recover programme at the decision boundary."""
    anchor = obs[-1][0][3]
    o, h, l, _, _ = case["ohlcv"]
    limits = [anchor + h - o + 1, max(1, anchor - (o - l + 1))]
    assert spec["peg"] == [0, 1, 2] and spec["chase"] == [1, 1]
    assert spec["prices"] == [
        max(1, limits[s] - sign * d)
        for d in (0, 1, 2)
        for s, sign in enumerate((1, -1))
    ]
    buy, sell = spec["total"][:2]
    if buy != sell:
        fraction = abs(buy - sell) / (buy + sell)
        extra = int(source_atr20 * fraction / 20 + 0.5)
        s = int(sell > buy)
        limits[s] = max(1, limits[s] + (1 - 2 * s) * extra)
    assert spec["limit"] == limits


def check_search(records, head, curves, job):
    mode = job["history"]
    bars, lines = closed(records)
    z, query = projection(bars, lines)
    q = keys(z, head["center"], head["multiplier"])
    codes = np.asarray(head["keys"], dtype="i4")
    bank = head["cases"]
    labels = np.asarray(head["labels"])
    days = np.array([p["day"] for p in bank[: len(labels)]])
    ids, costs = search(
        q, codes[: len(labels)], days, np.array(head["centers"]), labels, WIDTH
    )
    best, score, distances, _ = rerank(query, curves, ids, costs)
    if mode == "chain":
        best, score = ids[:, :K], costs[:, :K]
    index = {s["row"]: i for i, s in enumerate(bank)}
    pick = np.array([index[s["row"]] for _, _, s in records])
    compact2 = d2(q, codes[pick])
    macd2 = d2(query, curves[pick])
    if job.get("participation") == "relative":
        expected = relative_scale(q, codes[pick], head["turnover"])
        assert np.array_equal(
            expected, [case["participation_bps"] for _, _, case in records]
        )
    counts = Counter()
    for t, (obs, spec, case) in enumerate(records):
        matched = bank[pick[t]]
        assert all(case[k] == matched[k] for k in ("day", "contract", "ms", "ohlcv"))
        assert (
            case["proxy"]
            == np.array(matched["plan"]["raw"][:16]).reshape(4, 4).sum(0).tolist()
        )
        search_log = case["search"]
        rank = search_log["fresh_rank"] - 1
        assert search_log["fresh_row"] == bank[best[t, rank]]["row"]
        assert search_log["fresh2"] == score[t, rank]
        assert search_log["cutoff2"] == score[t, -1] * 2
        assert search_log["baseline_macd2"] == distances[t, rank]
        assert search_log["macd2"] == macd2[t] and search_log["compact2"] == compact2[t]
        recent = bars[t + HISTORY - 20 : t + HISTORY]
        atr = max(20, (recent[:, 1] - recent[:, 2]).sum())
        assert atr == spec["atr20"]
        assert spec["radius20"] == min(atr, 2 * matched["plan"]["atr20"])
        if job.get("execution") == "recover":
            validate_envelope(obs, spec, case, matched["plan"]["atr20"])
        counts[search_log["reason"]] += 1
        if mode == "curve":
            assert search_log["reason"] == "fresh"
        # A first decision may continue a case chosen during warm-up.
        if not t or mode == "curve":
            continue
        _, prev_spec, prev = records[t - 1]
        reason = rejection(prev["ohlcv"], obs[-1][0], prev_spec["atr20"])
        link = head["next"][pick[t - 1]]
        if prev["search"]["age"] == MAX_CHAIN:
            reason = "length"
        elif reason is None:
            if link is None:
                reason = "end"
            else:
                total = np.square(codes[link] - q[t]).sum()
                if mode != "chain":
                    total += np.square(curves[link].astype("i4") - query[t]).sum() // 8
                reason = "continue" if total <= score[t, -1] * 2 else "distance"
                if reason == "continue":
                    assert pick[t] == link
        assert reason == search_log["reason"]
    return counts


def aggregate(rows, width):
    o, h, l, c, v = (
        np.array([r["bar"] for r in rows]).reshape(-1, width, 5).transpose(2, 0, 1)
    )
    return np.column_stack([o[:, 0], h.max(1), l.min(1), c[:, -1], v.sum(1)])


def before_decisions(rows, width):
    """Only closes followed by a decision are present in the exported history.

    The 310-minute stress path ends ten minutes into its last 30-minute
    instruction. Keep the tenth complete close at minute 300. On an exact
    boundary there is no additional decision at the end of the recording.
    """
    count = (len(rows) - 1) // width
    return aggregate(rows[: count * width], width)


def reaction_counts(ten_seconds, past_minutes, retail, strength):
    """Replicate the six arrival clocks from public bars, including warm-up context.

    Only the first five blocks of each minute can affect that minute's
    decision count. The final 10s is never needed, including at the end.
    """
    assert len(ten_seconds) % 6 == 5 and 1 <= strength <= 4
    n = (len(ten_seconds) + 1) // 6
    assert len(past_minutes) == 20 + n - 1
    prior = past_minutes[:, 1] - past_minutes[:, 2]
    typical = np.maximum(1, np.lib.stride_tricks.sliding_window_view(prior, 20).mean(1))
    index = 6 * np.arange(n)[:, None] + np.arange(5)
    high = np.maximum.accumulate(ten_seconds[index, 1], axis=1)
    low = np.minimum.accumulate(ten_seconds[index, 2], axis=1)
    scale = typical[:, None] * np.sqrt(np.arange(1, 6) / 6)
    ratio = (high - low + 1) / (scale + 1)
    x = np.column_stack([np.ones(n), ratio])
    # Respect the engine's half-up rule and its fixed count of random draws.
    factor = (x, x * x, x * x * x, (x * x) * (x * x))[strength - 1]
    nominal = 180 * retail // 4000
    slots = np.floor(nominal * factor / 6 + 0.5).astype("i8")
    return slots.clip(5 * retail // 4000, 720 * retail // 24000)


def check_tape(rows, groups, job):
    """Check that searches saw the actual market, including the trader's prints."""
    tape = closed(groups[0])[0]
    if job.get("activity_response") and not job.get("retail_activity"):
        minutes = closed(groups[1])[0]
        slots = reaction_counts(
            tape[HISTORY:],
            minutes[HISTORY - 20 :],
            job["retail"],
            job["activity_response"],
        )
        assert np.array_equal(slots.sum(1), [r["retail_decisions"] for r in rows])
    for i, records in enumerate(groups):
        if job.get("participation") == "pulse":
            spot = np.arange(len(records)) * BARS[i] + HISTORY - 1
            sizes = pulse_scale(tape[:, 4], spot)
            assert np.array_equal(
                sizes, [case["participation_bps"] for _, _, case in records]
            )
        x = closed(records)[0][HISTORY:]
        if i:
            assert np.array_equal(x, before_decisions(rows, BARS[i] // 6))
        else:
            blocks = [{"bar": row} for row in x[: len(x) // 6 * 6]]
            assert np.array_equal(
                aggregate(blocks, 6), np.array([r["bar"] for r in rows[:-1]])
            )


def burst_effect(control, shock, job):
    sign = job["direction"]
    by_clock = {}
    for i, step in enumerate(BARS):
        t = 360 // step
        a, b = control[i], shock[i]
        assert a[: t + 1] == b[: t + 1]
        ref, new = a[t + 1], b[t + 1]
        x, y = ref[0][-1][0], new[0][-1][0]
        by_clock[TIMES[i]] = {
            "after_seconds": step * 10,
            "observed_impact": sign * (y[3] - x[3]),
            "volume_difference": y[4] - x[4],
            "changed_input": x != y,
            "changed_search": ref[2]["search"]["fresh_row"]
            != new[2]["search"]["fresh_row"],
            "changed_case": ref[2]["row"] != new[2]["row"],
            "changed_budget": ref[1]["total"] != new[1]["total"],
            "would_continue": ref[2]["search"]["reason"] == "continue",
            "stopped_following": ref[2]["search"]["reason"] == "continue"
            and new[2]["search"]["reason"] != "continue",
            "reason": new[2]["search"]["reason"],
        }
    return by_clock


def due_flow(rows):
    """Time the initial release of each IOC lot exactly once, even on retry."""
    due = np.zeros((len(rows), 4), dtype="i8")
    for t, row in enumerate(rows):
        trace = row["plans"]
        for start, plan in zip(
            trace["starts"], trace["ladder"]["schedules"], strict=True
        ):
            i, slot = start[:2]
            previous = [0, 0]
            for half, side, qty in plan["ioc"]:
                minute = t + (slot * 20 + half) // 120
                assert qty >= previous[side] and minute < len(rows)
                due[minute, i] += qty - previous[side]
                previous[side] = qty
            assert previous == plan["total"][:2]
    return due


def activity_breakdown(rows):
    """Compare the submitted schedule to prints. No assumption of instant liquidity."""
    due = due_flow(rows)
    trades = np.array([r["flow"] for r in rows])
    assert np.array_equal(trades.sum(1), [r["bar"][4] for r in rows])
    assert (trades[:, :4].cumsum(0) <= due.cumsum(0)).all()

    def profile(series):
        x = series.reshape(-1, 60)
        v = x.mean(1)
        w = np.lib.stride_tricks.sliding_window_view(x, 3, axis=1)
        rising = (np.diff(w, axis=2) > 0).all(2)
        return np.array(
            [
                v.mean(),
                np.divide(x.std(1), v, out=np.zeros_like(v), where=v > 0).mean(),
                rising.mean(),
                (rising & (w[:, :, 2] >= 2 * w[:, :, 0])).mean(),
            ]
        )

    extras = trades[:, 4:].sum(1)
    all_due = due.sum(1)
    return {
        **{clock: profile(due[:, i]) for i, clock in enumerate(TIMES)},
        "due": profile(all_due),
        "printed": profile(trades[:, :4].sum(1)),
        "other_printed": profile(extras),
        "due_plus_other": profile(all_due + extras),
        "tape": profile(trades.sum(1)),
    }


def flow_summary(items):
    columns = ("lots_per_minute", "cv", "rising", "double_rising")
    return {
        name: dict(
            zip(
                columns, np.mean([r[name] for r in items], axis=0).tolist(), strict=True
            )
        )
        for name in items[0]
    }


def execution_audit(rows):
    """Separate missed deadline capacity from turnover and from price-shape scores."""
    event = [r["plans"]["ladder"]["audit"] for r in rows]
    deadlines = np.asarray(
        [pt for e in event for pt in e["deadlines"]], dtype="i8"
    ).reshape(-1, 6)
    extremes = np.asarray(
        [pt for e in event for pt in (e["high"], e["low"]) if pt], dtype="i8"
    ).reshape(-1, 5)
    result = {}
    for i, paths in enumerate(reconstruct(rows)):
        opened = np.array([roles(s["amounts"]) for s in paths])
        fills = np.array([roles(s["fills"]) for s in paths])
        debt, inside, outside = deadlines[deadlines[:, 0] == i, 3:].T
        missed = np.maximum(0, debt - inside)
        assert missed.sum() == (opened[:, :2] - fills[:, :2]).sum()
        result[TIMES[i]] = np.r_[
            execution(opened, fills),
            debt.sum(),
            missed.sum(),
            np.minimum(missed, outside).sum(),
            missed[inside == 0].sum(),
        ]
    return result, np.r_[
        len(extremes),
        (abs(extremes[:, 2]) >= 4).sum(),
        np.bincount(extremes[:, 3], minlength=7),
        np.bincount(extremes[:, 4], minlength=10),
    ]


def summarize_audit(totals, points):
    clocks = {}
    for clock, a in totals.items():
        clocks[clock] = {
            **ratios(a),
            "due_at_deadline": int(a[-4]),
            "expired": int(a[-3]),
            "outside_capacity": int(a[-2]),
            "without_inside": int(a[-1]),
        }
    return {
        "clocks": clocks,
        "extremes": {
            "n": int(points[0]),
            "large_jump": int(points[1]),
            "aggressor": points[2:9].tolist(),
            "passive": points[9:].tolist(),
        },
    }


def analyze(folder, book, check):
    manifest = loads((folder / "run.json").read_bytes())
    assert manifest["audit"] and manifest["plan_detail"]
    totals = defaultdict(lambda: defaultdict(int))
    extremes = defaultdict(int)
    responses = []
    volumes = defaultdict(list)
    count = defaultdict(Counter)
    for code in manifest["codes"]:
        if check:
            assert manifest["history"]
            lib = loads((book / f"{code}.json").read_bytes())
            curves = [
                np.memmap(
                    book / f"{code}-{h['seconds']}.curves", dtype="u1", mode="r"
                ).reshape(-1, 360)
                for h in lib["heads"]
            ]
        for arm in manifest["arms"]:
            for seed in range(manifest["seed"], manifest["seed"] + manifest["count"]):
                for side in manifest["side"]:
                    file = folder / f"{code}-{arm}-{seed}-{side:+d}.json.gz"
                    w = loads(gzip.decompress(file.read_bytes()))
                    verify(w)
                    job = w["job"]
                    plain = side == manifest["side"][0]
                    for key in ("reference", "matched", "idle") if plain else ():
                        if key not in w:
                            continue
                        report, pts = execution_audit(w[key])
                        tag = arm + "/" + key
                        volumes[tag].append(activity_breakdown(w[key]))
                        for clock, values in report.items():
                            totals[tag][clock] += values
                        extremes[tag] += pts
                    if job.get("history"):
                        base = group(w["idle"])
                        for key in ("idle", "shock", "live", "even", "adaptive"):
                            if key not in w or (not plain and key == "idle"):
                                continue
                            rows = (
                                w[key]["bars"]
                                if key in ("even", "adaptive")
                                else w[key]
                            )
                            groups = base if key == "idle" else group(rows)
                            check_tape(rows, groups, job)
                            if check:
                                for i, records in enumerate(groups):
                                    count[arm + "/" + key + "/" + TIMES[i]].update(
                                        check_search(
                                            records,
                                            lib["heads"][i],
                                            curves[i],
                                            job,
                                        )
                                    )
                            if key == "shock":
                                responses.append(
                                    {
                                        "code": code,
                                        "seed": seed,
                                        "side": side,
                                        "arm": arm,
                                        "request": job["shock"],
                                        "filled": w[key][60]["whale"] * side,
                                        "clocks": burst_effect(base, groups, job),
                                    }
                                )
                    del w
        if check:
            del lib, curves
        print(folder.name, code, len(responses), flush=True)
    return {
        "execution": {k: summarize_audit(v, extremes[k]) for k, v in totals.items()},
        "verified": dict(count),
        "minute_activity": {k: flow_summary(v) for k, v in volumes.items()},
        "shocks": responses,
    }


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders", nargs="+", type=Path)
    p.add_argument("--cases", type=Path, default=LIBRARY)
    p.add_argument("--out", type=Path, default=OUT / "audit.json")
    p.add_argument("--check-search", action="store_true")
    args = p.parse_args()
    results = {d.name: analyze(d, args.cases, args.check_search) for d in args.folders}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write(args.out, results)
