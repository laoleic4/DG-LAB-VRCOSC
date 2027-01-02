import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from services.device_types import Channel, StrengthData, StrengthOperationType

import command_types
import dglab_controller
from command_types import CommandType
from dglab_controller import (
    DGLabController,
    OSC_FEEDBACK_PREFIX,
    PANIC_OSC_ADDRESS,
    apply_interaction_curve,
)
from global_hotkey import parse_hotkey
from gui.bluetooth_panel import BluetoothPanel
from gui.controller_settings_tab import ControllerSettingsTab
from gui.ton_damage_system_tab import TonDamageSystemTab
from ton_websocket_handler import WebSocketClient


def _ensure_qapp():
    return QApplication.instance() or QApplication([])


def _make_device_mock():
    device = Mock()
    device.set_strength = AsyncMock()
    device.clear_pulses = AsyncMock()
    device.add_pulses = AsyncMock()
    return device


class GlobalHotkeyParseTests(unittest.TestCase):
    def test_valid_hotkeys(self):
        self.assertEqual(parse_hotkey("Ctrl+Alt+F12"), (0x0002 | 0x0001, 0x7B))
        self.assertEqual(parse_hotkey("shift+space"), (0x0004, 0x20))
        self.assertEqual(parse_hotkey("F1"), (0, 0x70))
        self.assertEqual(parse_hotkey("Ctrl+K"), (0x0002, ord("K")))

    def test_invalid_hotkeys(self):
        for bad in ("", "   ", "Ctrl+Alt", "A+B", "Ctrl+UnknownKey", "F25", None):
            self.assertIsNone(parse_hotkey(bad), f"expected None for {bad!r}")


class ControllerEmergencyAndModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.device = _make_device_mock()
        self.osc = Mock()
        self.main_window = Mock()
        self.main_window.on_controller_emergency = Mock()
        self.controller = DGLabController(self.device, self.osc, self.main_window)
        self.controller.last_strength = StrengthData(a=40, b=30, a_limit=100, b_limit=100)

    async def asyncTearDown(self):
        await self.controller.close()

    def test_channel_command_not_duplicated(self):
        self.assertIs(dglab_controller.ChannelCommand, command_types.ChannelCommand)
        cmd = command_types.ChannelCommand(
            CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 10
        )
        self.assertTrue(cmd.source_id)
        self.assertGreater(cmd.timestamp, 0)

    async def test_emergency_stop_blocks_commands_and_release_restores(self):
        emergency_events = []
        self.controller.signals.emergency_changed.connect(
            lambda active, reason: emergency_events.append((active, reason))
        )

        # 先塞一条未处理的命令，确认急停会清空队列并归零
        ok = await self.controller.add_command(
            CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 50, "before"
        )
        self.assertTrue(ok)

        result = await self.controller.emergency_stop("manual")
        self.assertTrue(result)
        self.assertTrue(self.controller.emergency_active)
        self.assertEqual(emergency_events, [(True, "manual")])
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 0)
        self.device.set_strength.assert_any_await(Channel.B, StrengthOperationType.SET_TO, 0)
        self.device.clear_pulses.assert_any_await(Channel.A)
        self.device.clear_pulses.assert_any_await(Channel.B)

        # 急停锁定期间命令和波形下发均被拒绝
        self.device.reset_mock()
        blocked = await self.controller.add_command(
            CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 20, "during"
        )
        self.assertFalse(blocked)
        await self.controller.set_pulse_data(None, Channel.A, 1)
        self.device.add_pulses.assert_not_awaited()

        # 解除急停后命令恢复正常
        self.controller.release_emergency()
        self.assertFalse(self.controller.emergency_active)
        self.assertEqual(emergency_events[-1], (False, "release"))
        allowed = await self.controller.add_command(
            CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 15, "after"
        )
        self.assertTrue(allowed)
        await asyncio.sleep(0.05)
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 15)

    async def test_malformed_osc_inputs_do_not_raise(self):
        # 非数字按钮后缀不应抛异常
        await self.controller.handle_osc_message_pad("/avatar/parameters/SoundPad/Button/notanumber", 1)
        # 非数值或越界 PhysBone 参数不应抛异常，且超范围数值会被钳制到 [0, 1]
        await self.controller.handle_osc_message_pb("/avatar/parameters/DG-LAB/UpperLeg_L", "bad", channels=["A"])
        self.device.set_strength.assert_not_awaited()

        await self.controller.handle_osc_message_pb("/avatar/parameters/DG-LAB/UpperLeg_L", 2.5, channels=["A"])
        await asyncio.sleep(0.05)
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 100)

    async def test_interaction_curve_and_deadzone(self):
        # 死区拦截：<= deadzone 返回 in_deadzone=True，输出强制为 0（即使 min > 0）
        self.assertEqual(apply_interaction_curve(0.15, deadzone=0.2, curve="linear"), (0.0, True))
        # 线性重新归一化：(0.6 - 0.2) / 0.8 = 0.5
        val, dz = apply_interaction_curve(0.6, deadzone=0.2, curve="linear")
        self.assertFalse(dz)
        self.assertAlmostEqual(val, 0.5)
        # ease_in (平方): 0.5^2 = 0.25
        val_in, _ = apply_interaction_curve(0.6, deadzone=0.2, curve="ease_in")
        self.assertAlmostEqual(val_in, 0.25)
        # ease_out (开方): sqrt(0.25) = 0.5
        val_out, _ = apply_interaction_curve(0.25, deadzone=0.0, curve="ease_out")
        self.assertAlmostEqual(val_out, 0.5)
        # threshold: 低于死区为 0，达到死区直接 1.0
        self.assertEqual(apply_interaction_curve(0.19, deadzone=0.2, curve="threshold"), (0.0, True))
        self.assertEqual(apply_interaction_curve(0.20, deadzone=0.2, curve="threshold"), (1.0, False))

        # 通过 handle_osc_message_pb 验证死区内强制归零、死区外按曲线映射
        ranges = {"A": {"min": 20, "max": 100}, "B": {"min": 0, "max": 100}}
        await self.controller.handle_osc_message_pb(
            "/avatar/parameters/CurveTest", 0.1, channels=["A"], mapping_ranges=ranges, deadzone=0.2, curve="ease_in"
        )
        await asyncio.sleep(0.06)
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 0)

        await self.controller.handle_osc_message_pb(
            "/avatar/parameters/CurveTest", 0.6, channels=["A"], mapping_ranges=ranges, deadzone=0.2, curve="ease_in"
        )
        await asyncio.sleep(0.06)
        # shaped=0.25 -> 20% + 80%*0.25 = 40% -> limit 100 -> 40
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 40)

    async def test_osc_panic_triggers_but_false_does_not_release(self):
        await self.controller.handle_osc_message_pad(PANIC_OSC_ADDRESS, True)
        self.assertTrue(self.controller.emergency_active)

        await self.controller.handle_osc_message_pad(PANIC_OSC_ADDRESS, False)
        self.assertTrue(self.controller.emergency_active)

    async def test_set_mode_short_press_cancels_long_press_toggles(self):
        self.controller.main_window = None
        initial = self.controller.enable_interaction_mode_a

        # 短按：按下后立刻松开，不应切换模式
        await self.controller.set_mode(1, Channel.A)
        self.assertIsNotNone(self.controller.mode_toggle_timer)
        await self.controller.set_mode(0, Channel.A)
        self.assertIsNone(self.controller.mode_toggle_timer)
        await asyncio.sleep(0.02)
        self.assertEqual(self.controller.enable_interaction_mode_a, initial)

        # 长按：等待计时结束，应切换模式
        real_sleep = asyncio.sleep

        async def fast_sleep(_s):
            await real_sleep(0.02)

        with patch("dglab_controller.asyncio.sleep", new=fast_sleep):
            await self.controller.set_mode(1, Channel.A)
            await real_sleep(0.06)
        self.assertEqual(self.controller.enable_interaction_mode_a, not initial)

    async def test_osc_feedback_and_deduplication(self):
        self.controller.app_status_online = True
        self.controller.last_strength = StrengthData(a=50, b=25, a_limit=100, b_limit=50)
        self.controller.sync_osc_feedback(battery_level=80)

        sent = {call.args[0]: call.args[1] for call in self.osc.send_message.call_args_list}
        self.assertEqual(sent[f"{OSC_FEEDBACK_PREFIX}/Connected"], True)
        self.assertEqual(sent[f"{OSC_FEEDBACK_PREFIX}/Emergency"], False)
        self.assertEqual(sent[f"{OSC_FEEDBACK_PREFIX}/StrengthA"], 0.5)
        self.assertEqual(sent[f"{OSC_FEEDBACK_PREFIX}/StrengthB"], 0.5)
        self.assertEqual(sent[f"{OSC_FEEDBACK_PREFIX}/Battery"], 0.8)

        # 相同状态再次同步不应重复发送
        self.osc.send_message.reset_mock()
        self.controller.sync_osc_feedback(battery_level=80)
        self.osc.send_message.assert_not_called()

        # 电量变化只发变化的字段
        self.controller.sync_osc_feedback(battery_level=15)
        self.osc.send_message.assert_called_once_with(f"{OSC_FEEDBACK_PREFIX}/Battery", 0.15)

    async def test_chatbox_compact_mode_and_low_battery_indicator(self):
        self.controller.chatbox_compact_mode = True
        self.controller.battery_level = 15
        self.controller.last_strength = StrengthData(a=20, b=10, a_limit=100, b_limit=80)
        await self.controller.send_strength_status()

        msg = self.osc.send_message.call_args.args[1][0]
        self.assertNotIn("\n", msg)
        self.assertIn("A: 20/100", msg)
        self.assertIn("B: 10/80", msg)
        self.assertIn("[BAT 15%]", msg)

    async def test_idle_timeout_auto_zeroes_output(self):
        self.controller.app_status_online = True
        self.controller.idle_timeout_minutes = 5
        self.controller.channel_states[Channel.A]["current_strength"] = 30
        self.controller.last_activity_time -= 301

        await self.controller.check_idle_timeout()
        await asyncio.sleep(0.05)

        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 0)
        self.device.set_strength.assert_any_await(Channel.B, StrengthOperationType.SET_TO, 0)

    async def test_controller_signals_sync_ui_without_direct_coupling(self):
        _ensure_qapp()
        # 控制器完全不传入 main_window，仅通过 Qt 信号同步 UI
        ctrl = DGLabController(_make_device_mock(), Mock(), ui_callback=None)
        mw = SimpleNamespace(settings={}, controller=ctrl, save_settings=Mock())
        tab = ControllerSettingsTab(mw)
        tab.bind_controller_settings()

        try:
            await ctrl.handle_osc_message_pad("/avatar/parameters/SoundPad/Volume", 0.55)
            self.assertEqual(tab.strength_step_spinbox.value(), 55)

            await ctrl.set_channel(2)  # Channel B
            self.assertIn("B", tab.current_channel_label.text())

            await ctrl.set_pulse_data(True, Channel.A, 4)
            self.assertEqual(tab.pulse_mode_a_combobox.currentIndex(), 4)

            real_sleep = asyncio.sleep

            async def fast_sleep(_s):
                await real_sleep(0.01)

            with patch("dglab_controller.asyncio.sleep", new=fast_sleep):
                prev_a = tab.enable_interaction_commands_a_checkbox.isChecked()
                await ctrl.set_mode_timer_handle(Channel.A)
                self.assertEqual(tab.enable_interaction_commands_a_checkbox.isChecked(), not prev_a)

                prev_cb = tab.enable_chatbox_status_checkbox.isChecked()
                await ctrl.chatbox_toggle_timer_handle()
                self.assertEqual(tab.enable_chatbox_status_checkbox.isChecked(), not prev_cb)

            # 关闭后信号被阻断，不会再更新 UI
            await ctrl.close()
            await ctrl.set_channel(0)
            self.assertIn("B", tab.current_channel_label.text())
        finally:
            await ctrl.close()


class SettingsPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qapp()

    def test_controller_settings_roundtrip(self):
        saved_settings = {}
        mw = SimpleNamespace(
            settings=saved_settings,
            controller=None,
            save_settings=Mock(),
        )
        tab1 = ControllerSettingsTab(mw)
        tab1.strength_step_spinbox.setValue(45)
        tab1.adjust_strength_step_spinbox.setValue(12)
        tab1.pulse_mode_a_combobox.setCurrentIndex(3)
        tab1.pulse_mode_b_combobox.setCurrentIndex(5)
        tab1.enable_chatbox_status_checkbox.setChecked(True)
        tab1.chatbox_compact_checkbox.setChecked(True)
        tab1.idle_timeout_spinbox.setValue(15)
        tab1.enable_interaction_commands_a_checkbox.setChecked(False)
        tab1.enable_ton_commands_checkbox.setChecked(False)
        tab1.persist_settings()
        mw.save_settings.assert_called_once()

        tab2 = ControllerSettingsTab(mw)
        self.assertEqual(tab2.strength_step_spinbox.value(), 45)
        self.assertEqual(tab2.adjust_strength_step_spinbox.value(), 12)
        self.assertEqual(tab2.pulse_mode_a_combobox.currentIndex(), 3)
        self.assertEqual(tab2.pulse_mode_b_combobox.currentIndex(), 5)
        self.assertTrue(tab2.enable_chatbox_status_checkbox.isChecked())
        self.assertTrue(tab2.chatbox_compact_checkbox.isChecked())
        self.assertEqual(tab2.idle_timeout_spinbox.value(), 15)
        self.assertFalse(tab2.enable_interaction_commands_a_checkbox.isChecked())
        self.assertFalse(tab2.enable_ton_commands_checkbox.isChecked())

    def test_ton_settings_roundtrip(self):
        saved_settings = {}
        mw = SimpleNamespace(
            settings=saved_settings,
            controller=None,
            app_status_online=False,
            save_settings=Mock(),
        )
        tab1 = TonDamageSystemTab(mw)
        tab1.damage_reduction_slider.setValue(7)
        tab1.damage_strength_slider.setValue(120)
        tab1.death_penalty_strength_slider.setValue(65)
        tab1.death_penalty_time_spinbox.setValue(15)
        tab1.channel_a_checkbox.setChecked(False)
        tab1.channel_b_checkbox.setChecked(True)
        tab1.persist_settings()
        mw.save_settings.assert_called_once()

        tab2 = TonDamageSystemTab(mw)
        self.assertEqual(tab2.damage_reduction_slider.value(), 7)
        self.assertEqual(tab2.damage_strength_slider.value(), 120)
        self.assertEqual(tab2.death_penalty_strength_slider.value(), 65)
        self.assertEqual(tab2.death_penalty_time_spinbox.value(), 15)
        self.assertFalse(tab2.channel_a_checkbox.isChecked())
        self.assertTrue(tab2.channel_b_checkbox.isChecked())


class TonDamageLogicTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qapp()

    async def asyncSetUp(self):
        self.device = _make_device_mock()
        self.controller = DGLabController(self.device, Mock())
        self.controller.last_strength = StrengthData(a=0, b=0, a_limit=80, b_limit=50)
        self.main_window = SimpleNamespace(
            settings={},
            controller=self.controller,
            app_status_online=True,
            save_settings=Mock(),
        )
        self.tab = TonDamageSystemTab(self.main_window)
        self.tab.enable_damage_checkbox.blockSignals(True)
        self.tab.enable_damage_checkbox.setChecked(True)
        self.tab.enable_damage_checkbox.blockSignals(False)

    async def asyncTearDown(self):
        self.tab._cancel_death_penalty()
        await self.controller.close()

    async def test_damage_applies_to_selected_channels_with_limit(self):
        self.tab.channel_a_checkbox.setChecked(True)
        self.tab.channel_b_checkbox.setChecked(True)
        self.tab.damage_strength_slider.setValue(100)

        self.tab.accumulate_damage(60)
        await asyncio.sleep(0.05)

        # A 上限 80 -> 60；B 上限 50 -> 被钳制为 50
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 60)
        self.device.set_strength.assert_any_await(Channel.B, StrengthOperationType.SET_TO, 50)

    async def test_reduce_damage_paused_during_death_penalty(self):
        self.tab.death_penalty_strength_slider.setValue(40)
        self.tab.death_penalty_time_spinbox.setValue(1)

        real_sleep = asyncio.sleep

        async def fast_sleep(_s):
            await real_sleep(0.08)

        with patch("dglab_controller.asyncio.sleep", new=fast_sleep):
            self.tab.start_death_penalty()
            await real_sleep(0.02)
            self.assertTrue(self.tab.death_penalty_active)
            self.assertEqual(self.tab.damage_progress_bar.value(), 100)
            # 死亡惩罚期间调用 reduce_damage 不应扣减伤害
            self.tab.reduce_damage()
            self.assertEqual(self.tab.damage_progress_bar.value(), 100)
            await self.tab._death_penalty_task
            await real_sleep(0.02)

        self.assertEqual(self.tab.damage_progress_bar.value(), 0)
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 40)
        self.device.set_strength.assert_any_await(Channel.A, StrengthOperationType.SET_TO, 0)

    async def test_emergency_stop_cancels_death_penalty(self):
        self.tab.death_penalty_time_spinbox.setValue(10)
        self.tab.start_death_penalty()
        await asyncio.sleep(0.02)
        self.assertTrue(self.tab.death_penalty_active)

        self.tab.on_emergency_stop()
        await asyncio.sleep(0.02)
        self.assertFalse(self.tab.death_penalty_active)
        self.assertEqual(self.tab.damage_progress_bar.value(), 0)

    async def test_ton_websocket_retries_until_stopped(self):
        client = WebSocketClient("ws://127.0.0.1:1", reconnect_interval=0.01)
        attempts = 0
        errors = []
        client.error_signal.connect(errors.append)

        def fake_connect(_url, *, proxy=None):
            nonlocal attempts
            attempts += 1
            if attempts >= 2:
                client.stop()
            raise OSError("refused")

        with patch("ton_websocket_handler.websockets.connect", side_effect=fake_connect):
            await client.start_connection()

        self.assertEqual(attempts, 2)
        # 相同错误只上报一次，避免刷屏
        self.assertEqual(len(errors), 1)


class BluetoothPanelEnhancementsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_qapp()

    async def test_restore_last_device_and_low_battery_highlight(self):
        mw = SimpleNamespace(
            settings={
                "bluetooth_address": "AA:BB:CC:DD:EE:FF",
                "bluetooth_name": "47L121000",
                "bluetooth_auto_reconnect": True,
            }
        )
        panel = BluetoothPanel(mw, lambda: Mock())
        self.assertEqual(panel.device_combo.count(), 1)
        self.assertIn("AA:BB:CC:DD:EE:FF", panel.device_combo.itemText(0))

        panel.update_battery(15)
        self.assertIn("15%", panel.battery_label.text())
        self.assertIn("#c0392b", panel.battery_label.styleSheet())

        panel.update_battery(80)
        self.assertEqual(panel.battery_label.styleSheet(), "")

    async def test_auto_reconnect_on_unexpected_disconnect(self):
        mw = SimpleNamespace(
            settings={
                "bluetooth_address": "AA:BB:CC:DD:EE:FF",
                "bluetooth_name": "47L121000",
                "bluetooth_auto_reconnect": True,
            }
        )
        fake_client = Mock()
        fake_client.is_connected = False
        fake_client.connect = AsyncMock(return_value=True)
        fake_client.set_connected_callback = Mock()
        fake_client.set_disconnected_callback = Mock()

        panel = BluetoothPanel(mw, lambda: fake_client)
        panel.ensure_client()
        panel.on_client_ready = AsyncMock()

        with patch("gui.bluetooth_panel.AUTO_RECONNECT_INTERVAL", 0.01):
            await panel._on_disconnected()
            await asyncio.sleep(0.05)

        fake_client.connect.assert_awaited_once()
        panel.on_client_ready.assert_awaited_once_with(fake_client)

    async def test_battery_callback_updates_panel_realtime(self):
        from dglab_bluetooth.client import BluetoothDGClient

        client = BluetoothDGClient()
        mw = SimpleNamespace(settings={})
        panel = BluetoothPanel(mw, lambda: client)
        panel.ensure_client()

        await client._handle_battery(18)
        self.assertEqual(client.battery_level, 18)
        self.assertIn("18%", panel.battery_label.text())
        self.assertIn("#c0392b", panel.battery_label.styleSheet())

        await client._handle_battery(95)
        self.assertIn("95%", panel.battery_label.text())
        self.assertEqual(panel.battery_label.styleSheet(), "")

    async def test_balance_params_and_auto_connect_persistence(self):
        mw = SimpleNamespace(
            settings={
                "bluetooth_limit_a": 120,
                "bluetooth_limit_b": 110,
                "bluetooth_freq_balance": 140,
                "bluetooth_strength_balance": 85,
                "bluetooth_auto_connect": True,
            }
        )
        fake_client = Mock()
        fake_client.is_connected = True
        fake_client.set_limits = Mock()
        fake_client.set_balances = Mock()
        fake_client.apply_device_params = AsyncMock(return_value=True)
        fake_client.set_connected_callback = Mock()
        fake_client.set_disconnected_callback = Mock()
        fake_client.set_battery_callback = Mock()

        panel = BluetoothPanel(mw, lambda: fake_client)
        self.assertEqual(panel.freq_balance_spinbox.value(), 140)
        self.assertEqual(panel.strength_balance_spinbox.value(), 85)
        self.assertTrue(panel.auto_connect_checkbox.isChecked())

        panel.ensure_client()
        panel.limit_a_spinbox.setValue(90)
        panel.limit_b_spinbox.setValue(80)
        panel.freq_balance_spinbox.setValue(160)
        panel.strength_balance_spinbox.setValue(120)

        with patch("config.save_settings") as mock_save:
            await panel._apply_limits_task()

        fake_client.set_limits.assert_called_once_with(90, 80)
        fake_client.set_balances.assert_called_once_with(160, 120)
        fake_client.apply_device_params.assert_awaited_once()
        mock_save.assert_called_once()
        self.assertEqual(mw.settings["bluetooth_freq_balance"], 160)
        self.assertEqual(mw.settings["bluetooth_strength_balance"], 120)

    async def test_auto_connect_on_startup_conditions(self):
        from gui.network_config_tab import NetworkConfigTab

        dummy = SimpleNamespace(
            main_window=SimpleNamespace(
                settings={
                    "bluetooth_auto_connect": True,
                    "bluetooth_address": "AA:BB:CC:DD:EE:FF",
                    "bluetooth_name": "47L121000",
                }
            ),
            _current_mode=lambda: "bluetooth",
            _server_is_busy=lambda: False,
            start_server=Mock(),
            bluetooth_panel=SimpleNamespace(connect_device=Mock()),
        )

        with patch("gui.network_config_tab.bleak_available", return_value=True):
            started = NetworkConfigTab.auto_connect_bluetooth_on_startup(dummy)

        self.assertTrue(started)
        dummy.start_server.assert_called_once()
        dummy.bluetooth_panel.connect_device.assert_called_once()

        # 未开启自动连接时不应触发
        dummy.main_window.settings["bluetooth_auto_connect"] = False
        dummy.start_server.reset_mock()
        dummy.bluetooth_panel.connect_device.reset_mock()
        with patch("gui.network_config_tab.bleak_available", return_value=True):
            started = NetworkConfigTab.auto_connect_bluetooth_on_startup(dummy)
        self.assertFalse(started)
        dummy.start_server.assert_not_called()
        dummy.bluetooth_panel.connect_device.assert_not_called()

    async def test_bluetooth_connect_auto_starts_osc_server(self):
        from gui.network_config_tab import NetworkConfigTab

        event = asyncio.Event()
        dummy = SimpleNamespace(
            _bluetooth_connected_event=event,
            _current_mode=lambda: "bluetooth",
            _server_is_busy=lambda: False,
            start_server=Mock(),
        )
        await NetworkConfigTab._on_bluetooth_client_ready(dummy, Mock())
        self.assertTrue(event.is_set())
        dummy.start_server.assert_called_once()

    async def test_bluetooth_manual_disconnect_stops_server_task(self):
        from gui.network_config_tab import NetworkConfigTab

        task = asyncio.create_task(asyncio.sleep(10))
        dummy = SimpleNamespace(
            _server_task=task,
            _current_mode=lambda: "bluetooth",
            _server_is_busy=lambda: not task.done(),
            _mark_bluetooth_online=Mock(),
        )
        await NetworkConfigTab._on_bluetooth_client_lost(dummy)
        await asyncio.sleep(0)
        self.assertTrue(task.cancelled())
        dummy._mark_bluetooth_online.assert_called_once_with(False)
