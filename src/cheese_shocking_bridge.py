"""
cheese_shocking_bridge.py - 芝士台球日志监听 + ShockingManager 本地 HTTP 接口

兼容两类常见 VRChat 地图电击触发协议：
1. 芝士台球系 VRChat 日志触发：
   `[DGLABCheeseShocking]LocalShocking调用: mode=<mode>, seconds=<seconds>, hand=<hand>`
2. ShockingManager / Shocking-VRChat 兼容本地 HTTP API（默认 127.0.0.1:8800）：
   - GET /api/v1/status 或 GET /?ret=status
   - GET /api/v1/shock?channel=A&second=5 或 GET /api/v1/shock/A/5
   - GET /api/v1/sendwave?channel=A&repeat=10&wavedata=... 或 GET /api/v1/sendwave/A/10/<hex>

安全原则：
- 日志监听启动时直接定位到文件末尾，绝不重放历史电击记录。
- HTTP 服务仅绑定 127.0.0.1（本机回环），默认校验 User-Agent 包含 UnityPlayer。
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, QTimer, Signal

from rushdown_log_watcher import DEFAULT_VRCHAT_LOG_DIR, find_latest_vrchat_log

logger = logging.getLogger(__name__)

_RE_CHEESE_SHOCK = re.compile(
    r"\[DGLABCheeseShocking\]\s*LocalShocking调用\s*[:：]\s*"
    r"mode\s*=\s*([^,\s]+)\s*,\s*seconds\s*=\s*(\d+(?:\.\d+)?)\s*,\s*hand\s*=\s*([^\s,]+)",
    re.IGNORECASE,
)


@dataclass
class CheeseShockEvent:
    """统一的电击触发事件（来自芝士日志或 ShockingManager HTTP）"""

    source: str  # "log" | "http_shock" | "http_wave"
    channels: Tuple[str, ...]  # ("A",), ("B",), ("A", "B"), 或 () 表示跟随界面默认勾选
    seconds: float
    mode: str = ""
    hand: str = ""
    wavedata: str = ""


def resolve_channel_names(mode: str = "", hand: str = "") -> Tuple[str, ...]:
    """根据 mode / hand 字段解析目标通道名集合。无法明确判断时返回空元组（跟随界面默认通道）。"""
    m = (mode or "").strip().lower()
    h = (hand or "").strip().lower()

    if m in ("0", "a", "channel_a", "left"):
        return ("A",)
    if m in ("1", "b", "channel_b", "right"):
        return ("B",)
    if m in ("2", "all", "both", "ab"):
        return ("A", "B")

    if h in ("left", "l", "a"):
        return ("A",)
    if h in ("right", "r", "b"):
        return ("B",)
    if h in ("both", "all", "ab"):
        return ("A", "B")

    return ()


def parse_cheese_log_line(line: str) -> Optional[CheeseShockEvent]:
    """解析单行 VRChat 日志，命中芝士台球电击调用则返回 CheeseShockEvent。"""
    if not line or "[DGLABCheeseShocking]" not in line:
        return None
    m = _RE_CHEESE_SHOCK.search(line)
    if not m:
        return None
    mode = m.group(1).strip()
    try:
        seconds = float(m.group(2))
    except ValueError:
        return None
    if seconds <= 0:
        return None
    hand = m.group(3).strip()
    channels = resolve_channel_names(mode=mode, hand=hand)
    return CheeseShockEvent(
        source="log",
        channels=channels,
        seconds=seconds,
        mode=mode,
        hand=hand,
    )


class CheeseLogWatcher(QObject):
    """基于 QTimer 的轻量芝士台球 VRChat 日志追踪器（仅响应启动后的新行）"""

    shock_received = Signal(object)     # CheeseShockEvent
    status_changed = Signal(str, str)   # (state_code, detail)

    def __init__(
        self,
        log_dir: str = DEFAULT_VRCHAT_LOG_DIR,
        poll_interval_ms: int = 100,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self.log_dir = log_dir
        self._poll_interval_ms = max(50, int(poll_interval_ms))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._poll_ticks = 0

        self._running = False
        self._current_log_path: Optional[str] = None
        self._file_pos: int = 0
        self._line_buffer: str = ""

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self):
        if self._running:
            return
        self._running = True
        self._poll_ticks = 0
        self._attach_latest_log(initial=True)
        self._timer.start(self._poll_interval_ms)

    def stop(self):
        self._running = False
        self._timer.stop()
        self._current_log_path = None
        self._file_pos = 0
        self._line_buffer = ""
        self.status_changed.emit("stopped", "")

    def _attach_latest_log(self, initial: bool = False):
        latest = find_latest_vrchat_log(self.log_dir)
        if not latest:
            self._current_log_path = None
            self._file_pos = 0
            self._line_buffer = ""
            self.status_changed.emit("waiting", self.log_dir)
            return

        if latest == self._current_log_path and not initial:
            return

        self._current_log_path = latest
        self._line_buffer = ""
        try:
            self._file_pos = os.path.getsize(latest)
        except OSError:
            self._file_pos = 0
        self.status_changed.emit("watching", os.path.basename(latest))
        logger.info(f"芝士台球日志监听已附着: {os.path.basename(latest)}")

    def _poll(self):
        if not self._running:
            return
        self._poll_ticks += 1

        if self._current_log_path is None or self._poll_ticks % 20 == 0:
            latest = find_latest_vrchat_log(self.log_dir)
            if latest and latest != self._current_log_path:
                self._attach_latest_log(initial=False)
                return
            if not latest:
                if self._current_log_path is not None:
                    self._current_log_path = None
                    self.status_changed.emit("waiting", self.log_dir)
                return

        path = self._current_log_path
        if not path:
            return

        try:
            size = os.path.getsize(path)
            if size < self._file_pos:
                self._file_pos = 0
                self._line_buffer = ""
            if size == self._file_pos:
                return
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(self._file_pos)
                chunk = f.read()
                self._file_pos = f.tell()
        except OSError as e:
            logger.debug(f"读取 VRChat 日志失败: {e}")
            return

        if not chunk:
            return

        data = self._line_buffer + chunk
        lines = data.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._line_buffer = lines.pop()
        else:
            self._line_buffer = ""

        for raw_line in lines:
            event = parse_cheese_log_line(raw_line)
            if event is not None:
                self.shock_received.emit(event)


class _ReusableHTTPServer(HTTPServer):
    allow_reuse_address = True

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()


class ShockingHTTPServer(QObject):
    """
    ShockingManager / Shocking-VRChat 兼容的本地 HTTP 服务器。
    仅绑定 127.0.0.1，避免局域网/外网误触发。
    """

    shock_received = Signal(object)     # CheeseShockEvent
    status_changed = Signal(str, str)   # ("stopped" | "running" | "error", detail)

    def __init__(
        self,
        status_provider: Callable[[], Dict],
        require_vrchat_ua: bool = True,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._status_provider = status_provider
        self.require_vrchat_ua = require_vrchat_ua
        self._server: Optional[_ReusableHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._port: int = 8800

    @property
    def is_running(self) -> bool:
        return self._server is not None

    @property
    def bound_port(self) -> int:
        if self._server is not None:
            return int(self._server.server_address[1])
        return self._port

    def start(self, port: int = 8800) -> bool:
        self.stop()
        self._port = int(port)
        bridge = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                logger.debug("ShockingManager HTTP: " + (fmt % args))

            def _send_json(self, payload: Dict, code: int = 200):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if bridge.require_vrchat_ua:
                    ua = self.headers.get("User-Agent", "")
                    if "UnityPlayer" not in ua:
                        self._send_json(
                            {"status": "error", "message": "origin not allowed"},
                            code=403,
                        )
                        return

                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                params = parse_qs(parsed.query)

                if path == "/api/v1/status" or params.get("ret") == ["status"]:
                    self._handle_status()
                elif path == "/api/v1/shock" or path.startswith("/api/v1/shock/"):
                    self._handle_shock(path, params)
                elif path == "/api/v1/sendwave" or path.startswith("/api/v1/sendwave/"):
                    self._handle_sendwave(path, params)
                else:
                    self._handle_status()

            def _handle_status(self):
                info = bridge._status_provider() or {}
                if not info.get("online"):
                    self._send_json({"healthy": "ok", "devices": []})
                    return
                self._send_json(
                    {
                        "healthy": "ok",
                        "devices": [
                            {
                                "type": "shock",
                                "device": info.get("device", "coyotev3"),
                                "attr": {
                                    "strength": {
                                        "A": int(info.get("strength_a", 0)),
                                        "B": int(info.get("strength_b", 0)),
                                    },
                                    "uuid": str(info.get("uuid", "")),
                                },
                            }
                        ],
                    }
                )

            def _handle_shock(self, path: str, params: Dict[str, List[str]]):
                info = bridge._status_provider() or {}
                if not info.get("online") or info.get("emergency"):
                    self._send_json(
                        {"status": "error", "message": "not connected or emergency stopped"},
                        code=503,
                    )
                    return

                # 兼容 /api/v1/shock?channel=A&second=5 与 /api/v1/shock/A/5
                channel_str = params.get("channel", [""])[0]
                second_str = params.get("second", [""])[0]
                parts = [p for p in path.split("/") if p]
                # ["api", "v1", "shock", channel?, second?]
                if not channel_str and len(parts) >= 4:
                    channel_str = parts[3]
                if not second_str and len(parts) >= 5:
                    second_str = parts[4]
                if not channel_str:
                    channel_str = "all"
                if not second_str:
                    second_str = "1"

                try:
                    seconds = float(second_str)
                except ValueError:
                    seconds = 1.0
                seconds = max(0.5, min(seconds, 15.0))
                channels = resolve_channel_names(mode=channel_str)
                bridge.shock_received.emit(
                    CheeseShockEvent(
                        source="http_shock",
                        channels=channels,
                        seconds=seconds,
                        mode=channel_str,
                    )
                )
                self._send_json({"status": "ok"})

            def _handle_sendwave(self, path: str, params: Dict[str, List[str]]):
                info = bridge._status_provider() or {}
                if not info.get("online") or info.get("emergency"):
                    self._send_json(
                        {"status": "error", "message": "not connected or emergency stopped"},
                        code=503,
                    )
                    return

                # 兼容 /api/v1/sendwave?channel=A&repeat=10&wavedata=... 与 /api/v1/sendwave/A/10/<hex>
                channel_str = params.get("channel", [""])[0]
                repeat_str = params.get("repeat", [""])[0]
                wavedata = params.get("wavedata", [""])[0]
                parts = [p for p in path.split("/") if p]
                if not channel_str and len(parts) >= 4:
                    channel_str = parts[3]
                if not repeat_str and len(parts) >= 5:
                    repeat_str = parts[4]
                if not wavedata and len(parts) >= 6:
                    wavedata = parts[5]

                try:
                    repeat = max(1, min(int(repeat_str or "10"), 150))
                except ValueError:
                    repeat = 10
                seconds = max(1.0, min(repeat / 10.0, 15.0))
                channels = resolve_channel_names(mode=channel_str or "A")
                bridge.shock_received.emit(
                    CheeseShockEvent(
                        source="http_wave",
                        channels=channels,
                        seconds=seconds,
                        mode=channel_str or "A",
                        wavedata=wavedata,
                    )
                )
                self._send_json({"status": "ok"})

        try:
            self._server = _ReusableHTTPServer(("127.0.0.1", self._port), _Handler)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="ShockingManagerHTTP",
                daemon=True,
            )
            self._thread.start()
            actual_port = self.bound_port
            logger.info(f"ShockingManager 本地 HTTP 服务已启动: http://127.0.0.1:{actual_port}")
            self.status_changed.emit("running", str(actual_port))
            return True
        except OSError as e:
            logger.error(f"ShockingManager HTTP 服务启动失败 (端口 {self._port}): {e}")
            self._server = None
            self._thread = None
            self.status_changed.emit("error", str(e))
            return False

    def stop(self):
        if self._server is not None:
            server = self._server
            self._server = None
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None
        self.status_changed.emit("stopped", "")
