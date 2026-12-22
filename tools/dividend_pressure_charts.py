"""Pack real five-tick fills and tagged volume from verified Tier 0 runs."""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import json
from collections import defaultdict
from pathlib import Path

from dividend_lab import digest
from dividend_pressure import DIFFUSION, FORKS
from dividend_pressure_metrics import (
    BROAD,
    accelerating,
    confirm,
    first,
    prices,
    time_at,
)
from dividend_pressure_report import raw
from dividend_reversal_charts import compact
from dividend_turn_metrics import require
from dividend_windows import read

# Extra fields after the common 16 columns, aggregated on the client.
EXTRA = (
    "chase_filled",
    "chase_passive",
    "sprint_filled",
    "release_filled",
    "qualified",
    "unqualified",
    "qualified_basis_delta",
    "bid_depth",
    "ask_depth",
    "samples",
    "buy_taker",
    "rush_decisions",
    "at_capacity",
    "release_to_earners",
    "stop_pullback",
    "stop_stale",
    "stop_risk",
)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def pack(bars, flows, log):
    result = compact(bars, flows)
    for r, p, b in zip(result, log, bars, strict=True):
        r.extend(p[k] for k in EXTRA)
        r.append(b["net_slots"][7])
    return result


def labels(bars, broad=False, after=0):
    p = prices(bars)
    hit = first(p, BROAD) if broad else first(p)
    if after:
        hit = next(
            (
                (i, j)
                for i in range(after, len(p) - 5)
                if (j := confirm(p, i)) is not None
            ),
            None,
        )
    if not hit:
        return []
    i, j = hit
    return [
        [time_at(i - 12), "前段起点"],
        [time_at(i - 3), "加速前"],
        [time_at(i), "均价峰"],
        [time_at(j), "回落确认"],
    ]


class Gallery:
    def __init__(self, root, report):
        self.root = root
        self.report = report
        self.data = {}
        self.marks = {}
        self.groups = []
        stamp = read(report / "summary.json")
        self.files = {}
        for plan, h in stamp["plans"].items():
            f = root / plan / "manifest.json"
            require(digest(f) == h, "unverified chart input")
            self.files[plan] = read(f)["runs"]
        for extra in ("mix", "existing", "high", "late"):
            if (root / extra / "verified.json").is_file():
                meta = read(root / extra / "verified.json")
                f = root / extra / "manifest.json"
                require(digest(f) == meta["manifest"], "additional inputs changed")
                self.files[extra] = read(f)["runs"]
        self.keys = set()

    def path(self, plan, case, arm, seed, stock):
        name = f"{case}-{arm}-{seed}"
        key = f"{plan}/{name}/S{stock}"
        if key not in self.data:
            work = self.root / plan / name
            hashes = self.files[plan][name]["hashes"]
            for f in ("pressure.json", "bars.json", "flows.json"):
                require(digest(work / f) == hashes[f], "market changed after analysis")
            b, f, p = (a[stock - 1] for a in raw(work))
            self.data[key] = pack(b, f, p)
            self.marks[key] = (
                labels(b, after=25 if plan in ("diffusion", "depth") else 0),
                labels(b, True),
            )
        return key

    def group(self, code, name, note, arms, mode):
        self.groups.append(
            {
                "code": code,
                "name": name,
                "note": note,
                "arms": [a[0] for a in arms],
                "items": [],
                "mode": mode,
            }
        )
        self.arms = arms

    def add(
        self,
        plan,
        seed,
        stock,
        tick=None,
        *,
        kind="",
        bins=None,
        broad=False,
        late_peak=None,
    ):
        group = self.groups[-1]
        slug = f"{group['code']}-{seed}-{stock}"
        require(slug not in self.keys, "duplicate chart")
        self.keys.add(slug)
        paths = [self.path(p or plan, c, a, seed, stock) for _, a, c, p in self.arms]
        if tick is not None:
            count = (tick + 1) // 5
            require(
                all(
                    self.data[k][:count] == self.data[paths[0]][:count]
                    for k in paths[1:]
                ),
                "chart changed history",
            )
            marks = [[[tick, "切换前"]] for _ in paths]
            focus = [max(0, tick + 1 - 220), tick + 200]
        else:
            marks = [self.marks[k][int(broad)] for k in paths]
            if group["code"] == "continued":
                r = self.data[paths[0]]
                p = prices([{"volume": b[4], "turnover_cents": b[5]} for b in r])
                i = next(i for i in range(12, len(p) - 5) if accelerating(p, i))
                marks[0] = [
                    [time_at(i - 12), "前段起点"],
                    [time_at(i - 3), "加速前"],
                    [time_at(i), "加速达标"],
                ]
            a = marks[0]
            focus = [max(0, a[2][0] - 359), a[2][0] + 200] if a else None
        if plan == "diffusion":
            focus = [360, 1700]
        if plan == "long":
            focus = None
        if late_peak is not None:
            require(tick is None and 4360 <= late_peak <= 5899, "invalid third segment")
            marks = [
                [
                    [late_peak - 360, "前段起点"],
                    [late_peak - 60, "冲刺前"],
                    [late_peak, "高点"],
                    [late_peak + 40, "40 tick 后"],
                ],
                *[[] for _ in paths[1:]],
            ]
            focus = [late_peak - 479, min(5999, late_peak + 160)]
        group["items"].append(
            {
                "slug": slug,
                "seed": seed,
                "stock": stock,
                "kind": kind,
                "tick": tick,
                "paths": paths,
                "marks": marks,
                "focus": focus,
                "bins": bins,
            }
        )

    def save(self, path):
        require(self.data and all(g["items"] for g in self.groups), "empty gallery")
        # Decompress one comparison at a time. Store each verified common
        # prefix once and put columns together to compress the sparse tags.
        for group in self.groups:
            for item in group["items"]:
                cut = 0 if item["tick"] is None else (item["tick"] + 1) // 5
                arr = []
                for i, pathkey in enumerate(item["paths"]):
                    series = self.data[pathkey][cut if i else 0 :]
                    arr.append(list(zip(*series, strict=True)))
                buf = json.dumps(arr, separators=(",", ":")).encode()
                item["payload"] = base64.b64encode(
                    gzip.compress(buf, compresslevel=6, mtime=0)
                ).decode()
        content = json.dumps(
            {"groups": self.groups, "fields": EXTRA + ("flow_net",)},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as out:
            out.write(f"window.pressurePack={content};\n")
        print(
            len(self.keys),
            "comparisons",
            len(self.data),
            "series",
            path.stat().st_size,
            "bytes",
        )


def fixed(*arms, source=None):
    return [(label, name, "fixed", source) for label, name in arms]


def examples(g):
    paths = rows(g.report / "paths.csv")
    cases = [
        r for r in paths if r["plan"] in ("core", "repeat") and r["arm"] == "breakout"
    ]
    high = [r for r in cases if r["high_a"] == "1"]
    if high:
        g.group(
            "crest",
            "高位 A 杀",
            "分红和支付固定。这里列出追价挂单组全部符合高位条件的股票，按事后形态选出。其他规则从开局就不同。",
            fixed(
                ("追价挂单", "breakout"),
                ("同价即撤", "ioc"),
                ("慢退出", "rotate"),
                ("原策略", "original"),
                ("加解套", "joint"),
            ),
            "rush",
        )
        high.sort(
            key=lambda r: (r["seed"] != "982229213", r["plan"], int(r["first_peak"]))
        )
        for r in high:
            g.add(
                r["plan"], int(r["seed"]), int(r["stock"]), kind=f"峰 {r['first_peak']}"
            )
    slow = [
        r
        for r in paths
        if r["plan"] in ("core", "repeat")
        and r["arm"] == "rotate"
        and r["high_a"] == "1"
    ]
    if slow:
        g.group(
            "slow",
            "慢退出也会急跌",
            "固定分红，追价者停止买入后交回原策略，没有专门的快速卖出指令。以下为该组全部高位 A 杀。其他规则从开局就不同。",
            fixed(
                ("慢退出", "rotate"), ("快速退出", "breakout"), ("原策略", "original")
            ),
            "net",
        )
        for r in slow:
            g.add(
                r["plan"], int(r["seed"]), int(r["stock"]), kind=f"峰 {r['first_peak']}"
            )
    for name, title, col, value, note in (
        (
            "rebound",
            "低位反弹",
            "broad_a",
            "1",
            "只符合宽口径，涨速和回落幅度合格，但起点、路径或峰值偏低。",
        ),
        (
            "continued",
            "加速后未确认",
            "accelerating",
            "1",
            "前段和冲刺都达到高位门槛，后续没有确认高位 A 杀。",
        ),
    ):
        seen = set()
        for r in cases:
            if r[col] != value or r["high_a"] == "1" or r["seed"] in seen:
                continue
            if not seen:
                g.group(
                    name,
                    title,
                    note + "按原始顺序每个市场取首只符合的股票，最多六例。",
                    fixed(
                        ("追价挂单", "breakout"),
                        ("同价即撤", "ioc"),
                        ("原策略", "original"),
                    ),
                    "rush",
                )
            seen.add(r["seed"])
            g.add(r["plan"], int(r["seed"]), int(r["stock"]), broad=name == "rebound")
            if len(seen) == 6:
                break


def pairs(g, inspections):
    dataset = rows(g.report / "pairs.csv")
    by_cost = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    for plan in FORKS:
        if plan not in g.files:
            continue
        for row in rows(inspections / plan / "bins.csv"):
            key = (int(row["seed"]), int(row["stock"]))
            record = by_cost[key][int(row["cents"])]
            require(record[0] in (0, int(row["held"])), "cost histogram differs")
            record[0] = int(row["held"])
            record[1 if row["arm"] == "unlock" else 2] = int(row["sold"])
    kinds = [
        (
            "unlock",
            "cost",
            "套牢与回本",
            "前 3 组对全市场采用同一规则，旧仓组只改变本股切换前已被套的股份。成本按个人买入含费成本计。",
            ("回本卖", "unlock"),
            ("恢复常规", "hold"),
            ("多等 2%", "premium"),
            "cost",
        ),
        (
            "join",
            "join",
            "追价与留单",
            "同一次上涨中开启追价。即撤组用同样的报价算法和预算，未成交数量随即撤销。",
            ("追价挂单", "join"),
            ("同价即撤", "take"),
            ("原策略", "original"),
            "rush",
        ),
        (
            "fast",
            "exit",
            "快速退出",
            "两组都能追价挂单。在已经加速的同一段行情中，只切换回撤或涨势停滞后的退出方式。",
            ("快速退出", "fast"),
            ("慢退出", "rotate"),
            None,
            "rush",
        ),
    ]
    for code, slug, title, desc, active, base, other, mode in kinds:
        chosen = [r for r in dataset if r["arm"] == code]
        if not chosen:
            continue
        g.group(slug, title, desc + "每个市场只取第一次满足条件的时刻。", [], mode)
        for r in chosen:
            plan = r["plan"]
            seed, stock, tick = (int(r[k]) for k in ("seed", "stock", "tick"))
            # The IOC comparator starts chasing at the same split. The
            # hold and rotate comparators are the unchanged parent histories.
            comparator = plan if code == "join" else FORKS[plan]
            g.arms = fixed(active, source=plan) + fixed(base, source=comparator)
            if other:
                g.arms += fixed(other, source=plan if code == "unlock" else FORKS[plan])
            if code == "join" and plan.replace("forks", "bids") in g.files:
                g.arms += fixed(
                    ("小步抬价", "penny"),
                    ("半幅抬价", "modest"),
                    ("慢退出", "slow"),
                    ("慢退即撤", "slowtake"),
                    source=plan.replace("forks", "bids"),
                )
            if code == "fast" and "mix" in g.files:
                g.arms += fixed(
                    *[(f"快退 {pct}%", "mix" + str(pct)) for pct in (10, 25, 50, 75)],
                    source="mix",
                )
            if code == "unlock" and "existing" in g.files:
                g.arms += fixed(
                    ("仅旧仓", "unlock"), ("旧仓多等 2%", "premium"), source="existing"
                )
            g.groups[-1]["arms"] = [a[0] for a in g.arms]
            bins = None
            if code == "unlock":
                bins = [[p, *vals] for p, vals in sorted(by_cost[seed, stock].items())]
                require(
                    sum(v[1] for v in bins) == int(r["locked_shares"]),
                    "old stock count",
                )
            g.add(plan, seed, stock, tick, kind=f"切换 {tick + 1}", bins=bins)


def diffusion(g):
    g.group(
        "diffusion",
        "只上调分红",
        "只看 S3。前六组均从 tick 500 起先上调三成领息者的分红，另六成逐步跟上。首组追价留单、快速退出。同步组一次调完，无变化组全程不动。四个特殊席位都只看行情。",
        [
            ("逐步扩散", "breakout", "diffuse", None),
            ("无追价", "original", "diffuse", None),
            ("同价即撤", "ioc", "diffuse", None),
            ("慢退出", "rotate", "diffuse", None),
            ("加解套", "joint", "diffuse", None),
            ("关趋势止盈", "noprofit", "diffuse", None),
            ("同步上调", "breakout", "jump", None),
            ("无变化", "breakout", "neutral", None),
        ],
        "dividend",
    )
    outcomes = {
        int(r["seed"]): r
        for r in rows(g.report / "diffusion.csv")
        if r["arm"] == "breakout" and r["case"] == "diffuse"
    }
    for seed in DIFFUSION:
        row = outcomes[seed]
        g.add("diffusion", seed, 3, kind="高位 A" if row["high"] == "1" else "未确认")


def build(root, report, inspections, out):
    g = Gallery(root, report)
    if "core" in g.files:
        examples(g)
    if "sensitivity" in g.files:
        samples = {}
        for r in rows(report / "paths.csv"):
            if (
                r["plan"] == "sensitivity"
                and r["arm"] == "noprofit"
                and r["high_a"] == "1"
            ):
                seed = int(r["seed"])
                peak, stock = int(r["first_peak"]), int(r["stock"])
                samples[seed] = min(samples.get(seed, (peak, stock)), (peak, stock))
        if samples:
            g.group(
                "profit",
                "原趋势组止盈",
                "固定分红。只列关闭趋势止盈且开启追价快退时出现过高位 A 杀的市场，每市取最早的一只。前 3 组都有追价和快退，后 2 组没有。止盈门槛是相对于个人买入成本的净收益。",
                fixed(
                    ("关止盈", "noprofit"),
                    ("止盈 1.5%", "breakout"),
                    ("止盈 3%", "later"),
                    ("无追价、关止盈", "noexit"),
                    ("无追价、开止盈", "original"),
                ),
                "rush",
            )
            for seed, (peak, stock) in samples.items():
                g.add("sensitivity", seed, stock, kind=f"峰 {peak}")
    if any(p in g.files for p in FORKS):
        pairs(g, inspections)
    if "high" in g.files:
        shares = (100, 0, 50)
        g.group(
            "high",
            "高位加速后快退",
            "切换前均满足高位上涨与末段加速，之后是否下跌不影响入选。固定分红在 9 只股票中选第一次机会，分红扩散只看 S3 在上调后的第一次机会。",
            [(f"快退 {pct}%",) for pct in shares],
            "rush",
        )
        for row in rows(root / "high" / "high.csv"):
            if row["pct"] != "100":
                continue
            ramp = row["plan"] == "diffusion"
            case = "diffuse" if ramp else "fixed"
            g.arms = [(f"快退 {pct}%", f"high{pct}", case, "high") for pct in shares]
            g.add(
                "high",
                int(row["seed"]),
                int(row["stock"]),
                int(row["tick"]),
                kind="分红扩散" if ramp else "固定分红",
            )
    if "diffusion" in g.files:
        diffusion(g)
        if "depth" in g.files:
            g.group(
                "depth",
                "做市人数",
                "同一个 S3 分红扩散过程。只在 600 名价差账户中调整双边报价人数，另 600 名追价者保留相同的快退规则。下方盘口图为前两档抽样。",
                [
                    (
                        f"做市 {count} · " + ("留单" if arm == "breakout" else "即撤"),
                        arm + suffix,
                        "diffuse",
                        "depth" if suffix else "diffusion",
                    )
                    for arm in ("breakout", "ioc")
                    for count, suffix in ((151, ""), (0, "0"), (600, "100"))
                ],
                "book",
            )
            for seed in DIFFUSION:
                g.add("diffusion", seed, 3, kind="做市对照")
    if "long" in g.files:
        extra = []
        if "participation" in g.files:
            extra = fixed(
                ("追价加 25% 解套", "quarter"),
                ("追价加保护", "protect"),
                ("只加 25% 解套", "few"),
                ("只加保护", "hold"),
                source="participation",
            )
        g.group(
            "long",
            "长期观察",
            "6,000 tick 全程。连续取长跑首个市场的十只股票，S5 为负均值对照。保护组回本后恢复常规交易。解套组未标明比例时采用 50%。",
            fixed(
                ("追价挂单", "breakout"),
                ("原策略", "original"),
                ("加解套", "joint"),
                ("只加解套", "release"),
            )
            + extra,
            "net",
        )
        seed = int(next(iter(g.files["long"])).split("-")[-1])
        for s in range(1, 11):
            g.add("long", seed, s)
    if {"long", "participation", "persistence"} <= g.files.keys():
        selected = [
            r
            for r in rows(report / "long_events.csv")
            if r["arm"] == "protect"
            and r["block"] == "3"
            and r["lead300_retraced"] == "1"
        ]
        if selected:
            names = ("惜售后恢复常规", "不惜售", "惜售后主动解套", "无追价、无惜售")
            g.group(
                "late",
                "长跑末段的 A 杀",
                "分红固定。在最后 2,000 tick，第一组有至少 300 tick 趋势，最后急涨后在 40 tick 内吐尽涨幅。只标出第一组的高点。四组的交易规则从开局就不同。",
                [(name,) for name in names],
                "rush",
            )
            for r in selected:
                plan = r["plan"]
                other = "long" if plan == "participation" else plan
                g.arms = fixed((names[0], "protect"), source=plan) + fixed(
                    (names[1], "breakout"),
                    (names[2], "joint"),
                    (names[3], "original"),
                    source=other,
                )
                peak = int(r["lead300_retraced_tick"])
                g.add(
                    plan,
                    int(r["seed"]),
                    int(r["stock"]),
                    kind=f"峰 {peak}",
                    late_peak=peak,
                )
    if "late" in g.files:
        for world, desc in (("fixed", "固定分红"), ("quiet", "个人分红变化")):
            g.group(
                "fresh-" + world,
                "末段切换 · " + desc,
                "新种子，每个市场在 tick 3999 按尚未回本的股数选最多的一只。此前两组相同，之后全市场分别恢复常规判断或主动卖出。选股不看后面的涨跌。",
                [
                    ("后来主动卖", "switch", world, "late"),
                    ("恢复常规判断", "protect", world, "late"),
                ],
                "cost",
            )
            for row in rows(root / "late" / "late_choices.csv"):
                if row["case"] != world:
                    continue
                g.add(
                    "late",
                    int(row["seed"]),
                    int(row["stock"]),
                    3999,
                    kind=f"被套 {int(row['held']):,} 股",
                )
                g.groups[-1]["items"][-1]["focus"] = [3600, 5999]
    g.save(out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("runs", "report", "inspections", "out"):
        p.add_argument("--" + flag, required=True, type=Path)
    a = p.parse_args()
    build(a.runs, a.report, a.inspections, a.out)
