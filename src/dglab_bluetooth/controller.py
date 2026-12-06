"""DG-LAB V3 蓝牙控制器（移植自 MofuNadenade/DG-LAB-VRCOSC）。

业务控制层，封装 Protocol 与蓝牙通信，负责：
1. 设备连接管理
2. 业务逻辑处理
3. 状态管理
4. 序列号管理
5. 定时数据发送（每 100ms 一条 B0）
6. 回调处理

移植改动：
- 移除对 recording / models 模块的依赖，波形数据只接受 PulseOperation 列表
- 使用 bleak 直接操作 GATT；bleak 在运行时按需导入，未安装时不影响其它功能
- 修正原实现中 disconnect 后事件未复位导致数据发送循环卡死的问题
"""

import asyncio
import logging
import time
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from .channel_state import BluetoothChannelStateHandler
from .models import (
    B1Response,
    BluetoothFrame,
    BluetoothStrengthOperationType,
    BluetoothUUIDs,
    Channel,
    ConnectionStateCallback,
    DataSyncCallback,
    DeviceInfo,
    DeviceState,
    FramesEventCallback,
    FramesEventType,
    PlaybackMode,
    PlaybackModeChangedCallback,
    ProtocolConstants,
    ProgressChangedCallback,
    PulseOperation,
    StrengthParsingMethod,
    WaveformFrequencyOperation,
    WaveformStrengthOperation,
)
from .protocol import BluetoothProtocol

logger = logging.getLogger(__name__)


class BluetoothUnavailableError(RuntimeError):
    """bleak 未安装时抛出，供上层提示用户"""


def _require_bleak():
    """延迟导入 bleak，返回 (BleakClient, BleakScanner, BleakGATTCharacteristic)"""
    try:
        from bleak import BleakClient, BleakScanner  # type: ignore
        from bleak.backends.characteristic import BleakGATTCharacteristic  # type: ignore
    except ImportError as exc:  # pragma: no cover - 取决于运行环境
        raise BluetoothUnavailableError(
            "未安装 bleak，无法使用蓝牙直连。请执行 pip install bleak"
        ) from exc
    return BleakClient, BleakScanner, BleakGATTCharacteristic


def bleak_available() -> bool:
    """bleak 是否可用（供 GUI 预先给出友好提示，避免点击后才失败）"""
    try:
        _require_bleak()
    except BluetoothUnavailableError:
        return False
    return True


class BluetoothController:
    """DG-LAB V3 蓝牙控制器"""

    def __init__(self) -> None:
        super().__init__()
        self._protocol = BluetoothProtocol()

        # 蓝牙连接
        self._client = None
        self._is_connected = False
        self._is_connecting = False
        self._is_disconnecting = False
        self._current_device: Optional[DeviceInfo] = None

        # GATT 特性对象缓存
        self._write_characteristic = None
        self._notify_characteristic = None
        self._battery_characteristic = None

        # 设备状态
        self._device_state: DeviceState = self._create_device_state()

        # 通道状态处理器（统一管理 AB 通道）
        self._channel_handler = BluetoothChannelStateHandler()

        # 定时任务
        self._data_send_task: Optional[asyncio.Task] = None
        self._battery_polling_task: Optional[asyncio.Task] = None
        self._is_running = False
        self._battery_polling_interval = 5.0
        self._pulse_buffer_count = 0
        self._pulse_buffer_min = 5
        self._pulse_buffer_max = 5

        # 暂停状态
        self._is_paused: bool = False

        # 播放模式相关状态
        self._current_playback_mode: PlaybackMode = PlaybackMode.ONCE
        self._last_frame_finished: bool = False

        # 连接状态事件信号
        self._connected_event = asyncio.Event()

        # 序列号和强度变更状态
        self._sequence_no: int = 0
        self._input_allowed: bool = True
        self._accumulated_changes: Dict[Channel, int] = {Channel.A: 0, Channel.B: 0}
        self._pending_sequence_no: int = 0
        self._request_time: float = 0.0

        # 回调函数
        self._on_notification: Optional[Callable[[bytes], Awaitable[None]]] = None
        self._on_connecting: Optional[ConnectionStateCallback] = None
        self._on_connected: Optional[ConnectionStateCallback] = None
        self._on_disconnected: Optional[ConnectionStateCallback] = None
        self._on_connection_lost: Optional[ConnectionStateCallback] = None
        self._on_strength_changed: Optional[Callable[[Dict[Channel, int]], Awaitable[None]]] = None
        self._on_battery_changed: Optional[Callable[[int], Awaitable[None]]] = None
        self._on_data_sync: Optional[DataSyncCallback] = None
        self._on_progress_changed: Optional[ProgressChangedCallback] = None
        self._on_frames_event: Optional[FramesEventCallback] = None
        self._on_playback_mode_changed: Optional[PlaybackModeChangedCallback] = None

        logger.info("V3 蓝牙控制器已初始化")

    # ============ 序列号与超时 ============

    def _next_sequence_no(self) -> int:
        self._sequence_no = (self._sequence_no + 1) % 16
        if self._sequence_no == 0:
            self._sequence_no = 1
        return self._sequence_no

    def _check_timeout(self) -> None:
        if not self._input_allowed and time.time() - self._request_time > 1.0:
            logger.warning("强度变更请求超时，重置状态")
            self._input_allowed = True
            self._accumulated_changes = {Channel.A: 0, Channel.B: 0}
            self._pending_sequence_no = 0

    # ============ 回调设置 ============

    def set_notification_callback(self, callback: Callable[[bytes], Awaitable[None]]) -> None:
        self._on_notification = callback

    def set_connecting_callback(self, callback: Optional[ConnectionStateCallback]) -> None:
        self._on_connecting = callback

    def set_connected_callback(self, callback: Optional[ConnectionStateCallback]) -> None:
        self._on_connected = callback

    def set_disconnected_callback(self, callback: Optional[ConnectionStateCallback]) -> None:
        self._on_disconnected = callback

    def set_connection_lost_callback(self, callback: Optional[ConnectionStateCallback]) -> None:
        self._on_connection_lost = callback

    def set_strength_changed_callback(
        self, callback: Callable[[Dict[Channel, int]], Awaitable[None]]
    ) -> None:
        self._on_strength_changed = callback

    def set_battery_callback(self, callback: Callable[[int], Awaitable[None]]) -> None:
        self._on_battery_changed = callback

    def set_data_sync_callback(self, callback: Optional[DataSyncCallback]) -> None:
        self._on_data_sync = callback

    def set_progress_changed_callback(self, callback: Optional[ProgressChangedCallback]) -> None:
        self._on_progress_changed = callback

    def set_frames_event_callback(self, callback: Optional[FramesEventCallback]) -> None:
        self._on_frames_event = callback

    def set_playback_mode_changed_callback(
        self, callback: Optional[PlaybackModeChangedCallback]
    ) -> None:
        self._on_playback_mode_changed = callback

    # ============ 播放模式接口 ============

    def set_playback_mode(self, mode: PlaybackMode) -> None:
        old_mode = self._current_playback_mode
        self._current_playback_mode = mode
        self._channel_handler.set_playback_mode(mode)
        self._notify_playback_mode_changed(old_mode, mode)

    def get_playback_mode(self) -> PlaybackMode:
        return self._current_playback_mode

    # ============ 公共接口 ============

    @property
    def is_connected(self) -> bool:
        return self._is_connected

    @property
    def is_connecting(self) -> bool:
        return self._is_connecting

    @property
    def is_disconnecting(self) -> bool:
        return self._is_disconnecting

    @property
    def current_device(self) -> Optional[DeviceInfo]:
        return self._current_device

    def get_device_state(self) -> DeviceState:
        return self._device_state

    def get_battery_level(self) -> int:
        return self._device_state['battery_level']

    async def scan_devices(self, scan_time: float = 5.0) -> List[DeviceInfo]:
        """扫描可用的 DG-LAB V3 设备，按 RSSI 从强到弱返回"""
        try:
            _, BleakScanner, _ = _require_bleak()
            logger.info(f"开始扫描 DG-LAB V3 设备，扫描时间: {scan_time} 秒")

            devices = await BleakScanner.discover(timeout=scan_time, return_adv=True)

            dglab_devices: List[DeviceInfo] = []
            for device_and_adv in devices.values():
                device, adv_data = device_and_adv
                if adv_data.local_name in (
                    BluetoothUUIDs.DEVICE_NAME,
                    BluetoothUUIDs.WIRELESS_SENSOR_NAME,
                ):
                    device_info = self._create_device_info(
                        address=device.address,
                        rssi=adv_data.rssi,
                        name=adv_data.local_name or "Unknown",
                    )
                    dglab_devices.append(device_info)
                    logger.info(
                        f"发现 DG-LAB V3 设备: {device_info['name']} "
                        f"({device_info['address']}), RSSI: {device_info['rssi']}"
                    )

            if not dglab_devices:
                logger.warning("未发现任何 DG-LAB V3 设备")
            else:
                logger.info(f"扫描完成，共发现 {len(dglab_devices)} 个设备")

            dglab_devices.sort(key=lambda d: d['rssi'], reverse=True)
            return dglab_devices

        except BluetoothUnavailableError:
            raise
        except Exception as e:
            logger.error(f"扫描设备失败: {e}")
            return []

    async def connect_device(self, device: Optional[DeviceInfo] = None, timeout: float = 20.0) -> bool:
        """连接到 DG-LAB V3 设备；device 为 None 时自动扫描并连接信号最强的设备"""
        try:
            if self.is_connecting:
                return False

            if self.is_connected:
                await self.disconnect_device()

            self._is_connecting = True

            if self._on_connecting:
                await self._on_connecting()

            target_device = device
            if target_device is None:
                logger.info("未指定设备，开始自动扫描...")
                devices = await self.scan_devices()
                if not devices:
                    logger.error("未找到可连接的 DG-LAB V3 设备")
                    return False
                target_device = devices[0]

            logger.info(f"尝试连接设备: {target_device['name']} ({target_device['address']})")

            BleakClient, _, _ = _require_bleak()
            self._client = BleakClient(
                target_device['address'],
                timeout=timeout,
                disconnected_callback=self._on_disconnect_callback,
            )
            await self._client.connect()

            # 等待服务发现完成
            await asyncio.sleep(1.0)

            if not await self._validate_device_services():
                logger.error("设备服务验证失败")
                await self._cleanup_connection()
                return False

            if not await self._cache_characteristics():
                logger.error("缓存 GATT 特性失败")
                await self._cleanup_connection()
                return False

            if not await self._setup_notifications():
                logger.error("设置通知失败")
                await self._cleanup_connection()
                return False

            self._is_connected = True
            self._current_device = target_device
            self._device_state['is_connected'] = True

            await self._start_services()

            if self._on_connected:
                await self._on_connected()

            self._connected_event.set()

            logger.info(f"成功连接到设备: {target_device['name']} ({target_device['address']})")
            return True

        except Exception as e:
            logger.error(f"连接设备失败: {e}")
            await self._cleanup_connection()
            return False
        finally:
            self._is_connecting = False

    async def disconnect_device(self) -> bool:
        """断开设备连接"""
        try:
            if self._is_disconnecting:
                return False

            if not self._is_connected:
                return True

            logger.info("正在断开设备连接...")
            self._is_disconnecting = True

            await self._stop_services()

            if self._client and self._client.is_connected:
                await self._client.disconnect()

            if self._on_disconnected:
                await self._on_disconnected()

            await self._cleanup_connection()
            logger.info("设备连接已断开")
            return True

        except Exception as e:
            logger.error(f"断开连接失败: {e}")
            await self._cleanup_connection()
            return False
        finally:
            self._is_disconnecting = False

    async def set_device_params(
        self,
        strength_limit_a: int = 200,
        strength_limit_b: int = 200,
        freq_balance_a: int = 100,
        freq_balance_b: int = 100,
        strength_balance_a: int = 100,
        strength_balance_b: int = 100,
    ) -> bool:
        """设置设备参数（每次重连后必须调用，否则软上限不生效）"""
        try:
            if not self.is_connected:
                logger.error("设备未连接，无法设置设备参数")
                return False

            bf_data = self._protocol.build_bf_command(
                strength_limit_a,
                strength_limit_b,
                freq_balance_a,
                freq_balance_b,
                strength_balance_a,
                strength_balance_b,
            )

            if bf_data is None:
                logger.error("BF 指令参数验证失败")
                return False

            if not await self._send_data(bf_data):
                logger.error("发送 BF 指令失败")
                return False

            self._device_state['channel_a']['strength_limit'] = strength_limit_a
            self._device_state['channel_b']['strength_limit'] = strength_limit_b
            self._device_state['channel_a']['frequency_balance'] = freq_balance_a
            self._device_state['channel_b']['frequency_balance'] = freq_balance_b
            self._device_state['channel_a']['strength_balance'] = strength_balance_a
            self._device_state['channel_b']['strength_balance'] = strength_balance_b

            logger.info(
                "设备参数初始化成功: "
                f"A 上限={strength_limit_a}, B 上限={strength_limit_b}, "
                f"A 频率平衡={freq_balance_a}, B 频率平衡={freq_balance_b}, "
                f"A 强度平衡={strength_balance_a}, B 强度平衡={strength_balance_b}"
            )
            return True

        except Exception as e:
            logger.error(f"设备参数设置失败: {e}")
            return False

    async def set_strength_absolute(self, channel: Channel, strength: int) -> bool:
        """排队一次绝对强度变更，由 100ms 发送循环下发"""
        if not self.is_connected:
            logger.warning("设备未连接，无法设置强度")
            return False

        if not self._protocol.validate_strength(strength):
            logger.error(f"强度值超出范围: {strength}")
            return False

        self._check_timeout()

        current_strength = self._get_current_strength(channel)
        self._accumulated_changes[channel] = strength - current_strength
        return True

    async def set_strength_relative(self, channel: Channel, delta: int) -> bool:
        if not self.is_connected:
            logger.warning("设备未连接，无法调整强度")
            return False

        self._check_timeout()

        current_strength = self._get_current_strength(channel)
        new_strength = current_strength + self._accumulated_changes[channel] + delta

        if not self._protocol.validate_strength(new_strength):
            logger.error(f"累积后强度值超出范围: {new_strength}")
            return False

        self._accumulated_changes[channel] += delta
        return True

    async def reset_strength(self, channel: Channel) -> bool:
        return await self.set_strength_absolute(channel, 0)

    async def set_strength(
        self, channel: Channel, operation_type: BluetoothStrengthOperationType, value: int
    ) -> bool:
        if operation_type == BluetoothStrengthOperationType.SET_TO:
            return await self.set_strength_absolute(channel, value)
        if operation_type == BluetoothStrengthOperationType.INCREASE:
            return await self.set_strength_relative(channel, value)
        if operation_type == BluetoothStrengthOperationType.DECREASE:
            return await self.set_strength_relative(channel, -value)
        return False

    async def query_battery_level(self) -> Optional[int]:
        """读取电量特性，返回 0-100 的百分比，失败返回 None"""
        try:
            if not self.is_connected:
                logger.warning("设备未连接，无法查询电量")
                return None

            if not self._battery_characteristic or not self._client:
                logger.warning("电量特性不可用，无法查询电量")
                return None

            battery_data = await self._client.read_gatt_char(self._battery_characteristic)
            if not battery_data:
                logger.warning("读取电量数据为空")
                return None

            battery_level = int.from_bytes(battery_data, byteorder='little')
            if not (0 <= battery_level <= 100):
                logger.warning(f"读取到异常电量值: {battery_level}%")
                return None

            self._device_state['battery_level'] = battery_level

            if self._on_battery_changed:
                await self._on_battery_changed(battery_level)

            return battery_level

        except Exception as e:
            logger.error(f"手动查询电量失败: {e}")
            return None

    # ============ 波形数据 ============

    async def set_pulse_data(self, channel: Channel, pulses: List[PulseOperation]) -> None:
        """设置通道循环波形数据（频率/强度自动钳制到协议范围）"""
        if not self.is_connected:
            logger.warning("设备未连接，无法设置波形数据")
            return

        clamped_pulses = [self._clamp_pulse(pulse) for pulse in pulses]
        self._channel_handler.set_pulse_data(channel, clamped_pulses)
        self._is_paused = False
        self._last_frame_finished = False

    async def clear_frame_data(self, channel: Channel) -> None:
        """清空指定通道波形；另一通道继续按原进度播放"""
        self._channel_handler.clear_frame_data(channel)

    def clear_frames(self) -> None:
        self._channel_handler.clear_all_frames()

    def pause_frames(self) -> None:
        self._is_paused = True

    def resume_frames(self) -> None:
        self._is_paused = False

    def get_frames_position(self) -> int:
        return self._channel_handler.get_frame_position()

    def set_frames_position(self, position: int) -> None:
        self._channel_handler.set_frame_position(position)
        if self._on_progress_changed:
            self._on_progress_changed()

    def get_current_pulse_data(self, channel: Channel) -> Optional[PulseOperation]:
        return self._channel_handler.get_current_pulse_data(channel)

    def get_current_strength(self, channel: Channel) -> int:
        return self._get_current_strength(channel)

    @property
    def channel_handler(self) -> BluetoothChannelStateHandler:
        return self._channel_handler

    def has_any_frame_data(self) -> bool:
        return self._channel_handler.has_any_frame_data()

    def prepare_bluetooth_data(
        self,
    ) -> Tuple[Optional[PulseOperation], Optional[PulseOperation]]:
        return self._channel_handler.prepare_bluetooth_command_data()

    # ============ 内部实现 ============

    def _clamp_pulse(self, pulse: PulseOperation) -> PulseOperation:
        freq = pulse[0]
        strength = pulse[1]
        clamped_freq: WaveformFrequencyOperation = (
            self._protocol.clamp_pulse_frequency(freq[0]),
            self._protocol.clamp_pulse_frequency(freq[1]),
            self._protocol.clamp_pulse_frequency(freq[2]),
            self._protocol.clamp_pulse_frequency(freq[3]),
        )
        clamped_strength: WaveformStrengthOperation = (
            self._protocol.clamp_pulse_strength(strength[0]),
            self._protocol.clamp_pulse_strength(strength[1]),
            self._protocol.clamp_pulse_strength(strength[2]),
            self._protocol.clamp_pulse_strength(strength[3]),
        )
        return (clamped_freq, clamped_strength)

    def _create_device_state(self) -> DeviceState:
        return {
            'channel_a': {
                'strength': 0,
                'strength_limit': ProtocolConstants.DEFAULT_STRENGTH_LIMIT,
                'frequency_balance': ProtocolConstants.DEFAULT_FREQUENCY_BALANCE,
                'strength_balance': ProtocolConstants.DEFAULT_STRENGTH_BALANCE,
            },
            'channel_b': {
                'strength': 0,
                'strength_limit': ProtocolConstants.DEFAULT_STRENGTH_LIMIT,
                'frequency_balance': ProtocolConstants.DEFAULT_FREQUENCY_BALANCE,
                'strength_balance': ProtocolConstants.DEFAULT_STRENGTH_BALANCE,
            },
            'is_connected': False,
            'battery_level': 0,
        }

    def _create_device_info(self, address: str, rssi: int, name: str) -> DeviceInfo:
        return {'address': address, 'rssi': rssi, 'name': name}

    def _get_current_strength(self, channel: Channel) -> int:
        if channel == Channel.A:
            return self._device_state['channel_a']['strength']
        return self._device_state['channel_b']['strength']

    async def _send_data(self, data: bytes) -> bool:
        try:
            if not self.is_connected or not self._write_characteristic:
                logger.error("设备未连接或写入特性不可用")
                return False

            if self._client:
                await self._client.write_gatt_char(self._write_characteristic, data)
            return True

        except Exception as e:
            logger.error(f"发送数据失败: {e}")
            return False

    async def _validate_device_services(self) -> bool:
        try:
            if not self._client:
                return False

            service_uuids = [service.uuid for service in self._client.services]
            if (
                BluetoothUUIDs.SERVICE_WRITE not in service_uuids
                or BluetoothUUIDs.SERVICE_NOTIFY not in service_uuids
            ):
                logger.error("设备缺少必需的服务")
                return False
            return True

        except Exception as e:
            logger.error(f"验证设备服务失败: {e}")
            return False

    async def _cache_characteristics(self) -> bool:
        try:
            if not self._client:
                return False

            for service in self._client.services:
                for char in service.characteristics:
                    if char.uuid == BluetoothUUIDs.CHARACTERISTIC_WRITE:
                        self._write_characteristic = char
                    elif char.uuid == BluetoothUUIDs.CHARACTERISTIC_NOTIFY:
                        self._notify_characteristic = char
                    elif char.uuid == BluetoothUUIDs.CHARACTERISTIC_BATTERY:
                        self._battery_characteristic = char

            if not self._write_characteristic:
                logger.error("未找到写入特性")
                return False

            if not self._notify_characteristic:
                logger.error("未找到通知特性")
                return False

            return True

        except Exception as e:
            logger.error(f"缓存特性失败: {e}")
            return False

    async def _setup_notifications(self) -> bool:
        try:
            if not self._notify_characteristic:
                logger.error("通知特性不可用")
                return False

            if self._client:
                await self._client.start_notify(
                    self._notify_characteristic, self._on_notification_received
                )
            return True

        except Exception as e:
            logger.error(f"设置通知失败: {e}")
            return False

    async def _on_notification_received(self, sender, data: bytearray) -> None:
        try:
            if len(data) >= 4 and data[0] == 0xB1:
                await self._handle_b1_response(bytes(data))

            if self._on_notification:
                await self._on_notification(bytes(data))

        except Exception as e:
            logger.error(f"处理通知失败: {e}")

    async def _handle_b1_response(self, data: bytes) -> None:
        try:
            response: Optional[B1Response] = self._protocol.parse_b1_response(data)
            if not response:
                return

            self._device_state['channel_a']['strength'] = response['strength_a']
            self._device_state['channel_b']['strength'] = response['strength_b']

            logger.debug(
                f"收到 B1 回应: 序列号={response['sequence_no']}, "
                f"强度A={response['strength_a']}, B={response['strength_b']}"
            )

            if response['sequence_no'] > 0 and response['sequence_no'] == self._pending_sequence_no:
                self._input_allowed = True
                self._pending_sequence_no = 0
            elif response['sequence_no'] > 0:
                logger.warning(
                    f"B1 序列号不匹配: 期望={self._pending_sequence_no}, "
                    f"实际={response['sequence_no']}"
                )

            if self._on_strength_changed:
                await self._on_strength_changed(
                    {Channel.A: response['strength_a'], Channel.B: response['strength_b']}
                )

        except Exception as e:
            logger.error(f"处理 B1 回应失败: {e}")

    async def _start_services(self) -> None:
        if self._is_running:
            return

        self._is_running = True
        self._data_send_task = asyncio.create_task(self._data_send_loop())
        self._battery_polling_task = asyncio.create_task(self._battery_polling_loop())
        logger.debug("控制器服务已启动")

    async def _stop_services(self) -> None:
        if not self._is_running:
            return

        self._is_running = False

        for attr in ('_data_send_task', '_battery_polling_task'):
            task = getattr(self, attr)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
                setattr(self, attr, None)

        logger.debug("控制器服务已停止")

    async def _data_send_loop(self) -> None:
        """每 100ms 发送一条 B0 指令；断线时等待重连事件"""
        try:
            next_time = time.time()
            while self._is_running:
                if not self.is_connected:
                    # 关键修正：等待事件前不清空，避免断线后永远等待已置位的事件
                    try:
                        await asyncio.wait_for(self._connected_event.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    self._pulse_buffer_count = 0
                    next_time = time.time()
                    continue

                if not self._is_paused:
                    if self._pulse_buffer_count < self._pulse_buffer_min:
                        for _ in range(self._pulse_buffer_max - self._pulse_buffer_count):
                            await self._process_and_send_b0_command()
                            self._pulse_buffer_count += 1

                    if self._pulse_buffer_count > 0:
                        self._pulse_buffer_count -= 1

                    self._channel_handler.advance_logical_frame()

                    current_finished = self._channel_handler.is_frame_sequence_finished()

                    if not self._last_frame_finished and current_finished:
                        if self._current_playback_mode == PlaybackMode.ONCE:
                            logger.info("帧序列播放已完成（单次模式）")
                            self._notify_frames_event(FramesEventType.COMPLETED)
                            self._channel_handler.clear_all_frames()
                        elif self._current_playback_mode == PlaybackMode.LOOP:
                            logger.info("帧序列播放完成，开始新循环")
                            self._notify_frames_event(FramesEventType.LOOPED)
                            self._channel_handler.reset_frame_progress()

                    self._last_frame_finished = current_finished

                    if self._on_progress_changed:
                        self._on_progress_changed()

                self._notify_data_sync()

                next_time += (0.1 - 0.001)  # 时间补偿，减少累积误差
                sleep_time = max(0, next_time - time.time())
                await asyncio.sleep(sleep_time)

        except asyncio.CancelledError:
            logger.debug("波形发送任务被取消")
        except Exception as e:
            logger.error(f"数据发送循环错误: {e}")

    def _next_frame_pair(self) -> Tuple[BluetoothFrame, BluetoothFrame]:
        """一次性推进统一缓冲区，返回 (A, B) 两通道本帧数据。

        注意：每条 B0 只能推进一次缓冲区，否则 A/B 会拿到不同帧
        （早期移植版本按通道各自推进，导致波形跳帧）。
        """
        frame_data = self._channel_handler.advance_buffer_for_send()
        return frame_data[Channel.A], frame_data[Channel.B]

    async def _process_and_send_b0_command(self) -> None:
        """处理并发送 B0 指令（含强度变更逻辑）"""
        try:
            self._check_timeout()

            frame_a, frame_b = self._next_frame_pair()
            pulse_freq_a, pulse_strength_a = frame_a.pulse_operation
            pulse_freq_b, pulse_strength_b = frame_b.pulse_operation
            target_strength_a = frame_a.target_strength
            target_strength_b = frame_b.target_strength

            if target_strength_a is not None:
                await self.set_strength_absolute(Channel.A, target_strength_a)
            if target_strength_b is not None:
                await self.set_strength_absolute(Channel.B, target_strength_b)

            has_strength_changes = any(self._accumulated_changes.values())

            if has_strength_changes and self._input_allowed:
                sequence_no = self._next_sequence_no()
                self._pending_sequence_no = sequence_no
                self._input_allowed = False
                self._request_time = time.time()

                method_a = (
                    StrengthParsingMethod.INCREASE
                    if self._accumulated_changes[Channel.A] > 0
                    else StrengthParsingMethod.DECREASE
                    if self._accumulated_changes[Channel.A] < 0
                    else StrengthParsingMethod.NO_CHANGE
                )
                method_b = (
                    StrengthParsingMethod.INCREASE
                    if self._accumulated_changes[Channel.B] > 0
                    else StrengthParsingMethod.DECREASE
                    if self._accumulated_changes[Channel.B] < 0
                    else StrengthParsingMethod.NO_CHANGE
                )
                strength_parsing_method = self._protocol.build_strength_parsing_method(method_a, method_b)

                strength_a = abs(self._accumulated_changes[Channel.A])
                strength_b = abs(self._accumulated_changes[Channel.B])

                current_strength_a = self._get_current_strength(Channel.A)
                current_strength_b = self._get_current_strength(Channel.B)

                final_strength_a = current_strength_a + self._accumulated_changes[Channel.A]
                final_strength_b = current_strength_b + self._accumulated_changes[Channel.B]

                # 提前更新本地强度，等 B1 回来再校准，避免后续 set_strength_* 使用过期值
                self._device_state['channel_a']['strength'] = final_strength_a
                self._device_state['channel_b']['strength'] = final_strength_b

                logger.debug(
                    f"发送强度变更: 序列号={sequence_no}, "
                    f"A={final_strength_a}({current_strength_a}{self._accumulated_changes[Channel.A]:+d}) "
                    f"B={final_strength_b}({current_strength_b}{self._accumulated_changes[Channel.B]:+d})"
                )

                self._accumulated_changes = {Channel.A: 0, Channel.B: 0}

            else:
                sequence_no = 0
                strength_parsing_method = self._protocol.build_strength_parsing_method(
                    StrengthParsingMethod.NO_CHANGE, StrengthParsingMethod.NO_CHANGE
                )
                strength_a = 0
                strength_b = 0

            b0_data = self._protocol.build_b0_command(
                sequence_no=sequence_no,
                strength_parsing_method=strength_parsing_method,
                strength_a=strength_a,
                strength_b=strength_b,
                pulse_freq_a=pulse_freq_a,
                pulse_strength_a=pulse_strength_a,
                pulse_freq_b=pulse_freq_b,
                pulse_strength_b=pulse_strength_b,
            )

            if b0_data is not None:
                await self._send_data(b0_data)
            else:
                logger.error("B0 指令参数验证失败，跳过发送")

        except Exception as e:
            logger.error(f"处理 B0 指令失败: {e}")

    def _notify_data_sync(self) -> None:
        if self._on_data_sync:
            self._on_data_sync()

    def _notify_frames_event(self, event_type: FramesEventType) -> None:
        if self._on_frames_event:
            try:
                self._on_frames_event(event_type)
            except Exception as e:
                logger.error(f"Frames event callback failed: {e}")

    def _notify_playback_mode_changed(self, old_mode: PlaybackMode, new_mode: PlaybackMode) -> None:
        if self._on_playback_mode_changed:
            try:
                self._on_playback_mode_changed(old_mode, new_mode)
            except Exception as e:
                logger.error(f"Playback mode changed callback failed: {e}")

    async def _battery_polling_loop(self) -> None:
        while self._is_running:
            try:
                if not self.is_connected:
                    try:
                        await asyncio.wait_for(self._connected_event.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    continue

                await self.query_battery_level()
                await asyncio.sleep(self._battery_polling_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"电量轮询错误: {e}")
                await asyncio.sleep(5.0)

    async def _cleanup_connection(self) -> None:
        self._is_connected = False
        self._is_connecting = False
        self._current_device = None
        self._device_state['is_connected'] = False
        self._write_characteristic = None
        self._notify_characteristic = None
        self._battery_characteristic = None

        self._input_allowed = True
        self._accumulated_changes = {Channel.A: 0, Channel.B: 0}
        self._pending_sequence_no = 0
        self._request_time = 0.0
        self._sequence_no = 0

        self._connected_event.clear()
        self._client = None

    def _on_disconnect_callback(self, client) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("断开回调触发时没有运行中的事件循环")
            return
        loop.create_task(self._on_disconnected_async())

    async def _on_disconnected_async(self) -> None:
        logger.info("设备连接已断开")
        was_disconnecting = self._is_disconnecting
        await self._cleanup_connection()

        if not was_disconnecting and self._on_connection_lost:
            await self._on_connection_lost()
