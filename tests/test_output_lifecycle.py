"""输出归零、回报同步、急停和连接生命周期的无设备回归测试。"""
import asyncio
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtWidgets import QApplication
from services.device_types import Channel, StrengthData, StrengthOperationType
from cheese_shocking_bridge import CheeseLogWatcher, CheeseShockEvent
from command_types import CommandType
from dglab_controller import DGLabController
from gui.cheese_shocking_tab import CheeseShockingTab
from gui.network_config_tab import NetworkConfigTab
from gui.controller_settings_tab import ControllerSettingsTab
from gui.bluetooth_panel import BluetoothPanel


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    return QApplication.instance() or QApplication([])


async def drain(ctrl):
    await asyncio.sleep(0)
    await asyncio.wait_for(ctrl.command_queue.join(), timeout=1)


def simulate(case):
    async def run():
        device = Mock(set_strength=AsyncMock(), clear_pulses=AsyncMock(), add_pulses=AsyncMock())
        ctrl = DGLabController(device, Mock())
        ctrl.enable_chatbox_status = False
        ctrl.app_status_online = True
        ctrl.last_strength = StrengthData(a=0, b=0, a_limit=100, b_limit=100)
        def sent():
            return [(call.args[0].name, call.args[2]) for call in device.set_strength.await_args_list]
        try:
            await case(ctrl, sent)
        finally:
            await ctrl.close()
    asyncio.run(run())


@pytest.mark.parametrize("enabled", [True, False])
def test_idle_zero_independent_of_gui(enabled):
    async def case(ctrl, sent):
        await ctrl.add_command(CommandType.PANEL_COMMAND, Channel.A, StrengthOperationType.SET_TO, 10)
        await drain(ctrl)
        assert sent() == [("A", 10)]
        settings = SimpleNamespace(main_window=SimpleNamespace(controller=ctrl))
        ControllerSettingsTab.update_gui_commands_state(settings, 2 if enabled else 0)
        ctrl.idle_timeout_minutes = 1
        ctrl.last_activity_time -= 61
        await ctrl.check_idle_timeout()
        await drain(ctrl)
        assert ("A", 0) in sent() and ("B", 0) in sent(), sent()
    simulate(case)


def test_cheese_expiry_after_disabling_game_commands(tmp_path):
    async def case(ctrl, sent):
        window = SimpleNamespace(controller=ctrl, app_status_online=True, settings={}, save_settings=Mock())
        tab = CheeseShockingTab(window, log_watcher=CheeseLogWatcher(log_dir=str(tmp_path)))
        try:
            tab.enable_log_checkbox.setChecked(True)
            tab.channel_a_checkbox.setChecked(True)
            tab.strength_a_slider.setValue(10)
            tab.handle_shock_event(CheeseShockEvent("log", ("A",), 2.0))
            await drain(ctrl)
            assert sent() == [("A", 10)]
            ControllerSettingsTab.update_ton_commands_state(SimpleNamespace(main_window=window), 0)
            tab._channel_deadline[Channel.A] = 0.001
            tab._on_countdown_tick()
            await drain(ctrl)
            assert ("A", 0) in sent(), sent()
        finally:
            tab.stop_linkage()
    simulate(case)


def test_fire_release_restores_original_channel():
    async def case(ctrl, sent):
        pad = "/avatar/parameters/SoundPad/"
        await ctrl.handle_osc_message_pad(pad + "Button/5", True)
        await drain(ctrl)
        assert sent() == [("A", 30)]
        await ctrl.handle_osc_message_pad(pad + "Page", 3)
        await ctrl.handle_osc_message_pad(pad + "Button/5", False)
        await drain(ctrl)
        assert sent() == [("A", 30), ("A", 0)]
    simulate(case)


def test_repeated_press_keeps_first_baseline():
    async def case(ctrl, sent):
        for value in (True, True, False):
            await ctrl.strength_fire_mode(value, Channel.A, 10)
            await drain(ctrl)
        assert sent()[-1] == ("A", 0), sent()
    simulate(case)


def test_decrease_after_new_device_report():
    async def case(ctrl, sent):
        await ctrl.add_command(CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 30)
        await drain(ctrl)
        # 走真实的蓝牙回调，设备与视图由模拟对象代替。
        network = SimpleNamespace(main_window=Mock(controller=ctrl), update_connection_status=Mock())
        client = ctrl.client
        client.battery_level = 0
        NetworkConfigTab._wire_bluetooth_strength(network, client, ctrl)
        on_strength = client.set_strength_callback.call_args.args[0]
        await on_strength(StrengthData(a=10, b=0, a_limit=100, b_limit=100))
        assert ctrl.last_strength.a == 10
        await ctrl.handle_osc_message_pad("/avatar/parameters/SoundPad/Button/3", True)
        await drain(ctrl)
        assert sent()[-1] == ("A", 5), sent()
    simulate(case)


def test_registered_panel_control_has_handler(caplog):
    async def case(ctrl, sent):
        with caplog.at_level(logging.ERROR, logger="dglab_controller"):
            await ctrl.handle_osc_message_pad("/avatar/parameters/SoundPad/PanelControl", True)
        assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    simulate(case)


def test_waiting_waveform_stays_blocked_after_emergency():
    async def case(ctrl, sent):
        ctrl.last_strength = None  # 关闭自动波形维护，单独验证手动切换
        async with ctrl.pulse_update_lock:
            pending = asyncio.create_task(ctrl.set_pulse_data(None, Channel.A, 1))
            await asyncio.sleep(0)
            assert not pending.done()
            assert await ctrl.emergency_stop("mock")
            assert sent() == [("A", 0), ("B", 0)]
            ctrl.client.add_pulses.reset_mock()
        await asyncio.wait_for(pending, timeout=1)
        assert ctrl.emergency_active
        assert ctrl.client.add_pulses.await_count == 0
    simulate(case)


def test_emergency_rejects_new_commands():
    async def case(ctrl, sent):
        assert await ctrl.emergency_stop("mock")
        for source in CommandType:
            assert not await ctrl.add_command(source, Channel.A, StrengthOperationType.SET_TO, 10)
        await drain(ctrl)
        assert sent() == [("A", 0), ("B", 0)]
    simulate(case)


def test_bluetooth_replacement_client_gets_its_own_callback():
    window = SimpleNamespace(settings={}, controller=None)
    panel = BluetoothPanel(window, lambda: Mock(is_connected=False))
    network = SimpleNamespace(main_window=window, bluetooth_panel=panel)
    first = panel.ensure_client()
    NetworkConfigTab._wire_bluetooth_strength(network, first, Mock())
    assert first.set_strength_callback.call_count == 1
    panel.set_protocol_version("v2")
    second = panel.ensure_client()
    assert second is not first
    NetworkConfigTab._wire_bluetooth_strength(network, second, Mock())
    assert second.set_strength_callback.call_count == 1
    NetworkConfigTab._wire_bluetooth_strength(network, second, Mock())
    assert second.set_strength_callback.call_count == 1
    window.controller = Mock(last_strength=None)
    asyncio.run(first.set_strength_callback.call_args.args[0](Mock()))
    assert window.controller.last_strength is None


def test_report_during_send_is_not_overwritten():
    async def case(ctrl, sent):
        async def during_send(*args):
            ctrl.last_strength = StrengthData(a=6, b=2, a_limit=100, b_limit=100)
        ctrl.client.set_strength.side_effect = during_send
        await ctrl.add_command(CommandType.GUI_COMMAND, Channel.A, StrengthOperationType.SET_TO, 20)
        await drain(ctrl)
        ctrl.client.set_strength.side_effect = None
        await ctrl.handle_osc_message_pad("/avatar/parameters/SoundPad/Button/3", True)
        await drain(ctrl)
        assert sent() == [("A", 20), ("A", 1)]
    simulate(case)


def test_game_cleanup_cannot_override_new_source():
    async def case(ctrl, sent):
        for source, kind, value in [
            ("cheese_shock_A", CommandType.TON_COMMAND, 10),
            ("slider", CommandType.GUI_COMMAND, 3),
            ("cheese_shock_A", CommandType.GAME_RELEASE, 0),
        ]:
            await ctrl.add_command(kind, Channel.A, StrengthOperationType.SET_TO, value, source)
            await drain(ctrl)
        assert sent() == [("A", 10), ("A", 3)]
        for kind in (CommandType.GAME_RELEASE, CommandType.IDLE_ZERO):
            assert not await ctrl.add_command(kind, Channel.A, StrengthOperationType.SET_TO, 1)
    simulate(case)


def test_emergency_release_does_not_resume_old_chunks():
    async def case(ctrl, sent):
        ctrl.last_strength = None
        async def stop_after_first(*args):
            await ctrl.emergency_stop()
            ctrl.release_emergency()
        ctrl.client.add_pulses.side_effect = stop_after_first
        completed = await ctrl.send_pulse_chunks(Channel.A, [(1,), (2,)], ctrl.output_epoch, paced=False)
        assert not completed
        assert ctrl.client.add_pulses.await_count == 1
        assert not ctrl.pulse_last_update_time
    simulate(case)


def test_cheese_disabling_commands_immediately_ends_owned_output(tmp_path):
    async def case(ctrl, sent):
        window = SimpleNamespace(controller=ctrl, app_status_online=True, settings={}, save_settings=Mock())
        tab = CheeseShockingTab(window, log_watcher=CheeseLogWatcher(log_dir=str(tmp_path)))
        window.cheese_shocking_tab = tab
        try:
            tab.enable_log_checkbox.setChecked(True)
            tab.channel_a_checkbox.setChecked(True)
            tab.strength_a_slider.setValue(8)
            tab.handle_shock_event(CheeseShockEvent("log", ("A",), 4))
            await drain(ctrl)
            ControllerSettingsTab.update_ton_commands_state(SimpleNamespace(main_window=window), 0)
            await drain(ctrl)
            assert sent() == [("A", 8), ("A", 0)]
            assert not tab._countdown_timer.isActive()
        finally:
            tab.stop_linkage()
    simulate(case)


def test_fire_release_after_switch_keeps_nonzero_baseline_and_obeys_limit():
    async def case(ctrl, sent):
        ctrl.last_strength = StrengthData(a=7, b=2, a_limit=10, b_limit=8)
        await ctrl.strength_fire_mode(True, Channel.A, 10)
        await drain(ctrl)
        ctrl.enable_panel_commands = False
        await ctrl.strength_fire_mode(False, Channel.B, 10)
        await drain(ctrl)
        assert sent() == [("A", 10), ("A", 7)]
    simulate(case)
