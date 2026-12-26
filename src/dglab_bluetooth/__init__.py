"""DG-LAB V3 蓝牙直连模块（移植自 MofuNadenade/DG-LAB-VRCOSC）。

对外只暴露协议层、通道状态处理、控制器和 pydglab 兼容客户端。
"""

from .channel_state import BluetoothChannelStateHandler
from .client import BluetoothDGClient
from .client_v2 import BluetoothDGClientV2
from .controller import BluetoothController, BluetoothUnavailableError, bleak_available
from .models import (
    B0Command,
    B1Response,
    BFCommand,
    BluetoothFrame,
    BluetoothStrengthOperationType,
    BluetoothUUIDs,
    Channel,
    DeviceInfo,
    DeviceState,
    FramesEventType,
    PlaybackMode,
    ProtocolConstants,
    PulseOperation,
    StrengthParsingMethod,
)
from .protocol import BluetoothProtocol

__all__ = [
    'BluetoothChannelStateHandler',
    'BluetoothDGClient',
    'BluetoothDGClientV2',
    'BluetoothController',
    'BluetoothUnavailableError',
    'bleak_available',
    'BluetoothProtocol',
    'BluetoothFrame',
    'BluetoothStrengthOperationType',
    'BluetoothUUIDs',
    'Channel',
    'DeviceInfo',
    'DeviceState',
    'FramesEventType',
    'PlaybackMode',
    'ProtocolConstants',
    'PulseOperation',
    'StrengthParsingMethod',
    'B0Command',
    'B1Response',
    'BFCommand',
]
