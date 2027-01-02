import asyncio
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from PySide6.QtWidgets import QApplication

from i18n import set_language
from services.device_types import Channel, StrengthOperationType
from rushdown_log_watcher import (
    RushdownEvent,
    RushdownLogWatcher,
    find_latest_vrchat_log,
    is_rushdown_room,
    parse_rushdown_line,
    scan_log_context,
)
from gui.rushdown_tab import RushdownTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_fake_main_window(settings=None, online=True, a_limit=100, b_limit=100):
    osc_messages = []
    controller = SimpleNamespace(
        last_strength=SimpleNamespace(a=0, b=0, a_limit=a_limit, b_limit=b_limit),
        emergency_active=False,
        enable_ton_commands=True,
        fire_mode_active=False,
        channel_limit=lambda ch: a_limit if ch == Channel.A else b_limit,
        add_command=AsyncMock(return_value=True),
        handle_ton_death=AsyncMock(return_value=None),
        set_pulse_data=AsyncMock(return_value=None),
        osc_client=SimpleNamespace(send_message=lambda addr, val: osc_messages.append((addr, val))),
        _osc_messages=osc_messages,
    )
    saved_calls = []
    mw = SimpleNamespace(
        settings=settings if settings is not None else {},
        controller=controller,
        app_status_online=online,
        save_settings=lambda: saved_calls.append(True),
        _saved_calls=saved_calls,
    )
    return mw


# ==================== 日志解析单元测试 ====================


def test_parse_world_enter():
    ev = parse_rushdown_line(
        "2026.12.26 02:27:10 Debug      -  [Behaviour] Entering Room: RUSHDOWN DEBUG\n"
    )
    assert ev is not None
    assert ev.kind == "world_enter"
    assert ev.data["room"] == "RUSHDOWN DEBUG"
    assert ev.data["is_rushdown"] is True

    ev2 = parse_rushdown_line(
        "2026.12.26 07:25:35 Debug      -  [Behaviour] Entering Room: The Last Willow\n"
    )
    assert ev2 is not None
    assert ev2.kind == "world_enter"
    assert ev2.data["is_rushdown"] is False
    assert is_rushdown_room("Rushdown v2") is True
    assert is_rushdown_room("拾光KTV") is False


def test_parse_lab4_hit_and_death():
    hit = parse_rushdown_line(
        "2026.12.26 02:53:03 Debug      -  [GiboKF] lab4 hit dmg=22.8 absorbed=5 hp=36.3 armor=10 yaw=-45 src=fire t=7 row=-1 dt=3\n"
    )
    assert hit is not None
    assert hit.kind == "hit"
    assert hit.data["dmg"] == pytest.approx(22.8)
    assert hit.data["absorbed"] == pytest.approx(5.0)
    assert hit.data["hp"] == pytest.approx(36.3)
    assert hit.data["armor"] == pytest.approx(10.0)
    assert hit.data["yaw"] == pytest.approx(-45.0)
    assert hit.data["src"] == "fire"
    assert hit.data["fallback"] is False

    # 死亡瞬间应解析，但后续 move to gallery 应忽略（防止重复触发）
    death = parse_rushdown_line(
        "2026.12.26 02:53:08 Debug      -  [GiboKF] lab4 death pose=4 (wanted 4) land=2.75 blinks=1.40 black=5.15\n"
    )
    assert death is not None
    assert death.kind == "death"
    assert death.data["pose"] == 4

    gallery = parse_rushdown_line(
        "2026.12.26 02:53:14 Debug      -  [GiboKF] lab4 death move to gallery after 5.77 s, looks=0\n"
    )
    assert gallery is None


def test_parse_fallback_lethal_hits_only():
    # 非致死 zab1 / remnant 应忽略（由 lab4 hit 统一处理）
    assert (
        parse_rushdown_line(
            "2026.12.26 02:53:03 Debug - [GiboKF] zab1 hit Z08 fb d=1.34 dmg=22.8 took=22.8 hp=36\n"
        )
        is None
    )
    assert (
        parse_rushdown_line(
            "2026.12.26 03:00:00 Debug - [GiboKF] remnant hit kind=boom hp0=180 hp1=161 max=180 arm=15\n"
        )
        is None
    )

    # 致死 (hp=0 / hp1=0) 时作为兜底事件返回
    z_lethal = parse_rushdown_line(
        "2026.12.26 03:10:00 Debug - [GiboKF] zab1 hit Z08 fb d=1.18 dmg=35.0 took=27.0 aimed=1 hp=0\n"
    )
    assert z_lethal is not None
    assert z_lethal.kind == "hit"
    assert z_lethal.data["fallback"] is True
    assert z_lethal.data["dmg"] == pytest.approx(27.0)

    r_lethal = parse_rushdown_line(
        "2026.12.26 03:20:00 Debug - [GiboKF] remnant hit kind=core hp0=35 hp1=0 max=150 arm=0\n"
    )
    assert r_lethal is not None
    assert r_lethal.kind == "hit"
    assert r_lethal.data["fallback"] is True
    assert r_lethal.data["dmg"] == pytest.approx(35.0)


def test_parse_player_revive_heal_ride_wave():
    join = parse_rushdown_line(
        "2026.12.26 02:27:10 Debug - [GiboKF] plr me.join t=1001.2 run=2 w=6 dir=0 id=3 name=laoleic4 n=3\n"
    )
    assert join is not None and join.kind == "player_join" and join.data["name"] == "laoleic4"

    # 仅匹配本地玩家 revive
    assert (
        parse_rushdown_line(
            "2026.12.26 02:30:00 Debug - [GiboKF] plr revive t=100 run=2 w=6 name=OtherPlayer hp=100 deaths=1\n",
            local_player="laoleic4",
        )
        is None
    )
    my_revive = parse_rushdown_line(
        "2026.12.26 02:30:00 Debug - [GiboKF] plr revive t=100 run=2 w=6 name=laoleic4 hp=100 deaths=1\n",
        local_player="laoleic4",
    )
    assert my_revive is not None and my_revive.kind == "revive"

    heal = parse_rushdown_line(
        "2026.12.26 02:31:00 Debug - [GiboKF] plr heal.in t=183.9 run=3 w=2 from=Traumland h=1 add=20.0 total=20.0 hp=92\n"
    )
    assert heal is not None and heal.kind == "heal" and heal.data["add"] == pytest.approx(20.0)

    ride_on = parse_rushdown_line(
        "2026.12.26 03:30:00 Debug - [GiboKF] ride me ev=on ms=62465 vr=1 hp=119/150\n"
    )
    assert ride_on is not None and ride_on.kind == "ride" and ride_on.data["ev"] == "on"

    wave_start = parse_rushdown_line(
        "2026.12.26 02:35:00 Debug - [GiboKF] game wave.start t=999.1 run=2 w=7 dir=0\n"
    )
    assert wave_start is not None and wave_start.kind == "wave" and wave_start.data["wave"] == 7

    boss_start = parse_rushdown_line(
        "2026.12.27 02:47:51 Debug - [GiboKF] game boss.start t=1904.0 run=2 w=9 dir=0 boss=3 hp=152418/152418 living=2\n"
    )
    assert boss_start is not None and boss_start.kind == "wave"
    assert boss_start.data["wave"] == 9 and boss_start.data["boss"] is True

    supply = parse_rushdown_line(
        "2026.12.26 06:08:16 Debug - [GiboKF] game supply t=3672.1 run=5 w=14 dir=0 crate=0 s=59\n"
    )
    assert supply is not None and supply.kind == "wave" and supply.data["wave"] == 14

    run_end = parse_rushdown_line(
        "2026.12.26 07:17:40 Debug - [GiboKF] game run.end t=7836.5 run=5 w=0 dir=0 result=win\n"
    )
    assert run_end is not None and run_end.kind == "wave" and run_end.data["wave"] == 0

    # 高频无关日志直接跳过
    assert (
        parse_rushdown_line(
            "2026.12.26 02:35:00 Debug - [GiboKF] perf hitch t=2.0 run=0 w=0 ms=951\n"
        )
        is None
    )


# ==================== 日志监听器测试 ====================


def test_watcher_tails_only_new_lines_and_scans_context(qapp, tmp_path):
    log_file = tmp_path / "output_log_2026-12-26_01-00-00.txt"
    log_file.write_text(
        "2026.12.26 02:27:10 Debug - [Behaviour] Entering Room: RUSHDOWN DEBUG\n"
        "2026.12.26 02:27:11 Debug - [GiboKF] plr me.join t=1.0 run=1 w=3 name=laoleic4\n"
        "2026.12.26 02:27:15 Debug - [GiboKF] lab4 hit dmg=50.0 absorbed=0 hp=50 armor=0 yaw=0 src=zed\n"
        "2026.12.26 02:27:16 Debug - [GiboKF] lab4 death pose=1\n",
        encoding="utf-8",
    )

    assert find_latest_vrchat_log(str(tmp_path)) == str(log_file)
    ctx = scan_log_context(str(log_file))
    assert ctx["is_rushdown"] is True
    assert ctx["player"] == "laoleic4"
    assert ctx["wave"] == 3

    watcher = RushdownLogWatcher(log_dir=str(tmp_path), poll_interval_ms=50)
    received = []
    watcher.event_received.connect(received.append)
    watcher.start()

    # 历史中的 hit 和 death 绝对不能被回放
    watcher._poll()
    assert received == []
    assert watcher.in_rushdown is True
    assert watcher.local_player == "laoleic4"

    # 分片写入一条新受击日志
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("2026.12.26 02:28:00 Debug - [GiboKF] lab4 hit dmg=12.5 ")
    watcher._poll()
    assert received == []

    with open(log_file, "a", encoding="utf-8") as f:
        f.write("absorbed=0 hp=87.5 armor=0 yaw=-40 src=zed\n")
    watcher._poll()
    assert len(received) == 1
    assert received[0].kind == "hit"
    assert received[0].data["dmg"] == pytest.approx(12.5)

    watcher.stop()


# ==================== RushdownTab GUI & 逻辑测试 ====================


def test_rushdown_tab_damage_directional_heal_ride_and_decay(qapp):
    mw = _make_fake_main_window(a_limit=100, b_limit=100)
    tab = RushdownTab(mw)
    tab.damage_group.setEnabled(True)
    tab.enable_checkbox.blockSignals(True)
    tab.enable_checkbox.setChecked(True)
    tab.enable_checkbox.blockSignals(False)

    # 同时勾选 A、B 并开启方向分通道
    tab.channel_a_checkbox.setChecked(True)
    tab.channel_b_checkbox.setChecked(True)
    tab.directional_checkbox.setChecked(True)
    tab.damage_scale_slider.setValue(100)  # 1.0x
    tab.damage_strength_slider.setValue(100)
    tab.damage_reduction_slider.setValue(5)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        # 左侧受击 (yaw=-60) -> 仅 A 通道加伤 20
        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 20.0, "hp": 80.0, "armor": 0.0, "yaw": -60.0, "src": "zed", "fallback": False})
        )
        assert tab._damage[Channel.A] == pytest.approx(20.0)
        assert tab._damage[Channel.B] == pytest.approx(0.0)

        # 右侧受击 (yaw=+60) -> 仅 B 通道加伤 30
        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 30.0, "hp": 50.0, "armor": 0.0, "yaw": 60.0, "src": "zed", "fallback": False})
        )
        assert tab._damage[Channel.A] == pytest.approx(20.0)
        assert tab._damage[Channel.B] == pytest.approx(30.0)

        # 灼烧伤害 (burn) 即使带 yaw 也作用于双通道
        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 10.0, "hp": 40.0, "armor": 0.0, "yaw": -60.0, "src": "burn", "fallback": False})
        )
        assert tab._damage[Channel.A] == pytest.approx(30.0)
        assert tab._damage[Channel.B] == pytest.approx(40.0)

        # 0.35s 内的 fallback 致死事件应被去重，不重复加伤
        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 40.0, "hp": 0.0, "armor": 0.0, "yaw": None, "src": "ability", "fallback": True})
        )
        assert tab._damage[Channel.A] == pytest.approx(30.0)
        assert tab._damage[Channel.B] == pytest.approx(40.0)

        # 治疗减伤 10
        tab.handle_rushdown_event(RushdownEvent("heal", {"add": 10.0, "hp": 50.0, "from": "Medic"}))
        assert tab._damage[Channel.A] == pytest.approx(20.0)
        assert tab._damage[Channel.B] == pytest.approx(30.0)

        # 被 Boss 扑倒: 加伤 15 且暂停衰减
        tab.handle_rushdown_event(RushdownEvent("ride", {"ev": "on"}))
        assert tab._riding is True
        assert tab._damage[Channel.A] == pytest.approx(35.0)
        assert tab._damage[Channel.B] == pytest.approx(45.0)
        tab.reduce_damage()
        assert tab._damage[Channel.A] == pytest.approx(35.0)  # 扑倒期间未衰减

        # 解除扑倒后恢复每秒衰减
        tab.handle_rushdown_event(RushdownEvent("ride", {"ev": "off"}))
        tab.reduce_damage()
        assert tab._damage[Channel.A] == pytest.approx(30.0)
        assert tab._damage[Channel.B] == pytest.approx(40.0)

        # 急停立即清零并释放接管
        tab.on_emergency_stop()
        assert tab._damage[Channel.A] == 0.0
        assert tab._damage[Channel.B] == 0.0
        assert tab._last_sent == {Channel.A: None, Channel.B: None}

        loop.run_until_complete(asyncio.sleep(0))
    finally:
        loop.close()


def test_rushdown_tab_persistence_and_i18n(qapp):
    mw = _make_fake_main_window()
    tab = RushdownTab(mw)
    tab.damage_scale_slider.setValue(150)
    tab.damage_reduction_slider.setValue(8)
    tab.damage_strength_slider.setValue(85)
    tab.death_penalty_strength_slider.setValue(45)
    tab.death_penalty_time_spinbox.setValue(7)
    tab.channel_b_checkbox.setChecked(True)
    tab.directional_checkbox.setChecked(True)
    tab.damage_waveform_checkbox.setChecked(True)
    tab.heal_reduces_checkbox.setChecked(False)
    tab.parry_reduces_checkbox.setChecked(False)
    tab.ride_boost_checkbox.setChecked(False)
    tab.armor_break_checkbox.setChecked(False)
    tab.teammate_down_checkbox.setChecked(True)
    tab.ear_ring_checkbox.setChecked(True)
    tab.osc_sync_checkbox.setChecked(True)
    tab.persist_settings()

    tab2 = RushdownTab(mw)
    assert tab2.damage_scale_slider.value() == 150
    assert tab2.damage_reduction_slider.value() == 8
    assert tab2.damage_strength_slider.value() == 85
    assert tab2.death_penalty_strength_slider.value() == 45
    assert tab2.death_penalty_time_spinbox.value() == 7
    assert tab2.channel_b_checkbox.isChecked() is True
    assert tab2.directional_checkbox.isChecked() is True
    assert tab2.damage_waveform_checkbox.isChecked() is True
    assert tab2.heal_reduces_checkbox.isChecked() is False
    assert tab2.parry_reduces_checkbox.isChecked() is False
    assert tab2.ride_boost_checkbox.isChecked() is False
    assert tab2.armor_break_checkbox.isChecked() is False
    assert tab2.teammate_down_checkbox.isChecked() is True
    assert tab2.ear_ring_checkbox.isChecked() is True
    assert tab2.osc_sync_checkbox.isChecked() is True

    # 三语切换无缺失键
    for lang in ("zh", "en", "ja"):
        set_language(lang)
        tab2.update_ui_texts()
        assert "rushdown_tab." not in tab2.damage_group.title()
        assert "rushdown_tab." not in tab2.enable_checkbox.text()
        assert "rushdown_tab." not in tab2.status_label.text()
        assert "rushdown_tab." not in tab2.damage_waveform_checkbox.text()
        assert "rushdown_tab." not in tab2.osc_sync_checkbox.text()
    set_language("zh")


def test_parse_new_events_and_tab_extended_features(qapp):
    # 1. 解析新事件
    big_hit = parse_rushdown_line(
        "2026.12.27 03:32:00 Debug - [GiboKF] plr hit.big t=743.4 run=3 w=4 dir=0 zed=Z10 atk=chainsawStab d=1.81 dmg=48.5 abs=0 hp=0\n"
    )
    assert big_hit is not None and big_hit.kind == "big_hit" and big_hit.data["atk"] == "chainsawStab"

    parry = parse_rushdown_line(
        "2026.12.27 04:10:00 Debug - [GiboKF] blk parry how=box z=44 t=Z06 w=W101 h=1 ttl=0.09\n"
    )
    assert parry is not None and parry.kind == "parry" and parry.data["zed"] == "Z06"

    grab_s = parse_rushdown_line(
        "2026.12.27 03:20:02 Debug - [GiboKF] lab4 grab start z=6 hold=1.20\n"
    )
    grab_e = parse_rushdown_line(
        "2026.12.27 03:20:03 Debug - [GiboKF] lab4 grab end z=6 held=1.04\n"
    )
    assert grab_s is not None and grab_s.kind == "grab" and grab_s.data["active"] is True
    assert grab_e is not None and grab_e.kind == "grab" and grab_e.data["active"] is False

    run_hp = parse_rushdown_line("2026.12.27 03:19:40 Debug - [GiboKF] lab4 run start hp=100\n")
    assert run_hp is not None and run_hp.kind == "run_hp" and run_hp.data["hp"] == pytest.approx(100.0)

    tm = parse_rushdown_line("2026.12.27 02:25:00 Debug - [GiboKF] lab4 teammate down slot=0 pose=4\n")
    assert tm is not None and tm.kind == "teammate_down" and tm.data["slot"] == 0

    ear = parse_rushdown_line("2026.12.27 04:01:00 Debug - [GiboKF] gren2 ear ring gap=15\n")
    assert ear is not None and ear.kind == "ear_ring"

    # 2. Tab 联动验证：波形切换、破甲、弹反减伤、抓取、队友倒地、耳鸣、开局血量、OSC 同步
    mw = _make_fake_main_window()
    tab = RushdownTab(mw)
    tab.damage_group.setEnabled(True)
    tab.enable_checkbox.blockSignals(True)
    tab.enable_checkbox.setChecked(True)
    tab.enable_checkbox.blockSignals(False)

    tab.damage_waveform_checkbox.setChecked(True)
    tab.parry_reduces_checkbox.setChecked(True)
    tab.armor_break_checkbox.setChecked(True)
    tab.teammate_down_checkbox.setChecked(True)
    tab.ear_ring_checkbox.setChecked(True)
    tab.osc_sync_checkbox.setChecked(True)
    tab.damage_scale_slider.setValue(100)
    tab.damage_reduction_slider.setValue(5)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        # 开局重置血量
        tab.handle_rushdown_event(run_hp)
        assert tab._current_hp == pytest.approx(100.0)

        # 带护甲受击（armor=20），然后破甲（armor=0）-> 额外 +15 伤害且切换压缩波形
        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 10.0, "hp": 90.0, "armor": 20.0, "yaw": 0.0, "src": "zed", "fallback": False})
        )
        assert tab._damage[Channel.A] == pytest.approx(10.0)

        tab.handle_rushdown_event(
            RushdownEvent("hit", {"dmg": 10.0, "hp": 80.0, "armor": 0.0, "yaw": 0.0, "src": "zed", "fallback": False})
        )
        assert tab._damage[Channel.A] == pytest.approx(35.0)  # 10 + 10 + 15(破甲)

        # 弹反减伤 -12
        tab.handle_rushdown_event(parry)
        assert tab._damage[Channel.A] == pytest.approx(23.0)

        # 僵尸抓取 +8 且暂停衰减
        tab.handle_rushdown_event(grab_s)
        assert tab._grabbed is True
        assert tab._damage[Channel.A] == pytest.approx(31.0)
        tab.reduce_damage()
        assert tab._damage[Channel.A] == pytest.approx(31.0)
        tab.handle_rushdown_event(grab_e)
        assert tab._grabbed is False

        # 队友倒地连坐 +12
        tab.handle_rushdown_event(tm)
        assert tab._damage[Channel.A] == pytest.approx(43.0)

        # 手雷耳鸣 +8，1.5s 内第二次防抖忽略
        tab.handle_rushdown_event(ear)
        assert tab._damage[Channel.A] == pytest.approx(51.0)
        tab.handle_rushdown_event(ear)
        assert tab._damage[Channel.A] == pytest.approx(51.0)

        loop.run_until_complete(asyncio.sleep(0))
        # 波形切换曾被调用
        assert mw.controller.set_pulse_data.await_count >= 2
        # OSC 仅发送 RUSHDOWN 参数，绝不触碰 ChatBox
        sent_addrs = {addr for addr, _val in mw.controller._osc_messages}
        assert "/avatar/parameters/DGLAB/RUSHDOWN/HP" in sent_addrs
        assert "/avatar/parameters/DGLAB/RUSHDOWN/Damage" in sent_addrs
        assert not any("chatbox" in addr.lower() for addr in sent_addrs)
    finally:
        loop.close()
