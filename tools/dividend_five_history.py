"""Separate cash supply and liquidity-provider costs in a long simulation."""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from dividend_five_check import require

PROVIDERS = ("maker", "spread")
QUOTE_ARMS = ("base", "learn-maker", "learn-spread", "learn")


def quote_paths(providers):
    """Equal weight by market, with all four switches at each observation."""
    values = {}
    seeds, times = set(), set()
    for row in providers:
        if row["arm"] not in QUOTE_ARMS:
            continue
        t = int(row["through"])
        times.add(t)
        seeds.add(row["seed"])
        key = row["group"], t, row["arm"], row["seed"]
        require(key not in values, "duplicate quote history")
        values[key] = float(row["excess"])
    require(seeds and times, "no quote histories")
    require(
        len(values) == len(seeds) * len(times) * len(PROVIDERS) * len(QUOTE_ARMS)
        and all(k[0] in PROVIDERS for k in values),
        "incomplete four-way quote history",
    )
    paths = {
        (group, arm): [
            mean(values[group, t, arm, s] for s in sorted(seeds)) for t in sorted(times)
        ]
        for group in PROVIDERS
        for arm in QUOTE_ARMS
    }
    return len(seeds), sorted(times), paths


def history(market, tape, people, balances, step=500):
    """Mark the deviation from the opening inventory at the latest traded close.
    Only use this approximation inside a run. The last point uses cleared ledgers.
    """
    r = market["row"]
    n = r["ticks"]
    ident = {"seed": r["seed"], "arm": r["arm"]}
    positions = defaultdict(list)
    eligible = set()
    for a in people:
        if "policy" in a:
            positions[a["group"]].append(a)
            if a["eligible"]:
                eligible.add(a["group"])
    require(
        r["bad_debt"] == 0 and all(positions[k] for k in PROVIDERS),
        "history requires both provider groups and no defaults",
    )
    ticks = [*range(step - 1, n - 1, step), n - 1]
    times = set(ticks)
    sampled = defaultdict(dict)
    for v in balances:
        if (t := int(v["tick"])) in times:
            sampled[t][v["group"]] = v
    sources = {
        g: sum(a["initial_cash"] for a in actors) for g, actors in positions.items()
    }
    opening = {
        g: [sum(a["opening_shares"][s] for a in positions[g]) for s in range(5)]
        for g in PROVIDERS
    }
    require(not eligible.intersection(PROVIDERS), "provider received dividends")
    marks = [None] * 5
    cash = []
    results = []
    j = 0
    for t in ticks:
        snap = sampled[t]
        require(
            snap.keys() == positions.keys(),
            "history requires --balances for all groups",
        )
        while j <= t // 5:
            for s, bars in enumerate(tape["series"]):
                marks[s] = bars[j][1] or marks[s]
            j += 1

        def available(pool, snap=snap):
            size = sum(int(snap[k]["count"]) for k in pool)
            return sum(int(snap[k]["available"]) for k in pool) / (100 * size)

        cash.append(
            {
                **ident,
                "through": t + 1,
                "earner_free": available(eligible),
                "public_free": available(positions.keys() - eligible),
            }
        )
        if not all(marks) and t + 1 < n:
            continue
        for g in PROVIDERS:
            b = snap[g]
            den = len(positions[g]) * 100
            require(
                int(b["count"]) * 100 == den
                and int(b["received"]) == int(b["combos"]) == 0,
                "provider ledger",
            )
            estimate = None
            if all(marks):
                residual = sum(
                    (int(b[f"s{s + 1}"]) - q) * marks[s]
                    for s, q in enumerate(opening[g])
                )
                estimate = (int(b["cash"]) - sources[g] + residual) / den
            if t + 1 == n:
                excess = sum(a["excess"] for a in positions[g]) / den
                fees = sum(a["fees"] for a in positions[g]) / den
            else:
                excess = estimate
                fees = int(b["fees"]) / den
            results.append(
                {
                    **ident,
                    "group": g,
                    "through": t + 1,
                    "source": "closing" if t + 1 == n else "sample",
                    "gross_trading": excess + fees,
                    "fees": fees,
                    "excess": excess,
                    "free_cash": available([g]),
                    "closing_estimate_error": estimate - excess
                    if t + 1 == n and estimate is not None
                    else None,
                }
            )
    return results, cash


def plot(tables, destination):
    import matplotlib.pyplot as plt
    from matplotlib.ticker import StrMethodFormatter

    providers = tables["providers.csv"]
    people = tables["funds.csv"]
    by_seed = {r["seed"] for r in providers if r["arm"] == "base"}
    require(
        by_seed and by_seed == {r["seed"] for r in providers if r["arm"] == "entry"},
        "missing matched risk histories",
    )
    timeline = sorted({v["through"] for v in people})
    n = timeline[-1]
    points = [0, *timeline]
    seed_count = len(by_seed)
    ink, muted, teal, red, blue = "#193744", "#627783", "#008678", "#bc4e3c", "#305fa3"
    fig, panels = plt.subplots(2, 2, figsize=(13.6, 8.2), dpi=140)
    fig.subplots_adjust(
        left=0.078, right=0.967, top=0.814, bottom=0.137, hspace=0.56, wspace=0.22
    )
    fig.text(
        0.045, 0.932, "交易毛利能覆盖长期成本吗", fontsize=21, weight="bold", color=ink
    )
    fig.text(
        0.045,
        0.885,
        f"{seed_count} 组同种子实验　·　每局 {n:,} tick　·　金额按账户平均，人员按局平均",
        color=muted,
        fontsize=11,
    )

    def style(ax, label, ticks=True):
        ax.spines[:].set_visible(False)
        ax.set_title(label, loc="left", color=ink, fontsize=12, weight="bold", pad=12)
        ax.grid(axis="y", lw=0.85, color="#e8eeef")
        ax.set_axisbelow(True)
        ax.tick_params(axis="both", length=0, pad=7, labelsize=10, colors=muted)
        if ticks:
            ax.set_xlim(0, n)
            ax.set_xticks([n * i / 4 for i in range(5)])
            ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
        ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
        ax.locator_params(axis="y", nbins=5)
        ax.legend(
            frameon=False,
            fontsize=9.5,
            loc="best",
            ncol=2,
            handlelength=1.6,
            columnspacing=1.4,
        )

    def path(rows, key):
        vals = defaultdict(list)
        for v in rows:
            if v["arm"] == "base":
                vals[v["through"]].append(v[key])
        require(
            all(len(vals[t]) == seed_count for t in timeline), "incomplete histories"
        )
        return [mean(vals[t]) for t in timeline]

    for ax, g, name in zip(panels[0], PROVIDERS, ["双边做市", "单边价差"], strict=True):
        chosen = [v for v in providers if v["group"] == g]
        ax.axhline(0, color=muted, lw=0.8)
        for key, label, color, ls in [
            ("gross_trading", "交易毛利", blue, "-"),
            ("fees", "累计费用", red, "--"),
            ("excess", "原仓超额", teal, "-"),
        ]:
            values = [0, *path(chosen, key)]
            ax.plot(
                points,
                values,
                color=color,
                lw=2 if key == "excess" else 1.5,
                ls=ls,
                label=label,
            )
            ax.scatter([n], [values[-1]], s=22, color=color, zorder=5, clip_on=False)
        style(ax, name + "　·　累计元 / 户")
    ax = panels[1][0]
    for key, label, color in [
        ("earner_free", "分红户", blue),
        ("public_free", "纯交易户", teal),
    ]:
        ax.plot(timeline, path(people, key), color=color, lw=2, label=label)
    style(ax, "普通账户可用现金　·　元 / 户")
    ax = panels[1][1]
    for arm, label, color, shift in [
        ("base", "定期考核", teal, -0.17),
        ("entry", "只按任期", "#98abc0", 0.17),
    ]:
        quarterly = [
            v
            for v in tables["quarters.csv"]
            if v["seed"] in by_seed and v["arm"] == arm
        ]
        values = [
            mean(v["exits"] for v in quarterly if v["quarter"] == q)
            for q in range(1, 5)
        ]
        rects = ax.bar(
            [q + shift for q in range(1, 5)],
            values,
            width=0.31,
            label=label,
            color=color,
        )
        ax.bar_label(rects, fmt="%.0f", padding=3, color=ink, fontsize=9.5)
    ax.set_xticks(range(1, 5), ["第一段", "第二段", "第三段", "第四段"])
    ax.margins(y=0.21)
    style(ax, f"完成离场的人次　·　每 {n // 4:,} tick", False)
    fig.text(
        0.077,
        0.043,
        "上排为定期考核组。局中每 500 tick 取一次账户快照并按收盘价估算，末点用结算完成的账本。下排可用现金扣除挂单占款。",
        color=muted,
        fontsize=10,
    )
    fig.savefig(destination, facecolor="white")
    plt.close(fig)


def plot_quotes(providers, destination):
    """Use closing ledgers for the changes shown in the lower panels."""
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import StrMethodFormatter

    count, timeline, paths = quote_paths(providers)
    labels = ["五股基准", "仅双边做市调整", "仅单边价差调整", "两类都调整"]
    ink, muted = "#193744", "#536e7b"
    colors = ["#647784", "#345fa5", "#c4771d", "#008479"]
    fig, axes = plt.subplots(
        2, 2, figsize=(13.8, 8.3), dpi=140, gridspec_kw={"height_ratios": [1.6, 1]}
    )
    fig.subplots_adjust(
        left=0.08, right=0.968, top=0.779, bottom=0.143, hspace=0.62, wspace=0.25
    )
    fig.text(
        0.045,
        0.927,
        "成交后调整报价，谁的损益变了",
        color=ink,
        fontsize=21,
        weight="bold",
    )
    fig.text(
        0.045,
        0.879,
        f"{count} 组新种子，每组重开四局　·　{timeline[-1]:,} tick　·　每局按组内账户平均，再对种子等权",
        color=muted,
        fontsize=11,
    )
    fig.legend(
        handles=[
            Line2D([0], [0], color=c, ls="--" if i == 0 else "-", lw=2.2, label=label)
            for i, (c, label) in enumerate(zip(colors, labels, strict=True))
        ],
        bbox_to_anchor=(0.975, 0.958),
        loc="upper right",
        ncol=2,
        frameon=False,
        fontsize=10,
        columnspacing=1.6,
        labelcolor=ink,
    )

    def style(ax):
        ax.spines[:].set_visible(False)
        ax.grid(axis="y", lw=0.85, color="#e7edef")
        ax.axhline(0, color="#a7bac2", lw=1.0)
        ax.set_axisbelow(True)
        ax.tick_params(axis="both", length=0, pad=8, labelsize=10, colors=muted)
        ax.locator_params(axis="y", nbins=5)
        ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))

    for j, (g, name) in enumerate(
        zip(PROVIDERS, ["双边做市", "单边价差"], strict=True)
    ):
        ax, lower = axes[:, j]
        values = [paths[g, k] for k in QUOTE_ARMS]
        for i, line in enumerate(values):
            ax.plot(
                [0, *timeline],
                [0, *line],
                color=colors[i],
                lw=2 if i in (0, 3) else 1.5,
                ls="--" if i == 0 else "-",
            )
            ax.scatter(
                timeline[-1], line[-1], color=colors[i], s=19, zorder=4, clip_on=False
            )
        ax.set_title(
            name + "　·　累计原仓超额（元 / 户）",
            loc="left",
            pad=11,
            fontsize=12,
            color=ink,
            weight="bold",
        )
        ax.set_xlim(0, timeline[-1])
        ax.set_xticks([timeline[-1] * i / 4 for i in range(5)])
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
        style(ax)
        final = [line[-1] for line in values]
        delta = [value - final[0] for value in final[1:]]
        rects = lower.bar(range(3), delta, color=colors[1:], width=0.55)
        lower.bar_label(
            rects,
            labels=[f"{v:+,.1f}" for v in delta],
            fontsize=11,
            padding=4,
            color=ink,
        )
        lower.set_xticks(range(3), labels[1:])
        ext = max(max(abs(v) for v in delta), 1)
        lower.set_ylim(min(0, min(delta)) - 0.19 * ext, max(0, max(delta)) + 0.28 * ext)
        lower.set_title(
            f"{name}　·　期末相对基准的变化（元 / 户）",
            loc="left",
            pad=14,
            fontsize=12,
            color=ink,
            weight="bold",
        )
        style(lower)
    fig.text(
        0.08,
        0.048,
        "上排每 500 tick 用账户快照与收盘价估算，期末按结算账本。下排为同种子的差，正值表示比基准改善，实际超额仍可能为负。",
        fontsize=10,
        color=muted,
    )
    fig.savefig(destination, facecolor="white")
    plt.close(fig)
