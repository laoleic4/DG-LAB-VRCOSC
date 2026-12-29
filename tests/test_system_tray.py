"""系统托盘常驻与快捷急停单元测试"""

import os
import sys

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from app import MainWindow
from i18n import set_language


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_close_minimizes_to_tray_and_force_quit_closes(qapp, monkeypatch):
    monkeypatch.setattr("gui.network_config_tab.save_settings", lambda *_a, **_kw: None)
    w = MainWindow()
    w.settings["minimize_to_tray"] = True
    w.show()

    if w.tray_icon is not None and w.tray_icon.isVisible():
        # 关闭窗口应忽略事件并隐藏到托盘
        ev = QCloseEvent()
        w.closeEvent(ev)
        assert not ev.isAccepted()
        assert not w.isVisible()

        # 托盘急停菜单项可正常触发并解除急停
        w.tray_emergency_action.trigger()
        assert w.emergency_latched is True
        w.tray_emergency_action.trigger()
        assert w.emergency_latched is False

        # 多语言切换更新托盘文案不报错
        for lang in ("en", "ja", "zh"):
            set_language(lang)
            assert w.tray_quit_action.text()

        # 勾选关闭最小化到托盘为 False 时应真正关闭
        w.settings["minimize_to_tray"] = False
        ev2 = QCloseEvent()
        w.closeEvent(ev2)
        assert ev2.isAccepted()
    else:
        # 无系统托盘环境也应能正常关闭
        ev = QCloseEvent()
        w.closeEvent(ev)
        assert ev.isAccepted()
