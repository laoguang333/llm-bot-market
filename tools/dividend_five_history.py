"""Separate cash supply and liquidity-provider costs in a long simulation."""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from dividend_five_check import require

PROVIDERS = ("maker", "spread")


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
