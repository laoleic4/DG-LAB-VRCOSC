"""公网 IPv4 获取与多出口展开选择测试"""

import inspect
import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from gui.network_config_tab import NetworkConfigTab

_NCT_MODULE = inspect.getmodule(NetworkConfigTab)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_tab(monkeypatch):
    monkeypatch.setattr(_NCT_MODULE, "save_settings", lambda *_a, **_kw: None)
    mw = SimpleNamespace(
        settings={
            "interface": "",
            "ip": "",
            "port": 5678,
            "osc_port": 9001,
            "osc_auto": True,
            "remote_address": "",
            "enable_remote": True,
            "connection_mode": "websocket",
            "language": "zh",
        },
        app_status_online=False,
    )
    return NetworkConfigTab(mw)


def test_single_ipv4_fills_directly_and_ignores_ipv6(qapp, monkeypatch):
    tab = _make_tab(monkeypatch)
    responses = {
        "http://myip.ipip.net": SimpleNamespace(status_code=200, text="当前 IP：203.0.113.10  来自于：测试"),
        "https://ip.3322.net": SimpleNamespace(status_code=200, text="203.0.113.10\n"),
        "https://api4.ipify.org": SimpleNamespace(status_code=200, text="2001:db8::1\n"),
        "https://v4.ident.me": SimpleNamespace(status_code=200, text="203.0.113.10"),
        "https://ipv4.icanhazip.com": SimpleNamespace(status_code=200, text="203.0.113.10\n"),
        "https://api-ipv4.ip.sb/ip": SimpleNamespace(status_code=200, text="203.0.113.10\n"),
    }
    monkeypatch.setattr(_NCT_MODULE, "requests", SimpleNamespace(get=lambda url, timeout=3: responses[url]))

    tab.get_public_ip()
    assert tab.remote_address_edit.text() == "203.0.113.10"
    assert not tab.remote_address_edit.isHidden()
    assert tab.remote_address_combo.isHidden()


def test_multiple_ipv4_switches_to_clean_dropdown_without_sources(qapp, monkeypatch):
    tab = _make_tab(monkeypatch)
    assert not tab.remote_address_edit.isHidden()
    assert tab.remote_address_combo.isHidden()

    responses = {
        "http://myip.ipip.net": SimpleNamespace(status_code=200, text="当前 IP：203.0.113.10  来自于：国内直连"),
        "https://ip.3322.net": SimpleNamespace(status_code=200, text="203.0.113.10\n"),
        "https://api4.ipify.org": SimpleNamespace(status_code=200, text="198.51.100.25"),
        "https://v4.ident.me": SimpleNamespace(status_code=200, text="198.51.100.25"),
        "https://ipv4.icanhazip.com": SimpleNamespace(status_code=200, text="198.51.100.25"),
        "https://api-ipv4.ip.sb/ip": SimpleNamespace(status_code=200, text="198.51.100.25"),
    }
    monkeypatch.setattr(_NCT_MODULE, "requests", SimpleNamespace(get=lambda url, timeout=3: responses[url]))

    tab.get_public_ip()
    assert tab.remote_address_edit.isHidden()
    assert not tab.remote_address_combo.isHidden()
    items = [tab.remote_address_combo.itemText(i) for i in range(tab.remote_address_combo.count())]
    assert items == ["203.0.113.10", "198.51.100.25"]
    assert tab.remote_address_edit.text() == "203.0.113.10"

    # 切换下拉框第二项，自动同步回 remote_address_edit
    tab.remote_address_combo.setCurrentIndex(1)
    assert tab.remote_address_edit.text() == "198.51.100.25"
