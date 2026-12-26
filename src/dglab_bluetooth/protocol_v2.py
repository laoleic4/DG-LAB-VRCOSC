"""DG-LAB V2（脉冲主机 2.0 / D-LAB ESTIM01）纯蓝牙协议层。

参考 DG-LAB V2 官方开源 BLE GATT 规范：
- 广播名称前缀: D-LAB ESTIM01
- 基础 UUID: 955Axxxx-0FE2-F5AA-A094-84B8D4F3E8AD
- 电量服务 0x180A / 特征值 0x1500: 1 字节无符号整数 (0-100)
- 控制服务 0x180B:
  - 0x1504 (PWM_AB2): 3 字节小端，[23:22] 保留，[21:11] A 通道强度(0-2047)，[10:0] B 通道强度(0-2047)
  - 0x1506 (PWM_A34): 3 字节小端，A 通道波形 [23:20] 保留，[19:15] Z(0-31)，[14:5] Y(0-1023)，[4:0] X(0-31)
  - 0x1505 (PWM_B34): 3 字节小端，B 通道波形（结构同 PWM_A34）

所有函数均为纯数据转换，不依赖 bleak 或事件循环，便于单元测试。
"""

from __future__ import annotations

import math
from typing import Tuple

from .models import PulseOperation


class V2UUIDs:
    """DG-LAB V2 官方 GATT UUID 常量"""

    DEVICE_NAME_PREFIX = "D-LAB ESTIM"
    SERVICE_BATTERY = "955a180a-0fe2-f5aa-a094-84b8d4f3e8ad"
    CHAR_BATTERY = "955a1500-0fe2-f5aa-a094-84b8d4f3e8ad"

    SERVICE_CONTROL = "955a180b-0fe2-f5aa-a094-84b8d4f3e8ad"
    CHAR_STRENGTH = "955a1504-0fe2-f5aa-a094-84b8d4f3e8ad"  # PWM_AB2 (Read/Write/Notify)
    CHAR_WAVE_B = "955a1505-0fe2-f5aa-a094-84b8d4f3e8ad"    # PWM_B34 (Read/Write)
    CHAR_WAVE_A = "955a1506-0fe2-f5aa-a094-84b8d4f3e8ad"    # PWM_A34 (Read/Write)


# V2 逻辑强度 (0-200) 与底层 11-bit 数值 (0-2047) 的换算步进：
# 官方 V2 App 每 1 档对应底层 7（200 档 = 1400 <= 2047），安全且手感一致。
V2_STRENGTH_STEP = 7
V2_MAX_LOGICAL_STRENGTH = 200
V2_MAX_RAW_STRENGTH = 2047


def is_v2_device_name(name: str) -> bool:
    """判断蓝牙广播名称是否为 DG-LAB V2 主机"""
    if not name:
        return False
    return name.upper().startswith(V2UUIDs.DEVICE_NAME_PREFIX)


def strength_to_v2_raw(strength: int) -> int:
    """将逻辑强度 (0-200) 转换为 V2 底层 11-bit 数值 (0-2047)"""
    clamped = max(0, min(int(strength), V2_MAX_LOGICAL_STRENGTH))
    return min(V2_MAX_RAW_STRENGTH, clamped * V2_STRENGTH_STEP)


def v2_raw_to_strength(raw: int) -> int:
    """将 V2 底层 11-bit 数值 (0-2047) 换算回逻辑强度 (0-200)"""
    clamped = max(0, min(int(raw), V2_MAX_RAW_STRENGTH))
    return min(V2_MAX_LOGICAL_STRENGTH, int(round(clamped / V2_STRENGTH_STEP)))


def encode_v2_strength_raw(a_raw: int, b_raw: int) -> bytes:
    """编码 3 字节小端 PWM_AB2 载荷（输入为底层 0-2047）"""
    a = max(0, min(int(a_raw), V2_MAX_RAW_STRENGTH)) & 0x7FF
    b = max(0, min(int(b_raw), V2_MAX_RAW_STRENGTH)) & 0x7FF
    combined = (a << 11) | b
    return combined.to_bytes(3, byteorder="little")


def decode_v2_strength_raw(data: bytes) -> Tuple[int, int]:
    """解码 3 字节小端 PWM_AB2 载荷，返回 (a_raw, b_raw)"""
    if len(data) != 3:
        raise ValueError(f"V2 强度数据包长度必须为 3 字节，实际: {len(data)}")
    combined = int.from_bytes(data, byteorder="little")
    b_raw = combined & 0x7FF
    a_raw = (combined >> 11) & 0x7FF
    return a_raw, b_raw


def encode_v2_strength(a_strength: int, b_strength: int) -> bytes:
    """编码逻辑强度 (0-200) 为 V2 PWM_AB2 3 字节小端载荷"""
    return encode_v2_strength_raw(
        strength_to_v2_raw(a_strength),
        strength_to_v2_raw(b_strength),
    )


def decode_v2_strength(data: bytes) -> Tuple[int, int]:
    """解码 V2 PWM_AB2 载荷为逻辑强度 (a_strength, b_strength)"""
    a_raw, b_raw = decode_v2_strength_raw(data)
    return v2_raw_to_strength(a_raw), v2_raw_to_strength(b_raw)


def encode_v2_wave(x: int, y: int, z: int) -> bytes:
    """编码 V2 波形三元组 (X: 0-31, Y: 0-1023, Z: 0-31) 为 3 字节小端载荷"""
    sx = max(0, min(int(x), 31)) & 0x1F
    sy = max(0, min(int(y), 1023)) & 0x3FF
    sz = max(0, min(int(z), 31)) & 0x1F
    combined = (sz << 15) | (sy << 5) | sx
    return combined.to_bytes(3, byteorder="little")


def decode_v2_wave(data: bytes) -> Tuple[int, int, int]:
    """解码 3 字节小端 V2 波形载荷，返回 (x, y, z)"""
    if len(data) != 3:
        raise ValueError(f"V2 波形数据包长度必须为 3 字节，实际: {len(data)}")
    combined = int.from_bytes(data, byteorder="little")
    x = combined & 0x1F
    y = (combined >> 5) & 0x3FF
    z = (combined >> 15) & 0x1F
    return x, y, z


def _v3_freq_to_period_ms(freq_value: float) -> float:
    """将 V3 协议频率参数 (10-240) 转换为真实脉冲周期 (ms)"""
    f = max(10.0, min(240.0, float(freq_value)))
    if f <= 100.0:
        return f
    if f <= 200.0:
        return (f - 100.0) * 5.0 + 100.0
    return (f - 200.0) * 10.0 + 600.0


def v3_pulse_to_v2_xyz(pulse: PulseOperation) -> Tuple[int, int, int]:
    """
    将单帧 V3 PulseOperation ((f1..f4), (s1..s4)) 换算为 V2 (X, Y, Z) 波形三元组。
    静音帧（强度全为 0）返回 (0, 0, 0)。
    """
    freqs, strengths = pulse
    avg_strength = sum(strengths) / len(strengths) if strengths else 0.0
    if avg_strength <= 0:
        return (0, 0, 0)

    valid_freqs = [f for f in freqs if f > 0]
    avg_freq = (sum(valid_freqs) / len(valid_freqs)) if valid_freqs else 10.0
    period_ms = _v3_freq_to_period_ms(avg_freq)

    # 社区标准换算：X 为连续脉冲数(1-31)，Y 为脉冲间隔(0-1023)，Z 为脉宽(1-20 安全上限)
    x = max(1, min(31, int(round(math.sqrt(period_ms / 1000.0) * 15.0))))
    y = max(0, min(1023, int(round(period_ms - x))))
    z = max(1, min(20, int(round(avg_strength * 20.0 / 100.0))))
    return (x, y, z)
