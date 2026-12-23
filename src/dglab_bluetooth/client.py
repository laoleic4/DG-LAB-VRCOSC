"""pydglab_ws 兼容的蓝牙直连客户端。

把 MofuNadenade 版本的 V3 蓝牙控制器包装成与 ``pydglab_ws`` 客户端一致的最小接口，
使得 ccvrc 版本中已有的 ``DGLabController``（命令队列、波形维护、强度映射）
无需改动即可跑在蓝牙直连模式上：

    await client.set_strength(Channel.A, StrengthOperationType.SET_TO, 30)
    await client.add_pulses(Channel.A, *PULSE_DATA['呼吸'])
    await client.clear_pulses(Channel.B)

回调 ``on_strength_changed`` 会以与 App 上报一致的 ``StrengthData`` 形式
（a / b / a_limit / b_limit）通知上层，便于复用原有 UI 更新逻辑。
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Dict, List, Optional

from dglab_bluetooth.controller import BluetoothController
from dglab_bluetooth.models import (
    BluetoothStrengthOperationType,
    Channel as BtChannel,
    DeviceInfo,
    PlaybackMode,
    PulseOperation,
)

logger = logging.getLogger(__name__)

try:  # pragma: no cover - 运行环境通常已安装 pydglab-ws
    from pydglab_ws import StrengthData as _StrengthData
except Exception:  # noqa: BLE001 - 允许在未安装依赖时导入本模块

    class _StrengthData:  # type: ignore[no-redef]
        """pydglab_ws.StrengthData 的最小替代实现"""

        def __init__(self, a: int = 0, b: int = 0, a_limit: int = 200, b_limit: int = 200):
            self.a = a
            self.b = b
            self.a_limit = a_limit
            self.b_limit = b_limit

        def __repr__(self) -> str:
            return (
                f"StrengthData(a={self.a}, b={self.b}, "
                f"a_limit={self.a_limit}, b_limit={self.b_limit})"
            )


StrengthDataFactory = _StrengthData

# 协议层强度操作类型（与 pydglab_ws 数值一致：DECREASE=0, INCREASE=1, SET_TO=2）
_OPERATION_BY_VALUE: Dict[int, BluetoothStrengthOperationType] = {
    0: BluetoothStrengthOperationType.DECREASE,
    1: BluetoothStrengthOperationType.INCREASE,
    2: BluetoothStrengthOperationType.SET_TO,
}

_OPERATION_BY_NAME: Dict[str, BluetoothStrengthOperationType] = {
    'DECREASE': BluetoothStrengthOperationType.DECREASE,
    'INCREASE': BluetoothStrengthOperationType.INCREASE,
    'SET_TO': BluetoothStrengthOperationType.SET_TO,
}


def _to_bt_channel(channel) -> BtChannel:
    """把 pydglab_ws.Channel（或 'A' / 'B'）转换为协议层通道"""
    name = getattr(channel, 'name', None)
    if name in ('A', 'B'):
        return BtChannel[name]
    value = getattr(channel, 'value', channel)
    if value in ('A', 'B'):
        return BtChannel[value]
    raise ValueError(f"未知通道: {channel!r}")


def _to_bt_operation(operation_type) -> BluetoothStrengthOperationType:
    name = getattr(operation_type, 'name', None)
    if name in _OPERATION_BY_NAME:
        return _OPERATION_BY_NAME[name]
    try:
        return _OPERATION_BY_VALUE[int(operation_type)]  # type: ignore[arg-type]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"未知强度操作类型: {operation_type!r}") from exc


class BluetoothDGClient:
    """蓝牙直连客户端（pydglab_ws 客户端子集）"""

    def __init__(
        self,
        limits_a: int = 200,
        limits_b: int = 200,
        freq_balance: int = 100,
        strength_balance: int = 100,
    ) -> None:
        self._controller = BluetoothController()
        self._limits: Dict[BtChannel, int] = {BtChannel.A: limits_a, BtChannel.B: limits_b}
        self._freq_balance = freq_balance
        self._strength_balance = strength_balance

        self._on_strength: List[Callable[[object], Awaitable[None]]] = []
        self._on_connected: List[Callable[[], Awaitable[None]]] = []
        self._on_disconnected: List[Callable[[], Awaitable[None]]] = []
        self._on_battery: List[Callable[[int], Awaitable[None]]] = []

        self._controller.set_connected_callback(self._handle_connected)
        self._controller.set_disconnected_callback(self._handle_disconnected)
        self._controller.set_connection_lost_callback(self._handle_connection_lost)
        self._controller.set_strength_changed_callback(self._handle_strength_changed)
        self._controller.set_battery_callback(self._handle_battery)

        self.battery_level: int = 0
        self.connected: bool = False

    # ============ 生命周期 ============

    @property
    def is_connected(self) -> bool:
        return self._controller.is_connected

    @property
    def device(self) -> Optional[DeviceInfo]:
        return self._controller.current_device

    async def scan(self, scan_time: float = 5.0) -> List[DeviceInfo]:
        return await self._controller.scan_devices(scan_time)

    async def connect(self, device: Optional[DeviceInfo] = None) -> bool:
        """连接设备并写入 BF 参数（软上限 + 平衡参数）"""
        ok = await self._controller.connect_device(device)
        if not ok:
            return False

        await self._controller.set_device_params(
            strength_limit_a=self._limits[BtChannel.A],
            strength_limit_b=self._limits[BtChannel.B],
            freq_balance_a=self._freq_balance,
            freq_balance_b=self._freq_balance,
            strength_balance_a=self._strength_balance,
            strength_balance_b=self._strength_balance,
        )
        await self._controller.query_battery_level()

        # 让控制器拿到初始强度（否则其波形维护任务不会启动）
        await self._emit_strength(0, 0)
        return True

    async def disconnect(self) -> bool:
        return await self._controller.disconnect_device()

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

        limit = self._limits[bt_channel]
        clamped = max(0, min(int(value), limit))

        await self._controller.set_strength(bt_channel, bt_operation, clamped)

    async def add_pulses(self, channel, *pulses: PulseOperation) -> None:
        bt_channel = _to_bt_channel(channel)
        # 循环播放，避免 App 端队列耗尽；蓝牙侧由 100ms 定时循环发送
        await self._controller.set_pulse_data(bt_channel, list(pulses))
        self._controller.set_playback_mode(PlaybackMode.LOOP)

    async def clear_pulses(self, channel) -> None:
        bt_channel = _to_bt_channel(channel)
        await self._controller.clear_frame_data(bt_channel)

    # ============ 设备参数 ============

    def set_limits(self, a_limit: int, b_limit: int) -> None:
        self._limits[BtChannel.A] = max(0, min(int(a_limit), 200))
        self._limits[BtChannel.B] = max(0, min(int(b_limit), 200))

    def get_limits(self) -> tuple[int, int]:
        return self._limits[BtChannel.A], self._limits[BtChannel.B]

    def set_balances(self, freq_balance: int, strength_balance: int) -> None:
        self._freq_balance = max(0, min(int(freq_balance), 255))
        self._strength_balance = max(0, min(int(strength_balance), 255))

    async def apply_device_params(self) -> bool:
        return await self._controller.set_device_params(
            strength_limit_a=self._limits[BtChannel.A],
            strength_limit_b=self._limits[BtChannel.B],
            freq_balance_a=self._freq_balance,
            freq_balance_b=self._freq_balance,
            strength_balance_a=self._strength_balance,
            strength_balance_b=self._strength_balance,
        )

    async def emit_current_strength(self) -> None:
        """把当前强度快照推给上层。

        蓝牙设备只在强度变化时回 B1，若上层在连接之后才注册回调，
        会一直拿不到 StrengthData（ccvrc 的控制器依赖它）。
        """
        a = self._controller.get_current_strength(BtChannel.A)
        b = self._controller.get_current_strength(BtChannel.B)
        await self._emit_strength(a, b)

    # ============ 内部回调 ============

    async def _emit_strength(self, a: int, b: int) -> None:
        data = StrengthDataFactory(
            a=a, b=b, a_limit=self._limits[BtChannel.A], b_limit=self._limits[BtChannel.B]
        )
        for callback in self._on_strength:
            await callback(data)

    async def _handle_connected(self) -> None:
        self.connected = True
        for callback in self._on_connected:
            await callback()

    async def _handle_disconnected(self) -> None:
        self.connected = False
        for callback in self._on_disconnected:
            await callback()

    async def _handle_connection_lost(self) -> None:
        """设备意外断开：复位强度缓存并通知 UI（不自动重连，交给用户操作）"""
        self.connected = False
        await self._emit_strength(0, 0)
        for callback in self._on_disconnected:
            await callback()

    async def _handle_strength_changed(self, strengths: Dict[BtChannel, int]) -> None:
        await self._emit_strength(strengths[BtChannel.A], strengths[BtChannel.B])

    async def _handle_battery(self, level: int) -> None:
        self.battery_level = level
        for callback in self._on_battery:
            await callback(level)
