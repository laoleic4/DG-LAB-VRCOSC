"""ChatBox 增强功能单元测试（自定义模板、进度条、常驻电量、仅变化发送、多语言）"""

import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dglab_controller import DGLabController
from i18n import set_language


def test_chatbox_template_bar_battery_and_only_on_change():
    sent_messages = []

    class FakeOscClient:
        def send_message(self, address, payload):
            if address == "/chatbox/input":
                sent_messages.append(payload[0])

    async def scenario():
        set_language("zh")
        ctrl = DGLabController(SimpleNamespace(), FakeOscClient())
        try:
            ctrl.last_strength = SimpleNamespace(a=40, b=0, a_limit=100, b_limit=100)
            ctrl.battery_level = 85

            # 1. 精简模式 + 进度条 + 常驻电量
            ctrl.chatbox_compact_mode = True
            ctrl.chatbox_progress_bar = True
            ctrl.chatbox_show_battery = True
            msg = ctrl.format_chatbox_message()
            assert "██░░░ 40/100" in msg
            assert "[BAT 85%]" in msg

            # 2. 仅变化时发送：相同内容只发一次，内容变化后再次发送
            ctrl.chatbox_only_on_change = True
            await ctrl.send_strength_status()
            await ctrl.send_strength_status()
            assert len(sent_messages) == 1
            ctrl.last_strength.a = 60
            await ctrl.send_strength_status()
            assert len(sent_messages) == 2

            # 3. 自定义模板（含未知占位符不崩溃）
            ctrl.chatbox_custom_template = "⚡A={a}/{a_limit} {bar_a} BAT={battery} {unknown_key}"
            custom_msg = ctrl.format_chatbox_message()
            assert "⚡A=60/100" in custom_msg
            assert "BAT=85%" in custom_msg
            assert "{unknown_key}" in custom_msg

            # 4. 英文模式急停文本
            set_language("en")
            ctrl.emergency_active = True
            assert "Output locked" in ctrl.format_chatbox_message()
        finally:
            set_language("zh")
            await ctrl.close()

    asyncio.run(scenario())
