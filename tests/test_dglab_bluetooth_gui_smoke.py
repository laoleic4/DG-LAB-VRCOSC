"""GUI 层冒烟测试：用桩件替换 PySide6 / qasync / pydglab_ws 等依赖后导入模块。

本机（以及 CI 的精简环境）不一定装了 PySide6；这里验证的是
「模块级依赖、类定义、接口完整性」，不启动真实窗口。
所有桩件都通过 monkeypatch 注入，测试结束自动还原，不会污染其它测试。
"""
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

SRC = Path(__file__).resolve().parent.parent / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class _Widget:
    """能接受任意构造参数、任意属性访问都返回 Mock 的桩控件"""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return MagicMock(name=name)


def _build_stub_modules():
    """构造一整套桩模块，返回 {模块名: module}"""
    modules = {}

    pyside = types.ModuleType('PySide6')
    widgets = types.ModuleType('PySide6.QtWidgets')
    core = types.ModuleType('PySide6.QtCore')
    gui = types.ModuleType('PySide6.QtGui')

    for name in ('QWidget', 'QGroupBox', 'QFormLayout', 'QComboBox', 'QSpinBox',
                 'QLabel', 'QPushButton', 'QHBoxLayout', 'QVBoxLayout', 'QLineEdit',
                 'QCheckBox', 'QSizePolicy', 'QApplication', 'QTabWidget', 'QSlider',
                 'QMessageBox', 'QFileDialog'):
        setattr(widgets, name, type(name, (_Widget,), {}))

    for name in ('QObject', 'QSize', 'QTimer', 'QUrl'):
        setattr(core, name, type(name, (_Widget,), {}))
    core.Qt = MagicMock()
    core.QLocale = type('QLocale', (_Widget,), {})
    core.Signal = lambda *a, **k: MagicMock()
    core.Slot = lambda *a, **k: (lambda fn: fn)

    for name in ('QPixmap', 'QIcon', 'QColor', 'QFont'):
        setattr(gui, name, type(name, (_Widget,), {}))

    pyside.QtWidgets = widgets
    pyside.QtCore = core
    pyside.QtGui = gui
    modules['PySide6'] = pyside
    modules['PySide6.QtWidgets'] = widgets
    modules['PySide6.QtCore'] = core
    modules['PySide6.QtGui'] = gui

    import asyncio as _asyncio
    qasync = types.ModuleType('qasync')
    qasync.asyncio = _asyncio
    qasync.QEventLoop = type('QEventLoop', (_Widget,), {})
    modules['qasync'] = qasync

    pydglab = types.ModuleType('pydglab_ws')

    class _StrengthData:
        def __init__(self, a=0, b=0, a_limit=200, b_limit=200):
            self.a, self.b, self.a_limit, self.b_limit = a, b, a_limit, b_limit

    class _Channel:
        A = 'A'
        B = 'B'

    class _Op:
        DECREASE = 0
        INCREASE = 1
        SET_TO = 2

    pydglab.DGLabWSServer = type('DGLabWSServer', (_Widget,), {})
    pydglab.RetCode = MagicMock()
    pydglab.StrengthData = _StrengthData
    pydglab.FeedbackButton = type('FeedbackButton', (_Widget,), {})
    pydglab.Channel = _Channel
    pydglab.StrengthOperationType = _Op
    modules['pydglab_ws'] = pydglab

    psutil = types.ModuleType('psutil')
    psutil.net_if_addrs = lambda: {}
    modules['psutil'] = psutil

    for name in ('requests', 'qrcode', 'zeroconf', 'aiohttp', 'packaging', 'colorlog'):
        modules.setdefault(name, MagicMock(name=name))

    osc = types.ModuleType('pythonosc')
    osc.dispatcher = MagicMock()
    osc.osc_server = MagicMock()
    osc.udp_client = MagicMock()
    modules['pythonosc'] = osc
    modules['pythonosc.dispatcher'] = osc.dispatcher
    modules['pythonosc.osc_server'] = osc.osc_server
    modules['pythonosc.udp_client'] = osc.udp_client

    return modules


@pytest.fixture
def gui_modules(monkeypatch):
    for name, module in _build_stub_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    # 让被测模块重新导入，拿到桩件
    for cached in ('gui.bluetooth_panel', 'gui.network_config_tab'):
        monkeypatch.delitem(sys.modules, cached, raising=False)
    import gui.bluetooth_panel as bp
    import gui.network_config_tab as nct
    return bp, nct


def test_panel_importable(gui_modules):
    bp, _ = gui_modules
    assert hasattr(bp, 'BluetoothPanel')
    for method in ('scan_devices', 'connect_device', 'disconnect_device',
                   'ensure_client', 'update_battery', 'update_ui_texts',
                   'apply_limits', '_apply_limits_task'):
        assert hasattr(bp.BluetoothPanel, method), method


def test_network_tab_bluetooth_hooks(gui_modules):
    _, nct = gui_modules
    assert hasattr(nct, 'NetworkConfigTab')
    for method in ('_current_mode', 'on_connection_mode_changed', '_update_mode_visibility',
                   'run_bluetooth_mode', '_wire_bluetooth_strength', '_create_bluetooth_client',
                   '_attach_controller', '_set_form_row_visible'):
        assert hasattr(nct.NetworkConfigTab, method), method


def test_controller_public_api():
    from dglab_bluetooth import BluetoothController
    for method in ('scan_devices', 'connect_device', 'disconnect_device', 'set_device_params',
                   'set_strength', 'set_pulse_data', 'clear_frame_data', 'query_battery_level',
                   'get_current_strength', '_process_and_send_b0_command', '_next_frame_pair'):
        assert hasattr(BluetoothController, method), method


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
