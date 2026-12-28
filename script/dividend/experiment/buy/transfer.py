"""Re-score the frozen public card and check whether it only picks a stock or era."""

import argparse
import csv
from collections import defaultdict

import numpy as np

from script.dividend.experiment.buy.inputs import book_features
from script.dividend.experiment.buy.models import set_targets
from script.dividend.experiment.buy.plan import MAIN, START, STOP, schedule
from script.dividend.experiment.buy.results import avg, diff, key, load_rows, ordinary, values
from script.dividend.experiment.buy.runs import DEST, SEEDS, folder
from script.dividend.analysis.liquidity import require
from script.dividend.analysis.macd_tape import DAY, NAMES
from script.dividend.experiment.sell.results import read, save_csv

TARGETS = (
    "extra_end",
    "continued",
    "late",
    "extra_late",
    "helped_flat",
    "strong",
    "blend",
)
METRICS = (
    "extra_end",
    "continued",
    "base_late",
    "late",
    "extra_late",
    "high_flat",
    "helped_flat",
    "strong",
    "all_three",
    "step_up",
    "continued4",
)


def read_csv(path):
    with path.open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def score(card, row):
    """Only use pre-order features. No model fit or outcome data at scoring time."""
    value = float(card[0]["intercept"])
    for a in card:
        name = a["feature"]
        require(name.startswith(("price_", "book_")), "unexpected score input")
        z = (float(row[name]) - float(a["mean"])) / float(a["std"])
        value += max(-4, min(4, z)) * float(a["beta"])
    return value


def describe(before, cut):
    """Describe observable conditions, separately from model-based rankings."""
    state = {-1: "下跌", 0: "震荡", 1: "上涨"}[int(float(before["price_regime"]))]
    low = float(before["turnover"]) <= cut
    peers = float(before["price_market80"]) > 0
    position = {
        "below": "低于下沿",
        "lower": "下沿到核心之间",
        "core": "核心内",
        "upper": "核心到上沿之间",
        "above": "高于上沿",
        "old": "",
    }[before["region"]]
    yield f"本股{state}，其余四股平均{'上涨' if peers else '持平或下跌'}，成交额{'低于或等于' if low else '高于'}分界值 {cut:,.2f} 元"
    if position:
        edges = [float(before[k]) / 100 for k in ("lower_edge", "upper_edge")]
        yield f"近 200 tick 最新密集中枢外沿为 {edges[0]:.2f}～{edges[1]:.2f} 元，收盘位置为{position}。"
    else:
        yield "近 200 tick 未确认新的密集中枢。"


def inspect(seed, symbol, day):
    """Reconstruct just the public pre-order snapshot of one scheduled V4 trial."""
    require(
        seed in SEEDS and symbol in NAMES and START < day <= STOP,
        "choose a main seed, S1..S5 and day 11..494",
    )
    src = folder(seed)
    stock = NAMES.index(symbol)
    (event,) = (
        r
        for r in read(src / "events.json")
        if r.get("clock") and r["stock"] == stock and r["at"] // DAY == day - 1
    )
    job, _, _ = schedule(seed, event)
    with (src / "features.csv").open(encoding="utf8") as f:
        before = next(r for r in csv.DictReader(f) if key(r) == key(event))
    # Read the quote captured at the fork. Never use the subsequent execution.
    with (src / (job + "-measures.csv")).open(encoding="utf8") as f:
        quote = next(
            r
            for r in csv.DictReader(f)
            if key(r) == key(event) and int(r["budget"]) == MAIN
        )
    x = {k: float(v) for k, v in before.items() if k.startswith("price_")}
    x.update(book_features(quote))
    require(int(quote["start"]) == event["price"], "wrong starting quote")
    print(
        f"V4 {seed} {symbol} 第 {day} 天 T{event['at']}，起价 {event['price'] / 100:.2f} 元"
    )
    print(
        f"前 80 tick 成交 {float(before['turnover']):,.2f} 元，其他四股平均涨幅 {100 * x['price_market80']:+.2f}%"
    )
    print(
        f"前 240 tick 振幅 {100 * x['price_width240']:.2f}%，收盘位于区间 {100 * x['price_location240']:.1f}%，两档卖单 {x['ask_value']:.2f} 元"
    )
    cut = float(read_csv(DEST / "thresholds.csv")[0]["turnover"])
    for line in describe(before, cut):
        print(line)
    cards = read_csv(DEST / "coefficients.csv")
    print("以下是排序分数，门槛沿用开发局。")
    for k, label in (
        ("extra_end", "即时增量"),
        ("continued", "续涨"),
        ("extra_late", "后段增量"),
        ("helped_flat", "企稳占优"),
        ("strong", "严格同时达成"),
        ("blend", "综合表现"),
    ):
        card = [r for r in cards if r["target"] == k]
        y = score(card, x)
        cutoff = float(card[0]["cut"])
        print(
            f"{label} {y:.4f}，门槛 {cutoff:.4f}，{'入选' if y >= cutoff else '未入选'}"
        )


def summarize(part, selected):
    out = {"pool": len(part), "n": len(selected)}
    if not selected:
        return out
    for k in METRICS:
        out[k] = round(avg(selected, k), 5)
        out["pool_" + k] = round(avg(part, k), 5)
    for k in (
        "turnover",
        "start",
        "price_width240",
        "price_location240",
        "price_market80",
        "price_relative",
        "bid_value",
        "ask_value",
        "ask_first",
        "price_time",
        "state",
        "price_s5",
        "same_day",
    ):
        for prefix, q in (("", selected), ("pool_", part)):
            out[prefix + "median_" + k] = round(float(np.median(values(q, k))), 6)
            out[prefix + "mean_" + k] = round(avg(q, k), 6)
    return out


def within(q, chosen, minimum=1):
    """Compare each selected start with unselected starts in the same stock-month."""
    blocks = defaultdict(lambda: ([], []))
    for r, take in zip(q, chosen, strict=True):
        blocks[r["seed"], r["stock"], (r["day"] - 11) // 30][int(take)].append(r)
    out = []
    for (seed, _, period), (rest, picks) in blocks.items():
        if min(len(rest), len(picks)) < minimum:
            continue
        control = {k: avg(rest, k) for k in METRICS}
        # Coarsen dates to resample the whole 30-day block, across all stocks.
        for r in picks:
            out.append(
                {
                    "seed": seed,
                    "day": 11 + period * 30,
                    **{"d_" + k: avg([r], k) - control[k] for k in METRICS},
                }
            )
    return out


def examples(q):
    found = {}
    for r in sorted(q, key=lambda a: (a["seed"], a["at"], a["stock"])):
        if not r["event"].get("new_center"):
            continue
        edge = r["upper_edge"]
        if not r["max_floor"] > edge >= r["base_max_floor"]:
            continue
        group = (
            "lost"
            if r["late_price"] <= edge
            else ("both" if r["base_late_price"] > edge else "only")
        )
        if group not in found:
            found[group] = {
                "class": group,
                "seed": r["seed"],
                "stock": "S" + str(r["stock"] + 1),
                "tick": r["at"],
                "start": r["start"] / 100,
                "upper_edge": edge / 100,
                "end": round(r["start"] * (1 + r["end"] / 100) / 100, 3),
                "base_end": round(r["start"] * (1 + r["base_end"] / 100) / 100, 3),
                "late": r["late_price"] / 100,
                "base_late": r["base_late_price"] / 100,
                "paid_yuan": r["paid"] / 100,
            }
    return list(found.values())


def direct(q, label):
    """In selected starts, what actually changed when the buyer was added?"""
    for r in q:
        for k in ("step_up", "continued4", "over", "quiet_high"):
            r["change_" + k] = 100 * (r[k] - r["base_" + k])
    phases = {
        "all": (
            q,
            (
                "extra_end",
                "extra_incumbent",
                "extra_follow",
                "extra_late",
                "delta_continue",
                "change_step_up",
                "change_continued4",
                "delta_flat",
                "change_over",
                "change_quiet_high",
            ),
        ),
        "settled": ([r for r in q if r["stable"]], ("extra_at_stable",)),
        "extended": ([r for r in q if r["long"] is not None], ("extra_long",)),
    }
    for group, (subset, keys) in phases.items():
        if subset:
            for metric, (gap, low, high) in diff(subset, [], keys).items():
                yield {
                    "screen": label,
                    "subset": group,
                    "n": len(subset),
                    "metric": metric,
                    "gap": gap,
                    "low": low,
                    "high": high,
                }


def publish(path=DEST, seeds=SEEDS[1:]):
    data = [r for seed in seeds for r in load_rows(seed) if r["budget"] == MAIN]
    q = ordinary(data)
    set_targets(q, float(read_csv(path / "thresholds.csv")[0]["extra_end"]))
    for r in q:
        r["ask_first"] = r["ask1"] * r["askqty1"] / 100
    output = []
    robustness = []
    paired = list(direct(q, "all"))
    cut = float(read_csv(path / "thresholds.csv")[0]["turnover"])
    aligned = [r for r in q if r["state"] == 1 and r["price_market80"] > 0]
    paired.extend(direct(aligned, "up_peers"))
    paired.extend(direct([r for r in aligned if r["turnover"] <= cut], "low_up_peers"))
    cards = read_csv(path / "coefficients.csv")
    screens = {
        r["screen"]: r
        for r in read_csv(path / "screens.csv")
        if r["layer"] == "book" and r["split"] == "test"
    }
    for k in TARGETS:
        card = [r for r in cards if r["target"] == k]
        picks = [score(card, r) >= float(card[0]["cut"]) for r in q]
        require(sum(picks) == int(screens[k]["n"]), "different threshold membership")
        groups = defaultdict(lambda: ([], []))
        for z, chosen in zip(q, picks, strict=True):
            era = str(1 + int(z["day"] > 170) + int(z["day"] > 330))
            for group in (
                "all",
                "S" + str(z["stock"] + 1),
                "era" + era,
                "day" if z["same_day"] else "overnight",
            ):
                base, subset = groups[group]
                base.append(z)
                if chosen:
                    subset.append(z)
        for label, (base, subset) in sorted(groups.items()):
            if subset:
                record = summarize(base, subset)
                if label == "all":
                    paired.extend(direct(subset, k))
                    require(
                        all(
                            abs(record[m] - float(screens[k][m])) < 0.00002
                            for m in METRICS
                        ),
                        "different scored rows",
                    )
                output.append({"screen": k, "group": label, **record})
        for minimum in (1, 5):
            adjusted = within(q, picks, minimum)
            for name, (gap, low, high) in diff(
                adjusted, [], tuple("d_" + m for m in METRICS), block_days=30
            ).items():
                robustness.append(
                    {
                        "screen": k,
                        "minimum_each": minimum,
                        "selected": sum(picks),
                        "comparable": len(adjusted),
                        "metric": name[2:],
                        "gap": gap,
                        "low": low,
                        "high": high,
                    }
                )
    save_csv(path / "profiles.csv", output)
    save_csv(path / "within.csv", robustness)
    save_csv(path / "examples.csv", examples(data))
    save_csv(path / "paired.csv", paired)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", nargs=3, metavar=("SEED", "STOCK", "DAY"))
    args = parser.parse_args()
    if args.inspect:
        seed, symbol, day = args.inspect
        inspect(int(seed), symbol, int(day))
    else:
        publish()
