"""DG-LAB V3 蓝牙协议数据模型（移植自 MofuNadenade/DG-LAB-VRCOSC）。

只保留协议层需要的类型定义，去掉了原工程对 recording / models 模块的依赖，
以便在 ccvrc 版本中独立使用。
"""

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import List, Optional, Protocol, Tuple, TypedDict, Awaitable

# 基础类型定义
WaveformFrequency = int
"""波形频率，范围在 [10, 240]"""

WaveformStrength = int
"""波形强度，范围在 [0, 100]"""

WaveformFrequencyOperation = Tuple[int, int, int, int]
"""波形频率操作数据（4 组，每组 25ms）"""

WaveformStrengthOperation = Tuple[int, int, int, int]
"""波形强度操作数据（4 组，每组 25ms）"""

PulseOperation = Tuple[WaveformFrequencyOperation, WaveformStrengthOperation]
"""一组 100ms 的波形操作数据"""


class PlaybackMode(Enum):
    """播放模式"""

    ONCE = "once"  # 播放一次后停止
    LOOP = "loop"  # 循环播放


class FramesEventType(Enum):
    """帧事件类型"""

    COMPLETED = "completed"  # 单次播放完成
    LOOPED = "looped"  # 循环播放重新开始


class ConnectionStateCallback(Protocol):
    """连接状态回调协议"""

    def __call__(self) -> Awaitable[None]: ...


class DataSyncCallback(Protocol):
    """数据同步回调协议"""

    def __call__(self) -> None: ...


class ProgressChangedCallback(Protocol):
    """进度变化回调协议"""

    def __call__(self) -> None: ...


class FramesEventCallback(Protocol):
    """帧事件回调协议"""

    def __call__(self, event_type: FramesEventType) -> None: ...


class PlaybackModeChangedCallback(Protocol):
    """播放模式变更回调协议"""

    def __call__(self, old_mode: PlaybackMode, new_mode: PlaybackMode) -> None: ...


@dataclass
class BluetoothFrame:
    """Bluetooth 内部帧数据，包含脉冲操作和强度信息"""

    pulse_operation: PulseOperation
    target_strength: Optional[int] = None

    def has_strength_change(self) -> bool:
        return self.target_strength is not None


class Channel(Enum):
    """通道枚举"""

    A = "A"
    B = "B"


class StrengthParsingMethod(IntEnum):
    """强度值解读方式"""

    NO_CHANGE = 0b00
    INCREASE = 0b01
    DECREASE = 0b10
    ABSOLUTE = 0b11


class BluetoothStrengthOperationType(IntEnum):
    """蓝牙协议层强度操作类型（与 pydglab_ws.StrengthOperationType 数值一致）"""

    DECREASE = 0
    INCREASE = 1
    SET_TO = 2


class DeviceInfo(TypedDict):
    """设备信息"""

    address: str
    rssi: int
    name: str


class ChannelState(TypedDict):
    """通道状态"""

    strength: int
    strength_limit: int
    frequency_balance: int
    strength_balance: int


class DeviceState(TypedDict):
    """设备状态"""

    channel_a: ChannelState
    channel_b: ChannelState
    is_connected: bool
    battery_level: int


class B0Command(TypedDict):
    """B0 指令数据结构（20 字节）"""

    sequence_no: int
    strength_parsing_method: int
    strength_a: int
    strength_b: int
    pulse_freq_a: WaveformFrequencyOperation
    pulse_strength_a: WaveformStrengthOperation
    pulse_freq_b: WaveformFrequencyOperation
    pulse_strength_b: WaveformStrengthOperation


class BFCommand(TypedDict):
    """BF 指令数据结构（7 字节）"""

    strength_limit_a: int
    strength_limit_b: int
    freq_balance_a: int
    freq_balance_b: int
    strength_balance_a: int
    strength_balance_b: int


class B1Response(TypedDict):
    """B1 回应消息数据结构（4 字节）"""

    sequence_no: int
    strength_a: int
    strength_b: int


class FrequencyConverter:
    """频率转换工具类（10~1000Hz 输入 -> 10~240 协议值）"""

    @staticmethod
    def from_frequency(input_freq: int) -> int:
        if 10 <= input_freq <= 100:
            return input_freq
        if 101 <= input_freq <= 600:
            return (input_freq - 100) // 5 + 100
        if 601 <= input_freq <= 1000:
            return (input_freq - 600) // 10 + 200
        return 10

    @staticmethod
    def to_frequency(protocol_freq: int) -> int:
        if 10 <= protocol_freq <= 100:
            return protocol_freq
        if 101 <= protocol_freq <= 200:
            return (protocol_freq - 100) * 5 + 100
        if 201 <= protocol_freq <= 240:
            return (protocol_freq - 200) * 10 + 600
        return 10


class BluetoothUUIDs:
    """蓝牙 UUID 常量"""

    DEVICE_NAME = "47L121000"
    WIRELESS_SENSOR_NAME = "47L120100"

    SERVICE_WRITE = "0000180c-0000-1000-8000-00805f9b34fb"
    SERVICE_NOTIFY = "0000180c-0000-1000-8000-00805f9b34fb"
    SERVICE_BATTERY = "0000180a-0000-1000-8000-00805f9b34fb"

    CHARACTERISTIC_WRITE = "0000150a-0000-1000-8000-00805f9b34fb"
    CHARACTERISTIC_NOTIFY = "0000150b-0000-1000-8000-00805f9b34fb"
    CHARACTERISTIC_BATTERY = "00001500-0000-1000-8000-00805f9b34fb"


class ProtocolConstants:
    """协议常量"""

    DATA_SEND_INTERVAL = 0.1  # 100ms

    STRENGTH_MIN = 0
    STRENGTH_MAX = 200
    WAVE_FREQUENCY_MIN = 10
    WAVE_FREQUENCY_MAX = 240
    WAVE_STRENGTH_MIN = 0
    WAVE_STRENGTH_MAX = 100
    # 协议规定：波形强度写入 100 以上的任意值（常见写法 101）表示该通道放弃本帧全部 4 组数据，
    # 用于「只想让另一个通道输出波形」的场合。这里保留 101 作为显式哨兵值。
    WAVE_STRENGTH_DISCARD_SENTINEL = 101
    BALANCE_PARAM_MIN = 0
    BALANCE_PARAM_MAX = 255
    SEQUENCE_NO_MIN = 0
    SEQUENCE_NO_MAX = 15

    DEFAULT_STRENGTH_LIMIT = 200
    DEFAULT_FREQUENCY_BALANCE = 100
    DEFAULT_STRENGTH_BALANCE = 100


class BluetoothChannelState:
    """蓝牙通道状态 - 仅存储帧数据"""

    def __init__(self) -> None:
        self._frame_data: List[BluetoothFrame] = []

    def set_pulse_data(self, pulses: List[PulseOperation]) -> None:
        self._frame_data = [BluetoothFrame(pulse, None) for pulse in pulses]

    def clear_frame_data(self) -> None:
        self._frame_data.clear()

    @property
    def frame_data(self) -> List[BluetoothFrame]:
        return self._frame_data

    def get_looped_frame_data(self, index: int) -> Optional[BluetoothFrame]:
        if not self._frame_data:
            return None
        return self._frame_data[index % len(self._frame_data)]
