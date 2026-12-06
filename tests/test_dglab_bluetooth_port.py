"""移植后的蓝牙模块单元测试：协议编解码、通道状态推进、客户端接口映射。

不依赖 PySide6 / bleak / pydglab_ws，可在最小环境下运行：
    pytest tests/test_dglab_bluetooth_port.py -q
    python tests/test_dglab_bluetooth_port.py
"""
import asyncio
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from dglab_bluetooth import (  # noqa: E402
    BluetoothChannelStateHandler,
    BluetoothProtocol,
    Channel,
    PlaybackMode,
    StrengthParsingMethod,
)
from dglab_bluetooth.client import BluetoothDGClient  # noqa: E402


# ============ 协议层 ============

def test_b0_serialization():
    proto = BluetoothProtocol()
    data = proto.build_b0_command(
        sequence_no=0,
        strength_parsing_method=0b0000,
        strength_a=0,
        strength_b=0,
        pulse_freq_a=(10, 10, 10, 10),
        pulse_strength_a=(0, 10, 20, 30),
        pulse_freq_b=(10, 10, 10, 10),
        pulse_strength_b=(0, 0, 0, 0),
    )
    assert data == bytes.fromhex('B00000000A0A0A0A000A141E0A0A0A0A00000000')


def test_b0_rejects_discard_sentinel():
    """官方文档用 {0,0,0,101} 表示「该通道放弃本帧」，严格校验应拒绝构造。"""
    proto = BluetoothProtocol()
    assert proto.build_b0_command(0, 0, 0, 0, (10, 10, 10, 10), (0, 10, 20, 30),
                                  (0, 0, 0, 0), (0, 0, 0, 101)) is None


def test_b0_parsing():
    proto = BluetoothProtocol()
    frames = bytes.fromhex('B00000000A0A0A0A000A141E0A0A0A0A00000000')
    parsed = proto.parse_b0_command(frames)
    assert parsed['sequence_no'] == 0
    assert parsed['strength_parsing_method'] == 0
    assert parsed['pulse_strength_a'] == (0, 10, 20, 30)
    assert parsed['pulse_freq_b'] == (10, 10, 10, 10)

    doc_hex = bytes.fromhex('B00000000A0A0A0A000A141E0000000000000065')
    assert proto.parse_b0_command(doc_hex)['pulse_strength_b'] == (0, 0, 0, 101)


def test_b0_strength_change_bytes():
    proto = BluetoothProtocol()
    data = proto.build_b0_command(
        sequence_no=1,
        strength_parsing_method=0b0100,
        strength_a=10,
        strength_b=0,
        pulse_freq_a=(40, 60, 80, 100),
        pulse_strength_a=(100, 90, 90, 90),
        pulse_freq_b=(10, 10, 10, 10),
        pulse_strength_b=(0, 0, 0, 0),
    )
    assert data == bytes.fromhex('B0140A00283C5064645A5A5A0A0A0A0A00000000')


def test_b0_rejects_out_of_range_strength():
    proto = BluetoothProtocol()
    assert proto.build_b0_command(0, 0, 0, 0, (10, 10, 10, 10), (0, 0, 0, 101),
                                  (10, 10, 10, 10), (0, 0, 0, 0)) is None


def test_bf_command_roundtrip():
    proto = BluetoothProtocol()
    bf = proto.build_bf_command(150, 30, 100, 100, 100, 100)
    assert bf == bytes([0xBF, 150, 30, 100, 100, 100, 100])
    assert proto.parse_bf_command(bf)['strength_limit_b'] == 30


def test_b1_response():
    proto = BluetoothProtocol()
    assert proto.parse_b1_response(bytes([0xB1, 1, 25, 3])) == {
        'sequence_no': 1, 'strength_a': 25, 'strength_b': 3
    }
    assert proto.parse_b1_response(bytes([0xB0, 1, 2, 3])) is None


def test_strength_parsing_method_bits():
    """A 通道占高两位，B 通道占低两位。"""
    proto = BluetoothProtocol()
    method = proto.build_strength_parsing_method(
        StrengthParsingMethod.DECREASE, StrengthParsingMethod.INCREASE
    )
    assert method == 0b1001
    assert proto.parse_strength_parsing_method(0b1101) == (
        StrengthParsingMethod.ABSOLUTE, StrengthParsingMethod.INCREASE
    )


# ============ 通道状态处理器 ============

def test_channel_handler_once_mode():
    handler = BluetoothChannelStateHandler()
    pulses_a = [((10, 10, 10, 10), (i, i, i, i)) for i in range(3)]
    pulses_b = [((10, 10, 10, 10), (100, 100, 100, 100))]

    handler.set_pulse_data(Channel.A, pulses_a)
    handler.set_pulse_data(Channel.B, pulses_b)

    frames = [handler.advance_buffer_for_send() for _ in range(4)]
    # 短通道循环，直到最长通道结束
    assert [f[Channel.A].pulse_operation[1][0] for f in frames] == [0, 1, 2, 0]
    assert [f[Channel.B].pulse_operation[1][0] for f in frames] == [100, 100, 100, 0]


def test_channel_handler_keeps_progress_on_repeat():
    """控制器每 3 秒重发同一波形；重发不应把另一通道的进度打断。"""
    handler = BluetoothChannelStateHandler()
    handler.set_pulse_data(Channel.A, [((10, 10, 10, 10), (i, i, i, i)) for i in range(4)])
    handler.set_pulse_data(Channel.B, [((10, 10, 10, 10), (7, 7, 7, 7)) for _ in range(4)])

    # 推进两帧
    handler.advance_buffer_for_send()
    handler.advance_buffer_for_send()

    # 重发 B 通道（等价 clear_pulses + add_pulses）
    handler.clear_frame_data(Channel.B)
    handler.set_pulse_data(Channel.B, [((10, 10, 10, 10), (7, 7, 7, 7)) for _ in range(4)])

    frame = handler.advance_buffer_for_send()
    # A 通道继续第 3 帧，而不是回到第 1 帧
    assert frame[Channel.A].pulse_operation[1][0] == 2


def test_channel_handler_first_set_starts_at_zero():
    handler = BluetoothChannelStateHandler()
    handler.advance_buffer_for_send()  # 无数据也推进
    handler.set_pulse_data(Channel.A, [((10, 10, 10, 10), (i, i, i, i)) for i in range(3)])
    assert handler.advance_buffer_for_send()[Channel.A].pulse_operation[1][0] == 0


def test_channel_handler_silent_frame():
    handler = BluetoothChannelStateHandler()
    handler.set_pulse_data(Channel.A, [((10, 10, 10, 10), (1, 1, 1, 1))])
    handler.clear_all_frames()
    silent = handler.advance_buffer_for_send()
    assert silent[Channel.A].pulse_operation == ((10, 10, 10, 10), (0, 0, 0, 0))


def test_channel_handler_loop_mode():
    handler = BluetoothChannelStateHandler()
    handler.set_pulse_data(Channel.A, [((10, 10, 10, 10), (i, i, i, i)) for i in range(3)])
    handler.set_playback_mode(PlaybackMode.LOOP)
    handler.reset_frame_progress()
    seq = [handler.advance_buffer_for_send()[Channel.A].pulse_operation[1][0] for _ in range(5)]
    assert seq == [0, 1, 2, 0, 1]
    assert handler.is_frame_sequence_finished() is False


# ============ pydglab 兼容客户端 ============

class _FakeEnum:
    """模拟 pydglab_ws 的 Channel / StrengthOperationType 枚举成员"""

    def __init__(self, name, value):
        self.name = name
        self.value = value


def test_client_defaults():
    client = BluetoothDGClient()
    assert client.is_connected is False
    assert client.get_limits() == (200, 200)
    assert client.device is None


def test_client_safe_when_disconnected():
    """未连接时调用不应抛异常，只是记录警告。"""
    client = BluetoothDGClient()

    async def scenario():
        client.set_limits(120, 80)
        await client.set_strength(_FakeEnum('A', 'A'), _FakeEnum('SET_TO', 2), 50)
        await client.add_pulses(_FakeEnum('B', 'B'), ((10, 10, 10, 10), (0, 0, 0, 0)))
        await client.clear_pulses('A')

    asyncio.run(scenario())
    assert client.get_limits() == (120, 80)


def test_client_strength_callback_limits():
    client = BluetoothDGClient()
    captured = []

    async def on_strength(data):
        captured.append((data.a, data.b, data.a_limit, data.b_limit))

    client.set_strength_callback(on_strength)

    async def scenario():
        client.set_limits(120, 80)
        await client._emit_strength(12, 34)

    asyncio.run(scenario())
    assert captured == [(12, 34, 120, 80)]


def test_client_multiple_callbacks():
    """GUI 与控制器可能各自注册回调，不能互相覆盖。"""
    client = BluetoothDGClient()
    seen = []

    def make(name):
        async def cb(data):
            seen.append(name)
        return cb

    client.set_strength_callback(make('a'))
    client.set_strength_callback(make('b'))
    asyncio.run(client._emit_strength(1, 2))
    assert seen == ['a', 'b']


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
