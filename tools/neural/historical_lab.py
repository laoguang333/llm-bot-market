"""Optional read-only, loopback-only viewer for querying the local frozen snapshot."""

import argparse
import json
import os
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from historical import (
    CODES,
    FIRST,
    LOOK,
    MODES,
    ROOT,
    SPLIT,
    Library,
    TooFewDates,
    TooFewPatterns,
    load_tape,
    lookup,
    observed_grid,
    windows_build_budget,
)

HOME = "/docs/retail-retrieval/index.html"
PUBLIC = {
    "/docs/retail-retrieval/" + name
    for name in (
        "index.html",
        "viewer.css",
        "viewer.js",
        "cases.js",
        "stress.js",
        "recent.js",
        "anchor.js",
        "results.md",
        "markets.js",
        "paths.js",
    )
} | {
    "/docs/retail-ladder/shapes.html",
    "/docs/retail-ladder/markets.js",
    "/tools/debugger/vendor/echarts-5.6.0.min.js",
}
TYPES = {
    "css": "text/css",
    "html": "text/html",
    "md": "text/plain",
    "js": "text/javascript",
}


@lru_cache(maxsize=1)
def tape_for(code):
    return load_tape(code)


@lru_cache(maxsize=1)
def index_for(tape, cutoff, grid, since):
    return Library(tape, cutoff, grid, since)


def respond(params):
    def value(name, default=""):
        return params.get(name, [default])[0]

    code = value("code")
    mode = value("mode", "shape")
    if value("strict") and mode != "shape":
        raise ValueError("要求同形时请选择完整形态检索。")
    steps = int(value("steps", "60"))
    width = int(value("width", "5"))
    seed = int(value("seed", "105001"))
    if (
        code not in CODES
        or mode not in MODES
        or not 1 <= steps <= 60
        or width not in (1, 5)
        or not 0 <= seed < 2**32
    ):
        raise ValueError("请检查品种、步长、检索方式和种子。")
    tape = tape_for(code)
    try:
        t = tape.query(int(value("day").replace("-", "")), value("time"))
    except ValueError as err:
        raise ValueError(
            "所选时间缺少连续 24 根已收线。请检查交易日、休市时段和分钟标签。"
        ) from err
    origin = tape.describe(t - 1)
    prefix = tape.raw[t - LOOK : t]
    grid = int(observed_grid(prefix[None])[0]) if value("grid") else None
    if grid == 0:
        raise ValueError("这 24 根价格没有变化，请取消「同价格间隔」后再试。")
    since = 20260101 if value("recent") else FIRST
    try:
        lib = index_for(tape, min(SPLIT, origin["day"]), grid, since)
        result = lookup(
            lib,
            prefix,
            origin,
            mode,
            width,
            steps,
            seed,
            bool(value("nearest")),
            bool(value("anchor")),
            bool(value("strict")),
        )
    except TooFewPatterns as err:
        raise ValueError(
            "能同时匹配输入形态的日期不足八天，请放宽筛选或缩短接续。"
        ) from err
    except TooFewDates as err:
        raise ValueError(
            "可用历史交易日不够。请缩短生成长度、放宽筛选或选择较晚的起点。"
        ) from err
    # This optional overlay is read only after all selections are frozen.
    end = t
    while (
        end < min(t + steps, len(tape.raw)) and tape.segment[end] == tape.segment[t - 1]
    ):
        end += 1
    if end > t:
        result["actual"] = tape.raw[t:end].tolist()
    return result


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", HOME)
            self.end_headers()
        elif url.path == "/query" and self.headers.get("X-Local-Query") == "1":
            try:
                data = respond(parse_qs(url.query, max_num_fields=16))
            except ValueError as err:
                self.reply(400, str(err).encode(), "text/plain")
            except (OSError, RuntimeError):
                self.reply(500, "无法读取本地行情快照。".encode(), "text/plain")
            else:
                self.reply(
                    200, json.dumps(data, allow_nan=False).encode(), "application/json"
                )
        elif url.path in PUBLIC and (file := ROOT / url.path[1:]).is_file():
            self.reply(200, file.read_bytes(), TYPES[file.suffix[1:]])
        else:
            self.send_error(404)


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8724)
    args = parser.parse_args()
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
