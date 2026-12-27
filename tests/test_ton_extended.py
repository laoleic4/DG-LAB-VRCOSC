"""ToN 扩展 WebSocket 事件单元测试"""

import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from gui.ton_damage_system_tab import (
    PAGE_COLLECT_DAMAGE,
    SABOTEUR_ALERT_DAMAGE,
    TEAMMATE_DEATH_DAMAGE,
    TonDamageSystemTab,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_tab():
    mw = SimpleNamespace(
        settings={},
        controller=None,
        app_status_online=False,
        save_settings=lambda: None,
    )
    return TonDamageSystemTab(mw)


def test_ton_connected_syncs_state_without_replaying_damage(qapp):
    tab = _make_tab()
    tab.handle_websocket_message({
        "Type": "CONNECTED",
        "DisplayName": "Alice",
        "Args": [
            {"Type": "ROUND_ACTIVE", "Value": True},
            {"Type": "ROUND_TYPE", "Command": 1, "Name": "Bloodbath", "DisplayName": "Bloodbath"},
            {"Type": "LOCATION", "Command": 1, "Name": "Hell"},
            {"Type": "TERRORS", "Command": 1, "DisplayName": "Akumii-kari"},
            {"Type": "ITEM", "Command": 1, "Name": "Medkit"},
            {"Type": "DAMAGED", "Value": 80},  # 不应重放历史伤害
        ],
    })
    assert tab.user_display_name == "Alice"
    assert tab.round_active is True
    assert tab.is_special_round is True
    assert tab.current_location == "Hell"
    assert tab.current_terrors == "Akumii-kari"
    assert tab.current_item == "Medkit"
    assert tab.damage_progress_bar.value() == 0

    # 特殊回合倍率生效
    tab.damage_strength_slider.setValue(80)
    assert tab.damage_to_strength(50, 200) == 50  # 0.5 * 80 * 1.25 = 50
    tab.special_round_boost_checkbox.setChecked(False)
    assert tab.damage_to_strength(50, 200) == 40  # 0.5 * 80 = 40


def test_ton_round_end_opt_out_and_extra_events(qapp):
    tab = _make_tab()
    tab.teammate_death_checkbox.setChecked(True)
    tab.saboteur_alert_checkbox.setChecked(True)
    tab.page_pulse_checkbox.setChecked(True)

    tab.handle_websocket_message({"Type": "ROUND_ACTIVE", "Value": True})
    tab.handle_websocket_message({"Type": "DEATH", "Name": "Bob", "IsLocal": False})
    assert tab.damage_progress_bar.value() == TEAMMATE_DEATH_DAMAGE

    tab.handle_websocket_message({"Type": "IS_SABOTEUR", "Value": True})
    assert tab.damage_progress_bar.value() == TEAMMATE_DEATH_DAMAGE + SABOTEUR_ALERT_DAMAGE

    tab.handle_websocket_message({"Type": "PAGE_COUNT", "Value": 1})
    assert tab.damage_progress_bar.value() == (
        TEAMMATE_DEATH_DAMAGE + SABOTEUR_ALERT_DAMAGE + PAGE_COLLECT_DAMAGE
    )

    # 回合结束自动清零
    tab.handle_websocket_message({"Type": "ROUND_ACTIVE", "Value": False})
    assert tab.damage_progress_bar.value() == 0

    # 退出本局自动清零
    tab.accumulate_damage(40)
    assert tab.damage_progress_bar.value() == 40
    tab.handle_websocket_message({"Type": "OPTED_IN", "Value": False})
    assert tab.damage_progress_bar.value() == 0
