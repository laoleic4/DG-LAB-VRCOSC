"""用假 bleak 后端驱动蓝牙控制器，验证连接流程与 B0/BF/B1 闭环。

不依赖真实蓝牙硬件，也不需要安装 bleak；假模块只在本次测试内生效，
不影响同一 pytest 会话中的其它测试。
"""
import asyncio
import sys
import types
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

WRITE_UUID = '0000150a-0000-1000-8000-00805f9b34fb'
NOTIFY_UUID = '0000150b-0000-1000-8000-00805f9b34fb'
BATTERY_UUID = '00001500-0000-1000-8000-00805f9b34fb'
SERVICE_UUID = '0000180c-0000-1000-8000-00805f9b34fb'


class FakeCharacteristic:
    def __init__(self, uuid):
        self.uuid = uuid


class FakeService:
    def __init__(self, uuid, characteristics):
        self.uuid = uuid
        self.characteristics = characteristics


class FakeClient:
    """记录所有写入，并保存通知回调供测试触发"""

    instances = []

    def __init__(self, address, timeout=None, disconnected_callback=None):
        self.address = address
        self.timeout = timeout
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.writes = []
        self.notify_callback = None
        self.services = [
            FakeService(
                SERVICE_UUID,
                [
                    FakeCharacteristic(WRITE_UUID),
                    FakeCharacteristic(NOTIFY_UUID),
                    FakeCharacteristic(BATTERY_UUID),
                ],
            )
        ]
        FakeClient.instances.append(self)

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        if self.disconnected_callback:
            self.disconnected_callback(self)

    async def write_gatt_char(self, characteristic, data):
        self.writes.append((characteristic.uuid, bytes(data)))

    async def start_notify(self, characteristic, callback):
        self.notify_callback = callback

    async def read_gatt_char(self, characteristic):
        return bytearray([88])


class FakeAdv:
    def __init__(self, name, rssi):
        self.local_name = name
        self.rssi = rssi


class FakeDevice:
    def __init__(self, address):
        self.address = address


class FakeScanner:
    @staticmethod
    async def discover(timeout=5.0, return_adv=False):
        return {
            'aa': (FakeDevice('AA:BB:CC:DD:EE:FF'), FakeAdv('47L121000', -55)),
            'bb': (FakeDevice('11:22:33:44:55:66'), FakeAdv('other', -40)),
        }


@pytest.fixture
def bleak_stub(monkeypatch):
    """把 bleak 换成假实现，测试结束后自动从 sys.modules 还原"""
    bleak = types.ModuleType('bleak')
    bleak.BleakClient = FakeClient
    bleak.BleakScanner = FakeScanner
    backends = types.ModuleType('bleak.backends')
    characteristic = types.ModuleType('bleak.backends.characteristic')
    characteristic.BleakGATTCharacteristic = FakeCharacteristic
    backends.characteristic = characteristic

    monkeypatch.setitem(sys.modules, 'bleak', bleak)
    monkeypatch.setitem(sys.modules, 'bleak.backends', backends)
    monkeypatch.setitem(sys.modules, 'bleak.backends.characteristic', characteristic)

    FakeClient.instances.clear()
    return bleak


def _import_controller():
    from dglab_bluetooth import (
        BluetoothController,
        BluetoothStrengthOperationType,
        Channel,
        PlaybackMode,
    )
    return BluetoothController, BluetoothStrengthOperationType, Channel, PlaybackMode


async def _noop(*_args, **_kwargs):
    return None


def test_scan_filters_v3_devices(bleak_stub):
    BluetoothController, _, _, _ = _import_controller()

    async def scenario():
        ctrl = BluetoothController()
        return await ctrl.scan_devices(scan_time=0.1)

    devices = asyncio.run(scenario())
    assert len(devices) == 1
    assert devices[0]['name'] == '47L121000'


def test_connect_and_bf_and_b1(bleak_stub):
    BluetoothController, BluetoothStrengthOperationType, Channel, PlaybackMode = _import_controller()

    async def scenario():
        ctrl = BluetoothController()
        events = {'connected': 0, 'strength': [], 'battery': []}
        ctrl.set_connected_callback(lambda: _count(events, 'connected'))
        ctrl.set_strength_changed_callback(lambda data: _append(events, 'strength', data))
        ctrl.set_battery_callback(lambda level: _append(events, 'battery', level))

        devices = await ctrl.scan_devices(scan_time=0.1)
        assert await ctrl.connect_device(devices[0]) is True
        assert ctrl.is_connected
        assert events['connected'] == 1

        client = FakeClient.instances[-1]
        assert client.notify_callback is not None

        assert await ctrl.query_battery_level() == 88
        assert events['battery'] == [88]

        # 停掉周期任务，改为手动驱动，避免时序抖动
        await ctrl._stop_services()

        # BF：软上限必须下发（固件不保存，重连后要重写）
        assert await ctrl.set_device_params(150, 80, 100, 100, 100, 100) is True
        assert client.writes[-1][1] == bytes([0xBF, 150, 80, 100, 100, 100, 100])

        # 空闲帧：序列号 0 + 静默波形
        client.writes.clear()
        await ctrl._process_and_send_b0_command()
        idle = client.writes[-1][1]
        assert idle[1] == 0x00
        assert idle[4:20] == bytes([10, 10, 10, 10] + [0] * 4 + [10, 10, 10, 10] + [0] * 4)

        # 波形：循环模式下按序推进（每条 B0 只推进一次缓冲区）
        pulses = [((10, 10, 10, 10), (i, i, i, i)) for i in range(3)]
        await ctrl.set_pulse_data(Channel.A, pulses)
        ctrl.set_playback_mode(PlaybackMode.LOOP)
        client.writes.clear()
        for _ in range(3):
            await ctrl._process_and_send_b0_command()
        assert [w[1][8] for w in client.writes] == [0, 1, 2]

        # 绝对强度：非 0 序列号 + A 通道增量方式
        client.writes.clear()
        await ctrl.set_strength_absolute(Channel.A, 40)
        await ctrl._process_and_send_b0_command()
        b0 = client.writes[-1][1]
        seq = b0[1] >> 4
        method = b0[1] & 0x0F
        assert seq >= 1
        assert (method >> 2) == 0b01
        assert b0[2] == 40

        # B1 回报：回填强度并解锁
        await client.notify_callback(None, bytearray([0xB1, seq, 40, 0]))
        assert ctrl.get_device_state()['channel_a']['strength'] == 40
        assert events['strength'][-1][Channel.A] == 40

        # 相对减少：解读方式 0b10
        client.writes.clear()
        await ctrl.set_strength(Channel.A, BluetoothStrengthOperationType.DECREASE, 10)
        await ctrl._process_and_send_b0_command()
        assert ((client.writes[-1][1][1] & 0x0F) >> 2) == 0b10

        # 断开
        assert await ctrl.disconnect_device() is True
        assert not ctrl.is_connected
        assert ctrl.current_device is None

    asyncio.run(scenario())


def test_send_loop_not_stuck_after_disconnect(bleak_stub):
    """断线时发送循环必须继续轮转，而不是永远等待已置位的连接事件。"""
    BluetoothController, _, _, _ = _import_controller()

    async def scenario():
        ctrl = BluetoothController()
        await ctrl._start_services()
        await asyncio.sleep(0.3)
        running = ctrl._data_send_task is not None and not ctrl._data_send_task.done()
        await ctrl._stop_services()
        return running

    assert asyncio.run(scenario()) is True


def test_client_emits_snapshot_after_connect(bleak_stub):
    """连接后主动推一次强度快照，否则上层拿不到 StrengthData。"""
    from dglab_bluetooth import BluetoothDGClient

    async def scenario():
        client = BluetoothDGClient()
        seen = []

        async def on_strength(data):
            seen.append((data.a, data.b))

        client.set_strength_callback(on_strength)
        assert await client.connect() is True
        await client.emit_current_strength()
        await client.disconnect()
        return seen

    seen = asyncio.run(scenario())
    assert seen[0] == (0, 0)
    assert len(seen) >= 2


async def _count(events, key):
    events[key] += 1


async def _append(events, key, value):
    events[key].append(value)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
