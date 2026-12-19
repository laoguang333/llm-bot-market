"""Single-player, loopback-only bridge to retail-lab. See docs/player.md."""

import argparse
import http.client
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import webbrowser
from contextlib import ExitStack
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.build_release import windows_build_budget

from .scenario import (
    BIN,
    BOOK,
    CODES,
    EXECUTIONS,
    MODELS,
    MODES,
    OPERATORS,
    ROOT,
    Scenario,
)

UI = ROOT / "tools/player"
HOST = "127.0.0.1"
PORT = 8765
APP = b"retail-lab/player/2"
STATIC = {
    "/": (UI / "index.html", "text/html"),
    "/desk.css": (UI / "desk.css", "text/css"),
    "/desk.js": (UI / "desk.js", "text/javascript"),
    "/chart.js": (UI / "chart.js", "text/javascript"),
    "/echarts.js": (
        ROOT / "tools/debugger/vendor/echarts-5.6.0.min.js",
        "text/javascript",
    ),
}


class Worker:
    def __init__(self, binary, scenario):
        for suffix in ("json", "sessions.json"):
            if not (BOOK / f"{scenario.code}.{suffix}").is_file():
                raise RuntimeError(
                    f"缺少 {scenario.code} 的历史库，请按 docs/player.md 准备数据"
                )
        with ExitStack() as files:
            self.log = files.enter_context(tempfile.TemporaryFile())
            self.process = subprocess.Popen(
                [binary, "player", MODELS, scenario.code, BOOK],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.resources = files.pop_all()

    def _line(self, obj):
        try:
            self.process.stdin.write(json.dumps(obj, allow_nan=False).encode() + b"\n")
            self.process.stdin.flush()
            reply = self.process.stdout.readline()
        except (BrokenPipeError, OSError):
            reply = b""
        if not reply.endswith(b"\n"):
            self.log.seek(0)
            detail = self.log.read(1500).decode("utf-8", errors="replace")
            raise RuntimeError(
                "撮合进程已停止。请检查本地数据和 release 版本。" + detail
            )
        return reply

    def send(self, obj):
        return json.loads(self._line(obj))

    def snapshot(self, obj):
        # Full snapshots contain 28,080 warm candles. Only the local Rust
        # worker produces these compact JSON lines. Never splice HTTP input.
        line = self._line(obj)
        if not (
            line.startswith(b"{")
            and line.endswith((b"}\n", b"}\r\n"))
            and b'"warm":[' in line
        ):
            raise RuntimeError("撮合进程未返回完整行情，请检查 retail-lab 版本")
        return line

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()
        self.resources.close()


class Desk:
    """All tabs share one world. Reject stale actions, including HTTP retries."""

    def __init__(self, binary, scenario, audit=False):
        self.binary = binary
        self.scenario = scenario
        self.audit = audit
        self.worker = None
        self.previous = None
        self.lock = threading.Lock()
        self.version = None

    def _other_product(self, scenario, restart):
        # Hold at most two archives, including while opening a third product.
        # Leave the active game untouched until its replacement is ready.
        if self.previous:
            code, cached = self.previous
            self.previous = None
            if code == scenario.code:
                try:
                    return cached, cached.snapshot(restart)
                except (RuntimeError, OSError):
                    # An idle child may have exited. Retry on a fresh worker.
                    pass
            cached.close()

        worker = Worker(self.binary, scenario)
        try:
            return worker, worker.snapshot(scenario.opening(self.audit))
        except Exception:
            worker.close()
            raise

    def _start(self, scenario):
        restart = {
            "op": "restart",
            "seed": scenario.seed,
            "mode": scenario.mode,
            "execution": scenario.execution,
            **scenario.roles(),
        }
        if self.worker and self.scenario.code == scenario.code:
            state = self.worker.snapshot(restart)
        else:
            candidate, state = self._other_product(scenario, restart)
            if self.worker:
                # Keep the last product ready for A/B comparisons. Discard
                # both live branches, including all orders and positions.
                try:
                    self.worker.snapshot({"op": "reset"})
                except (RuntimeError, OSError):
                    self.worker.close()
                else:
                    self.previous = (self.scenario.code, self.worker)
            self.worker = candidate
        self.scenario = scenario
        self.version = secrets.token_hex(12)
        return state

    def handle(self, body=None, *, raw=False):
        with self.lock:
            if body is None:
                state = (
                    self.worker.snapshot({"op": "state"})
                    if self.worker
                    else self._start(self.scenario)
                )
            else:
                if not isinstance(body, dict) or not isinstance(body.get("cmd"), dict):
                    raise ValueError("指令格式不正确")
                if not self.version or body.get("version") != self.version:
                    return 409, {
                        "error": "本局已在其他页面更新。已暂停，请同步后再下单。"
                    }
                cmd = body["cmd"]
                if cmd.get("op") == "stop":
                    self.version = None
                    return 200, {"stopped": True}
                if cmd.get("op") == "new":
                    scene = Scenario(
                        cmd.get("code"),
                        cmd.get("seed"),
                        cmd.get("mode"),
                        cmd.get("execution", self.scenario.execution),
                        cmd.get("crowd", self.scenario.crowd),
                        cmd.get("operator", self.scenario.operator),
                    )
                    state = self._start(scene)
                elif cmd.get("op") == "reset":
                    state = self.worker.snapshot(cmd)
                    self.version = secrets.token_hex(12)
                elif cmd.get("op") in ("advance", "order", "close", "cancel", "finish"):
                    state = self.worker.send(cmd)
                    if "error" in state:
                        return 422, state
                    self.version = secrets.token_hex(12)
                else:
                    raise ValueError("未知操作")
            return 200, {
                "version": self.version,
                "scenario": asdict(self.scenario),
                "state": json.loads(state)
                if isinstance(state, bytes) and not raw
                else state,
            }

    def close(self):
        with self.lock:
            if self.previous:
                self.previous[1].close()
                self.previous = None
            if self.worker:
                self.worker.close()
                self.worker = None
                self.version = None


def encode_reply(result):
    """Encode the envelope once and pass through the engine's full snapshot."""

    def encode(value):
        return json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()

    if isinstance(state := result.get("state"), bytes):
        header = encode({"version": result["version"], "scenario": result["scenario"]})
        return b"".join((header[:-1], b',"state":', state, b"}"))
    return encode(result)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_data(self, status, data, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError):
            pass  # A refresh can retrieve the actual current state.

    def dispatch(self, body=None):
        try:
            status, result = self.server.desk.handle(body, raw=True)
        except (ValueError, TypeError) as exc:
            status, result = 400, {"error": str(exc)}
        except (OSError, RuntimeError) as exc:
            status, result = 503, {"error": str(exc)}
        self.send_data(status, encode_reply(result))
        if result.get("stopped"):
            self.server.shutdown()

    def valid_host(self):
        return self.headers.get("Host") == f"{HOST}:{self.server.server_port}"

    def do_GET(self):
        if not self.valid_host():
            return self.send_error(403)
        if self.path == "/health":
            return self.send_data(200, APP, "text/plain")
        if self.path == "/api/state":
            if self.headers.get("Sec-Fetch-Site", "same-origin") not in (
                "same-origin",
                "none",
            ):
                return self.send_error(403)
            return self.dispatch()
        if self.path not in STATIC:
            return self.send_error(404)
        path, mime = STATIC[self.path]
        self.send_data(200, path.read_bytes(), mime)

    def do_POST(self):
        if self.path != "/api/action":
            return self.send_error(404)
        if (
            not self.valid_host()
            or self.headers.get("Origin") != f"http://{self.headers['Host']}"
            or self.headers.get_content_type() != "application/json"
        ):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 2048:
                return self.send_error(413)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                return self.send_error(400)
        except (ValueError, RecursionError):
            return self.send_error(400)
        self.dispatch(body)


def already_running(port):
    connection = http.client.HTTPConnection(HOST, port, timeout=1)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().read(len(APP) + 1) == APP
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def listen(port):
    try:
        return ThreadingHTTPServer((HOST, port), Handler)
    except OSError:
        # If another application occupies the launcher's default port, ask
        # the OS for a free loopback port. Respect explicit alternative ports.
        if port != PORT:
            raise
        return ThreadingHTTPServer((HOST, 0), Handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--code", choices=CODES, default=Scenario.code)
    parser.add_argument("--mode", choices=MODES, default=Scenario.mode)
    parser.add_argument("--execution", choices=EXECUTIONS, default=Scenario.execution)
    parser.add_argument("--seed", type=int, default=Scenario.seed)
    parser.add_argument(
        "--crowd", action="store_true", help="Enable behavioral accounts"
    )
    parser.add_argument("--operator", choices=OPERATORS, default=Scenario.operator)
    parser.add_argument(
        "--open", action="store_true", help="Open the local desk in your browser"
    )
    parser.add_argument(
        "--audit", action="store_true", help="Enable expensive conservation checks"
    )
    parser.add_argument(
        "--no-build", action="store_true", help="Use an existing release build"
    )
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("invalid port")
    scene = Scenario(
        args.code, args.seed, args.mode, args.execution, args.crowd, args.operator
    )
    if args.port and already_running(args.port):
        url = f"http://{HOST}:{args.port}/"
        print("模拟盘已在运行", url)
        if args.open:
            webbrowser.open(url)
        return
    jobs = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    if not args.no_build:
        subprocess.run(
            [
                "cargo",
                "build",
                "--release",
                "--locked",
                "-j",
                str(jobs),
                "-p",
                "market",
                "--bin",
                "retail-lab",
            ],
            cwd=ROOT,
            check=True,
            env={**os.environ, "RUSTC_WRAPPER": ""},
        )
    # Avoid locking Cargo's build output for the duration of a Windows session.
    with tempfile.TemporaryDirectory(prefix="retail-player-") as tmp:
        binary = BIN
        if os.name == "nt":
            binary = Path(shutil.copy2(binary, tmp))
        with listen(args.port) as server:
            server.desk = Desk(binary, scene, args.audit)
            url = f"http://{HOST}:{server.server_port}/"
            print(
                f"本地模拟盘 {url}  可在页面内结束服务，或按 Ctrl+C 退出。", flush=True
            )
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.desk.close()


if __name__ == "__main__":
    main()
