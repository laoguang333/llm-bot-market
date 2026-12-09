"""Report submitted quotes, executed candles, intervention outcomes and paired costs."""

import argparse
import gzip
import json
import os
from pathlib import Path
from statistics import median

from acceptance_report import events, natural, reference, strategies
from intent_report import path_rows, resistance, summary
from quote_study import ARMS, CODES, ROOT, STAGES, check, windows_build_budget
from waves_figures import SHADE, draw, np, plt, style

DEST = ROOT / "docs/retail-quotes"
LABELS = {
    "base25": "原报价",
    "redraw25": "逐单重抽档位和市价倾向",
    "personal25": "固定个人报价类型",
    "liqdraw": "逐单独立抽报价条件",
    "liqgroup": "八组分别改变报价条件",
    "liqcommon": "全市场共同报价条件",
    "liqchart": "按个人两线变化调整报价",
    "chartlevels": "按图形调整档位",
    "chartmarket": "按图形调整市价比例",
    "protected": "按图形调整，追价有限",
}


def read(folder, code, name, seed):
    with gzip.open(folder / f"{code}-{name}-{seed}.json.gz") as f:
        w = json.load(f)
    check(w)
    return w


def bearish(b):
    mirrored = b[:, :, :5].copy()
    mirrored[:, :, :4] = -b[:, :, [0, 2, 1, 3]]
    return events(mirrored)["bull"]


def midpoint_events(paths):
    out = {
        "events": 0,
        "two_midpoints": 0,
        "half_body_same_direction": 0,
        "full_threshold": 0,
    }
    for path in paths:
        if "mid_close_twice" not in path:
            return None
        bars = np.asarray(path["bars"])
        mid = path["mid_close_twice"]
        for start in range(0, len(bars), 60):
            for t in range(start + 20, start + 50):
                pre = bars[t - 20 : t]
                scale = (pre[:, 1] - pre[:, 2]).mean()
                body = bars[t, 3] - bars[t, 0]
                if scale <= 0 or pre[:, 4].mean() <= 0 or abs(body) < 1.5 * scale:
                    continue
                out["events"] += 1
                if mid[t] is not None and mid[t - 1] is not None:
                    out["two_midpoints"] += 1
                    change = (mid[t] - mid[t - 1]) * np.sign(body) / 2
                    out["half_body_same_direction"] += int(change >= abs(body) * 0.5)
                    out["full_threshold"] += int(change >= 1.5 * scale)
    return out


def real_midpoints():
    from activity_data import windows
    from retail_data import SOURCE, TICK, digest, duckdb

    scales = json.loads((ROOT / "docs/retail-acceptance/scale.json").read_text("utf8"))
    result = {}
    with duckdb.connect(config={"threads": 2}) as db:
        for code in CODES:
            minute, tick = SOURCE / f"{code}.parquet", TICK / f"{code}.parquet"
            assert digest(minute) == scales[code]["minute_hash"]
            assert digest(tick) == scales[code]["tick_hash"]
            # Source minute numbers label the end of a minute on the 18:00 clock.
            data = db.execute(
                """
                with snapshots as (
                    select day, contract, ((epoch(cast(time as time))::bigint + 21600)
                        % 86400) // 60 + 1 as minute,
                        arg_max(struct_pack(px := LastPrice, b := BidPrice1, a := AskPrice1,
                            bq := BidVolume1, aq := AskVolume1), sequence) as final
                    from read_parquet(?) where day between 20260901 and 20261030
                    group by day, contract, minute
                )
                select m.day, m.minute, m.contract, raw_high, raw_low, raw_close, volume_source,
                    case when abs(raw_close - final.px) < 0.00001 and final.bq > 0
                        and final.aq > 0 and final.a > final.b and final.b > 0
                        then final.b + final.a else 'NaN'::double end as mid2
                from read_parquet(?) m left join snapshots using (day, minute, contract)
                where m.day between 20260901 and 20261030 order by m.day, m.minute
            """,
                [str(tick), str(minute)],
            ).fetchnumpy()
            bars, _ = windows(data, 20260831)
            mids, _ = windows({**data, "volume_source": data["mid2"]}, 20260831)
            flat = mids[:, :, 4].ravel()
            matched = np.isfinite(flat)
            path = {
                "bars": bars.reshape(-1, 5),
                "mid_close_twice": [
                    v if ok else None for v, ok in zip(flat, matched, strict=True)
                ],
            }
            bull = events(bars)["bull"]
            bear = bearish(bars)
            counts = midpoint_events([path])
            assert counts["events"] == bull["count"] + bear["count"]
            result[code] = {
                **counts,
                "eligible": bull["eligible"],
                "bull": bull["count"],
                "bear": bear["count"],
                "matched_minutes": int(matched.sum()),
                "minutes": len(flat),
            }
    return result


def report(folder, stage, names):
    cal, ref = reference(20260701, 20260831), reference(20260901, 20261030)
    codes = ["v"] if stage == "screen" else CODES
    results = {}
    for name in names:
        products, groups, rows = {}, [], []
        for code in codes:
            worlds = [read(folder, code, name, s) for s in STAGES[stage]]
            groups.append(worlds)
            idle = [w["paths"][0] for w in worlds]
            b = np.array([p["bars"] for p in idle]).reshape(-1, 60, 13)
            sample = natural(b, cal[code], ref[code], b)
            bear = bearish(b)
            rs = [
                r
                for w in worlds
                for r in path_rows(w, {"mode": name, "paths": w["paths"]}, code)
            ]
            rows.extend(rs)
            order = [p["orders"] for p in idle]
            lots = {
                k: sum(o[k] for o in order)
                for k in ("market", "limit", "market_filled", "posted", "limit_crossed")
            }
            total = lots["market"] + lots["limit"]
            summed_depth = float(b[:, :, 7].sum())
            samples = int(b[:, :, 5].sum())
            products[code] = {
                "natural": sample,
                "bear": bear,
                "real_bear": bearish(ref[code]),
                "mid_events": midpoint_events(idle),
                "median_range_ticks": float(np.median(b[:, :, 1] - b[:, :, 2])),
                "volume": float(np.median(b[:, :, 4])),
                "real_volume": float(np.median(ref[code][:, :, 4])),
                "lots": lots,
                "market_share": lots["market"] / total,
                "through_limit_share": sum(o.get("through", 0) for o in order)
                / lots["limit"],
                "market_fill": lots["market_filled"] / lots["market"]
                if lots["market"]
                else None,
                "distance_shares": (
                    np.sum([o["distances"] for o in order], axis=0) / lots["limit"]
                ).tolist(),
                "spread": b[:, :, 6].sum().item() / samples if samples else None,
                "depth_per_side": summed_depth / (2 * samples) if samples else None,
                "two_sided": samples / (30 * b.shape[0] * 60),
                "floor": sum(w["warm"]["floor_minutes"] > 0 for w in worlds),
                "warm_end": [w["warm"]["close"][-1] for w in worlds],
                "waves": summary(rs),
                "resistance": resistance(rs),
                "impacts": [summary(rs[i::3])["impact"] for i in range(3)],
                "classic": {
                    r["rule"]: median(w["rules"][j]["net"] for w in worlds)
                    for j, r in enumerate(worlds[0]["rules"])
                },
                "path_scores": [
                    {
                        "seed": w["job"]["seed"],
                        "bull": events(
                            np.array([w["paths"][0]["bars"]]).reshape(-1, 60, 13)
                        )["bull"]["count"],
                        "fill": [
                            r["filled"] / r["q"]
                            for r in rs
                            if r["seed"] == w["job"]["seed"]
                        ],
                    }
                    for w in worlds
                ],
            }
        results[name] = {
            "products": products,
            "waves": summary(rows),
            "resistance": resistance(rows),
            "by_wave": [summary(rows[i::3]) for i in range(3)],
        }
        if stage == "confirm":
            results[name]["strategies"] = strategies(groups)
    return results


def plot(folder, names):
    plt.rcParams.update(
        {
            "font.sans-serif": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "font.size": 9,
        }
    )
    fig = plt.figure(figsize=(12, 2.9 * len(names)), layout="constrained")
    grid = fig.add_gridspec(len(names), 2, width_ratios=[1, 1.8])
    seed = STAGES["confirm"][0]
    for i, name in enumerate(names):
        w = read(folder, "v", name, seed)
        for j, (a, z, width) in enumerate([(0, 80, 1), (50, 250, 2)]):
            sub = grid[i, j].subgridspec(2, 1, height_ratios=[3, 1], hspace=0.03)
            ax = fig.add_subplot(sub[0])
            vol = fig.add_subplot(sub[1], sharex=ax)
            b = np.array(w["paths"][3 if j else 0]["bars"])
            if j:
                for k in range(3):
                    for axis in (ax, vol):
                        axis.axvspan(60 + 50 * k, 90 + 50 * k, color=SHADE)
            draw(ax, b[a:z], a, width, vol)
            for axis in (ax, vol):
                style(axis)
                axis.set_xlim(a, z)
            if not j:
                mids = w["paths"][0].get("mid_close_twice", [])
                if mids:
                    mid = np.array(
                        [v / 2 if v is not None else np.nan for v in mids[a:z]]
                    )
                    ax.plot(
                        np.arange(a, z) + 0.5, mid, color="#285996", lw=0.9, alpha=0.85
                    )
            ax.set_title(
                LABELS.get(name, name)
                + "　"
                + ("三波各以 11,000 手为目标" if j else "散户自由交易"),
                loc="left",
            )
            ax.set_ylabel("模拟价格")
            vol.set_ylabel("手数")
            ax.tick_params(labelbottom=False)
    fig.suptitle(
        f"PVC · 90,000 户 · 固定种子 {seed} · 各图独立纵轴\n左侧为一分钟 K 线，蓝线为分钟末买卖中点。右侧为两分钟 K 线，金色为买入时段，深蓝柱为大户成交量。"
    )
    fig.savefig(DEST / "pvc.png", dpi=140)
    plt.close(fig)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("stage", choices=STAGES)
    p.add_argument("arms", nargs="+", choices=ARMS)
    p.add_argument("--plot", nargs="+", choices=ARMS)
    p.add_argument("--real-mid", action="store_true")
    args = p.parse_args()
    if os.name == "nt":
        windows_build_budget()
    result = report(args.folder, args.stage, args.arms)
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / f"{args.stage}.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )
    if args.plot:
        plot(args.folder, args.plot)
    if args.real_mid:
        (DEST / "real-midpoints.json").write_text(
            json.dumps(real_midpoints(), indent=2) + "\n", "utf8"
        )
