"""OSC 预设模板与实时地址捕获单元测试"""

import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from osc_presets import OSCLiveCaptureStore, OSC_PRESET_TEMPLATES, get_preset_by_id
from gui.osc_parameters import OSCParametersTab, OSCLiveCaptureDialog


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_live_capture_store_dedup_filter_and_bound():
    store = OSCLiveCaptureStore(max_entries=10)
    for i in range(15):
        store.record(f"/avatar/parameters/Test_{i}", (float(i) / 10.0,))

    assert len(store) == 10
    store.record("/avatar/parameters/pcs/contact/proximity", (0.75,))
    store.record("/avatar/parameters/pcs/contact/proximity", (0.85,))

    filtered = store.snapshot("pcs")
    assert len(filtered) == 1
    assert filtered[0]["address"] == "/avatar/parameters/pcs/contact/proximity"
    assert filtered[0]["value"] == "0.850"
    assert filtered[0]["count"] == 2

    store.clear()
    assert len(store) == 0


def test_osc_parameters_import_preset_and_dedup(qapp, tmp_path, monkeypatch):
    cfg_file = tmp_path / "osc_addresses.yml"
    monkeypatch.setattr("gui.osc_parameters.get_config_file_path", lambda name: str(cfg_file))

    capture_store = OSCLiveCaptureStore()
    capture_store.record("/avatar/parameters/CustomTail", (0.42,))
    mw = SimpleNamespace(network_config_tab=SimpleNamespace(osc_capture_store=capture_store))

    tab = OSCParametersTab(mw)
    initial_count = len(tab.addresses)

    added_first = tab.import_preset("pcs", show_message=False)
    assert added_first == len(get_preset_by_id("pcs")["entries"])
    assert len(tab.addresses) == initial_count + added_first

    # 重复导入不会产生重复项
    added_second = tab.import_preset("pcs", show_message=False)
    assert added_second == 0
    assert len(tab.addresses) == initial_count + added_first

    # 通过实时捕获对话框添加地址
    dialog = OSCLiveCaptureDialog(capture_store, tab.add_address_entry)
    assert dialog.table.rowCount() == 1
    dialog.table.selectRow(0)
    dialog._on_add_selected()
    assert any(a["address"] == "/avatar/parameters/CustomTail" for a in tab.addresses)
    # 再次添加相同地址去重
    assert tab.add_address_entry("/avatar/parameters/CustomTail") is False
    dialog.close()
