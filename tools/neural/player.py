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
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import horizon_run as lab

ROOT = lab.ROOT
BOOK = ROOT / "runs/retail-cohorts/book"
UI = ROOT / "tools/player"
HOST = "127.0.0.1"
PORT = 8765
APP = b"retail-lab/player/1"
MODES = ("parent", "quantile", "rolling")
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


@dataclass(frozen=True)
class Scenario:
    code: str = "p"
    seed: int = 111001
    mode: str = "parent"

    def __post_init__(self):
        if self.code not in lab.CODES or self.mode not in MODES:
            raise ValueError("未知的品种或成交量方案")
        if type(self.seed) is not int or not 1 <= self.seed <= 2**31 - 1:
            raise ValueError("种子须为 1 到 2147483647 的整数")

    def job(self, audit=False):
        # Same private arm as cohort_run.sessions(..., 150, extra=True).
        # Only import the standard-library job builder, not the research stack.
        args = SimpleNamespace(
            dose=1,
            funding=1.05,
            warm=4680,
            audit=audit,
            idle_only=True,
            frontload=False,
            policy="retrieval",
            history="follow",
            participation="relative",
            live_quotes=100,
            quote_floor=50,
            execution="tasks",
            coupling="adaptive",
            activity_response=4,
            timed_pct=15,
            rephase=True,
            volume_clock=self.mode,
            burst_pct=150,
            excess_only=True,
        )
        return lab.spec(self.code, "private", self.seed, 1, args)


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
                [binary, "player", ROOT / "models", scenario.code, BOOK],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.resources = files.pop_all()

    def send(self, obj):
        try:
            self.process.stdin.write(json.dumps(obj, allow_nan=False).encode() + b"\n")
            self.process.stdin.flush()
            reply = self.process.stdout.readline()
        except (BrokenPipeError, OSError):
            reply = b""
        if not reply:
            self.log.seek(0)
            detail = self.log.read(1500).decode("utf-8", errors="replace")
            raise RuntimeError(
                "撮合进程已停止。请检查本地数据和 release 版本。" + detail
            )
        return json.loads(reply)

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
        self.lock = threading.Lock()
        self.version = None

    def start(self, scenario):
        candidate = Worker(self.binary, scenario)
        try:
            state = candidate.send(scenario.job(self.audit))
            if "warm" not in state:
                raise RuntimeError("撮合进程未返回行情，请重新构建 retail-lab")
        except Exception:
            candidate.close()
            raise
        if self.worker:
            self.worker.close()
        self.worker = candidate
        self.scenario = scenario
        self.version = secrets.token_hex(12)
        return state

    def handle(self, body=None):
        with self.lock:
            if body is None:
                state = (
                    self.worker.send({"op": "state"})
                    if self.worker
                    else self.start(self.scenario)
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
                    scene = Scenario(cmd.get("code"), cmd.get("seed"), cmd.get("mode"))
                    state = self.start(scene)
                elif cmd.get("op") in ("advance", "reset", "order", "close", "cancel"):
                    state = self.worker.send(cmd)
                    if "error" in state:
                        return 422, state
                    self.version = secrets.token_hex(12)
                else:
                    raise ValueError("未知操作")
            return 200, {
                "version": self.version,
                "scenario": asdict(self.scenario),
                "state": state,
            }

    def close(self):
        with self.lock:
            if self.worker:
                self.worker.close()
                self.worker = None
                self.version = None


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
            status, result = self.server.desk.handle(body)
        except (ValueError, TypeError) as exc:
            status, result = 400, {"error": str(exc)}
        except (OSError, RuntimeError) as exc:
            status, result = 503, {"error": str(exc)}
        self.send_data(
            status,
            json.dumps(
                result, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode(),
        )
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--code", choices=lab.CODES, default=Scenario.code)
    parser.add_argument("--mode", choices=MODES, default=Scenario.mode)
    parser.add_argument("--seed", type=int, default=Scenario.seed)
    parser.add_argument(
        "--open", action="store_true", help="Open the local desk in your browser"
    )
    parser.add_argument(
        "--audit", action="store_true", help="Enable expensive conservation checks"
    )
    parser.add_argument(
        "--no-build", action="store_true", help="Use an existing release build"
    )
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("invalid port")
    scene = Scenario(args.code, args.seed, args.mode)
    if args.port and already_running(args.port):
        url = f"http://{HOST}:{args.port}/"
        print("模拟盘已在运行", url)
        if args.open:
            webbrowser.open(url)
        return
    jobs = lab.windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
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
        binary = lab.BIN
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
