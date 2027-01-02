import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PySide6.QtWidgets import QApplication

from ecliptica_log_watcher import (
    EclipticaEvent,
    EclipticaLogWatcher,
    is_ecliptica_room,
    parse_ecliptica_line,
    scan_ecliptica_context,
)
from gui.ecliptica_tab import EclipticaTab
from gui.game_integration_tab import GameIntegrationTab
from services.device_types import Channel


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _DummyController:
    def __init__(self):
        self.last_strength = SimpleNamespace(a=0, b=0, a_limit=100, b_limit=100)
        self.emergency_active = False
        self.enable_ton_commands = True
        self.fire_mode_active = False
        self.osc_client = MagicMock()
        self.commands = []
        self.death_calls = []

    def channel_limit(self, channel):
        return 100 if channel in (Channel.A, Channel.B) else None

    async def add_command(self, cmd_type, channel, op, value, source):
        self.commands.append((cmd_type, channel, op, value, source))
        return True

    async def handle_ton_death(self, strength, duration, channels=None, restore_strength=0):
        self.death_calls.append((strength, duration, list(channels or []), restore_strength))


def _make_main_window():
    return SimpleNamespace(
        settings={},
        app_status_online=True,
        controller=_DummyController(),
        save_settings=MagicMock(),
    )


class TestEclipticaLogParser:
    def test_room_detection(self):
        assert is_ecliptica_room("Ecliptica - Demo Playtest")
        assert is_ecliptica_room("ECLIPTICA v0.61")
        assert not is_ecliptica_room("Terrors of Nowhere")

    def test_parse_core_events(self):
        ev = parse_ecliptica_line(
            "2026.10.22 23:44:52 Debug      -  [Behaviour] Entering Room: Ecliptica - Demo Playtest"
        )
        assert ev == EclipticaEvent(
            kind="world_enter",
            data={"room": "Ecliptica - Demo Playtest", "is_ecliptica": True},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:44:55 Debug      -  User Authenticated: TestPlayer (usr_12345)"
        )
        assert ev == EclipticaEvent(kind="auth_player", data={"player": "TestPlayer"})

        ev = parse_ecliptica_line(
            "2026.10.22 23:45:01 Debug      -  ECLIPTICA - now in stage: Stage_Gilgamesh on phase: 1 as class: Vanguard"
        )
        assert ev == EclipticaEvent(
            kind="stage",
            data={"stage": "Gilgamesh", "phase": "1", "player_class": "Vanguard"},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:46:10 Debug      -  ECLIPTICA - now fighting boss: GilgameshPhase3(Clone) on phase: 3"
        )
        assert ev == EclipticaEvent(
            kind="boss_fight",
            data={"boss": "GilgameshPhase3", "phase": "3"},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:46:15 Debug      -  damage has been taken: 35, from source: GilgameshSlash"
        )
        assert ev == EclipticaEvent(
            kind="damage_taken",
            data={"amount": 35, "source": "GilgameshSlash"},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:46:16 Debug      -  Dealing 90 STRIKE damage"
        )
        assert ev == EclipticaEvent(
            kind="damage_dealt",
            data={"amount": 90, "is_strike": True},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:46:17 Debug      -  ownership of GilgameshPhase3(Clone) transferred to TestPlayer"
        )
        assert ev == EclipticaEvent(
            kind="ownership",
            data={"object": "GilgameshPhase3(Clone)", "player": "TestPlayer"},
        )

        ev = parse_ecliptica_line(
            "2026.10.22 23:46:20 Debug      -  Local controller dead, switching off."
        )
        assert ev == EclipticaEvent(kind="death", data={})

        ev = parse_ecliptica_line(
            "2026.10.22 23:47:00 Debug      -  Boss GilgameshPhase3 dead, personal damage dealt: 198976"
        )
        assert ev == EclipticaEvent(
            kind="boss_dead",
            data={"boss": "GilgameshPhase3", "is_final": True},
        )

        assert parse_ecliptica_line("2026.10.22 23:48:00 Debug - ECLIPTICA - now in intermission").kind == "intermission"
        assert parse_ecliptica_line("2026.10.22 23:49:00 Debug - ECLIPTICA - now in lobby").kind == "lobby"
        assert parse_ecliptica_line("2026.10.22 23:49:05 Debug - specytaty imput").kind == "spectator"
        assert parse_ecliptica_line("2026.10.22 23:50:00 Debug - [Behaviour] OnLeftRoom").kind == "world_leave"

    def test_scan_context_does_not_replay_damage(self, tmp_path):
        log_file = tmp_path / "output_log_2026-10-22.txt"
        log_file.write_text(
            "\n".join(
                [
                    "2026.10.22 23:44:52 Debug - User Authenticated: Alice (usr_abc)",
                    "2026.10.22 23:44:53 Debug - [Behaviour] Entering Room: Ecliptica - Demo Playtest",
                    "2026.10.22 23:45:00 Debug - ECLIPTICA - now in stage: Stage_Ruins on phase: 2 as class: Striker",
                    "2026.10.22 23:45:05 Debug - damage has been taken: 50, from source: Trap",
                    "2026.10.22 23:45:10 Debug - Local controller dead, switching off.",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        ctx = scan_ecliptica_context(str(log_file))
        assert ctx["is_ecliptica"] is True
        assert ctx["player"] == "Alice"
        assert ctx["mode"] == "stage"
        assert ctx["stage"] == "Ruins"
        assert ctx["player_class"] == "Striker"

    def test_watcher_tails_only_new_lines(self, qapp, tmp_path):
        log_file = tmp_path / "output_log_2026-10-22.txt"
        log_file.write_text(
            "2026.10.22 23:44:53 Debug - [Behaviour] Entering Room: Ecliptica - Demo Playtest\n"
            "2026.10.22 23:45:05 Debug - damage has been taken: 80, from source: Historical\n",
            encoding="utf-8",
        )
        watcher = EclipticaLogWatcher(log_dir=str(tmp_path), poll_interval_ms=50)
        events = []
        watcher.event_received.connect(events.append)
        watcher.start()
        try:
            assert events == []
            assert watcher.in_ecliptica is True
            with open(log_file, "a", encoding="utf-8") as f:
                f.write("2026.10.22 23:46:00 Debug - damage has been taken: 25, from source: LiveHit\n")
            watcher._poll()
            assert len(events) == 1
            assert events[0].kind == "damage_taken"
            assert events[0].data["amount"] == 25
            assert events[0].data["source"] == "LiveHit"
        finally:
            watcher.stop()


class TestEclipticaTab:
    def test_lobby_filtering_boss_boost_lock_and_reset(self, qapp, tmp_path):
        mw = _make_main_window()
        watcher = EclipticaLogWatcher(log_dir=str(tmp_path))
        tab = EclipticaTab(mw, log_watcher=watcher)
        tab.enable_checkbox.setChecked(True)

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            tab.handle_ecliptica_event(EclipticaEvent("auth_player", {"player": "Alice"}))
            tab.handle_ecliptica_event(
                EclipticaEvent("world_enter", {"room": "Ecliptica - Demo Playtest", "is_ecliptica": True})
            )
            # 大厅伤害应被默认过滤
            tab.handle_ecliptica_event(EclipticaEvent("damage_taken", {"amount": 40, "source": "Dummy"}))
            assert tab._damage[Channel.A] == 0.0

            # 进入关卡后正常累计
            tab.handle_ecliptica_event(
                EclipticaEvent("stage", {"stage": "Ruins", "phase": "1", "player_class": "Striker"})
            )
            tab.handle_ecliptica_event(EclipticaEvent("damage_taken", {"amount": 20, "source": "Mob"}))
            assert tab._damage[Channel.A] == pytest.approx(20.0)
            assert tab._total_damage_taken == 20

            # Boss 战享受 x1.25 加成
            tab.handle_ecliptica_event(EclipticaEvent("boss_fight", {"boss": "Beelzebub", "phase": "1"}))
            tab.handle_ecliptica_event(EclipticaEvent("damage_taken", {"amount": 20, "source": "Beelzebub"}))
            assert tab._damage[Channel.A] == pytest.approx(45.0)

            # Boss 点名锁定 +12%
            tab.handle_ecliptica_event(
                EclipticaEvent("ownership", {"object": "Beelzebub(Clone)", "player": "Alice"})
            )
            assert tab._boss_locked_me is True
            assert tab._damage[Channel.A] == pytest.approx(57.0)

            # 击杀 Boss 自动清零
            tab.handle_ecliptica_event(EclipticaEvent("boss_dead", {"boss": "Beelzebub", "is_final": False}))
            assert tab._damage[Channel.A] == 0.0
            assert tab._boss_locked_me is False

            loop.run_until_complete(asyncio.sleep(0))
            assert len(mw.controller.commands) > 0
        finally:
            tab.stop_linkage()
            loop.close()

    def test_death_penalty_emergency_stop_and_persistence(self, qapp, tmp_path):
        mw = _make_main_window()
        watcher = EclipticaLogWatcher(log_dir=str(tmp_path))
        tab = EclipticaTab(mw, log_watcher=watcher)
        tab.enable_checkbox.setChecked(True)
        tab.death_penalty_time_spinbox.setValue(2)
        tab.death_penalty_strength_slider.setValue(45)
        tab.persist_settings()
        assert mw.settings["ecliptica"]["death_penalty_strength"] == 45

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            tab.handle_ecliptica_event(
                EclipticaEvent("stage", {"stage": "Arena", "phase": "1", "player_class": "Blade"})
            )
            tab.handle_ecliptica_event(EclipticaEvent("death", {}))
            loop.run_until_complete(asyncio.sleep(0))
            assert mw.controller.death_calls == [(45, 2, [Channel.A], 0)]

            # 急停清零
            tab.accumulate_damage(50.0)
            loop.run_until_complete(asyncio.sleep(0))
            tab.on_emergency_stop()
            assert tab._damage[Channel.A] == 0.0
            assert tab._last_sent[Channel.A] is None
        finally:
            tab.stop_linkage()
            loop.close()

    def test_game_integration_container_has_three_sub_tabs(self, qapp, tmp_path):
        mw = _make_main_window()
        from PySide6.QtWidgets import QWidget

        e_tab = EclipticaTab(mw, log_watcher=EclipticaLogWatcher(log_dir=str(tmp_path)))
        container = GameIntegrationTab(QWidget(), QWidget(), e_tab)
        assert container.sub_tabs.count() == 3
        container.update_ui_texts()
        e_tab.stop_linkage()
