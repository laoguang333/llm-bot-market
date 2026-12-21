"""Verify the isolated population experiments and export a portable K-line workbook."""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import json
import shutil
from collections import defaultdict
from pathlib import Path

from dividend_lab import ROOT
from dividend_profile_metrics import (
    activity,
    cohorts,
    load_accounts,
    measures,
    preference_slices,
    rounded,
)
from dividend_profiles import ARMS, EVALUATION, checked_markets
from dividend_window_report import (
    FRACTIONS,
    avg,
    horizons,
    paired,
    pct,
    series_for_page,
    spectrum,
    summarize_spectra,
)
from dividend_windows import read

RESULTS = ROOT / "docs" / "dividend-lab"
CHART_SEEDS = EVALUATION[:2]
PLANS = ("smoke", "development", "evaluation", "events", "long")
WINDOWS = ("base", "quiet")
COMPARISONS = (
    ("memory", "control"),
    ("mix0", "control"),
    ("mix0", "memory"),
    ("mix40", "control"),
    ("mix40", "mix0"),
    ("mix40", "memory40"),
    ("mix40", "control40"),
    ("mix40", "common40"),
    ("mix40", "norisk40"),
    ("mix60", "mix40"),
    ("mix80", "mix40"),
)
KEYS = (
    "trades",
    "late_turnover",
    "late_active_pct",
    "two_sided_pct",
    "spread_cents",
    "thinner_depth",
    "three_moves_pct",
    "same20_pct",
    "same20_vwap_pct",
    "same40_vwap_pct",
    "move100_pct",
    "efficiency_pct",
    "level_corr",
    "center_corr",
    "change_corr",
    "flat_move_pct",
    "opposite_pct",
    "untreated_move_pct",
    "over10_pct",
    "s3_799_859",
    "s3_859_1099",
    "s3_1099_1999",
    "s3_center_change_after",
)


def digest_json(obj):
    return hashlib.sha256(json.dumps(obj, separators=(",", ":")).encode()).digest()


def table(path, rows):
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def grouped(rows, dimensions, columns):
    sets = defaultdict(list)
    for row in rows:
        sets["/".join(row[k] for k in dimensions)].append(row)
    return {
        label: rounded(
            {"runs": len(rr), **{k: avg(r.get(k) for r in rr) for k in columns}}
        )
        for label, rr in sets.items()
    }


def chart_sample(bars, people, profiles, measured):
    light = series_for_page(bars, people)
    light["center"] = [
        [
            [round(b["mean_center"], 4), round(b["positive_fraction"] * 100, 3)]
            for b in series
        ]
        for series in bars
    ]
    light["flow"] = [
        [
            [
                *b["net_slots"],
                b["net_early"],
                b["net_late"],
                b["net_resilient"],
                b["net_oracle"],
                b["net_chart"],
            ]
            for b in series
        ]
        for series in bars
    ]
    light["styles"] = profiles
    light["market"] = {k: measured[k] for k in ("trading_only", "late_active_pct")}
    return light


def event_pairs(rows):
    prices = {(r["seed"], r["mode"], r["case"]): r for r in rows}
    for seed in EVALUATION:
        for mode in ("control", "mix0", "mix40", "mix60"):
            if (seed, mode, "absent") not in prices:
                continue
            zero = prices[seed, mode, "absent"]
            for case in ("base", "instant"):
                r = prices[seed, mode, case]
                row = {"seed": seed, "mode": mode, "case": case}
                for t in [799, 804, 819, 839, 859, 899, 999, 1099, 1199, 1499, 1999]:
                    v = r[f"s3_p{t}"]
                    without = zero[f"s3_p{t}"]
                    row[f"premium_pct_{t}"] = pct(without, v)
                    row[f"premium_cents_{t}"] = (
                        None if v is None or without is None else v - without
                    )
                yield rounded(row)


def paired_check(known, k, digest):
    if known.setdefault(k, digest) != digest:
        raise ValueError(f"unpaired exogenous state or calendar for {k}")


def analyze(root, plans, charts):
    markets = []
    styles = []
    preferences = []
    audits = []
    spectra = defaultdict(list)
    shared = {}
    data = {}
    for m, d, u in checked_markets(root, plans):
        seed, case, mode = m.seed, m.case, m.arm
        sample = read(d / "bars.json")["bars"]
        people = activity(d, m, u)
        group, sig = load_accounts(d, m, u, sample)
        prof = cohorts(group)
        metrics = measures(m, u, sample, people)
        if m.audit or d.parent.name == "smoke":
            learned = 0
            if m.audit:
                with (d / "learning.csv").open(encoding="utf-8", newline="") as file:
                    learned = sum(int(row["n"]) for row in csv.DictReader(file))
                if m.threads == 1 and learned != u["earners"] * 10 * 3 * (
                    m.ticks // 20
                ):
                    raise ValueError("unexpected private estimates in learning audit")
            audits.append(
                {
                    "run": m.name(),
                    "trades": u["trades"],
                    "account_ticks": u["audited_account_ticks"],
                    "estimate_samples": learned,
                    "skipped": sum(g["skipped"] for g in u["groups"].values()),
                    "rejected": metrics["rejects"],
                }
            )
            continue
        # Verify equal active sets per tick in aggregate and equal calendar seed.
        paired_check(
            shared,
            ("clock", seed, m.ticks),
            digest_json([(p["active"], p["entered"]) for p in people]),
        )
        paired_check(
            shared, ("ranks", seed), digest_json([(s[0], s[1] % 4) for s in sig])
        )
        pct_trading = ARMS[mode][1]
        # The passive strategy on a retained personal contract must pay the
        # same integer amount even if a different fraction of peers are paid.
        for account, slot, payment, *_ in sig:
            if slot < 4:
                paired_check(shared, ("payout", seed, case, account), payment)
        paired_check(
            shared,
            ("people", seed, pct_trading),
            digest_json([(s[0], s[1]) for s in sig]),
        )
        paired_check(
            shared, ("hold", seed, case, pct_trading), digest_json([s[2] for s in sig])
        )
        if ARMS[mode][0] == "mixed":
            paired_check(
                shared, ("risk", seed, pct_trading), digest_json([s[7:] for s in sig])
            )
            if mode != "common40":
                paired_check(
                    shared,
                    ("signals", seed, pct_trading),
                    digest_json([s[3:] for s in sig]),
                )
        paired_check(
            shared,
            ("income", seed, case, pct_trading),
            digest_json(
                [[tuple(b[k] for k in FRACTIONS) for b in col] for col in sample]
            ),
        )
        if case in ("base", "absent", "instant"):
            paired_check(
                shared,
                ("preS3", seed, mode),
                digest_json([col[:160] for col in sample]),
            )
        tag = {"plan": d.parent.name, "seed": seed, "case": case, "mode": mode}
        if (
            tag["plan"] == "evaluation"
            and case == "base"
            and mode in ("mix40", "norisk40")
        ):
            preferences.extend({**tag, **r} for r in preference_slices(group))
        if case in WINDOWS:
            h = horizons(sample)
            metrics.update(
                {
                    "same20_pct": h["close"]["20"]["three_moves_pct"],
                    "same20_vwap_pct": h["vwap"]["20"]["three_moves_pct"],
                    "same40_vwap_pct": h["vwap"]["40"]["three_moves_pct"],
                }
            )
            if seed in EVALUATION and case == "quiet":
                spectra[mode].extend(spectrum(sample))
        markets.append({**tag, **metrics})
        styles.extend({**tag, **row} for row in prof)
        if charts and seed in CHART_SEEDS and case != "long":
            key = mode if case in WINDOWS else case + "-" + mode
            series = data.setdefault(str(seed), {}).setdefault(
                "quiet" if case == "quiet" else "base", {}
            )
            series[key] = chart_sample(sample, people, prof, metrics)

    summaries = grouped(
        markets,
        ("plan", "case", "mode"),
        [k for k in dict.fromkeys(k for r in markets for k in r) if k not in tag],
    )
    performance = grouped(
        styles,
        ("plan", "case", "mode", "style"),
        [k for k in styles[0] if k not in tag and k != "style"],
    )
    comparison = {}
    for case in WINDOWS:
        rows = [r for r in markets if r["case"] == case and r["plan"] == "evaluation"]
        if rows:
            for a, b in COMPARISONS:
                comparison[f"{case}/{a}-{b}"] = {k: paired(rows, a, b, k) for k in KEYS}
    pairs = list(event_pairs(markets))
    events = grouped(pairs, ("case", "mode"), list(pairs[0])[3:]) if pairs else {}
    result = {
        "runs": len(markets) + len(audits),
        "audits": audits,
        "markets": summaries,
        "performance": performance,
        "paired": comparison,
        "s3": events,
        "spectra": summarize_spectra(spectra),
    }
    return markets, styles, pairs, result, data, preferences


def bundle(data, dest):
    # Embed compressed local data. The page never performs an HTTP request.
    def pack(info):
        raw = json.dumps(info, separators=(",", ":"), allow_nan=False).encode("ascii")
        return base64.b64encode(gzip.compress(raw, compresslevel=6, mtime=0)).decode(
            "ascii"
        )

    (dest / "profile-data.js").write_text(
        "window.PROFILE_PACKS="
        + json.dumps({k: pack(v) for k, v in data.items()})
        + ";\n",
        encoding="utf-8",
    )
    for name in (
        "profiles.html",
        "profiles.css",
        "profiles.js",
        "windows.js",
        "windows-page.js",
        "windows.css",
    ):
        contents = (RESULTS / name).read_text(encoding="utf-8")
        if name == "profiles.html":
            contents = contents.replace("../../tools/debugger/vendor/", "").replace(
                'href="index.html"',
                'href="' + (RESULTS / "index.html").resolve().as_uri() + '"',
            )
        (dest / name).write_text(contents, encoding="utf-8")
    for name in (
        "echarts-5.6.0.min.js",
        "ECHARTS-LICENSE",
        "ECHARTS-NOTICE",
        "source.json",
    ):
        shutil.copy2(ROOT / "tools" / "debugger" / "vendor" / name, dest)


def costs(root):
    metadata = read(root / "cost" / "manifest.json")
    reference = read(root / "evaluation" / "manifest.json")
    if (
        metadata["workers"] != 1
        or metadata["executable_sha256"] != reference["executable_sha256"]
    ):
        raise ValueError("timings require identical input binaries and serial trials")
    for m, _, info in checked_markets(root, ["cost"]):
        trial = metadata["runs"][m.name()]
        if m.threads == 1:
            original = reference["runs"][m.name()]
            for file in ("bars.json", "accounts.jsonl", "activity.json"):
                if trial["files"][file] != original["files"][file]:
                    raise ValueError(f"serial replay differed for {m.name()} in {file}")
        groups = info["groups"].values()
        yield rounded(
            {
                "seed": m.seed,
                "threads": m.threads,
                "mode": m.arm,
                "accounts": info["accounts"],
                "ticks": info["ticks"],
                "wall": trial["seconds"],
                "engine": info["engine_seconds"],
                "through_report": info["through_report_seconds"],
                "trades": info["trades"],
                "orders": sum(r["orders"] for r in groups),
                "trading_decisions": info["activity"]["ordinary"]["active"],
                "seat_decisions": info["activity"]["seats"]["active"],
                "skipped": sum(r["skipped"] for r in groups),
                "over_budget": sum(r["over_budget"] for r in groups),
                "rejected": sum(r["rejects"] for r in groups),
            }
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    markets, styles, pairs, summary, data, preferences = analyze(args.runs, PLANS, True)
    summary["costs"] = list(costs(args.runs))
    summary["runs"] += len(summary["costs"])
    dest = args.out
    dest.mkdir(parents=True, exist_ok=False)
    table(dest / "profiles.csv", markets)
    table(dest / "profile-groups.csv", styles)
    table(dest / "profile-events.csv", pairs)
    table(dest / "profile-preferences.csv", preferences)
    table(dest / "profile-costs.csv", summary["costs"])
    (dest / "profiles.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8"
    )
    bundle(data, dest)
    print(
        f"Verified {summary['runs']} markets and {len(styles)} strategy groups in {dest}"
    )


if __name__ == "__main__":
    main()
