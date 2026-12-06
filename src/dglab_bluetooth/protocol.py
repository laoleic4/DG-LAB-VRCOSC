"""DG-LAB V3 蓝牙协议层（移植自 MofuNadenade/DG-LAB-VRCOSC）。

纯协议层，只负责 V3 协议的数据处理：
1. B0 指令构建和解析 - 控制通道强度和波形参数
2. BF 指令构建和解析 - 设置强度上限和平衡参数
3. B1 回应解析 - 处理设备状态回应
4. 强度解读方式处理 - A/B 通道解读模式管理
5. 协议数据验证 - 参数范围和格式验证
"""

import logging
import struct
from typing import Optional, Tuple

from .models import (
    B0Command,
    B1Response,
    BFCommand,
    ProtocolConstants,
    StrengthParsingMethod,
    WaveformFrequencyOperation,
    WaveformStrengthOperation,
)

logger = logging.getLogger(__name__)


class BluetoothProtocol:
    """DG-LAB V3 协议处理器（纯协议层，不管理连接状态）"""

    def __init__(self) -> None:
        super().__init__()

    # ============ B0 指令处理 ============

    def build_b0_command(
        self,
        sequence_no: int,
        strength_parsing_method: int,
        strength_a: int,
        strength_b: int,
        pulse_freq_a: WaveformFrequencyOperation,
        pulse_strength_a: WaveformStrengthOperation,
        pulse_freq_b: WaveformFrequencyOperation,
        pulse_strength_b: WaveformStrengthOperation,
    ) -> Optional[bytes]:
        """构建 20 字节 B0 指令，参数校验失败返回 None"""
        if not self._validate_b0_params(
            sequence_no,
            strength_parsing_method,
            strength_a,
            strength_b,
            pulse_freq_a,
            pulse_strength_a,
            pulse_freq_b,
            pulse_strength_b,
        ):
            return None

        command: B0Command = {
            'sequence_no': sequence_no,
            'strength_parsing_method': strength_parsing_method,
            'strength_a': strength_a,
            'strength_b': strength_b,
            'pulse_freq_a': pulse_freq_a,
            'pulse_strength_a': pulse_strength_a,
            'pulse_freq_b': pulse_freq_b,
            'pulse_strength_b': pulse_strength_b,
        }
        return self.b0_command_to_bytes(command)

    def parse_b0_command(self, data: bytes) -> Optional[B0Command]:
        try:
            return self.b0_command_from_bytes(data)
        except Exception:
            return None

    def b0_command_to_bytes(self, command: B0Command) -> bytes:
        seq_and_method = (command['sequence_no'] << 4) | command['strength_parsing_method']
        return struct.pack(
            'BBBB4B4B4B4B',
            0xB0,
            seq_and_method,
            command['strength_a'],
            command['strength_b'],
            *command['pulse_freq_a'],
            *command['pulse_strength_a'],
            *command['pulse_freq_b'],
            *command['pulse_strength_b'],
        )

    def b0_command_from_bytes(self, data: bytes) -> B0Command:
        if len(data) != 20:
            raise ValueError(f"B0 指令数据长度必须为 20 字节，实际: {len(data)}")

        unpacked = struct.unpack('BBBB4B4B4B4B', data)
        seq_and_method = unpacked[1]
        return {
            'sequence_no': (seq_and_method >> 4) & 0x0F,
            'strength_parsing_method': seq_and_method & 0x0F,
            'strength_a': unpacked[2],
            'strength_b': unpacked[3],
            'pulse_freq_a': tuple(unpacked[4:8]),
            'pulse_strength_a': tuple(unpacked[8:12]),
            'pulse_freq_b': tuple(unpacked[12:16]),
            'pulse_strength_b': tuple(unpacked[16:20]),
        }

    # ============ BF 指令处理 ============

    def build_bf_command(
        self,
        strength_limit_a: int,
        strength_limit_b: int,
        freq_balance_a: int,
        freq_balance_b: int,
        strength_balance_a: int,
        strength_balance_b: int,
    ) -> Optional[bytes]:
        """构建 7 字节 BF 指令（强度软上限 + 平衡参数），失败返回 None"""
        if not self._validate_bf_params(
            strength_limit_a,
            strength_limit_b,
            freq_balance_a,
            freq_balance_b,
            strength_balance_a,
            strength_balance_b,
        ):
            return None

        command: BFCommand = {
            'strength_limit_a': strength_limit_a,
            'strength_limit_b': strength_limit_b,
            'freq_balance_a': freq_balance_a,
            'freq_balance_b': freq_balance_b,
            'strength_balance_a': strength_balance_a,
            'strength_balance_b': strength_balance_b,
        }
        return self.bf_command_to_bytes(command)

    def parse_bf_command(self, data: bytes) -> Optional[BFCommand]:
        try:
            return self.bf_command_from_bytes(data)
        except Exception:
            return None

    def bf_command_to_bytes(self, command: BFCommand) -> bytes:
        return struct.pack(
            'BBBBBBB',
            0xBF,
            command['strength_limit_a'],
            command['strength_limit_b'],
            command['freq_balance_a'],
            command['freq_balance_b'],
            command['strength_balance_a'],
            command['strength_balance_b'],
        )

    def bf_command_from_bytes(self, data: bytes) -> BFCommand:
        if len(data) != 7:
            raise ValueError(f"BF 指令数据长度必须为 7 字节，实际: {len(data)}")

        unpacked = struct.unpack('BBBBBBB', data)
        return {
            'strength_limit_a': unpacked[1],
            'strength_limit_b': unpacked[2],
            'freq_balance_a': unpacked[3],
            'freq_balance_b': unpacked[4],
            'strength_balance_a': unpacked[5],
            'strength_balance_b': unpacked[6],
        }

    # ============ B1 回应处理 ============

    def parse_b1_response(self, data: bytes) -> Optional[B1Response]:
        try:
            if len(data) < 4 or data[0] != 0xB1:
                return None
            return self.b1_response_from_bytes(data)
        except Exception:
            return None

    def b1_response_from_bytes(self, data: bytes) -> B1Response:
        if len(data) < 4:
            raise ValueError(f"B1 回应数据长度至少为 4 字节，实际: {len(data)}")

        unpacked = struct.unpack('BBBB', data[:4])
        return {
            'sequence_no': unpacked[1],
            'strength_a': unpacked[2],
            'strength_b': unpacked[3],
        }

    # ============ 强度解读方式处理 ============

    def build_strength_parsing_method(
        self, method_a: StrengthParsingMethod, method_b: StrengthParsingMethod
    ) -> int:
        return (int(method_a) << 2) | int(method_b)

    def parse_strength_parsing_method(
        self, method: int
    ) -> Tuple[StrengthParsingMethod, StrengthParsingMethod]:
        method_a = StrengthParsingMethod((method >> 2) & 0x03)
        method_b = StrengthParsingMethod(method & 0x03)
        return method_a, method_b

    # ============ 数据验证 ============

    def validate_strength(self, strength: int) -> bool:
        return ProtocolConstants.STRENGTH_MIN <= strength <= ProtocolConstants.STRENGTH_MAX

    def validate_pulse_frequency(self, frequency: int) -> bool:
        return ProtocolConstants.WAVE_FREQUENCY_MIN <= frequency <= ProtocolConstants.WAVE_FREQUENCY_MAX

    def validate_pulse_strength(self, strength: int) -> bool:
        return ProtocolConstants.WAVE_STRENGTH_MIN <= strength <= ProtocolConstants.WAVE_STRENGTH_MAX

    def clamp_pulse_frequency(self, frequency: int) -> int:
        return max(
            ProtocolConstants.WAVE_FREQUENCY_MIN,
            min(ProtocolConstants.WAVE_FREQUENCY_MAX, frequency),
        )

    def clamp_pulse_strength(self, strength: int) -> int:
        return max(
            ProtocolConstants.WAVE_STRENGTH_MIN,
            min(ProtocolConstants.WAVE_STRENGTH_MAX, strength),
        )

    def validate_sequence_no(self, sequence_no: int) -> bool:
        return ProtocolConstants.SEQUENCE_NO_MIN <= sequence_no <= ProtocolConstants.SEQUENCE_NO_MAX

    def validate_balance_param(self, param: int) -> bool:
        return ProtocolConstants.BALANCE_PARAM_MIN <= param <= ProtocolConstants.BALANCE_PARAM_MAX

    # ============ 内部验证方法 ============

    def _validate_b0_params(
        self,
        sequence_no: int,
        strength_parsing_method: int,
        strength_a: int,
        strength_b: int,
        pulse_freq_a: WaveformFrequencyOperation,
        pulse_strength_a: WaveformStrengthOperation,
        pulse_freq_b: WaveformFrequencyOperation,
        pulse_strength_b: WaveformStrengthOperation,
    ) -> bool:
        if not self.validate_sequence_no(sequence_no):
            return False
        if not (0 <= strength_parsing_method <= 0x0F):
            return False
        if not (self.validate_strength(strength_a) and self.validate_strength(strength_b)):
            return False
        if not self._validate_pulse_frequency(pulse_freq_a, pulse_strength_a):
            return False
        if not self._validate_pulse_frequency(pulse_freq_b, pulse_strength_b):
            return False
        return True

    def _validate_bf_params(
        self,
        strength_limit_a: int,
        strength_limit_b: int,
        freq_balance_a: int,
        freq_balance_b: int,
        strength_balance_a: int,
        strength_balance_b: int,
    ) -> bool:
        if not (self.validate_strength(strength_limit_a) and self.validate_strength(strength_limit_b)):
            return False
        for param in (freq_balance_a, freq_balance_b, strength_balance_a, strength_balance_b):
            if not self.validate_balance_param(param):
                return False
        return True

    def _validate_pulse_frequency(
        self, freq: WaveformFrequencyOperation, strength: WaveformStrengthOperation
    ) -> bool:
        for data in freq:
            if not self.validate_pulse_frequency(data):
                return False
        for data in strength:
            if not self.validate_pulse_strength(data):
                return False
        return True
