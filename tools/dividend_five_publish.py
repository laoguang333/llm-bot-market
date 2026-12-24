"""Merge verified batches into a five-stock replay and a reproducible overview."""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from dividend_five_cases import casebook
from dividend_five_check import centers, read, require
from dividend_five_history import QUOTE_ARMS, history, plot, plot_quotes
from dividend_five_report import csv_file, portable, replay_data
from dividend_lab import digest


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def continuity(levels, width):
    """Every possible start. A single stock must meet a test for the whole window."""
    require(2 <= width <= levels.shape[1], "invalid continuity window")

    def whole(mask, size):
        prefix = np.pad(np.cumsum(mask, axis=1), ((0, 0), (1, 0)))
        return prefix[:, size:] - prefix[:, :-size] == size

    def count(mask):
        return int(np.count_nonzero(mask.any(axis=0)))

    positive = whole(levels > 0, width)
    delta = np.diff(levels, axis=1)
    rising = whole(delta > 0, width - 1)
    moving = rising | whole(delta < 0, width - 1)
    return {
        "width": width,
        "windows": levels.shape[1] - width + 1,
        "positive": count(positive),
        "monotone": count(moving),
        "positive_monotone": count(positive & moving),
        "rising": count(rising),
    }


def quarters(market, tape, events, samples):
    """Report consecutive quarters, splitting on complete 5-tick bars."""
    row = market["row"]
    n = len(tape["people"])
    for q in range(4):
        left, right = n * q // 4, n * (q + 1) // 4
        if left == right:
            continue
        start, end = left * 5, min(row["ticks"], right * 5)
        batch = [e for e in events if start <= e["tick"] < end]
        counts = Counter(e["kind"] for e in batch)
        exits = [e for e in batch if e["kind"] == "exit"]
        people = tape["people"][left:right]
        require(
            counts["exit"] == sum(b[3] for b in people)
            and counts["entry"] == sum(b[4] for b in people),
            "chart turnover mismatch",
        )
        bars = [b for series in tape["series"] for b in series[left:right]]
        balances = [v for v in samples if start <= int(v["tick"]) < end]
        count = sum(int(v["count"]) for v in balances)
        yield {
            "seed": row["seed"],
            "arm": row["arm"],
            "quarter": q + 1,
            "start": start,
            "end": end - 1,
            "trades": sum(b[6] for b in bars),
            "volume": sum(b[4] for b in bars),
            "occupied_bars": sum(b[4] > 0 for b in bars) / len(bars),
            "min_trading": min(b[5] for b in people),
            "end_trading": people[-1][0],
            "end_vacant": people[-1][2],
            "stops": counts["stop"],
            "hard_stops": sum(
                e["kind"] == "stop"
                and (e["entry_equity"] - e["equity"]) * 10000
                >= max(1, e["entry_equity"]) * e["loss_bps"]
                for e in batch
            ),
            "recent_only": sum(
                e["kind"] == "stop" and e["equity"] >= e["entry_equity"] for e in batch
            ),
            "exits": counts["exit"],
            "entries": counts["entry"],
            "successor_exits": sum(e["generation"] > 0 for e in exits),
            "exit_below_entry": sum(e["equity"] < e["entry_equity"] for e in exits),
            "exit_below_review": sum(e["equity"] < e["review_equity"] for e in exits),
            "sold_shares": sum(e["sold"] for e in exits),
            "no_free_cash": sum(int(v["fully_reserved"]) for v in balances) / count
            if count
            else None,
            "available_yuan": sum(int(v["available"]) for v in balances) / (100 * count)
            if count
            else None,
        }


def collect(sources, history_ticks=None):
    """Keep matched controls together and reject mixed builds and stale files."""
    combined = {"keys": [], "markets": {}}
    meta = {"batches": [], "commands": {}}
    hashes = {}
    cases = {}
    tables = defaultdict(list)
    for folder in sources:
        report = read(folder / "report.json")
        require(report["verified"], "run --report-only --verify before publishing")
        required = {
            "manifest.json",
            "checksums.json",
            "data.js",
            "markets.csv",
            "strategies.csv",
        }
        files = report["sha256"]
        require(required <= files.keys(), "incomplete verified report")
        for name in required | (
            {"moves.csv", "balances.csv", "execution.csv"} & files.keys()
        ):
            require(
                digest(folder / name) == report["sha256"][name],
                f"report changed: {name}",
            )
        raw = read(folder / "manifest.json")
        for name in ("exe_sha256", "scenario_sha256"):
            require(
                meta.setdefault(name, raw[name]) == raw[name], f"incompatible {name}"
            )
        meta["batches"].append(
            {
                "plan": raw["plan"],
                "workers": raw["workers"],
                "experiments": len(raw["commands"]),
            }
        )
        payload = (folder / "data.js").read_text(encoding="utf8").strip()
        pack = json.loads(payload.removeprefix("window.fivePack=").removesuffix(";"))
        checks = read(folder / "checksums.json")
        samples = defaultdict(list)
        if "balances.csv" in files:
            for r in rows(folder / "balances.csv"):
                samples[f"{r['arm']}-{r['seed']}"].append(r)
        require(
            list(raw["commands"])
            == pack["keys"]
            == list(pack["markets"])
            == list(checks),
            "mismatched market keys",
        )
        for name, cmd in raw["commands"].items():
            require(name not in combined["markets"], f"duplicate market {name}")
            combined["keys"].append(name)
            combined["markets"][name] = pack["markets"][name]
            meta["commands"][name] = cmd
            hashes[name] = checks[name]
            path = folder / name / "roster.json"
            require(digest(path) == checks[name]["roster.json"], "roster changed")
            log = read(path)
            regimes = folder / name / "regimes.json"
            require(digest(regimes) == checks[name]["regimes.json"], "regimes changed")
            path_data = read(regimes)
            cases[name] = casebook(log, path_data)
            market = pack["markets"][name]
            tape = json.loads(gzip.decompress(base64.b64decode(market["tape"])))
            r = market["row"]
            if r["arm"] in ("base", "flat"):
                # A 5-tick chart cannot resolve a reversal within one bar.
                # Reconstruct each tick from the verified regime file.
                j = read(folder / name / "summary.json")
                require(
                    j["ticks"] == r["ticks"] and j["earners"] == r["earners"],
                    "center dimensions",
                )
                spans = [
                    [
                        {"end": min((i + 1) * 5, j["ticks"]) - 1, "mean_center": b[7]}
                        for i, b in enumerate(series)
                    ]
                    for series in tape["series"]
                ]
                levels, _ = centers(j, path_data, spans)
                for width in (100, 320, 420):
                    if r["ticks"] >= width:
                        tables["continuity.csv"].append(
                            {
                                "seed": r["seed"],
                                "arm": r["arm"],
                                "ticks": r["ticks"],
                                **continuity(levels, width),
                            }
                        )
            tables["quarters.csv"].extend(
                quarters(market, tape, log["events"], samples[name])
            )
            if market["row"]["ticks"] == history_ticks and market["row"]["arm"] in (
                *QUOTE_ARMS,
                "entry",
            ):
                path = folder / name / "accounts.jsonl"
                require(
                    digest(path) == checks[name]["accounts.jsonl"], "accounts changed"
                )
                providers, funds = history(
                    market,
                    tape,
                    [json.loads(line) for line in path.read_bytes().splitlines()],
                    samples[name],
                )
                tables["providers.csv"].extend(providers)
                tables["funds.csv"].extend(funds)
        for name in ("markets.csv", "strategies.csv", "moves.csv", "execution.csv"):
            if name in files:
                tables[name].extend(rows(folder / name))
    require(
        [f"{r['arm']}-{r['seed']}" for r in tables["markets.csv"]] == combined["keys"],
        "CSV and chart runs differ",
    )
    if "execution.csv" in tables:
        require(
            [f"{r['arm']}-{r['seed']}" for r in tables["execution.csv"]]
            == combined["keys"],
            "incomplete exit data, recheck each batch with --report-only --verify",
        )
    return combined, meta, hashes, tables, cases


def plot_font():
    import matplotlib as mpl
    from matplotlib import font_manager

    available = {f.name for f in font_manager.fontManager.ttflist}
    preferred = [
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "SimHei",
        "PingFang SC",
    ]
    font = next((name for name in preferred if name in available), None)
    require(font, "a Chinese font is needed for the overview (or use --skip-plot)")
    mpl.rcParams.update(
        {"font.family": [font, "DejaVu Sans"], "axes.unicode_minus": False}
    )


def overview(folder, seed, destination):
    """Use the first matched example, including actual time-varying pair positions."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import StrMethodFormatter

    blue, green, red, ink = "#305fa3", "#008678", "#bb4536", "#193744"
    muted, pale = "#627783", "#edf1f2"
    palette = [red, "#bc7910", blue, "#81579c", green]
    base = folder / f"base-{seed}"
    bars = read(base / "bars.json")["bars"]
    roster = read(base / "roster.json")["changes"]
    summary = read(base / "summary.json")
    n = summary["ticks"]
    sampled = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in rows(folder / "balances.csv"):
        if r["seed"] == str(seed) and r["arm"] in {"base", "blind"}:
            sums = sampled[r["arm"]][int(r["tick"])]
            for i in (0, 1):
                sums[i] += int(r[f"pair{i + 1}"]) / summary["earners"]
    require(
        sampled["base"] and sampled["blind"], "missing --balances or matched blind arm"
    )
    fig, axs = plt.subplots(
        4,
        1,
        figsize=(13.6, 10),
        dpi=140,
        sharex=True,
        gridspec_kw={"height_ratios": [1.25, 1, 1, 0.94]},
    )
    fig.subplots_adjust(left=0.074, right=0.974, top=0.864, bottom=0.086, hspace=0.42)
    fig.patch.set_facecolor("white")
    fig.text(0.047, 0.945, "五股分红市场", color=ink, weight="bold", fontsize=22)
    fig.text(
        0.047,
        0.904,
        f"种子 {seed}　·　{n:,} tick　·　{summary['earners']:,} 户有分红资格　·　{summary['roster']['initial']:,} 个普通账户",
        color=muted,
        fontsize=11,
    )
    for i, s in enumerate(bars):
        t = [b["end"] for b in s]
        axs[0].plot(
            t,
            [b["close"] / 100 if b["close"] else None for b in s],
            color=palette[i],
            lw=1.25,
            label=f"S{i + 1}",
        )
        axs[1].plot(t, [b["mean_center"] for b in s], lw=1.8, color=palette[i])
    axs[0].legend(
        loc="upper right",
        bbox_to_anchor=(1.005, 1.53),
        ncol=5,
        frameon=False,
        handlelength=1.6,
        handletextpad=0.5,
        columnspacing=1.25,
        fontsize=11,
    )
    axs[1].axhline(0, lw=0.8, color=muted, ls="--")
    for arm in ("blind", "base"):
        for i, color in enumerate([red, blue]):
            values = sampled[arm]
            axs[2].plot(
                list(values),
                [v[i] for v in values.values()],
                color=color,
                lw=1.9 if arm == "base" else 1.25,
                ls="-" if arm == "base" else "--",
                alpha=1 if arm == "base" else 0.7,
            )
    axs[2].text(
        0.595,
        1.06,
        "S1 ＋ S2  奖励",
        color=red,
        transform=axs[2].transAxes,
        fontsize=10,
    )
    axs[2].text(
        0.755,
        1.06,
        "S3 ＋ S4  扣款",
        color=blue,
        transform=axs[2].transAxes,
        fontsize=10,
    )
    t = [r["tick"] for r in roster] + [n - 1]
    levels = [r["trading"] for r in roster]
    staffed = [r["trading"] + r["unwinding"] for r in roster]
    axs[3].step(t, levels + levels[-1:], where="post", color=green, lw=1.65)
    axs[3].fill_between(
        t, levels + levels[-1:], staffed + staffed[-1:], step="post", color="#91c5bc"
    )
    axs[3].fill_between(
        t, staffed + staffed[-1:], summary["roster"]["initial"], step="post", color=pale
    )
    lo = min(levels)
    when = t[levels.index(lo)]
    axs[3].scatter([when], [lo], color=green, s=26, zorder=4)
    axs[3].annotate(
        f"最低 {lo:,} 人",
        (when, lo),
        xytext=(-10 if when > n / 2 else 10, -10),
        textcoords="offset points",
        ha="right" if when > n / 2 else "left",
        color=green,
        fontsize=10,
    )
    axs[3].set_ylim(lo - max(1, (max(levels) - lo) * 0.2), max(levels) + 3)
    titles = [
        "成交价　·　每 5 tick 收盘，元",
        "各股分红中心　·　千分之一分 / 股 / 期",
        "户均配对持股　·　实线考虑组合，虚线只收付",
        "在岗交易员　·　浅绿为减仓中，浅灰为空缺",
    ]
    for ax, title in zip(axs, titles, strict=True):
        ax.set_title(title, loc="left", fontsize=11.5, pad=8, color=ink, weight="bold")
        ax.spines[:].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis="y", lw=0.85, color=pale)
        ax.tick_params(
            axis="both", which="both", length=0, pad=7, labelsize=10, colors=muted
        )
        ax.set_xlim(0, n)
        ax.locator_params(axis="y", nbins=5)
    axs[3].yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    axs[3].xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    fig.text(
        0.074,
        0.018,
        "时间轴为个人 tick。分红中心仅在事后可见。持股按每 50 tick 的各户本地记录汇总，人数按交接事件重建。",
        color=muted,
        fontsize=10,
    )
    fig.savefig(destination, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new data directory")
    parser.add_argument(
        "--portable", type=Path, help="new directory for a self-contained HTML"
    )
    parser.add_argument("--skip-plot", action="store_true")
    parser.add_argument(
        "--history-ticks",
        type=int,
        help="compare matched base/entry or four quote arms of this length, using --balances",
    )
    args = parser.parse_args()
    pack, manifest, hashes, tables, cases = collect(args.batches, args.history_ticks)
    if args.history_ticks is not None:
        require(
            tables.get("providers.csv"), "requested horizon is absent from the batches"
        )
    out = args.out
    out.mkdir(parents=True)
    for name, data in tables.items():
        csv_file(out / name, data)
    for name, data in {"manifest.json": manifest, "checksums.json": hashes}.items():
        (out / name).write_text(json.dumps(data, indent=2), encoding="utf8")
    payload, records = replay_data(out, pack, cases)
    if args.portable:
        args.portable.mkdir(parents=True)
        portable(args.portable, payload, records)
    if not args.skip_plot:
        plot_font()
        arms = {r["arm"] for r in tables.get("providers.csv", [])}
        if "blind" in {r["arm"] for r in tables["markets.csv"]}:
            seed = pack["markets"][pack["keys"][0]]["row"]["seed"]
            overview(args.batches[0], seed, out / "overview.png")
        if set(QUOTE_ARMS) <= arms:
            plot_quotes(tables["providers.csv"], out / "quotes.png")
        if "entry" in arms:
            plot(tables, out / "history.png")
    print(
        len(pack["keys"]),
        "markets",
        sum(int(r["trades"]) for r in tables["markets.csv"]),
        "trades",
        out,
    )


if __name__ == "__main__":
    main()
