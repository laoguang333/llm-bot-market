"""Pack independently verifiable five-stock candle and seller columns for local browsing."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
from dividend_market_dynamics import landmarks
from dividend_market_results import write_csv
from dividend_market_study import study
from dividend_market_tapes import (
    NAMES,
    VIEW,
    A,
    C,
    D,
    H,
    L,
    O,
    T,
    V,
    control_key,
    mark20,
    require,
    take,
)

STUDY_KEYS = (
    "active",
    "active_gain",
    "taken",
    "trailing",
    "sellers_30",
    "sellers_5",
    "net_floor_cents",
    "loss_hits",
    "grant_buys",
    "rights_held",
)
VENDOR = Path("tools/debugger/vendor/echarts-5.6.0.min.js")
HEAD = "window.marketTape("
SCHEMA = 1


def series(a, width, how):
    b = a.reshape(5, -1, width // 5)
    if how == "first":
        return b[:, :, 0]
    if how == "last":
        return b[:, :, -1]
    if how == "high":
        return b.max(axis=2)
    if how == "low":
        return b.min(axis=2)
    if how == "sum":
        return b.sum(axis=2, dtype=np.int64)
    raise ValueError(how)


def prepare(cache, key, width):
    m, a = take(cache, key)
    require(m["ticks"] % width == 0 and width % 5 == 0, "whole bars required")
    fields = {
        k: series(a[:, idx], width, mode)
        for k, idx, mode in [
            ("close", C, "last"),
            ("open", O, "first"),
            ("high", H, "high"),
            ("low", L, "low"),
            ("volume", V, "sum"),
            ("center", D, "last"),
            ("netTrend", T, "sum"),
        ]
    }
    traced = (cache / "studies" / f"{key}.npz").is_file()
    require(
        traced or not m.get("rights"),
        "finish the stock-specific entitlement study before publishing",
    )
    raw = None
    summary = None
    if traced:
        rows, raw = study(cache, key)
        summary = rows["summary"]
        for k in STUDY_KEYS:
            if k in ("loss_hits", "grant_buys") and not (m["rights"] or {}).get(
                "tenure"
            ):
                continue
            if k in raw and (k != "trailing" or raw[k].any()):
                fields[k] = series(
                    raw[k],
                    width,
                    "last" if k in ("rights_held", "sellers_30") else "sum",
                )
        if "rights_held" not in fields:
            q0 = np.array([r["start_shares"] for r in summary["stocks"]])[:, None]
            held = q0 + np.cumsum(
                sum(raw[k] for k in ("carry", "discount", "shield", "rotation")), axis=1
            )
            require(
                np.array_equal(
                    held[:, -1], [r["end_shares"] for r in summary["stocks"]]
                ),
                "static private holdings",
            )
            fields["rights_held"] = series(held, width, "last")
    stocks = []
    for s, name in enumerate(NAMES):
        end = a[s, C, -1]
        last = slice(a.shape[-1] * 19 // 20, None)
        vwap = a[s, A, last].sum() / a[s, V, last].sum()
        close = a[s, C]
        top = np.maximum.accumulate(close)
        bottom = int(np.argmin(close / top))
        dd = close[bottom] / top[bottom] - 1.0
        stocks.append(
            {
                "name": name,
                "start": 1200,
                "close": int(end),
                "mark20": mark20(a[s]),
                "vwap": float(vwap),
                "maxDD": round(float(dd), 7),
                "trough": bottom * 5 + 4,
                "endCenter": int(a[s, D, -1]),
                "peak": int(close[: bottom + 1].argmax()) * 5 + 4,
                "volume": int(a[s, V].sum()),
                "eligible": int(m["eligible_held"][s])
                if not traced
                else int(summary["stocks"][s]["end_shares"]),
                "float": m["float"][s],
                "active": int(raw["active"][s].sum()) if traced else None,
                "profit": int(raw["taken"][s].sum()) if traced else None,
                "gain": int(raw["active_gain"][s].sum()) if traced else None,
                "income": summary["stocks"][s]["income_cents"] if traced else None,
                "ever": summary["stocks"][s]["ever"] if traced else m["earners"],
                "changes": summary["stocks"][s]["regained"] if traced else 0,
                "holdingN": summary["stocks"][s]["active_positions"]
                if traced
                else None,
            }
        )
    info = {
        k: m[k]
        for k in (
            "key",
            "ticks",
            "seed",
            "policy",
            "multiple",
            "rights",
            "calendar",
            "earners",
            "public",
            "research",
            "cash",
            "initial_cash",
        )
    }
    info.update(
        width=width,
        traced=traced,
        segments=landmarks(m, a),
        stocks=stocks,
        recipients=summary["stocks"][0]["slots"] if traced else m["earners"],
        switches=summary["switches"] if traced else 0,
        hash=m["digests"]["bars.json"],
    )
    return info, fields


def delta(field):
    a = field.copy()
    a[:, 1:] -= field[:, :-1]
    return a


def inverse(a):
    return np.cumsum(a, dtype=np.int64, axis=1)


def encode(fields):
    encoded = fields.copy()
    op, cl = fields["open"], fields["close"]
    encoded["high"] = fields["high"] - np.maximum(op, cl)
    encoded["low"] = np.minimum(op, cl) - fields["low"]
    encoded["open"] = op - cl
    header = []
    blob = bytearray()
    for k, b in encoded.items():
        if k in ("center", "close", "rights_held"):
            b = delta(b)
        # Store each byte significance plane contiguously. This retains integer
        # precision and is particularly effective on signed price increments.
        lo, hi = b.min(), b.max()
        size = next(
            n
            for n in (1, 2, 4, 8)
            if -(1 << (8 * n - 1)) <= lo and hi < (1 << (8 * n - 1))
        )
        header.append([k, size])
        value = np.ascontiguousarray(b, dtype=f"<i{size}")
        blob.extend(value.view("u1").reshape(-1, size).T.tobytes())
    return header, gzip.compress(blob, compresslevel=4, mtime=0)


def decode(header, data, n):
    raw = gzip.decompress(data)
    out = {}
    i = 0
    for k, b in header:
        end = i + 5 * n * b
        arr = (
            np.frombuffer(raw[i:end], dtype="u1")
            .reshape(b, -1)
            .T.copy()
            .view(f"<i{b}")
            .reshape(5, n)
            .astype(np.int64)
        )
        out[k] = inverse(arr) if k in ("center", "close", "rights_held") else arr
        i = end
    require(i == len(raw), "unexpected data after last field")
    out["open"] += out["close"]
    out["high"] += np.maximum(out["open"], out["close"])
    out["low"] = np.minimum(out["open"], out["close"]) - out["low"]
    return out


def field_file(out, key):
    return out / "market" / ("tape-" + key + ".js")


def personal(cache, key, m):
    if not m["traced"]:
        return ""
    with np.load(cache / "studies" / f"{key}.npz") as f:
        desks = f["desks"]
        timeline = [[[] for _ in range(5)] for _ in desks]
        if (m["rights"] or {}).get("tenure"):
            for tick, s, i in f["windows"][:, :3]:
                timeline[i][s].append(int(tick))
        else:
            timeline = []
    # The control never receives its hypothetical comparison events here.
    raw = json.dumps([desks.tolist(), timeline], separators=(",", ":")).encode("ascii")
    zipped = gzip.compress(raw, compresslevel=4, mtime=0)
    m["desks_sha256"] = hashlib.sha256(zipped).hexdigest()
    return base64.b64encode(zipped).decode("ascii")


def data_script(cache, key, width, out):
    info, fields = prepare(cache, key, width)
    hdr, gz = encode(fields)
    restored = decode(hdr, gz, info["ticks"] // width)
    require(
        all(np.array_equal(v, restored[k]) for k, v in fields.items()),
        "lossy candle encoding",
    )
    payload = base64.b64encode(gz).decode("ascii")
    script = (
        HEAD
        + json.dumps(key)
        + ","
        + json.dumps(hdr, separators=(",", ":"))
        + ',"'
        + payload
        + ('","' + personal(cache, key, info) if info["traced"] else "")
        + '");\n'
    )
    dst = field_file(out, key)
    dst.parent.mkdir(exist_ok=True, parents=True)
    dst.write_text(script, encoding="ascii", newline="\n")
    info["bytes"] = len(script)
    info["sha256"] = hashlib.sha256(gz).hexdigest()
    return info


def assets(out):
    out.mkdir(exist_ok=True, parents=True)
    if out.resolve() == VIEW.resolve():
        return
    for f in ["market.html", "market.css", "market.js"]:
        if (VIEW / f).exists():
            if f.endswith(".html"):
                html = (
                    (VIEW / f)
                    .read_text(encoding="utf8")
                    .replace("../../" + VENDOR.as_posix(), VENDOR.name)
                )
                (out / f).write_text(html, encoding="utf8", newline="\n")
            else:
                shutil.copyfile(VIEW / f, out / f)
    shutil.copyfile(VENDOR, out / VENDOR.name)


def pricepaths(markets):
    """One line per stock. Keep the same-stock 1x comparison when it exists."""
    index = {m["key"]: m for m in markets}
    for market in markets:
        pair = control_key(market["key"])
        control = index.get(pair) if market["multiple"] == 10 else None
        for s, stock in enumerate(market["stocks"]):
            current = float(stock["vwap"])
            base = control["stocks"][s] if control else None
            yield {
                "key": market["key"],
                "seed": market["seed"],
                "ticks": market["ticks"],
                "policy": market["policy"],
                "s5_multiple": market["multiple"],
                "stock": stock["name"],
                "initial_yuan": stock["start"] / 100,
                "close_yuan": stock["close"] / 100,
                "mark20_yuan": stock["mark20"] / 100 if "mark20" in stock else None,
                "vwap_last_yuan": current / 100,
                "paired_1x_market": control["key"] if control else None,
                "paired_vwap_last_yuan": base["vwap"] / 100 if base else None,
                "paired_ratio": current / base["vwap"] if base else None,
                "volume": stock["volume"],
                "max_dd": stock["maxDD"],
                "peak_tick": stock["peak"],
                "trough_tick": stock["trough"],
                "final_center": stock["endCenter"] / 100000,
                "final_eligible_shares": stock["eligible"],
                "float": stock["float"],
                "payout_slots": market["recipients"],
                "ever_eligible": stock["ever"],
                "regained": stock["changes"],
                "cash_multiple": market["cash"] / market["initial_cash"],
                "profit_traced": market["traced"],
                "active": stock["active"],
                "profitable_sales": stock["gain"],
                "profit_orders_filled_qty": stock["profit"],
                "actual_dividends_yuan": stock["income"] / 100
                if stock["income"] is not None
                else None,
            }


def catalog(out, markets):
    markets = sorted(
        markets, key=lambda r: (-r["ticks"], r["seed"], r["policy"], -r["multiple"])
    )
    data = json.dumps(
        {"version": SCHEMA, "markets": markets},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    (out / "market" / "index.js").write_text(
        "window.marketIndex=" + data + ";\n", encoding="utf8", newline="\n"
    )
    write_csv(out / "market" / "prices.csv", list(pricepaths(markets)))
    return markets


def read_catalog(out):
    return json.loads(
        (out / "market" / "index.js")
        .read_text(encoding="utf8")
        .strip()
        .removeprefix("window.marketIndex=")
        .removesuffix(";")
    )["markets"]


def export(cache, out, keys, compact=False, update=False):
    assets(out)
    market = {r["key"]: r for r in read_catalog(out)} if update else {}
    for i, key in enumerate(keys):
        traced = (cache / "studies" / f"{key}.npz").is_file()
        full = traced or key.endswith("601501")
        w = 100 if compact and not full else 5
        info = data_script(cache, key, w, out)
        market[key] = info
        if i % 10 == 0:
            print(i + 1, key, w, info["bytes"], flush=True)
    result = catalog(out, market.values())
    print(len(result), "markets", sum(r["bytes"] for r in result), "bytes")


def portable(source, dest, seed=601501):
    """Make one self-contained file with all paired arms of the primary seed."""
    records = [r for r in read_catalog(source) if r["seed"] == seed]
    require(
        len(records) > 0 and all(r["width"] == 5 for r in records),
        "need 5-tick records for this seed",
    )
    payload = json.dumps(
        {"version": SCHEMA, "markets": records},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    page = (VIEW / "market.html").read_text(encoding="utf8")

    def inline(js):
        return "<script>" + js.replace("</script>", r"<\/script>") + "</script>"

    page = page.replace(
        '<link rel="stylesheet" href="market.css" />',
        "<style>" + (VIEW / "market.css").read_text(encoding="utf8") + "</style>",
    )
    page = page.replace(
        f'<script src="../../{VENDOR.as_posix()}"></script>',
        inline(VENDOR.read_text(encoding="utf8")),
    )
    page = page.replace(
        '<script src="market.js"></script>',
        inline((VIEW / "market.js").read_text(encoding="utf8")),
    )
    head, tail = page.split('<script src="market/index.js"></script>')
    require(
        "<script src="
        not in page.replace('<script src="market/index.js"></script>', "")
        and '<link rel="stylesheet"' not in page,
        "external resources",
    )
    dest.parent.mkdir(exist_ok=True, parents=True)
    tmp = dest.with_suffix(".writing")
    with tmp.open("w", encoding="utf8", newline="\n") as file:
        file.write(
            head
            + inline(
                "window.marketIndex="
                + payload
                + ";window.preloaded={};window.marketTape=(key,h,v,d)=>window.preloaded[key]=[h,v,d];"
            )
        )
        for r in records:
            src = field_file(source, r["key"])
            file.write(inline(src.read_text(encoding="utf8")))
        file.write(tail)
    tmp.replace(dest)
    print(len(records), "primary-seed comparisons in", dest)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, default=VIEW)
    p.add_argument("--only", nargs="+")
    p.add_argument("--compact", action="store_true")
    p.add_argument("--update", action="store_true")
    p.add_argument("--portable", type=Path)
    args = p.parse_args()
    keys = args.only or sorted(
        f.stem for f in args.cache.glob("*.npz") if not f.name.endswith(".partial.npz")
    )
    export(args.cache, args.out, keys, args.compact, args.update)
    if args.portable:
        portable(args.out, args.portable)


if __name__ == "__main__":
    main()
