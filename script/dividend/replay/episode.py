"""Build the standalone V4 replay from existing fills, without running a market."""

import base64
import csv
import json
from pathlib import Path

import numpy as np

from script.dividend.analysis.episodes.bottom_context import load
from script.dividend.analysis.liquidity import EVENT, HIT, ROOT, require
from script.dividend.analysis.macd import macd
from script.dividend.analysis.macd_tape import NAMES, OPEN, candles, read_tape
from script.dividend.analysis.reentry import clock
from script.dividend.analysis.episodes.s1_centers import CASE, ROT, reload_tapes
from script.dividend.analysis.episodes.s1_episode import DEST, TOUCHES, five
from script.dividend.analysis.episodes.s1_episode import load as episode_ticks

HERE = Path(__file__).parent
VENDOR = HERE.parents[1] / "common/vendor"
TARGET = DEST / "replay.html"
WIDTHS = (1, 5, 15, 30, 60, 120, 240, 960)


def prints(stock, first, stop):
    """Recover actual one-tick OHLCV. Keep empty slots for the exchange clock."""
    events = np.memmap(
        ROOT / f"formation/replay/events-{stock}.bin", dtype=EVENT, mode="r"
    )
    begin, end = events["tick"].searchsorted(
        np.array([first * 1200, stop * 1200], dtype="<u4")
    )
    part = events[begin:end]
    hits = part[part["kind"] == HIT]
    wall = hits["tick"].astype(np.int64)
    times = (wall // 1200 - first) * OPEN + wall % 1200
    require(
        (wall % 1200 < OPEN).all() and (np.diff(times) >= 0).all(),
        "session or ordering",
    )
    x = np.zeros(((stop - first) * OPEN, 8), dtype=np.int64)
    unique, indices = np.unique(times, return_index=True)
    px = hits["price"]
    x[unique, 0] = px[indices]
    x[unique, 1] = np.maximum.reduceat(px, indices)
    x[unique, 2] = np.minimum.reduceat(px, indices)
    x[unique, 3] = px[np.r_[indices[1:], len(times)] - 1]
    x[unique, 4] = np.add.reduceat(abs(hits["signed"]), indices)
    return x


def aggregate_ticks(x):
    b = x.reshape(-1, 5, 8)
    mask = b[:, :, 4] > 0
    j = np.arange(len(b))
    y = np.column_stack(
        [
            b[j, mask.argmax(axis=1), 0],
            b[:, :, 1].max(axis=1),
            np.where(mask, b[:, :, 2], 2**31).min(axis=1),
            b[j, 4 - mask[:, ::-1].argmax(axis=1), 3],
            b[:, :, 4].sum(axis=1),
        ]
    )
    y[~mask.any(axis=1)] = 0
    return y


def pack(x, times, start):
    """Store prices in cents and compute MACD before removing warmup history."""
    signal = macd(x[:, 3])
    k = int(times.searchsorted(start))
    return [
        [int(times[i]), *map(int, x[i, :5]), *(round(float(z[i]), 5) for z in signal)]
        for i in range(k, len(x))
    ]


def book(tape, stock, anchor, branch=False):
    day = anchor // 1200
    first = day - 5
    stop = day + (1 if branch else 4)
    raw = prints(stock, first, stop)
    x = tape[NAMES.index(stock), : stop * OPEN // 5].copy()
    if branch:
        part = reload_tapes()[ROT]
        part = part[part["tick"] > CASE["at"]]
        begin = clock(CASE["at"]) + 1
        require(
            begin + len(part) == stop * OPEN, "do not append original prices after fork"
        )
        raw[begin - first * OPEN :, :5] = np.column_stack(
            [part[k] for k in ("open", "high", "low", "close", "volume")]
        )
        x[begin // 5 :, :5] = aggregate_ticks(raw[begin - first * OPEN :])
    require(
        np.array_equal(aggregate_ticks(raw), x[first * OPEN // 5 :, :5]),
        "one-tick reconciliation",
    )
    out = {}
    for w in WIDTHS:
        if w == 1:
            idx = np.flatnonzero(raw[:, 4])
            out[w] = pack(raw[idx], idx + first * OPEN, (day - 3) * OPEN)
        else:
            data, ends = candles(x, w)
            out[w] = pack(
                data, ends * 5 + 4, max(0, day * OPEN - max(4 * OPEN, 500 * w))
            )
    return out


def original_scene(book):
    """Match the two clocks and the zero of the original rebound.png exactly."""
    tape = episode_ticks(DEST)
    overview = [r for r in book[5] if clock(437579) <= r[0] <= clock(438704)]
    require(len(overview) == 178, "original overview")
    expected = five(tape)[: len(overview), :5]
    require(np.array_equal(expected, np.array(overview)[:, 1:6]), "overview OHLCV")
    by_tick = {r[0]: r[1:6] for r in book[1]}
    detail = []
    funds = rotation = direct = reverse = 0
    for r in tape[(tape["tick"] >= 438315) & (tape["tick"] <= 438549)]:
        t = int(r["tick"])
        prices = [int(r[k]) for k in ("open", "high", "low", "close", "volume")]
        require(by_tick.get(clock(t), [0] * 5) == prices, f"tick {t}")
        if t > 438390:
            funds += sum(int(r[k]) for k in ("fund_tide", "fund_north", "fund_south"))
            rotation += int(r["rotation"])
            direct += int(r["rotation_to_funds"])
            reverse += int(r["funds_to_rotation"])
        detail.append(
            [
                clock(t),
                *prices,
                *([funds, rotation, direct, reverse] if t >= 438390 else [None] * 4),
            ]
        )
    require(
        len(detail) == 235 and detail[438442 - 438315][6:] == [1230, -1253, 655, 0],
        "S1 flow",
    )
    with (DEST / "touches.csv").open(encoding="utf8") as src:
        hits = [
            (int(r["tick"]), r["rest_side"], r["role"], int(r["qty"]))
            for r in csv.DictReader(src)
            if r["event"] == "hit" and r["price"] == "2397"
        ]
    require(
        hits
        == [(TOUCHES[0], "bid", "rotation", 6), (TOUCHES[1], "ask", "fund_north", 10)],
        "opposite aggressors at 23.97",
    )
    return {
        "overview": overview,
        "detail": detail,
        "touches": [
            [
                clock(t),
                "轮动户" if role == "rotation" else "北辰",
                "卖出" if side == "bid" else "买入",
                qty,
            ]
            for t, side, role, qty in hits
        ],
        "image": base64.b64encode((DEST / "rebound.png").read_bytes()).decode("ascii"),
    }


def build():
    tape = read_tape(ROOT / "official")
    rows = load("breach")
    books = {}
    cases = []
    for stock, at, title in [
        ("S3", 429344, "22.70 破底回收"),
        ("S2", 415784, "25.46 破底回收"),
        ("S1", 437759, "26.07 前高与下探"),
        ("S2", 578654, "29.74 二次探底"),
    ]:
        row = next(r for r in rows if r["stock"] == stock and r["at"] == at)
        key = str(at)
        books[key] = book(tape, stock, at)
        marks = [
            ("前低", row["old"]),
            ("底部确认", row["base"]),
            ("破位", row["breach"]),
            ("观察点", at),
        ]
        cases.append(
            {
                "stock": stock,
                "title": title,
                "key": key,
                "anchor": clock(at),
                "width": 5,
                "floor": row["floor"],
                "high": row["high"],
                "since": clock(row["base"]),
                "marks": [[label, clock(t)] for label, t in marks],
            }
        )
    cases.append(
        {
            "stock": "S1",
            "title": "23.97 两次回踩",
            "key": "437759",
            "anchor": clock(438442),
            "width": 1,
            "floor": 2407,
            "high": 2423,
            "since": clock(438442),
            "marks": [
                [s, clock(t)]
                for s, t in [
                    ("第一次", 438347),
                    ("第二次", 438402),
                    ("观察点", 438442),
                    ("回踩", 438497),
                ]
            ],
        }
    )
    books["rotation"] = book(tape, "S1", 439369, True)
    cases.append(
        {
            "stock": "S1",
            "title": "22.03 轮动恢复分支",
            "key": "rotation",
            "anchor": clock(439369),
            "width": 5,
            "floor": 2202,
            "high": 2247,
            "since": clock(439369),
            "marks": [
                [s, clock(t)]
                for s, t in [
                    ("恢复买入", 439200),
                    ("前低", 439284),
                    ("观察点", 439369),
                    ("再探", 439404),
                ]
            ],
        }
    )
    for r in load("context-bars"):
        k = clock(r["tick"])
        a = next(t for t in books[str(r["at"])][5] if t[0] == k)
        require(
            a[1:6] == [r[f] for f in ("open", "high", "low", "close", "volume")],
            "chart prices",
        )
        require(
            np.allclose(a[6:], [r[f] for f in ("dif", "dea", "hist")], atol=0.00001),
            "indicator",
        )
    cases.insert(
        0,
        {
            "stock": "S1",
            "title": "原图 · 两次回到 23.97",
            "key": "437759",
            "scene": True,
            "anchor": clock(438442),
            "width": 1,
            "floor": 2410,
            "high": 2448,
            "since": clock(438129),
            "marks": [
                [s, clock(t)]
                for s, t in [
                    ("前高 26.07", 437624),
                    ("低点 23.58", 438209),
                    ("第一次 23.97", 438347),
                    ("第二次 23.97", 438402),
                    ("小中枢", 438442),
                    ("24.26", 438486),
                    ("24.68", 438541),
                    ("收复前高", 438699),
                ]
            ],
        },
    )
    return {"cases": cases, "books": books, "scene": original_scene(books["437759"])}


def render(data):
    page = (HERE / "dividend_replay.html").read_text(encoding="utf-8-sig")
    library = (VENDOR / "echarts-5.6.0.min.js").read_text(encoding="utf8")
    notice = "\n".join(
        (VENDOR / name).read_text(encoding="utf8")
        for name in ("ECHARTS-NOTICE", "ECHARTS-LICENSE")
    )
    content = json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return (
        page.replace("/*ECHARTS*/", library)
        .replace("/*LEDGER*/", content)
        .replace("<!--LICENSE-->", notice)
    )


if __name__ == "__main__":
    TARGET.write_text(render(build()), encoding="utf8")
    print(TARGET, TARGET.stat().st_size)
