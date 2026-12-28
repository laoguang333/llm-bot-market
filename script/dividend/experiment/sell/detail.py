"""S1 volume around the 27.06 low and the sharp falls on the right of the original chart.

The reconstruction uses the exact V4 sell study and a single opt-in audit trace.
Amounts are integer cents until display. Trace quantities are positive for an
aggressive purchase. The older reference tape signs the passive leg instead.
"""

import argparse
import json
from pathlib import Path

import numpy as np


from script import PROJECT_ROOT
from script.dividend.analysis.liquidity import ROOT, require
from script.dividend.analysis.macd_tape import DAY, OPEN, read_tape
from script.dividend.replay.sell_plot import paths
from script.dividend.experiment.sell.results import read, verify_arms
from script.dividend.experiment.sell.study import execute, make_plan

AT, PRE, END = 433974, 160, 1600
DEST = PROJECT_ROOT / "docs/dividend/research/sell"


def reproduce(folder, binary):
    directory = folder / "s1-detail"
    directory.mkdir(exist_ok=True)
    case = read(folder / "cases.json")["historic"]
    require(
        case == {"at": 433974, "high": 2876, "price": 2857, "stock": 0}, "S1 reference"
    )
    make_plan(
        directory,
        "volume",
        [case],
        reference=(folder / "reference").as_posix(),
        grid=[1600],
        delays=[0],
        styles=["even", "guarded"],
        window=80,
        horizon=1600,
        continuous_cover=True,
        trace=True,
    )
    execute(directory, ["volume"], 1, binary)


def aggregate(prints, first, n, width=1):
    """Rebuild all 12 sell-study fields at 1 or 5 ticks, including true OHLC."""
    bars = np.zeros((n, 12), dtype=np.int64)
    last = first
    for age, price, qty, taker, maker in prints:
        require(last <= age < first + n * width and price > 0 and qty != 0, "bad trade")
        last = age
        b = bars[(age - first) // width]
        if not b[4]:
            b[0] = b[2] = price
        b[1] = max(price, b[1])
        b[2] = min(price, b[2])
        b[3] = price
        b[4] += abs(qty)
        for actor, change in ((taker, qty), (maker, -qty)):
            if actor >= 804:
                require(actor <= 807, "unexpected second seller")
                b[actor - 804 + 5] += change
        if max(taker, maker) < 807:
            b[9 if qty > 0 else 10] += abs(qty)
        b[11] += abs(qty) * price
    return bars


def before(folder, raw):
    """Take 160 open ticks of common history; the reference signs the maker."""
    data = np.memmap(folder / "reference" / "S1.bin", dtype="<i4", mode="r").reshape(
        -1, 5
    )
    lo, hi = data[:, 0].searchsorted([AT - PRE, AT], side="right")
    require(PRE <= AT % DAY < OPEN, "prefix crosses a close")
    trades = [
        (int(t) - AT, int(p), -int(q), int(a), int(m)) for t, a, m, p, q in data[lo:hi]
    ]
    end = (AT // DAY * OPEN + AT % DAY + 1) // 5
    five = aggregate(trades, 1 - PRE, PRE // 5, 5)
    require(
        np.array_equal(five[:, :8], raw[0, end - PRE // 5 : end]),
        "confirmation history",
    )
    return aggregate(trades, 1 - PRE, PRE), trades


def audit_orders(item, ticks):
    """Check both sides of each decision against the actual top two public bids."""
    protected = item["plan"]["style"] == "guarded"
    floor = (item["case"]["price"] * 97 + 99) // 100 if protected else 0
    require(len(item["bids"]) == 80, "missing bid view")
    sold = 0
    for k, (
        age,
        shares,
        best,
        qty1,
        second,
        qty2,
        limit,
        request,
        closing,
    ) in enumerate(item["bids"], 1):
        require(
            k == age and shares == 1600 - sold and not closing, "inventory before order"
        )
        require(best >= second >= 0 and qty1 >= 0 and qty2 >= 0, "bad depth")
        expected = min(40, max(0, k * 20 - sold)) if best and best >= floor else 0
        price = max(second or best, floor) if expected else 0
        require((request, limit) == (expected, price), f"changed sell rule +{k}")
        filled = -int(ticks[age - 1, 8])
        require(0 <= filled <= expected and filled <= qty1 + qty2, "sell execution")
        sold += filled
    require(sold == item["sold"] and not ticks[80:, 8].any(), "late trades")


def read_detail(folder):
    directory = folder / "s1-detail"
    raw = read_tape(ROOT / "official")
    checked = list(verify_arms(directory, "volume", raw, None))
    require(len(checked) == 7, "unexpected arm count")
    prior = before(folder, raw)
    result = {}
    base, even = paths(folder)
    for line in (
        (directory / "volume-run" / "results.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ):
        item = json.loads(line)
        p = item["plan"]
        name = p["style"]
        if p["cover"] or name == "buy_one":
            continue
        prints = item["prints"]
        bars = np.asarray(item["bars"], dtype=np.int64)
        require(
            np.array_equal(aggregate(prints, 1, END // 5, 5), bars),
            "trade tape differs from bars",
        )
        ticks = aggregate(prints, 1, END)
        require(
            np.array_equal(ticks[:, 4], ticks[:, 9] + ticks[:, 10] - ticks[:, 8]),
            "volume counted twice",
        )
        if name in ("control", "even"):
            require(
                np.array_equal(bars, base if name == "control" else even),
                "original chart changed",
            )
        if name != "control":
            audit_orders(item, ticks)
            actual = [[t, p, q] for t, p, q, taker, maker in prints if taker == 807]
            require(
                actual == [f[:3] for f in item["fills"]],
                "seller tape differs from receipts",
            )
        if name in result:
            require(
                item["prints"] == result[name]["prints"],
                "control print sequence changed",
            )
        result[name] = {
            "prints": prints,
            "bids": item["bids"],
            "ticks": ticks,
            "bars": bars,
        }
    require(set(result) == {"even", "guarded", "control"}, "missing path")
    return prior, result


def publish_data(prior, result, destination):
    """Compact the traces without including any account IDs in the viewer."""

    def compact(ticks):
        # O H L C, volume, new sales, incumbent aggressive buys and sells, net fund buys.
        return np.column_stack(
            [ticks[:, :5], -ticks[:, 8], ticks[:, 9:11], ticks[:, 5:8].sum(axis=1)]
        ).tolist()

    def prints_by_tick(prints, first, n):
        tape = [[] for _ in range(n)]
        for t, price, q, actor, _ in prints:
            tape[t - first].append([price, q, 1] if actor == 807 else [price, q])
        return tape

    prefix, previous = prior
    payload = {
        "at": AT,
        "prefix": compact(prefix),
        "previous": prints_by_tick(previous, 1 - PRE, PRE),
    }
    for name, data in result.items():
        payload[name] = {
            "ticks": compact(data["ticks"]),
            "bids": data["bids"],
            "tape": prints_by_tick(data["prints"], 1, END),
        }
    js = "window.s1Detail=" + json.dumps(payload, separators=(",", ":")) + ";\n"
    web = (
        PROJECT_ROOT / "script/dividend/replay/web"
        if destination.resolve() == DEST.resolve()
        else destination
    )
    (web / "s1-data.js").write_text(js, encoding="utf-8", newline="\n")


def check_case(result):
    """Assert the price and volume claims used as fixed captions on the charts."""
    even, guard = [result[k] for k in ("even", "guarded")]
    require(
        [p for p in even["prints"] if p[0] <= 73]
        == [p for p in guard["prints"] if p[0] <= 73],
        "decision contrast must have an identical prefix",
    )
    require(
        [(b[0], b[2]) for b in guard["bids"] if not b[7]] == [(74, 2770), (79, 2771)],
        "bid pauses",
    )
    require(
        -guard["ticks"][:, 8].sum() == 1565 and guard["bars"][:32, 2].min() == 2751,
        "guarded path",
    )
    require(
        [p for p in even["prints"] if p[1] == 2706] == [[80, 2706, -6, 236, 109]],
        "low print",
    )
    require(min(p[1] for p in even["prints"] if p[3] == 807) == 2710, "seller bottom")
    b = even["bars"]
    require((b[15, 4], -b[15, 8], b[15, 5:8].sum()) == (345, 100, 115), "last candle")
    require((b[7:15, 4].mean(), -b[7:15, 8].mean()) == (230.75, 100), "previous eight")
    require((b[16:20, 4].mean(), b[16:20, 5:8].sum()) == (323, 414), "absorption")
    for name, at, field, price in [
        ("even", 1345, 2, 3290),
        ("control", 1480, 2, 3261),
        ("even", 1565, 1, 3603),
    ]:
        require(result[name]["bars"][at // 5 - 1, field] == price, "wrong late event")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "sell-study")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--out", type=Path, default=DEST)
    parser.add_argument(
        "--replay", action="store_true", help="create the single-case detailed audit"
    )
    args = parser.parse_args()
    if args.replay:
        reproduce(args.folder, args.binary)
    prior, result = read_detail(args.folder)
    check_case(result)
    args.out.mkdir(parents=True, exist_ok=True)
    publish_data(prior, result, args.out)
    from script.dividend.replay.sell_detail_plot import decisions, first, late

    first(result, args.out / "s1-volume.png")
    late(result, args.out / "s1-late.png")
    decisions(result, args.out / "s1-ticks.png")


if __name__ == "__main__":
    main()
