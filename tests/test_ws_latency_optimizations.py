"""WebSocket 低延迟优化单元测试（命令合并、归零免冷却、TCP_NODELAY、状态同步去重）"""

import asyncio
import os
import socket
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from services.device_types import Channel, StrengthOperationType

from command_types import CommandType
from dglab_controller import DGLabController
from gui.network_config_tab import NetworkConfigTab


def test_zero_set_bypasses_cooldown_and_coalesces_stale_set_to():
    sent = []

    class FakeClient:
        async def set_strength(self, channel, op, value):
            sent.append((channel, op, value))
            await asyncio.sleep(0.02)

        async def clear_pulses(self, channel):
            pass

        async def add_pulses(self, channel, *ops):
            pass

    async def scenario():
        ctrl = DGLabController(FakeClient(), SimpleNamespace(send_message=lambda *a: None))
        try:
            # 连续快速推送多个 GUI SET_TO，应当合并跳过中间过期值
            for v in (10, 20, 30, 40, 50):
                await ctrl.add_command(CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, v, "slider")
            await ctrl.command_queue.join()
            # 第一条可能已开始发送，后续积压的 20/30/40 应合并为 50
            assert sent[-1] == (Channel.A, StrengthOperationType.SET_TO, 50)
            assert len(sent) <= 2

            # 交互命令在冷却期内，非零被限流但归零 SET_TO 0 应立即豁免入队
            sent.clear()
            ok1 = await ctrl.add_command(
                CommandType.INTERACTION_COMMAND, Channel.A, StrengthOperationType.SET_TO, 35, "pb_tail"
            )
            ok_mid = await ctrl.add_command(
                CommandType.INTERACTION_COMMAND, Channel.A, StrengthOperationType.SET_TO, 40, "pb_tail"
            )
            ok_zero = await ctrl.add_command(
                CommandType.INTERACTION_COMMAND, Channel.A, StrengthOperationType.SET_TO, 0, "pb_tail"
            )
            assert ok1 is True
            assert ok_mid is False
            assert ok_zero is True
            await ctrl.command_queue.join()
            assert sent[-1] == (Channel.A, StrengthOperationType.SET_TO, 0)
        finally:
            await ctrl.close()

    asyncio.run(scenario())


def test_enable_ws_tcp_nodelay_sets_socket_option():
    calls = []

    class FakeSock:
        def setsockopt(self, level, opt, val):
            calls.append((level, opt, val))

    class FakeTransport:
        def get_extra_info(self, key):
            return FakeSock() if key == "socket" else None

    ws = SimpleNamespace(transport=FakeTransport())
    NetworkConfigTab._enable_ws_tcp_nodelay("cid", ws)
    assert calls == [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)]
