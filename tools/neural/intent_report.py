"""Summarise private reservation prices and target holdings against matched stops."""

import gzip
import json
import os
from statistics import median

import numpy as np
from acceptance_report import natural, reference, strategies
from intent_run import CODES, DEST, FOLLOW_MODES, MODES, arguments, seeds_for, validate
from retail_run import windows_build_budget


def phase_after_stop(displacement, unit, crosses):
    if unit <= 0:
        return "unscaled"
    if displacement >= unit:
        return "up"
    if displacement <= -unit:
        return "down"
    return "range" if crosses >= 2 else "flat"


def path_rows(d, arm, code):
    q = next(iter(d["job"]["acceptance"].values()))
    full = np.array(arm["paths"][3]["bars"])
    result = []
    for i in range(3):
        start = 60 + 50 * i
        pre = full[start - 20 : start]
        push = full[start : start + 30]
        rest = full[start + 30 : start + 50]
        # Extend that particular pause without accidentally counting the next purchase.
        release60 = arm["paths"][i + 1]["bars"][start + 30 + 59][3]
        stopped = np.array(arm["paths"][i]["bars"])
        unit = float(np.mean(pre[:, 1] - pre[:, 2]))
        price = int(push[-1, 3])
        initial = int(push[0, 0])
        lots = int(push[:, 9].sum())
        support, old, new, opened, covered = arm["paths"][3]["support"][i]
        decisions = arm["paths"][3]["decisions"]
        active, met, sold, bought = (
            np.array(decisions)[start : start + 30].sum(0).tolist()
        )
        extra = {
            "active": active,
            "already_at_goal": met,
            "bull_long_sold": sold,
            "bear_short_bought": bought,
            "passive_open": opened,
            "passive_cover": covered,
        }
        displacement = int(rest[-1, 3]) - price
        center = np.sign(rest[:, 3] - np.median(rest[:, 3]))
        center = center[center != 0]
        crosses = int((center[1:] * center[:-1] < 0).sum())
        breakout = bool(
            unit > 0 and price > pre[:, 1].max() and price - initial >= 2 * unit
        )
        phase = phase_after_stop(displacement, unit, crosses)
        result.append(
            dict(
                code=code,
                seed=d["job"]["seed"],
                mode=arm["mode"],
                wave=i + 1,
                q=q,
                first=initial,
                end=price,
                unit=unit,
                filled=lots,
                enough=lots >= 0.9 * q,
                impact=(price - int(stopped[start + 29, 3])) * 1000 / lots
                if lots
                else None,
                push_pct=100 * (price / initial - 1),
                release_pct=100 * displacement / price,
                release60_pct=100 * (release60 / price - 1),
                breakout=breakout,
                held_break=bool(rest[-1, 3] > pre[:, 1].max()),
                held60=bool(release60 > pre[:, 1].max()),
                high_range=bool(
                    phase == "range"
                    and np.median(rest[:, 3]) >= np.median(pre[:, 3]) + unit
                ),
                outcome=phase,
                waiting=support,
                old_fills=old,
                new_fills=new,
                touched=bool(rest[:, 2].min() < price),
                lower=bool(unit > 0 and rest[:, 2].min() <= price - unit),
                pause_volume=int(rest[:, 4].sum()),
                pause_lots=int(rest[:, 9].sum()),
                **extra,
            )
        )
    return result


def summary(rows):
    valid = [r for r in rows if r["impact"] is not None]
    broken = [r for r in rows if r["breakout"]]

    def outcomes(data):
        return {
            k: sum(r["outcome"] == k for r in data)
            for k in ("up", "range", "down", "flat", "unscaled")
        }

    active = sum(r["active"] for r in rows)
    extra = {
        "at_goal_fraction": sum(r["already_at_goal"] for r in rows) / active
        if active
        else None,
        "bull_long_sold": median(r["bull_long_sold"] for r in rows),
        "bear_short_bought": median(r["bear_short_bought"] for r in rows),
        "passive_open": median(r["passive_open"] for r in rows),
        "passive_cover": median(r["passive_cover"] for r in rows),
    }
    return dict(
        **extra,
        n=len(rows),
        enough=sum(r["enough"] for r in rows),
        filled=median(r["filled"] for r in rows),
        impact=median(r["impact"] for r in valid) if valid else None,
        pricing_paths=len(valid),
        push_pct=median(r["push_pct"] for r in rows),
        release_pct=median(r["release_pct"] for r in rows),
        release60_pct=median(r["release60_pct"] for r in rows),
        breaks_held60=sum(r["held60"] for r in broken),
        high_ranges=sum(r["high_range"] for r in broken),
        all_outcomes=outcomes(rows),
        breaks=len(broken),
        held=sum(r["held_break"] for r in broken),
        break_outcomes=outcomes(broken),
        touched=sum(r["touched"] for r in rows),
        existing_hit=sum(r["old_fills"] > 0 for r in rows),
        new_hit=sum(r["new_fills"] > 0 for r in rows),
        waiting=median(r["waiting"] for r in rows),
        old_fills=median(r["old_fills"] for r in rows),
        new_fills=median(r["new_fills"] for r in rows),
        old_fill_fraction=sum(r["old_fills"] for r in rows)
        / max(1, sum(r["waiting"] for r in rows)),
    )


def resistance(rows):
    rs = [rows[i : i + 3] for i in range(0, len(rows), 3)]
    result = {}
    for i in (1, 2):
        enough = [p for p in rs if p[0]["enough"] and p[i]["enough"]]
        positive = [p for p in enough if p[0]["impact"] > 0]
        result[str(i + 1)] = {
            "enough": len(enough),
            "positive_first": len(positive),
            "harder": sum(p[i]["impact"] < p[0]["impact"] for p in enough),
            "reduced_quarter": sum(
                p[i]["impact"] <= 0.75 * p[0]["impact"] for p in positive
            ),
            "median_difference": median(p[i]["impact"] - p[0]["impact"] for p in enough)
            if enough
            else None,
        }
    return result


def main(folder, stage):
    modes = MODES if stage == "primary" else FOLLOW_MODES
    seeds = seeds_for(stage)
    cal = reference(20260701, 20260831)
    ref = reference(20260901, 20261030)
    results = {mode: {"products": {}} for mode in modes}
    groups = {mode: [] for mode in modes}
    rows = []
    for code in CODES:
        bymode = {mode: [] for mode in modes}
        for seed in seeds:
            with gzip.open(folder / f"{code}-{seed}.json.gz") as f:
                d = json.load(f)
            validate(d)
            for a in d["arms"]:
                bymode[a["mode"]].append(a)
                rows.extend(path_rows(d, a, code))
        for mode, arms in bymode.items():
            bars = np.array([a["paths"][0]["bars"] for a in arms]).reshape(-1, 60, 13)
            nat = natural(bars, cal[code], ref[code], bars)
            nat["median_volume"] = float(np.median(bars[:, :, 4]))
            nat["real_median_volume"] = float(np.median(ref[code][:, :, 4]))
            nat["minute_range_pct"] = float(
                np.median(100 * (bars[:, :, 1] - bars[:, :, 2]) / bars[:, :, 0])
            )
            nat["real_minute_range_pct"] = float(
                np.median(
                    100 * (ref[code][:, :, 1] - ref[code][:, :, 2]) / ref[code][:, :, 0]
                )
            )
            rs = [r for r in rows if r["code"] == code and r["mode"] == mode]
            results[mode]["products"][code] = {
                "natural": nat,
                "waves": [summary(rs[i::3]) for i in range(3)],
                "resistance": resistance(rs),
            }
            groups[mode].append([{"rules": [a["grid"]]} for a in arms])
    for mode in modes:
        rs = [r for r in rows if r["mode"] == mode]
        results[mode].update(
            waves=[summary(rs[i::3]) for i in range(3)],
            all_waves=summary(rs),
            resistance=resistance(rs),
            grid=strategies(groups[mode])["grid"],
        )
        results[mode]["grid"]["paths"] = [
            {"product": code, "seed": seed, **world["rules"][0]}
            for code, worlds in zip(CODES, groups[mode], strict=True)
            for seed, world in zip(seeds, worlds, strict=True)
        ]
    suffix = "" if stage == "primary" else "-" + stage
    (DEST / f"results{suffix}.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        "utf8",
    )
    with gzip.open(DEST / f"waves{suffix}.json.gz", "wt", encoding="utf8") as f:
        json.dump(rows, f, separators=(",", ":"), allow_nan=False)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    args = arguments()
    main(args.folder, args.stage)
