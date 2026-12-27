"""Reproduce the two S1 touches from this folder, without Git or the original runs tree."""

import argparse
import csv
import hashlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import chdir
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
MANIFEST = json.loads((HERE / "manifest.json").read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verify_files(folder, hashes):
    bad = [
        name
        for name, h in hashes.items()
        if not (folder / name).is_file() or digest(folder / name) != h
    ]
    require(not bad, f"文件缺失或内容不匹配 {folder} / {', '.join(bad)}")


def check_orders(show_tick=None):
    """Rebuild every price level, fill and selected group flow from the local slice."""
    book = {"bid": {}, "ask": {}}
    count = fills = ticks = 0
    selected = []
    focus = []
    with zipfile.ZipFile(HERE / "orders.zip") as z:
        with io.TextIOWrapper(z.open("opening-depth.csv"), encoding="utf8") as f:
            for r in csv.DictReader(f):
                book[r["side"]][int(r["price"])] = int(r["qty"])
        with (
            io.TextIOWrapper(z.open("orders.csv"), encoding="utf8") as f,
            (DATA / "ticks.csv").open(encoding="utf8") as g,
        ):
            groups = itertools.groupby(csv.DictReader(f), key=lambda r: int(r["tick"]))
            for (tick, events), target in zip(groups, csv.DictReader(g), strict=True):
                ticks += 1
                prices = []
                stats = Counter(tick=tick)
                for seq, r in enumerate(events, start=1):
                    count += 1
                    side, op = r["rest_side"], r["event"]
                    levels = book[side]
                    best = max if side == "bid" else min
                    px, qty = int(r["price"]), int(r["qty"])
                    require(
                        int(r["seq"]) == seq and int(r["best_before"]) == best(levels, default=0),
                        f"T{tick} 事件序号或前报价错误",
                    )
                    remain = levels.get(px, 0) + (qty if op == "post" else -qty)
                    require(remain >= 0, f"T{tick} 价位挂单余额为负")
                    if remain:
                        levels[px] = remain
                    else:
                        levels.pop(px)
                    require(int(r["best_after"]) == best(levels, default=0), f"T{tick} 后报价错误")
                    if tick in (438347, 438402):
                        focus.append(r)
                    if tick == show_tick:
                        selected.append(r)
                    if op != "hit":
                        continue
                    fills += 1
                    prices.append(px)
                    buyer, seller = r["role"], r["maker_role"]
                    if side == "bid":
                        buyer, seller = seller, buyer
                        stats["active_sell"] += qty
                    stats["volume"] += qty
                    stats[buyer] += qty
                    stats[seller] -= qty
                    if seller == "rotation" and buyer.startswith("fund_"):
                        stats["rotation_to_funds"] += qty
                    if buyer == "rotation" and seller.startswith("fund_"):
                        stats["funds_to_rotation"] += qty
                if prices:
                    stats.update(
                        open=prices[0], high=max(prices), low=min(prices), close=prices[-1]
                    )
                top = max(book["bid"], default=0)
                stats["near_bid"] = sum(book["bid"].get(p, 0) for p in range(top - 5, top + 1))
                require(
                    all(stats[k] == int(v) for k, v in target.items()),
                    f"T{tick} 成交或持仓净变化错误",
                )
    require((ticks, count, fills) == (1295, 47721, 10121), "逐笔覆盖范围错误")
    require(show_tick is None or selected, "请输入 T437575～439349 之间的开市时刻")
    return focus, selected


def check_kit(show_tick=None):
    verify_files(HERE, MANIFEST["files"])
    optional = MANIFEST["offline_extra_sha256"]
    # Git exports carry no Windows kit. If a bundle is present, also catch
    # partially extracted wheels or a missing historical executable.
    for part in ("wheels", "windows", "cargo-vendor.zip"):
        if (HERE / part).exists():
            verify_files(HERE, {k: v for k, v in optional.items() if k.split("/")[0] == part})
    for mode in ("official", "audit"):
        saved = json.loads((DATA / f"{mode}-summary.json").read_bytes())
        require(saved["args"][:-2] == MANIFEST["args"][mode], f"{mode} 启动参数与原命令不符")
        require(all(saved[k] == v for k, v in MANIFEST["output"].items()), f"{mode} 摘要不符")
    focus, selected = check_orders(show_tick)
    with (DATA / "touches.csv").open(encoding="utf8", newline="") as f:
        require(focus == list(csv.DictReader(f)), "两次触价的逐笔序列不符")
        touches = [
            (int(r["tick"]), r["role"], r["rest_side"], int(r["qty"]))
            for r in focus
            if r["price"] == "2397" and r["event"] == "hit"
        ]
    require(
        touches == [(438347, "rotation", "bid", 6), (438402, "fund_north", "ask", 10)],
        "两笔 23.97 的主动方或数量不匹配",
    )
    with (DATA / "ticks.csv").open(encoding="utf8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if 438390 < int(r["tick"]) <= 438442]
    totals = [
        sum(int(r[k]) for r in rows)
        for k in (
            "fund_tide",
            "fund_north",
            "fund_south",
            "rotation",
            "rotation_to_funds",
            "funds_to_rotation",
        )
    ]
    require(
        len(rows) == 52 and [sum(totals[:3]), *totals[3:]] == [1230, -1253, 655, 0],
        "小中枢净买入或直接成交不匹配",
    )
    if selected:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(selected[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(selected)
        return
    print("OK  47,721 条委托事件，10,121 笔成交，1,295 个开市 tick 的量价、资金和近端买盘一致。")
    print("OK  S1 23.97  T438347 轮动户主动卖 6 股，T438402 北辰主动买 10 股。")
    print("OK  T438390 收盘至 T438442  大户 +1,230，轮动 -1,253，直接转手 655 / 0 股。")


def normalized(summary):
    # These commands have unique flags. Parameter order and --out can vary.
    result = dict(summary)
    options = {}
    args = iter(result["args"])
    for key in args:
        require(key.startswith("--") and key not in options, f"无法核对启动参数 {key}")
        options[key] = (
            True
            if key in {"--five-world", "--audit", "--fund-intent", "--liquidity-audit"}
            else next(args, None)
        )
    require(options.pop("--out", None), "缺少输出路径")
    result["args"] = options
    for key in ("engine_seconds", "through_match_seconds", "through_report_seconds"):
        result.pop(key)
    result["groups"] = {
        name: {k: v for k, v in row.items() if k != "over_budget"}
        for name, row in result["groups"].items()
    }
    return result


def verify_run(folder, expected=None):
    summary = json.loads((folder / "summary.json").read_bytes())
    mode = "audit" if "--liquidity-audit" in summary["args"] else "official"
    require(expected in (None, mode), f"需要 {expected} 输出，实际是 {mode}")
    original = json.loads((DATA / f"{mode}-summary.json").read_bytes())
    a, b = normalized(original), normalized(summary)
    changes = sorted(k for k in a.keys() | b.keys() if k not in a or k not in b or a[k] != b[k])
    require(not changes, "与原运行摘要不符的字段 " + ", ".join(changes))
    hashes = dict(MANIFEST["economic_sha256"])
    if mode == "audit":
        hashes.update(MANIFEST["liquidity_sha256"])
    verify_files(folder, hashes)
    print(f"OK  {mode}  {summary['trades']:,} 笔成交，摘要一致，{len(hashes)} 份文件逐字节一致。")


def unpack(part, dest):
    with zipfile.ZipFile(HERE / "sources.zip") as z:
        z.extractall(dest, [n for n in z.namelist() if n.startswith(part + "/")])
    return dest / part


def scan(tape):
    from tools.dividend_macd_tape import tick
    from tools.dividend_swing import pick

    found = []
    for s, x, times in pick(tape):
        found.append(
            {
                "stock": s.stock,
                "extrema_ticks": [int(tick(times[i])) for i in s.rows],
                "extrema_cents": list(map(int, s.prices)),
                "reclaim_tick": int(tick(times[s.reclaim])),
                "close_180_cents": int(x[s.rows[5] + 180, 3]),
            }
        )
    require(found == MANIFEST["selected"], f"选段与原结果不符 {found}")
    print("OK  五股前 495 天，符合全部事后条件的仅 1 段。")
    for t, price in zip(found[0]["extrema_ticks"], found[0]["extrema_cents"], strict=True):
        print(f"    T{t}  {price / 100:.2f}")
    print(f"    T{found[0]['reclaim_tick']}  连续四根收在 26.07 以上。")


def stage_audit(src):
    """Use the old reader unchanged in a disposable tree, after full run verification."""
    root = Path("runs/dividend-lab/intent")
    official, replay = root / "official", root / "formation/replay"
    for target, names in [
        (
            official,
            (
                "summary.json",
                "sessions.json",
                "fund_days.json",
                "bars.json",
                "roster.json",
                "accounts.jsonl",
            ),
        ),
        (replay, ("events-S1.bin", "makers-S1.bin")),
    ]:
        target.mkdir(parents=True)
        for name in names:
            try:
                os.link(src / name, target / name)
            except OSError:
                shutil.copyfile(src / name, target / name)
    # The old reader also checks the bytes of summary.json, including elapsed
    # time and --out. Its semantic contents have already passed normalized().
    keys = ("sessions.json", "fund_days.json", "bars.json")
    fp = {(official / k).as_posix(): MANIFEST["economic_sha256"][k] for k in keys}
    fp[(official / "summary.json").as_posix()] = digest(official / "summary.json")
    (root / "verification.json").write_text(json.dumps({"fingerprints": fp}), encoding="utf8")
    return official


def draw(source, dest):
    from tools.dividend_s1_episode import load, study
    from tools.dividend_s1_episode_plot import plot

    events = load(source)
    raw, old, small, anchors, exit_at = study(events)
    require((old, small, exit_at) == ((2410, 2448), (2407, 2423), 438497), "中枢或离开时刻不符")
    plot(dest, events, raw, old, small, anchors)
    png = dest / "rebound.png"
    if digest(png) == MANIFEST["files"]["rebound.png"]:
        print(f"OK  PNG 与原图逐字节一致  {png}")
        return
    from PIL import Image

    with Image.open(png) as a, Image.open(HERE / "rebound.png") as b:
        require(
            a.size == b.size and a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes(),
            f"量价和资金已核对，像素有差异。检查字体与绘图库版本。新图在 {png}",
        )
    print(f"OK  像素完全一致，PNG 编码或元数据有差异  {png}")


def rebuild_orders(dest):
    """Reconstruct the slice from the day-one audit, including the book at its left edge."""
    from unittest.mock import patch

    import numpy as np

    from tools import dividend_s1_episode as episode
    from tools.dividend_liquidity import POST

    labels, lut, ids, gen, _ = episode.people(episode.ROOT / "official")
    prints = episode.Prints(episode.ROOT / "formation/replay", "S1", lut, labels)
    left = prints.events["tick"].searchsorted(np.uint32(episode.START))
    depth = {"bid": Counter(), "ask": Counter()}
    # Accumulate by price in chunks so the full history need not be copied into RAM.
    step = 800_000
    for i in range(0, left, step):
        block = prints.events[i : min(left, i + step)]
        for side, levels in depth.items():
            rows = block[(block["signed"] > 0) == (side == "bid")]
            qty = np.abs(rows["signed"])
            delta = np.bincount(rows["price"], np.where(rows["kind"] == POST, qty, -qty))
            for px in np.flatnonzero(delta):
                levels[int(px)] += int(delta[px])
    opening = [
        {"side": side, "price": px, "qty": q}
        for side, levels in depth.items()
        for px, q in sorted(levels.items(), reverse=side == "bid")
        if q
    ]
    # The original decoder selects two ticks. Use that same decoder for the whole window.
    with patch.object(episode, "TOUCHES", episode.TICKS.tolist()):
        orders = episode.order_events(prints, ids, gen)
    with zipfile.ZipFile(HERE / "orders.zip") as z:
        for name, rows in (("opening-depth.csv", opening), ("orders.csv", orders)):
            with (dest / name).open("x", encoding="utf8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
            require((dest / name).read_bytes() == z.read(name), f"与逐笔原始切片不符 {name}")
    print("OK  从首日挂单重建期初 28 档盘口和窗口内 47,721 条订单事件，全部一致。")


def analyze(dest=None, audit=None, *, only_draw=False):
    """Never change the working tree, an existing run, or the preserved figure."""
    import numpy as np

    if dest:
        dest.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=dest) as tmp, chdir(tmp):
        source = unpack("analysis", Path(tmp))
        sys.path.insert(0, str(source))
        from tools import dividend_s1_episode as episode
        from tools.dividend_macd_tape import read_tape

        ledger = episode.DEST.parent.parent / "swing"
        ledger.mkdir(parents=True)
        shutil.copyfile(DATA / "s1-flows.csv", ledger / "s1-flows.csv")
        if only_draw:
            draw(DATA, dest)
            return
        with np.load(HERE / "five.npz", allow_pickle=False) as f:
            tape = f["bars"].astype(np.int64)
        if audit:
            rebuilt = read_tape(stage_audit(audit))
            require(np.array_equal(tape, rebuilt), "五股行情或三席净买量不符")
            print("OK  五股 480,000 根 K 线及三席净买量全部一致。")
            tape = rebuilt
        scan(tape)
        if audit:
            episode.export(dest)
            for name in ("ticks.csv", "touches.csv"):
                require(
                    (dest / name).read_text(encoding="utf8")
                    == (DATA / name).read_text(encoding="utf8"),
                    f"逐笔还原与原图数据不符 {name}",
                )
            print("OK  从订单记录还原 ticks.csv、touches.csv，逐行一致。")
            rebuild_orders(dest)
            draw(dest, dest)


def prepare_build(mode, dest, offline):
    src = unpack(mode, dest)
    vendor = HERE / "cargo-vendor.zip"
    if offline and vendor.is_file():
        require(
            digest(vendor) == MANIFEST["offline_extra_sha256"][vendor.name], "Rust 依赖归档不符"
        )
        # Only this new source directory uses the bundled dependencies.
        with zipfile.ZipFile(vendor) as z:
            z.extractall(src)
    return src


def run(mode, dest, binary, offline):
    if binary:
        require(
            digest(binary) == MANIFEST["original_windows_exe_sha256"][mode], "与历史程序指纹不符"
        )
    dest.mkdir(parents=True, exist_ok=False)
    src = prepare_build(mode, dest, offline and not binary)
    if not binary:
        jobs = min(3, max(1, (os.cpu_count() or 1) // 2))
        cmd = [
            "cargo",
            "build",
            "--locked",
            "--release",
            "-p",
            "cli",
            "--bin",
            "dividend-lab",
            "-j",
            str(jobs),
            "--target-dir",
            "target",
        ]
        if offline:
            cmd.append("--offline")
        subprocess.run(cmd, cwd=src, check=True)
        binary = (
            src / "target/release" / ("dividend-lab.exe" if os.name == "nt" else "dividend-lab")
        )
    result = dest / "result"
    subprocess.run([binary, *MANIFEST["args"][mode], "--out", result], cwd=src, check=True)
    verify_run(result, mode)
    if mode == "audit":
        analyze(dest / "figure", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command")
    subs.add_parser("check", help="校验独立档案和关键成交，仅需 Python 标准库")
    orders = subs.add_parser("orders", help="查看指定时刻的逐笔委托和成交，价格单位为分")
    orders.add_argument("tick", type=lambda t: int(t.upper().removeprefix("T")))
    subs.add_parser("scan", help="从五股 5 tick 行情重新选段")
    for name, help_text in [
        ("draw", "用归档逐 tick 数据重画"),
        ("verify", "核对已有的正式赛或逐笔审计结果"),
        ("extract", "从已有审计结果重新选段、导出并画图"),
        ("official", "从第一个 tick 复验正式赛"),
        ("audit", "从第一个 tick 开启逐笔审计，一直到重画原图"),
    ]:
        sub = subs.add_parser(name, help=help_text)
        if name in ("verify", "extract"):
            sub.add_argument("result", type=Path, help="已有结果目录，内含 summary.json")
        if name != "verify":
            sub.add_argument("dest", type=Path, help="新建输出目录，不覆盖已有结果")
        if name in ("official", "audit"):
            sub.add_argument("--binary", type=Path, help="使用原始封存程序，逐字节校验后运行")
            sub.add_argument("--offline", action="store_true", help="Cargo 使用随包依赖或本机缓存")
    a = parser.parse_args()
    check_kit(a.tick if a.command == "orders" else None)
    if a.command == "scan":
        analyze()
    elif a.command == "draw":
        analyze(a.dest.resolve(), only_draw=True)
    elif a.command == "verify":
        verify_run(a.result)
    elif a.command == "extract":
        verify_run(a.result, "audit")
        analyze(a.dest.resolve(), a.result.resolve())
    elif a.command in ("official", "audit"):
        run(a.command, a.dest.resolve(), a.binary.resolve() if a.binary else None, a.offline)


if __name__ == "__main__":
    if os.name == "nt" and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf8")
    for var in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "RAYON_NUM_THREADS"):
        os.environ[var] = "1"
    try:
        main()
    except (ValueError, OSError, ImportError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
