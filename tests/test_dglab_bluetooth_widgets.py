"""真实 PySide6（offscreen）下的控件级测试：模式切换、可见性、蓝牙流程。

与 test_dglab_bluetooth_gui_smoke.py 不同，这里不桩件 PySide6，而是真的创建控件，
用假 client 驱动蓝牙模式，检查 UI 状态与控制器生命周期。
"""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

SRC = Path(__file__).resolve().parent.parent / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

pytest.importorskip('PySide6')

from PySide6.QtWidgets import QApplication  # noqa: E402

from config import DEFAULT_SETTINGS  # noqa: E402
from gui.network_config_tab import NetworkConfigTab  # noqa: E402


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


class FakeBtClient:
    """最小可用的蓝牙客户端替身，记录调用顺序"""

    def __init__(self, limits_a=200, limits_b=200, freq_balance=100, strength_balance=100):
        self.limits = (limits_a, limits_b)
        self.freq_balance = freq_balance
        self.strength_balance = strength_balance
        self.is_connected = False
        self.battery_level = 0
        self.device = None
        self.calls = []
        self._on_strength = []
        self._on_connected = []
        self._on_disconnected = []

    def set_strength_callback(self, cb):
        self._on_strength.append(cb)

    def set_connected_callback(self, cb):
        self._on_connected.append(cb)

    def set_disconnected_callback(self, cb):
        self._on_disconnected.append(cb)

    def set_limits(self, a, b):
        self.limits = (max(0, min(int(a), 200)), max(0, min(int(b), 200)))
        self.calls.append(('set_limits',) + self.limits)

    def get_limits(self):
        return self.limits

    async def scan(self, scan_time=5.0):
        self.calls.append(('scan',))
        return [{'name': '47L121000', 'address': 'AA:BB:CC:DD:EE:FF', 'rssi': -55}]

    async def connect(self, device=None):
        self.calls.append(('connect',))
        self.is_connected = True
        self.battery_level = 66
        for cb in self._on_connected:
            await cb()
        return True

    async def disconnect(self):
        self.calls.append(('disconnect',))
        self.is_connected = False
        for cb in self._on_disconnected:
            await cb()
        return True

    async def apply_device_params(self):
        self.calls.append(('apply_device_params',))
        return True

    async def emit_current_strength(self):
        self.calls.append(('emit_current_strength',))
        for cb in self._on_strength:
            await cb(SimpleNamespace(a=0, b=0, a_limit=self.limits[0], b_limit=self.limits[1]))


def make_window(settings=None):
    return SimpleNamespace(
        settings=dict(DEFAULT_SETTINGS if settings is None else settings),
        controller=None,
        app_status_online=False,
        get_osc_addresses=lambda: [],
        log_viewer_tab=SimpleNamespace(log_text_edit=Mock()),
        controller_settings_tab=Mock(),
        ton_damage_system_tab=Mock(),
        sps_config_tab=Mock(),
        osc_parameters_tab=SimpleNamespace(addresses_updated=Mock()),
    )


@pytest.fixture
def tab(qapp):
    window = make_window()
    with patch('gui.network_config_tab.get_active_ip_addresses',
               return_value={'Test': '127.0.0.1'}), \
         patch('gui.network_config_tab.save_settings'):
        widget = NetworkConfigTab(window)
    source = FakeBtClient()
    widget.bluetooth_panel._client = source
    yield widget
    widget.close()
    widget._osc_status_timer.stop()


def test_default_mode_is_websocket(tab):
    assert tab._current_mode() == 'websocket'
    assert tab.bluetooth_panel.isHidden()
    assert not tab.qrcode_label.isHidden()


def test_switch_to_bluetooth_hides_websocket_controls(tab):
    tab.connection_mode_combo.setCurrentIndex(1)
    assert tab._current_mode() == 'bluetooth'
    assert tab.bluetooth_panel.isVisibleTo(tab)
    assert tab.qrcode_label.isHidden()
    assert tab.main_window.settings['connection_mode'] == 'bluetooth'
    # 蓝牙模式不需要网卡地址，启动按钮依然可用
    assert tab.start_button.isEnabled()


def test_switch_back_restores_websocket_controls(tab):
    tab.connection_mode_combo.setCurrentIndex(1)
    tab.connection_mode_combo.setCurrentIndex(0)
    assert tab._current_mode() == 'websocket'
    assert tab.bluetooth_panel.isHidden()
    assert tab.main_window.settings['connection_mode'] == 'websocket'


def test_saved_mode_is_restored_on_startup(qapp):
    settings = dict(DEFAULT_SETTINGS)
    settings['connection_mode'] = 'bluetooth'
    window = make_window(settings)
    with patch('gui.network_config_tab.get_active_ip_addresses',
               return_value={'Test': '127.0.0.1'}), \
         patch('gui.network_config_tab.save_settings'):
        widget = NetworkConfigTab(window)
    try:
        assert widget._current_mode() == 'bluetooth'
    finally:
        widget.close()
        widget._osc_status_timer.stop()


def test_bluetooth_limits_are_passed_to_client_factory(tab):
    tab.main_window.settings['bluetooth_limit_a'] = 120
    tab.main_window.settings['bluetooth_limit_b'] = 80
    client = tab._create_bluetooth_client()
    assert client.get_limits() == (120, 80)


def test_panel_apply_limits_updates_client_and_settings(tab):
    panel = tab.bluetooth_panel
    panel._client.is_connected = True
    panel.limit_a_spinbox.setValue(90)
    panel.limit_b_spinbox.setValue(70)

    async def scenario():
        panel._task = asyncio.get_running_loop().create_task(panel._apply_limits_task())
        await panel._task

    with patch('config.save_settings') as save:
        asyncio.run(scenario())
    assert panel._client.get_limits() == (90, 70)
    assert ('apply_device_params',) in panel._client.calls
    assert panel.main_window.settings['bluetooth_limit_a'] == 90
    assert panel.main_window.settings['bluetooth_limit_b'] == 70
    save.assert_called_once()


def test_panel_apply_limits_requires_connection(tab):
    panel = tab.bluetooth_panel
    panel._client.is_connected = False
    panel.apply_limits()
    assert panel._task is None
    assert panel.apply_limit_button.isEnabled() is False


def test_run_bluetooth_mode_attaches_controller_and_emits_strength(tab):
    """连接后：建控制器 → 推一次强度快照 → 上线"""
    client = tab.bluetooth_panel._client
    controller = Mock()
    controller.close = AsyncMock()

    async def fake_attach(_client, _osc_port):
        # 真实的 _attach_controller 会把控制器挂到 main_window 上
        tab.main_window.controller = controller
        return controller, Mock()

    async def scenario():
        with patch.object(tab, '_attach_controller', new=fake_attach):
            client.is_connected = True
            task = asyncio.get_running_loop().create_task(tab.run_bluetooth_mode(9001))
            for _ in range(50):
                await asyncio.sleep(0.02)
                if ('emit_current_strength',) in client.calls:
                    break
            assert ('emit_current_strength',) in client.calls
            assert tab.main_window.controller is controller
            assert tab.main_window.app_status_online is True
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())
    controller.close.assert_awaited()


def test_run_bluetooth_mode_waits_then_attaches_once(tab):
    """设备未连接时不应创建控制器；连接后只创建一次"""
    client = tab.bluetooth_panel._client
    controller = Mock()
    controller.close = AsyncMock()
    attach = AsyncMock(return_value=(controller, Mock()))

    async def scenario():
        with patch.object(tab, '_attach_controller', new=attach):
            task = asyncio.get_running_loop().create_task(tab.run_bluetooth_mode(None))
            await asyncio.sleep(0.05)
            assert attach.await_count == 0

            client.is_connected = True
            client._on_connected.append(AsyncMock())
            await tab._bluetooth_event(tab._bluetooth_connected_event)
            for _ in range(50):
                await asyncio.sleep(0.02)
                if attach.await_count:
                    break
            assert attach.await_count == 1

            # 断开后重新连接，不应该再创建第二个控制器
            client.is_connected = False
            await asyncio.sleep(0.1)
            client.is_connected = True
            await tab._bluetooth_event(tab._bluetooth_connected_event)
            await asyncio.sleep(0.15)
            assert attach.await_count == 1, '重连不应重建控制器'

            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())


def test_strength_callback_updates_live_controller(tab):
    """回调必须取当前 controller，而不是连接时捕获的旧对象"""
    tab._wire_bluetooth_strength(tab.bluetooth_panel._client, tab.main_window.controller)

    fresh = Mock()
    fresh.last_strength = None
    fresh.data_updated_event = Mock()
    fresh.app_status_online = False
    tab.main_window.controller = fresh

    data = SimpleNamespace(a=12, b=34, a_limit=200, b_limit=200)

    async def scenario():
        for cb in tab.bluetooth_panel._client._on_strength:
            await cb(data)

    asyncio.run(scenario())
    assert fresh.last_strength is data
    assert fresh.app_status_online is True


def test_strength_callback_is_noop_without_controller(tab):
    """控制器被清理后，迟到的回调不能抛异常"""
    tab._wire_bluetooth_strength(tab.bluetooth_panel._client, tab.main_window.controller)
    tab.main_window.controller = None

    data = SimpleNamespace(a=1, b=2, a_limit=200, b_limit=200)

    async def scenario():
        for cb in tab.bluetooth_panel._client._on_strength:
            await cb(data)

    asyncio.run(scenario())  # 不抛异常即通过


def test_bluetooth_mode_stop_releases_controller_and_osc(tab):
    """停止蓝牙模式要关控制器、停 OGB/OSCQuery、清 OSC 映射"""
    controller = Mock()
    controller.close = AsyncMock()
    tab.ogb_enabled_service = Mock()
    tab.ogb_enabled_service.stop = AsyncMock()
    # 用未运行状态的服务替身，避免 refresh_osc_status 走 VRChat 分支
    tab.oscquery_service = SimpleNamespace(is_running=False, stop=AsyncMock())

    async def fake_attach(_client, _osc_port):
        tab.main_window.controller = controller
        return controller, Mock()

    client = tab.bluetooth_panel._client
    client.is_connected = True

    async def scenario():
        with patch.object(tab, '_attach_controller', new=fake_attach):
            task = asyncio.get_running_loop().create_task(tab.run_bluetooth_mode(None))
            for _ in range(50):
                await asyncio.sleep(0.02)
                if controller.close.await_count or tab.main_window.app_status_online:
                    break
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    with patch.object(tab, '_clear_osc_mappings') as clear:
        asyncio.run(scenario())
        controller.close.assert_awaited()
        tab.ogb_enabled_service is None or tab.ogb_enabled_service.stop.assert_awaited()
        clear.assert_called()


def test_settle_mode_after_disconnect_keeps_controller(tab):
    """设备断开不应销毁控制器，只把在线状态置为离线"""
    controller = Mock()
    controller.close = AsyncMock()
    controller.app_status_online = True

    async def fake_attach(_client, _osc_port):
        tab.main_window.controller = controller
        return controller, Mock()

    client = tab.bluetooth_panel._client
    client.is_connected = True

    async def scenario():
        with patch.object(tab, '_attach_controller', new=fake_attach):
            task = asyncio.get_running_loop().create_task(tab.run_bluetooth_mode(None))
            for _ in range(50):
                await asyncio.sleep(0.02)
                if tab.main_window.app_status_online:
                    break
            assert tab.main_window.app_status_online is True

            client.is_connected = False
            for _ in range(60):
                await asyncio.sleep(0.02)
                if not tab.main_window.app_status_online:
                    break
            assert tab.main_window.app_status_online is False
            assert controller.close.await_count == 0, '断开时不应关闭控制器'
            assert tab.main_window.controller is controller

            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())
