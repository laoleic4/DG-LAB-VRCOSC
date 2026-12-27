"""可视化波形编辑器单元测试"""

import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from pulse_data import (
    BUILTIN_PULSE_COUNT,
    PULSE_DATA,
    PULSE_NAME,
    unregister_imported_pulse,
    update_imported_pulse,
)
from gui.pulse_editor_tab import PulseEditorTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture(autouse=True)
def cleanup_custom_pulses():
    yield
    while len(PULSE_NAME) > BUILTIN_PULSE_COUNT:
        unregister_imported_pulse(len(PULSE_NAME) - 1)


def _make_dummy_window():
    return SimpleNamespace(
        settings={},
        controller=None,
        app_status_online=False,
        emergency_latched=False,
        save_settings=lambda: None,
    )


def test_create_edit_clone_delete_custom_pulse(qapp):
    mw = _make_dummy_window()
    tab = PulseEditorTab(mw)
    changed_count = []
    tab.pulses_changed.connect(lambda: changed_count.append(1))

    # 初始选中内置波形：只读且不可删除
    assert tab.pulse_list.count() == BUILTIN_PULSE_COUNT
    assert not tab.delete_btn.isEnabled()
    assert tab.name_edit.isReadOnly()

    # 新建自定义波形
    tab.create_new_pulse()
    assert len(PULSE_NAME) == BUILTIN_PULSE_COUNT + 1
    assert tab.delete_btn.isEnabled()
    assert not tab.name_edit.isReadOnly()
    assert len(changed_count) == 1

    # 增加并编辑步骤，重命名保存
    initial_rows = tab.steps_table.rowCount()
    tab.add_step()
    assert tab.steps_table.rowCount() == initial_rows + 1
    tab.steps_table.cellWidget(0, 0).setValue(80)
    tab.steps_table.cellWidget(0, 1).setValue(77)
    tab.name_edit.setText("MyTestWave")
    tab.save_current_pulse()

    assert PULSE_NAME[-1] == "MyTestWave"
    assert PULSE_DATA["MyTestWave"][0][0] == (80, 80, 80, 80)
    assert PULSE_DATA["MyTestWave"][0][1][0] == 77
    assert len(mw.settings["imported_pulses"]) == 1
    assert mw.settings["imported_pulses"][0]["name"] == "MyTestWave"

    # 复制波形
    tab.clone_selected_pulse()
    assert len(PULSE_NAME) == BUILTIN_PULSE_COUNT + 2
    assert PULSE_NAME[-1] == "MyTestWave_copy"

    # 删除副本
    tab.delete_selected_pulse()
    assert len(PULSE_NAME) == BUILTIN_PULSE_COUNT + 1
    assert "MyTestWave_copy" not in PULSE_DATA


def test_builtin_save_creates_custom_copy(qapp):
    mw = _make_dummy_window()
    tab = PulseEditorTab(mw)
    tab.pulse_list.setCurrentRow(0)
    tab.save_current_pulse()
    assert len(PULSE_NAME) == BUILTIN_PULSE_COUNT + 1
    assert PULSE_NAME[-1].startswith(PULSE_NAME[0])


def test_update_imported_pulse_validation():
    with pytest.raises(IndexError):
        update_imported_pulse(0, "invalid", [])
