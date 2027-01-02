import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from PySide6.QtWidgets import QApplication

from dglab_bluetooth.client_v2 import BluetoothDGClientV2
from dglab_bluetooth.protocol_v2 import (
    V2UUIDs,
    decode_v2_strength,
    decode_v2_strength_raw,
    decode_v2_wave,
    encode_v2_strength,
    encode_v2_strength_raw,
    encode_v2_wave,
    is_v2_device_name,
    v3_pulse_to_v2_xyz,
)
from pulse_data import PULSE_DATA, PULSE_NAME
from services.device_types import Channel, StrengthOperationType


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ==================== V2 协议编解码测试 ====================


def test_v2_device_name_matching():
    assert is_v2_device_name("D-LAB ESTIM01") is True
    assert is_v2_device_name("d-lab estim01") is True
    assert is_v2_device_name("47L121000") is False
    assert is_v2_device_name("") is False


def test_v2_strength_bit_packing_roundtrip():
    # 验证 24-bit 小端位布局: [23:22] 保留 | [21:11] A | [10:0] B
    raw_bytes = encode_v2_strength_raw(1000, 500)
    assert len(raw_bytes) == 3
    expected = ((1000 << 11) | 500).to_bytes(3, "little")
    assert raw_bytes == expected
    assert decode_v2_strength_raw(raw_bytes) == (1000, 500)

    # 逻辑强度 0..200 往返
    for a, b in ((0, 0), (1, 0), (0, 1), (35, 120), (200, 200)):
        data = encode_v2_strength(a, b)
        assert decode_v2_strength(data) == (a, b)

    # 越界自动安全截断
    assert decode_v2_strength(encode_v2_strength(-10, 999)) == (0, 200)


def test_v2_wave_bit_packing_roundtrip():
    # 验证 24-bit 小端位布局: [23:20] 保留 | [19:15] Z | [14:5] Y | [4:0] X
    data = encode_v2_wave(12, 345, 18)
    assert len(data) == 3
    assert data == ((18 << 15) | (345 << 5) | 12).to_bytes(3, "little")
    assert decode_v2_wave(data) == (12, 345, 18)

    # 越界安全截断
    assert decode_v2_wave(encode_v2_wave(99, 9999, 99)) == (31, 1023, 31)


def test_v3_builtin_pulses_convert_cleanly_to_v2():
    # 静音帧返回 (0, 0, 0)
    assert v3_pulse_to_v2_xyz(((10, 10, 10, 10), (0, 0, 0, 0))) == (0, 0, 0)

    # 全部 16 种内置波形都能无损转换成合法的 V2 (X, Y, Z)
    for name in PULSE_NAME[:16]:
        frames = PULSE_DATA[name]
        assert len(frames) > 0
        for frame in frames:
            x, y, z = v3_pulse_to_v2_xyz(frame)
            assert 0 <= x <= 31
            assert 0 <= y <= 1023
            assert 0 <= z <= 20


# ==================== V2 模拟蓝牙客户端测试 ====================


class _FakeChar:
    def __init__(self, uuid: str):
        self.uuid = uuid


class _FakeService:
    def __init__(self, chars):
        self.characteristics = chars


class _FakeBleakClient:
    def __init__(self, address, disconnected_callback=None):
        self.address = address
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.writes = []
        self.services = [
            _FakeService([_FakeChar(V2UUIDs.CHAR_BATTERY)]),
            _FakeService(
                [
                    _FakeChar(V2UUIDs.CHAR_STRENGTH),
                    _FakeChar(V2UUIDs.CHAR_WAVE_A),
                    _FakeChar(V2UUIDs.CHAR_WAVE_B),
                ]
            ),
        ]

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def start_notify(self, _char, _cb):
        pass

    async def read_gatt_char(self, char):
        if char.uuid == V2UUIDs.CHAR_BATTERY:
            return bytes([88])
        return bytes([0, 0, 0])

    async def write_gatt_char(self, char, payload, response=False):
        self.writes.append((char.uuid, bytes(payload)))


class _FakeScanner:
    @staticmethod
    async def discover(timeout=5.0, return_adv=True):
        return {
            "AA:BB:CC:DD:EE:01": (
                SimpleNamespace(name="D-LAB ESTIM01", address="AA:BB:CC:DD:EE:01"),
                SimpleNamespace(local_name="D-LAB ESTIM01", service_uuids=[V2UUIDs.SERVICE_CONTROL], rssi=-55),
            ),
            "AA:BB:CC:DD:EE:02": (
                SimpleNamespace(name="47L121000", address="AA:BB:CC:DD:EE:02"),
                SimpleNamespace(local_name="47L121000", service_uuids=[], rssi=-48),
            ),
        }


def test_v2_client_scan_connect_strength_limits_and_wave():
    async def scenario():
        with patch(
            "dglab_bluetooth.client_v2._require_bleak",
            return_value=(_FakeBleakClient, _FakeScanner, _FakeChar),
        ):
            client = BluetoothDGClientV2(limits_a=40, limits_b=50)
            strength_events = []
            battery_events = []

            async def on_s(data):
                strength_events.append((data.a, data.b, data.a_limit, data.b_limit))

            async def on_b(level):
                battery_events.append(level)

            client.set_strength_callback(on_s)
            client.set_battery_callback(on_b)

            # 扫描应只筛出 V2 主机，忽略 V3
            devices = await client.scan(1.0)
            assert len(devices) == 1
            assert devices[0]["name"] == "D-LAB ESTIM01"

            assert await client.connect(devices[0]) is True
            assert battery_events == [88]
            assert strength_events[-1] == (0, 0, 40, 50)

            # 设置超过软上限的强度应被软件层强制截断为 40
            await client.set_strength(Channel.A, StrengthOperationType.SET_TO, 99)
            assert strength_events[-1] == (40, 0, 40, 50)
            last_str_write = [p for u, p in client._ble_client.writes if u == V2UUIDs.CHAR_STRENGTH][-1]
            assert decode_v2_strength(last_str_write) == (40, 0)

            # 下调软件软上限并应用时，应立即把当前强度压低到新上限
            client.set_limits(20, 50)
            await client.apply_device_params()
            assert strength_events[-1] == (20, 0, 20, 50)

            # 加载波形并等待至少一帧 100ms 发送
            await client.add_pulses(Channel.A, *PULSE_DATA["呼吸"])
            await asyncio.sleep(0.15)
            wave_a_writes = [p for u, p in client._ble_client.writes if u == V2UUIDs.CHAR_WAVE_A]
            assert len(wave_a_writes) >= 1

            # 断开应安全归零强度
            assert await client.disconnect() is True
            assert client.is_connected is False
            assert strength_events[-1] == (0, 0, 20, 50)

    asyncio.run(scenario())


# ==================== GUI 模式切换测试 ====================


def test_network_tab_bluetooth_v2_mode_hides_balance_and_creates_v2_client(qapp):
    from gui.network_config_tab import NetworkConfigTab

    mw = SimpleNamespace(
        settings={
            "interface": "",
            "ip": "",
            "port": 5678,
            "osc_auto": True,
            "osc_port": 9001,
            "remote_address": "",
            "connection_mode": "websocket",
            "bluetooth_address": "11:22:33:44:55:66",
            "bluetooth_name": "47L121000",
            "bluetooth_v2_address": "AA:BB:CC:DD:EE:01",
            "bluetooth_v2_name": "D-LAB ESTIM01",
        },
        controller=None,
        app_status_online=False,
        controller_settings_tab=SimpleNamespace(
            controller_group=SimpleNamespace(setEnabled=lambda _v: None),
            command_types_group=SimpleNamespace(setEnabled=lambda _v: None),
            sync_from_controller=lambda: None,
        ),
        ton_damage_system_tab=SimpleNamespace(
            damage_group=SimpleNamespace(setEnabled=lambda _v: None),
        ),
        sps_config_tab=SimpleNamespace(schedule_auto_scan=lambda **_kw: None),
        osc_parameters_tab=SimpleNamespace(addresses_updated=SimpleNamespace(connect=lambda _cb: None)),
        log_viewer_tab=SimpleNamespace(log_text_edit=SimpleNamespace(append=lambda _t: None)),
    )

    tab = NetworkConfigTab(mw)
    # 切换到 V2 蓝牙直连
    idx_v2 = tab.connection_mode_combo.findData("bluetooth_v2")
    assert idx_v2 >= 0
    tab.connection_mode_combo.setCurrentIndex(idx_v2)

    assert tab._current_mode() == "bluetooth_v2"
    assert tab.bluetooth_panel.isHidden() is False
    assert tab.qrcode_label.isHidden() is True
    assert tab.bluetooth_panel.freq_balance_spinbox.isHidden() is True
    assert tab.bluetooth_panel.strength_balance_spinbox.isHidden() is True
    assert "D-LAB ESTIM01" in tab.bluetooth_panel.device_combo.currentText()
    assert isinstance(tab._create_bluetooth_client(), BluetoothDGClientV2)

    # 切回 V3 蓝牙直连应恢复平衡参数与 V3 记忆设备
    idx_v3 = tab.connection_mode_combo.findData("bluetooth")
    tab.connection_mode_combo.setCurrentIndex(idx_v3)
    assert tab.bluetooth_panel.freq_balance_spinbox.isHidden() is False
    assert "47L121000" in tab.bluetooth_panel.device_combo.currentText()


def test_v2_direct_connect_without_scan_persists_device_and_fills_combo(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from gui.bluetooth_panel import BluetoothPanel

    app = QApplication.instance() or QApplication([])
    saved_snapshots = []
    monkeypatch.setattr("config.save_settings", lambda s: saved_snapshots.append(dict(s)))

    class _AutoScanV2Client:
        PROTOCOL_VERSION = "v2"

        def __init__(self):
            self.is_connected = False
            self.device = None

        def set_connected_callback(self, _cb):
            pass

        def set_battery_callback(self, _cb):
            pass

        def set_disconnected_callback(self, _cb):
            pass

        async def connect(self, device=None):
            assert device is None
            self.device = {"name": "D-LAB ESTIM01", "address": "DE:C8:23:EC:82:8D"}
            self.is_connected = True
            return True

    mw = SimpleNamespace(settings={"connection_mode": "bluetooth_v2"})
    panel = BluetoothPanel(mw, client_factory=_AutoScanV2Client)
    panel.set_protocol_version("v2")
    assert panel.device_combo.count() == 0

    asyncio.run(panel._connect_task())

    assert mw.settings["bluetooth_v2_address"] == "DE:C8:23:EC:82:8D"
    assert mw.settings["bluetooth_v2_name"] == "D-LAB ESTIM01"
    assert len(saved_snapshots) == 1
    assert panel.device_combo.count() == 1
    assert "DE:C8:23:EC:82:8D" in panel.device_combo.currentText()
