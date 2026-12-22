"""Summarize the ten 15,000-tick Tier 0 markets and bundle all their chart paths."""

from __future__ import annotations

import argparse
import base64
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

import numpy as np
from dividend_horizon_metrics import (
    DRAWS,
    KINDS,
    STAGE,
    WINDOW,
    blocks,
    classify,
    compare_order,
    label_a,
    phase_stats,
    prospective,
)
from dividend_lab import SCENARIO, digest
from dividend_pressure import HORIZON_SEEDS, jobs, validate_run
from dividend_pressure_metrics import OPEN, UNIVERSE, locked, prices
from dividend_reversal_charts import compact
from dividend_reversal_report import write_csv
from dividend_reversals import check_files
from dividend_turn_metrics import portfolio, require
from dividend_windows import read


def mean_corr(path, step):
    returns = np.diff(np.log(path[:, ::step]), axis=1)
    c = np.corrcoef(returns)
    return float(c[np.triu_indices(len(c), 1)].mean())


def packed(bars, flow, pressure):
    """Compact one stock. Absolute locked inventory is a stock, not a flow."""
    data = compact(bars, flow)
    waiting = 0
    for row, p in zip(data, pressure, strict=True):
        waiting += p["qualified"] - p["unqualified"]
        row.extend(
            [p["chase_filled"] + p["chase_passive"], p["sprint_filled"], waiting]
        )
    buf = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    return base64.b64encode(gzip.compress(buf, compresslevel=5, mtime=0)).decode(
        "ascii"
    )


def stages(series, prs, flow, u):
    p = np.array([[OPEN, *prices(col)] for col in series], dtype=float)
    require(
        p.shape == (10, 751) and np.isfinite(p).all() and p.min() > 0,
        "incomplete 20-tick tape",
    )
    primary = p[list(UNIVERSE)]
    for offset in range(0, 750, STAGE):
        a = offset * 4
        b = (offset + STAGE) * 4
        ident = {"seed": u["seed"], "stage": 1 + offset // STAGE}
        batch = primary[:, offset : offset + STAGE + 1]
        yield "order", list(compare_order(batch, **ident))
        sync = dict(
            ident,
            corr20=mean_corr(batch, 1),
            corr100=mean_corr(batch, 5),
            corr500=mean_corr(batch, 25),
            median_return=float(np.median(batch[:, -1] / batch[:, 0] - 1) * 100),
            rising=int((batch[:, -1] > batch[:, 0]).sum()),
        )
        yield "sync", [sync]
        for s, (col, ps, fl) in enumerate(zip(series, prs, flow, strict=True)):
            key = dict(ident, stock=s + 1)
            sub = col[a:b]
            pr = ps[a:b]
            px = p[s, offset : offset + STAGE + 1]
            waits = [n for n, _ in locked(ps[:b])][offset:]
            windows = blocks(px)
            kinds = classify(windows)
            labels = []
            for j, (xp, kind) in enumerate(zip(windows, kinds, strict=True)):
                st = offset + j * WINDOW
                begin = st * 20
                peak = int(np.argmax(xp))
                bottom = int(np.argmin(xp))
                focus = {3: peak, 4: bottom}.get(int(kind), WINDOW // 2)
                labels.append(
                    dict(
                        key,
                        start=begin,
                        end=begin + 999,
                        kind=KINDS[int(kind)],
                        first=xp[0] / 100,
                        last=xp[-1] / 100,
                        high=xp[peak] / 100,
                        low=xp[bottom] / 100,
                        focus=begin + 20 * focus - 1,
                        change=100 * (xp[-1] / xp[0] - 1),
                        range_pct=100 * (xp[peak] / xp[bottom] - 1),
                    )
                )
            yield "windows", labels
            volume = sum(r["volume"] for r in sub)
            yield (
                "activity",
                [
                    dict(
                        key,
                        first=px[0] / 100,
                        last=px[-1] / 100,
                        change=100 * (px[-1] / px[0] - 1),
                        min_price=px.min() / 100,
                        max_price=px.max() / 100,
                        volume=volume,
                        trades=sum(r["trades"] for r in sub),
                        live=sum(r["trades"] > 0 for r in sub),
                        body=sum(r["open"] != r["close"] for r in sub),
                        mean_abs20=100 * float(np.mean(np.abs(np.diff(px) / px[:-1]))),
                        drawdown=100
                        * float(np.min(px / np.maximum.accumulate(px) - 1)),
                        chase=sum(r["chase_filled"] + r["chase_passive"] for r in pr),
                        fast_exit=sum(r["sprint_filled"] for r in pr),
                        trend_profit=sum(r["profit_filled"] for r in fl[a:b]),
                        trend_net=sum(r["net_slots"][4] for r in sub),
                        income_net=sum(sum(r["net_slots"][:4]) for r in sub),
                        avg_waiting=mean(waits),
                        end_waiting=waits[-1],
                        two_sided=sum(r["two_sided"] for r in pr),
                        samples=sum(r["samples"] for r in pr),
                        spread=sum(r["spread_sum"] for r in pr),
                        **Counter(r["kind"] for r in labels),
                    )
                ],
            )
    for s, (col, ps) in enumerate(zip(series, prs, strict=True)):
        key = {"seed": u["seed"], "stock": s + 1}
        px = p[s]
        # Use tick 499 as the first endpoint for both overlapping universes
        # of interval lengths. Never pair the opening price with a future sample.
        center = np.array([r["mean_center"] for r in col[3::4]])
        events = label_a(col, ps, **key)
        signals = prospective(col, ps, **key)
        yield "peaks", events
        yield "surges", signals
        yield (
            "paths",
            [
                dict(
                    key,
                    close=col[-1]["close"] / 100,
                    final_vwap=px[-1] / 100,
                    change=100 * (px[-1] / OPEN - 1),
                    low=px.min() / 100,
                    high=px.max() / 100,
                    drawdown=100 * float(np.min(px / np.maximum.accumulate(px) - 1)),
                    a_count=len(events),
                    stable=sum(r["grids"] >= 3 for r in events),
                    strict=sum(r["strict"] for r in events),
                    triggers=len(signals),
                    **phase_stats(px[25:], center[24:]),
                )
            ],
        )


def order_effects(rows):
    # Resample whole markets, retaining synchronized stocks and all three stages.
    rng = np.random.default_rng(37200000)
    draws = rng.integers(0, len(HORIZON_SEEDS), (10000, len(HORIZON_SEEDS)))
    for threshold in (4, 6, 8):
        group = [r for r in rows if r["threshold"] == threshold]
        for width in (20, 100):
            for stat in (
                *KINDS,
                "wide",
                "trend",
                "turn",
                "abs_log_move",
                "typical_range",
            ):

                def gather(chunk, stat=stat, group=group):
                    return np.array(
                        [
                            sum(
                                r[stat]
                                for r in group
                                if r["seed"] == s and r["chunk"] == chunk
                            )
                            for s in HORIZON_SEEDS
                        ]
                    )

                a, b = gather(0), gather(width)
                if stat in ("abs_log_move", "typical_range"):
                    a, b = a / 3, b / 3
                    scalar = 1
                else:
                    scalar = 100 / 135
                delta = (a - b) * scalar
                ci = np.percentile(delta[draws].mean(axis=1), [2.5, 97.5])
                yield {
                    "threshold": threshold,
                    "chunk": width,
                    "stat": stat,
                    "real": a.mean() * scalar,
                    "shuffled": b.mean() * scalar,
                    "diff": delta.mean(),
                    "low": ci[0],
                    "high": ci[1],
                    "positive": int((delta > 0).sum()),
                }


def summaries(tables):
    for stage in (1, 2, 3):
        for group in ("nine", "S5", "all"):

            def kept(r, stage=stage, group=group):
                return r["stage"] == stage and (
                    group == "all" or ((r["stock"] == 5) == (group == "S5"))
                )

            act = [r for r in tables["activity"] if kept(r)]
            events = [r for r in tables["peaks"] if kept(r)]
            shots = [r for r in tables["surges"] if kept(r)]
            paths = {(r["seed"], r["stock"]) for r in events}
            kinds = Counter(r["kind"] for r in tables["windows"] if kept(r))

            def total(k, act=act):
                return sum(r[k] for r in act)

            yield dict(
                stage=stage,
                group=group,
                stocks=len(act),
                volume=total("volume"),
                trades=total("trades"),
                live=total("live"),
                body=total("body"),
                change=median(r["change"] for r in act),
                up_paths=sum(r["change"] > 0 for r in act),
                mean_abs20=mean(r["mean_abs20"] for r in act),
                median_drawdown=median(r["drawdown"] for r in act),
                chase=total("chase"),
                fast_exit=total("fast_exit"),
                chase_pct=100 * total("chase") / total("volume"),
                trend_profit=total("trend_profit"),
                avg_wait=total("avg_waiting") / len(act),
                income_net=total("income_net"),
                trend_net=total("trend_net"),
                spread=total("spread") / total("two_sided"),
                two_sides_pct=100 * total("two_sided") / total("samples"),
                events=len(events),
                paths=len(paths),
                seeds=len({s for s, _ in paths}),
                robust=sum(r["grids"] >= 3 for r in events),
                strict=sum(r["strict"] for r in events),
                triggers=len(shots),
                retrace=sum(r["roundtrip"] for r in shots),
                keepgoing=sum(r["continued"] for r in shots),
                **{k: kinds[k] for k in KINDS},
            )


def collect(folder):
    manifest = read(folder / "manifest.json")
    plans = list(jobs("horizon"))
    require(
        manifest["plan"] == "horizon"
        and manifest["jobs"] == list(manifest["runs"]) == [m.name for m in plans]
        and manifest["original"] == digest(SCENARIO)
        and not manifest.get("audit_controls", False),
        "different set of markets or changed scenario",
    )
    tables = defaultdict(list)
    tapes = {}
    for m in plans:
        work = folder / m.name
        check_files(folder, manifest, m)
        u = validate_run(work, m)
        require(
            u["audits"] == 1
            and not u["settings"]["shocks"]
            and u["pressure_log"]
            and not u["settings"]["freeze_personal"]
            and u["settings"]["noise"] > 0,
            "unexpected conditions",
        )
        details = read(work / "bars.json")
        bars, flow, log = (
            details["bars"],
            read(work / "flows.json"),
            read(work / "pressure.json"),
        )
        require(
            details["width"] == 5
            and details["stocks"] == [f"S{i + 1}" for i in range(10)],
            "stock order",
        )
        accounting = portfolio(work, m, u, bars, flow, {})
        for group, item in accounting.items():
            tables["groups"].append(dict(seed=m.seed, group=group, **item))
        timing = manifest["runs"][m.name]
        tables["runs"].append(
            dict(
                seed=m.seed,
                threads=u["threads"],
                ticks=u["ticks"],
                seconds=timing["seconds"],
                engine=u["engine_seconds"],
                accounts=u["accounts"],
                earners=u["earners"],
                trades=u["trades"],
                audited_ticks=u["audited_account_ticks"],
                final_checks=u["audits"],
                bytes=sum((work / file).stat().st_size for file in m.files),
                **{
                    k: sum(r[k] for r in u["groups"].values())
                    for k in (
                        "skipped",
                        "rejects",
                        "decisions",
                        "orders",
                        "over_budget",
                    )
                },
            )
        )
        for name, rows in stages(bars, log, flow, u):
            tables[name].extend(rows)
        for s in range(10):
            tapes[f"{m.seed}-{s + 1}"] = packed(bars[s], flow[s], log[s])
        print("Verified", m.name, u["trades"], flush=True)
    tables["effects"] = list(order_effects(tables["order"]))
    tables["stages"] = list(summaries(tables))
    totals = {
        k: sum(row[k] for row in tables["runs"])
        for k in (
            "skipped",
            "rejects",
            "decisions",
            "orders",
            "trades",
            "bytes",
            "audited_ticks",
            "over_budget",
        )
    }
    require(
        totals["skipped"] == totals["audited_ticks"] == totals["rejects"] == 0,
        "execution check",
    )
    require(
        len(tables["windows"]) == 1500 and len(tapes) == len(tables["paths"]) == 100,
        "missing paths",
    )
    time_spans = list(manifest["runs"].values())
    meta = dict(
        binary=manifest["binary"],
        original=manifest["original"],
        manifest=digest(folder / "manifest.json"),
        workers=manifest["workers"],
        seeds=HORIZON_SEEDS,
        elapsed_s=(
            max(r["finished_ns"] for r in time_spans)
            - min(r["started_ns"] for r in time_spans)
        )
        / 1e9,
        overlap_s=max(
            0,
            (
                min(r["finished_ns"] for r in time_spans)
                - max(r["started_ns"] for r in time_spans)
            )
            / 1e9,
        ),
        draws=DRAWS,
        period=5,
        stocks=10,
        ticks=15000,
        **totals,
    )
    return meta, tables, tapes


def dump(x):
    return json.dumps(
        x, default=lambda v: v.item(), allow_nan=False, separators=(",", ":")
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs",
        type=Path,
        required=True,
        help="study root containing horizon/manifest.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new directory for tables and replay data",
    )
    args = parser.parse_args()
    if args.out.exists():
        parser.error("use a new output directory")
    meta, tables, tapes = collect(args.runs / "horizon")
    args.out.mkdir(parents=True, exist_ok=False)
    for name, rows in tables.items():
        write_csv(args.out / (name + ".csv"), rows)
    package = {"meta": meta, "data": tapes}
    for k in ("paths", "windows", "peaks", "surges"):
        package[k] = [
            {
                name: round(float(val), 7) if isinstance(val, float) else val
                for name, val in r.items()
            }
            for r in tables[k]
        ]
    (args.out / "data.js").write_text(
        "window.horizonPack=" + dump(package) + ";\n", encoding="utf8"
    )
    (args.out / "summary.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf8"
    )
    print(meta)


if __name__ == "__main__":
    main()
