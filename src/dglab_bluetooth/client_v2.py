"""DG-LAB V2（脉冲主机 2.0 / D-LAB ESTIM01）蓝牙直连客户端。

提供与 BluetoothDGClient (V3) 完全一致的异步接口，供 BluetoothPanel 和 DGLabController 透明复用。
V2 硬件不支持 BF 硬件软上限/平衡参数指令，因此软上限在软件层强制截断。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from dglab_bluetooth.client import (
    StrengthDataFactory,
    _to_bt_channel,
    _to_bt_operation,
)
from dglab_bluetooth.controller import _require_bleak
from dglab_bluetooth.models import (
    BluetoothStrengthOperationType,
    Channel as BtChannel,
    DeviceInfo,
    PulseOperation,
)
from dglab_bluetooth.protocol_v2 import (
    V2UUIDs,
    decode_v2_strength,
    encode_v2_strength,
    encode_v2_wave,
    is_v2_device_name,
    v3_pulse_to_v2_xyz,
)

logger = logging.getLogger(__name__)


class BluetoothDGClientV2:
    """DG-LAB V2 蓝牙直连客户端（pydglab_ws 兼容接口）"""

    PROTOCOL_VERSION = "v2"

    def __init__(
        self,
        limits_a: int = 200,
        limits_b: int = 200,
        freq_balance: int = 100,
        strength_balance: int = 100,
    ) -> None:
        self._limits: Dict[BtChannel, int] = {
            BtChannel.A: max(0, min(int(limits_a), 200)),
            BtChannel.B: max(0, min(int(limits_b), 200)),
        }
        self._strength: Dict[BtChannel, int] = {BtChannel.A: 0, BtChannel.B: 0}
        self._waves: Dict[BtChannel, List[Tuple[int, int, int]]] = {
            BtChannel.A: [],
            BtChannel.B: [],
        }
        self._wave_index: Dict[BtChannel, int] = {BtChannel.A: 0, BtChannel.B: 0}

        self._ble_client = None
        self._device: Optional[DeviceInfo] = None
        self._char_strength = None
        self._char_wave_a = None
        self._char_wave_b = None
        self._char_battery = None

        self._wave_task: Optional[asyncio.Task] = None
        self._battery_task: Optional[asyncio.Task] = None
        self._manual_disconnect = False

        self._on_strength: List[Callable[[object], Awaitable[None]]] = []
        self._on_connected: List[Callable[[], Awaitable[None]]] = []
        self._on_disconnected: List[Callable[[], Awaitable[None]]] = []
        self._on_battery: List[Callable[[int], Awaitable[None]]] = []

        self.battery_level: int = 0
        self.connected: bool = False

    # ============ 生命周期 ============

    @property
    def is_connected(self) -> bool:
        return bool(
            self.connected
            and self._ble_client is not None
            and getattr(self._ble_client, "is_connected", False)
        )

    @property
    def device(self) -> Optional[DeviceInfo]:
        return self._device

    async def scan(self, scan_time: float = 5.0) -> List[DeviceInfo]:
        _, BleakScanner, _ = _require_bleak()
        found: List[DeviceInfo] = []
        discovered = await BleakScanner.discover(timeout=scan_time, return_adv=True)
        for addr, pair in discovered.items():
            ble_dev, adv_data = pair
            name = (ble_dev.name or getattr(adv_data, "local_name", "") or "").strip()
            service_uuids = [u.lower() for u in (getattr(adv_data, "service_uuids", None) or [])]
            if is_v2_device_name(name) or V2UUIDs.SERVICE_CONTROL in service_uuids:
                found.append(
                    DeviceInfo(
                        name=name or "D-LAB ESTIM01",
                        address=ble_dev.address or addr,
                        rssi=getattr(adv_data, "rssi", None),
                    )
                )
        return found

    async def connect(self, device: Optional[DeviceInfo] = None) -> bool:
        BleakClient, _, _ = _require_bleak()
        if device is None:
            devices = await self.scan(5.0)
            if not devices:
                return False
            device = devices[0]

        self._manual_disconnect = False
        client = BleakClient(
            device["address"],
            disconnected_callback=self._on_ble_disconnected,
        )
        try:
            await client.connect()
            if not client.is_connected:
                return False

            self._ble_client = client
            self._device = device
            self._locate_characteristics(client)
            if self._char_strength is None:
                logger.error("未找到 DG-LAB V2 强度特征值 (955a1504)，确认所选设备为 V2 主机")
                await client.disconnect()
                self._ble_client = None
                return False

            # 订阅强度与电量通知（容错：部分蓝牙适配器可能不支持 notify）
            try:
                await client.start_notify(self._char_strength, self._on_strength_notify)
            except Exception as exc:
                logger.debug(f"V2 订阅强度通知失败（将使用本地缓存）: {exc}")

            if self._char_battery is not None:
                try:
                    await client.start_notify(self._char_battery, self._on_battery_notify)
                except Exception as exc:
                    logger.debug(f"V2 订阅电量通知失败（将使用轮询）: {exc}")

            self.connected = True
            await self._read_battery()
            await self._write_strength(0, 0)

            self._wave_task = asyncio.create_task(self._wave_loop())
            self._battery_task = asyncio.create_task(self._battery_loop())

            for cb in self._on_connected:
                await cb()
            await self._emit_strength(0, 0)
            logger.info(f"DG-LAB V2 蓝牙连接成功: {device['name']} ({device['address']})")
            return True
        except Exception as exc:
            logger.error(f"DG-LAB V2 蓝牙连接失败: {exc}")
            try:
                await client.disconnect()
            except Exception:
                pass
            self._ble_client = None
            self.connected = False
            return False

    async def disconnect(self) -> bool:
        self._manual_disconnect = True
        self._stop_tasks()
        client = self._ble_client
        self._ble_client = None
        if client is not None and getattr(client, "is_connected", False):
            try:
                await self._write_strength_on(client, 0, 0)
            except Exception:
                pass
            try:
                await client.disconnect()
            except Exception as exc:
                logger.debug(f"V2 断开连接异常: {exc}")
        was_connected = self.connected
        self.connected = False
        self._strength = {BtChannel.A: 0, BtChannel.B: 0}
        if was_connected:
            await self._emit_strength(0, 0)
            for cb in self._on_disconnected:
                await cb()
        return True

    def _locate_characteristics(self, client) -> None:
        self._char_strength = None
        self._char_wave_a = None
        self._char_wave_b = None
        self._char_battery = None
        for service in getattr(client, "services", []) or []:
            for char in getattr(service, "characteristics", []) or []:
                uuid = (getattr(char, "uuid", "") or "").lower()
                if uuid == V2UUIDs.CHAR_STRENGTH:
                    self._char_strength = char
                elif uuid == V2UUIDs.CHAR_WAVE_A:
                    self._char_wave_a = char
                elif uuid == V2UUIDs.CHAR_WAVE_B:
                    self._char_wave_b = char
                elif uuid == V2UUIDs.CHAR_BATTERY:
                    self._char_battery = char

    def _stop_tasks(self) -> None:
        for attr in ("_wave_task", "_battery_task"):
            task = getattr(self, attr, None)
            if task is not None and not task.done():
                task.cancel()
            setattr(self, attr, None)

    def _on_ble_disconnected(self, _client) -> None:
        if self._manual_disconnect:
            return
        self._stop_tasks()
        self.connected = False
        self._strength = {BtChannel.A: 0, BtChannel.B: 0}
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._notify_connection_lost())
        except RuntimeError:
            pass

    async def _notify_connection_lost(self) -> None:
        await self._emit_strength(0, 0)
        for cb in self._on_disconnected:
            await cb()

    # ============ 回调注册 ============

    def set_strength_callback(self, callback: Callable[[object], Awaitable[None]]) -> None:
        self._on_strength.append(callback)

    def set_connected_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        self._on_connected.append(callback)

    def set_disconnected_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        self._on_disconnected.append(callback)

    def set_battery_callback(self, callback: Callable[[int], Awaitable[None]]) -> None:
        self._on_battery.append(callback)

    # ============ pydglab 兼容接口 ============

    async def set_strength(self, channel, operation_type, value: int) -> None:
        bt_channel = _to_bt_channel(channel)
        bt_operation = _to_bt_operation(operation_type)
        current = self._strength[bt_channel]
        limit = self._limits[bt_channel]
        val = int(value)

        if bt_operation == BluetoothStrengthOperationType.SET_TO:
            target = val
        elif bt_operation == BluetoothStrengthOperationType.INCREASE:
            target = current + val
        else:
            target = current - val

        target = max(0, min(target, limit))
        new_a = target if bt_channel == BtChannel.A else self._strength[BtChannel.A]
        new_b = target if bt_channel == BtChannel.B else self._strength[BtChannel.B]
        await self._write_strength(new_a, new_b)

    async def add_pulses(self, channel, *pulses: PulseOperation) -> None:
        bt_channel = _to_bt_channel(channel)
        self._waves[bt_channel] = [v3_pulse_to_v2_xyz(p) for p in pulses]
        self._wave_index[bt_channel] = 0

    async def clear_pulses(self, channel) -> None:
        bt_channel = _to_bt_channel(channel)
        self._waves[bt_channel] = []
        self._wave_index[bt_channel] = 0

    # ============ 设备参数 ============

    def set_limits(self, a_limit: int, b_limit: int) -> None:
        self._limits[BtChannel.A] = max(0, min(int(a_limit), 200))
        self._limits[BtChannel.B] = max(0, min(int(b_limit), 200))

    def get_limits(self) -> tuple[int, int]:
        return self._limits[BtChannel.A], self._limits[BtChannel.B]

    def set_balances(self, freq_balance: int, strength_balance: int) -> None:
        # V2 硬件无平衡参数指令，保留空接口以兼容 BluetoothPanel
        pass

    async def apply_device_params(self) -> bool:
        """V2 软件软上限立即生效：若当前强度超过新上限则立刻下调"""
        new_a = min(self._strength[BtChannel.A], self._limits[BtChannel.A])
        new_b = min(self._strength[BtChannel.B], self._limits[BtChannel.B])
        if self.is_connected and (new_a != self._strength[BtChannel.A] or new_b != self._strength[BtChannel.B]):
            await self._write_strength(new_a, new_b)
        else:
            await self._emit_strength(new_a, new_b)
        return True

    async def emit_current_strength(self) -> None:
        await self._emit_strength(self._strength[BtChannel.A], self._strength[BtChannel.B])

    # ============ 底层读写与后台循环 ============

    async def _write_strength_on(self, client, a: int, b: int) -> None:
        if self._char_strength is None:
            return
        payload = encode_v2_strength(a, b)
        await client.write_gatt_char(self._char_strength, payload, response=False)

    async def _write_strength(self, a: int, b: int) -> None:
        a = max(0, min(int(a), self._limits[BtChannel.A]))
        b = max(0, min(int(b), self._limits[BtChannel.B]))
        self._strength[BtChannel.A] = a
        self._strength[BtChannel.B] = b
        if self.is_connected and self._ble_client is not None:
            try:
                await self._write_strength_on(self._ble_client, a, b)
            except Exception as exc:
                logger.warning(f"V2 写入强度失败: {exc}")
        await self._emit_strength(a, b)

    async def _wave_loop(self) -> None:
        """每 100ms 向 A/B 波形特征值写入当前一帧 (X, Y, Z)"""
        try:
            while self.is_connected and self._ble_client is not None:
                for ch, char in (
                    (BtChannel.A, self._char_wave_a),
                    (BtChannel.B, self._char_wave_b),
                ):
                    if char is None or self._strength[ch] <= 0:
                        continue
                    frames = self._waves[ch]
                    if not frames:
                        continue
                    idx = self._wave_index[ch] % len(frames)
                    x, y, z = frames[idx]
                    self._wave_index[ch] = (idx + 1) % len(frames)
                    if z <= 0:
                        continue
                    try:
                        await self._ble_client.write_gatt_char(
                            char, encode_v2_wave(x, y, z), response=False
                        )
                    except Exception as exc:
                        logger.debug(f"V2 写入 {ch.name} 波形失败: {exc}")
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            raise

    async def _battery_loop(self) -> None:
        try:
            while self.is_connected:
                await asyncio.sleep(5.0)
                await self._read_battery()
        except asyncio.CancelledError:
            raise

    async def _read_battery(self) -> None:
        if not self.is_connected or self._ble_client is None or self._char_battery is None:
            return
        try:
            raw = await self._ble_client.read_gatt_char(self._char_battery)
            if raw:
                await self._update_battery(int(raw[0]))
        except Exception as exc:
            logger.debug(f"V2 读取电量失败: {exc}")

    def _on_strength_notify(self, _sender, data: bytearray) -> None:
        try:
            a, b = decode_v2_strength(bytes(data))
        except ValueError:
            return
        self._strength[BtChannel.A] = a
        self._strength[BtChannel.B] = b
        try:
            asyncio.get_running_loop().create_task(self._emit_strength(a, b))
        except RuntimeError:
            pass

    def _on_battery_notify(self, _sender, data: bytearray) -> None:
        if not data:
            return
        try:
            asyncio.get_running_loop().create_task(self._update_battery(int(data[0])))
        except RuntimeError:
            pass

    async def _update_battery(self, level: int) -> None:
        level = max(0, min(100, int(level)))
        if level == self.battery_level and level > 0:
            return
        self.battery_level = level
        for cb in self._on_battery:
            await cb(level)

    async def _emit_strength(self, a: int, b: int) -> None:
        data = StrengthDataFactory(
            a=a,
            b=b,
            a_limit=self._limits[BtChannel.A],
            b_limit=self._limits[BtChannel.B],
        )
        for callback in self._on_strength:
            await callback(data)
