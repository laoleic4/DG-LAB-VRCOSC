import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PySide6.QtWidgets import QApplication, QWidget

from cheese_shocking_bridge import (
    CheeseLogWatcher,
    CheeseShockEvent,
    ShockingHTTPServer,
    parse_cheese_log_line,
    resolve_channel_names,
)
from gui.cheese_shocking_tab import CheeseShockingTab
from gui.game_integration_tab import GameIntegrationTab
from services.device_types import Channel


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _DummyController:
    def __init__(self):
        self.last_strength = SimpleNamespace(a=10, b=15, a_limit=100, b_limit=100)
        self.emergency_active = False
        self.enable_ton_commands = True
        self.fire_mode_active = False
        self.client_id = "test-client-uuid"
        self.commands = []

    def channel_limit(self, channel):
        return 100 if channel in (Channel.A, Channel.B) else None

    async def add_command(self, cmd_type, channel, op, value, source):
        self.commands.append((cmd_type, channel, op, value, source))
        return True


def _make_main_window():
    return SimpleNamespace(
        settings={},
        app_status_online=True,
        emergency_latched=False,
        controller=_DummyController(),
        save_settings=MagicMock(),
    )


def _http_get(url: str, ua: str = "UnityPlayer/2022.3.22f1"):
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


class TestCheeseLogAndHTTP:
    def test_parse_cheese_log_line(self):
        ev = parse_cheese_log_line(
            "2026.12.29 22:00:01 Debug - [DGLABCheeseShocking]LocalShocking调用: mode=0, seconds=3, hand=left"
        )
        assert ev == CheeseShockEvent(
            source="log", channels=("A",), seconds=3.0, mode="0", hand="left"
        )

        ev_cn = parse_cheese_log_line(
            "2026.12.29 22:00:02 Debug - [DGLABCheeseShocking]LocalShocking调用：mode=all, seconds=5, hand=both"
        )
        assert ev_cn == CheeseShockEvent(
            source="log", channels=("A", "B"), seconds=5.0, mode="all", hand="both"
        )

        assert resolve_channel_names(mode="1") == ("B",)
        assert resolve_channel_names(mode="custom", hand="right") == ("B",)
        assert parse_cheese_log_line("2026.12.29 22:00:03 Debug - unrelated line") is None

    def test_watcher_ignores_history_and_reads_live_lines(self, qapp, tmp_path):
        log_file = tmp_path / "output_log_2026-12-29.txt"
        log_file.write_text(
            "2026.12.29 22:00:01 Debug - [DGLABCheeseShocking]LocalShocking调用: mode=2, seconds=5, hand=both\n",
            encoding="utf-8",
        )
        watcher = CheeseLogWatcher(log_dir=str(tmp_path), poll_interval_ms=50)
        received = []
        watcher.shock_received.connect(received.append)
        watcher.start()
        try:
            assert received == []
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(
                    "2026.12.29 22:00:10 Debug - [DGLABCheeseShocking]LocalShocking调用: mode=B, seconds=2, hand=right\n"
                )
            watcher._poll()
            assert len(received) == 1
            assert received[0].channels == ("B",)
            assert received[0].seconds == 2.0
        finally:
            watcher.stop()

    def test_http_server_status_shock_sendwave_and_ua_guard(self, qapp):
        state = {
            "online": True,
            "emergency": False,
            "strength_a": 12,
            "strength_b": 24,
            "device": "coyotev3",
            "uuid": "abc-123",
        }
        server = ShockingHTTPServer(status_provider=lambda: state, require_vrchat_ua=True)
        received = []
        server.shock_received.connect(received.append)
        assert server.start(port=0)
        port = server.bound_port
        try:
            # 1. 非 UnityPlayer UA 应被 403 拒绝
            code, body = _http_get(f"http://127.0.0.1:{port}/api/v1/status", ua="Mozilla/5.0")
            assert code == 403
            assert body["status"] == "error"

            # 2. 状态查询
            code, body = _http_get(f"http://127.0.0.1:{port}/api/v1/status")
            assert code == 200
            assert body["healthy"] == "ok"
            assert body["devices"][0]["attr"]["strength"] == {"A": 12, "B": 24}

            # 3. query 风格电击
            code, body = _http_get(f"http://127.0.0.1:{port}/api/v1/shock?channel=A&second=4")
            assert code == 200
            qapp.processEvents()
            assert received[-1].channels == ("A",)
            assert received[-1].seconds == 4.0

            # 4. path 风格电击
            code, body = _http_get(f"http://127.0.0.1:{port}/api/v1/shock/all/3")
            assert code == 200
            qapp.processEvents()
            assert received[-1].channels == ("A", "B")
            assert received[-1].seconds == 3.0

            # 5. sendwave
            code, body = _http_get(
                f"http://127.0.0.1:{port}/api/v1/sendwave?channel=B&repeat=20&wavedata=0A0A0A0A64646464"
            )
            assert code == 200
            qapp.processEvents()
            assert received[-1].source == "http_wave"
            assert received[-1].channels == ("B",)
            assert received[-1].seconds == 2.0

            # 6. 急停时拒绝电击
            state["emergency"] = True
            code, _ = _http_get(f"http://127.0.0.1:{port}/api/v1/shock/A/2")
            assert code == 503
        finally:
            server.stop()


class TestCheeseShockingTab:
    def test_duration_stacking_cap_countdown_and_emergency(self, qapp, tmp_path):
        mw = _make_main_window()
        watcher = CheeseLogWatcher(log_dir=str(tmp_path))
        tab = CheeseShockingTab(mw, log_watcher=watcher)
        tab.enable_log_checkbox.setChecked(True)
        tab.strength_a_slider.setValue(35)
        tab.strength_b_slider.setValue(40)
        tab.max_duration_spinbox.setValue(8)
        tab.persist_settings()
        assert mw.settings["cheese_shocking"]["strength_a"] == 35

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            # 触发 5 秒 + 5 秒，叠加后应被上限 8 秒截断
            tab.handle_shock_event(CheeseShockEvent("log", ("A",), 5.0))
            tab.handle_shock_event(CheeseShockEvent("log", ("A",), 5.0))
            loop.run_until_complete(asyncio.sleep(0))
            assert tab._trigger_count == 2
            assert mw.controller.commands[-1][1] == Channel.A
            assert mw.controller.commands[-1][3] == 35
            assert tab._channel_deadline[Channel.A] > 0

            # 模拟到期自动归零
            tab._channel_deadline[Channel.A] = 0.001
            tab._on_countdown_tick()
            loop.run_until_complete(asyncio.sleep(0))
            assert mw.controller.commands[-1][1] == Channel.A
            assert mw.controller.commands[-1][3] == 0

            # 急停清空状态
            tab.handle_shock_event(CheeseShockEvent("log", ("A", "B"), 4.0))
            loop.run_until_complete(asyncio.sleep(0))
            tab.on_emergency_stop()
            assert tab._channel_deadline[Channel.A] == 0.0
            assert tab._channel_deadline[Channel.B] == 0.0
        finally:
            tab.stop_linkage()
            loop.close()

    def test_game_integration_container_has_four_sub_tabs(self, qapp, tmp_path):
        mw = _make_main_window()
        c_tab = CheeseShockingTab(mw, log_watcher=CheeseLogWatcher(log_dir=str(tmp_path)))
        container = GameIntegrationTab(QWidget(), QWidget(), QWidget(), c_tab)
        assert container.sub_tabs.count() == 4
        container.update_ui_texts()
        c_tab.stop_linkage()
