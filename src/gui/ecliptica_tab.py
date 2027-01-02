"""
ecliptica_tab.py - VRChat Ecliptica 实时日志联动页签

通过监听 VRChat output_log_*.txt 解析 Ecliptica 的承伤、阵亡、Boss 战、Boss 点名(ownership)、
关卡/大厅/休整/观战切换与自身输出，将战斗事件安全映射到 DG-LAB 通道输出。
"""

import asyncio
import logging
import math
import time

from PySide6.QtCore import QLocale, QPoint, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSlider,
    QSpinBox,
    QToolTip,
    QWidget,
)

from command_types import CommandType
from ecliptica_log_watcher import EclipticaEvent, EclipticaLogWatcher
from i18n import translate as _
from services.device_types import Channel, StrengthOperationType

logger = logging.getLogger(__name__)

# _last_sent 的特殊值：发送被丢弃（冷却/禁用），下次必须重发
_RESEND = -1

_ECLIPTICA_OSC_PREFIX = "/avatar/parameters/DGLAB/ECLIPTICA"


class EclipticaTab(QWidget):
    """VRChat Ecliptica 实时日志联动页签"""

    SETTINGS_KEY = "ecliptica"

    def __init__(self, main_window, log_watcher=None):
        super().__init__()
        self.main_window = main_window

        self.layout = QFormLayout(self)
        self.setLayout(self.layout)

        english_locale = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)

        self.damage_group = QGroupBox(_("ecliptica_tab.title"))
        self.damage_group.setEnabled(False)
        self.damage_layout = QFormLayout()

        # 顶部开关与日志状态行（与 ToN / RUSHDOWN 保持一致：均匀分布居中）
        self.top_row_layout = QHBoxLayout()
        self.enable_checkbox = QCheckBox(_("ecliptica_tab.enable"))
        self.enable_checkbox.stateChanged.connect(self.toggle_linkage)
        self.top_row_layout.addWidget(self.enable_checkbox, 1)

        self._watcher_state = "stopped"
        self._watcher_detail = ""
        self.status_label = QLabel()
        self.status_label.setAlignment(Qt.AlignCenter)
        self.top_row_layout.addWidget(self.status_label, 1)
        self.damage_layout.addRow(self.top_row_layout)

        # 实时游戏信息行（阶段/Boss / 承伤与输出 / 最近受击，均匀分布居中对齐）
        self.info_row_layout = QHBoxLayout()
        self._player_name = ""
        self._mode = "idle"  # idle | lobby | intermission | stage | boss | spectator
        self._stage_name = ""
        self._player_class = ""
        self._boss_name = ""
        self._boss_locked_me = False
        self._total_damage_taken = 0
        self._total_damage_dealt = 0
        self._last_hit_text = ""

        self.stage_label = QLabel()
        self.stage_label.setAlignment(Qt.AlignCenter)
        self.combat_label = QLabel()
        self.combat_label.setAlignment(Qt.AlignCenter)
        self.last_hit_label = QLabel()
        self.last_hit_label.setAlignment(Qt.AlignCenter)
        self.info_row_layout.addWidget(self.stage_label, 1)
        self.info_row_layout.addWidget(self.combat_label, 1)
        self.info_row_layout.addWidget(self.last_hit_label, 1)
        self.damage_layout.addRow(self.info_row_layout)

        # 作用通道 + 核心联动选项
        self.channel_layout = QHBoxLayout()
        self.channel_a_checkbox = QCheckBox("A")
        self.channel_a_checkbox.setChecked(True)
        self.channel_b_checkbox = QCheckBox("B")
        self.channel_b_checkbox.setChecked(False)
        self.ignore_lobby_checkbox = QCheckBox(_("ecliptica_tab.ignore_lobby"))
        self.ignore_lobby_checkbox.setChecked(True)
        self.boss_boost_checkbox = QCheckBox(_("ecliptica_tab.boss_boost"))
        self.boss_boost_checkbox.setChecked(True)
        self.boss_lock_checkbox = QCheckBox(_("ecliptica_tab.boss_lock"))
        self.boss_lock_checkbox.setChecked(True)
        self.boss_kill_reset_checkbox = QCheckBox(_("ecliptica_tab.boss_kill_reset"))
        self.boss_kill_reset_checkbox.setChecked(True)
        self.osc_sync_checkbox = QCheckBox(_("ecliptica_tab.osc_sync"))
        self.osc_sync_checkbox.setChecked(False)

        self.channel_layout.addWidget(self.channel_a_checkbox)
        self.channel_layout.addWidget(self.channel_b_checkbox)
        self.channel_layout.addSpacing(12)
        self.channel_layout.addWidget(self.ignore_lobby_checkbox)
        self.channel_layout.addWidget(self.boss_boost_checkbox)
        self.channel_layout.addWidget(self.boss_lock_checkbox)
        self.channel_layout.addWidget(self.boss_kill_reset_checkbox)
        self.channel_layout.addWidget(self.osc_sync_checkbox)
        self.channel_layout.addStretch()
        self.channels_row_label = QLabel(_("ecliptica_tab.channels") + ":")
        self.damage_layout.addRow(self.channels_row_label, self.channel_layout)

        # 累计伤害进度条
        self.damage_progress_bar = QProgressBar()
        self.damage_progress_bar.setLocale(english_locale)
        self.damage_progress_bar.setRange(0, 100)
        self.damage_progress_bar.setValue(0)
        self.accumulated_row_label = QLabel(_("ecliptica_tab.accumulated_damage") + ":")
        self.damage_layout.addRow(self.accumulated_row_label, self.damage_progress_bar)

        slider_max_width = 450

        # 伤害倍率（10% ~ 300%，默认 100% = 1.00x）
        self.damage_scale_layout = QHBoxLayout()
        self.damage_scale_label = QLabel()
        self.damage_scale_slider = QSlider(Qt.Horizontal)
        self.damage_scale_slider.setLocale(english_locale)
        self.damage_scale_slider.setRange(10, 300)
        self.damage_scale_slider.setValue(100)
        self.damage_scale_slider.setMaximumWidth(slider_max_width)
        self.damage_scale_layout.addWidget(self.damage_scale_label)
        self.damage_scale_layout.addWidget(self.damage_scale_slider)
        self.damage_scale_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.damage_scale_layout)

        # 每秒伤害衰减（0 ~ 20%/s，默认 4）
        self.damage_reduction_layout = QHBoxLayout()
        self.damage_reduction_label = QLabel()
        self.damage_reduction_slider = QSlider(Qt.Horizontal)
        self.damage_reduction_slider.setLocale(english_locale)
        self.damage_reduction_slider.setRange(0, 20)
        self.damage_reduction_slider.setValue(4)
        self.damage_reduction_slider.setMaximumWidth(slider_max_width)
        self.damage_reduction_layout.addWidget(self.damage_reduction_label)
        self.damage_reduction_layout.addWidget(self.damage_reduction_slider)
        self.damage_reduction_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.damage_reduction_layout)

        # 伤害对应强度上限（0 ~ 200，默认 60）
        self.damage_strength_layout = QHBoxLayout()
        self.damage_strength_label = QLabel()
        self.damage_strength_slider = QSlider(Qt.Horizontal)
        self.damage_strength_slider.setLocale(english_locale)
        self.damage_strength_slider.setRange(0, 200)
        self.damage_strength_slider.setValue(60)
        self.damage_strength_slider.setMaximumWidth(slider_max_width)
        self.damage_strength_layout.addWidget(self.damage_strength_label)
        self.damage_strength_layout.addWidget(self.damage_strength_slider)
        self.damage_strength_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.damage_strength_layout)

        # 死亡惩罚强度（0 ~ 100，默认 30）
        self.death_penalty_strength_layout = QHBoxLayout()
        self.death_penalty_strength_label = QLabel()
        self.death_penalty_strength_slider = QSlider(Qt.Horizontal)
        self.death_penalty_strength_slider.setLocale(english_locale)
        self.death_penalty_strength_slider.setRange(0, 100)
        self.death_penalty_strength_slider.setValue(30)
        self.death_penalty_strength_slider.setMaximumWidth(slider_max_width)
        self.death_penalty_strength_layout.addWidget(self.death_penalty_strength_label)
        self.death_penalty_strength_layout.addWidget(self.death_penalty_strength_slider)
        self.death_penalty_strength_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.death_penalty_strength_layout)

        # 死亡惩罚持续时间（0 ~ 30 秒，默认 5 秒）
        self.death_penalty_time_spinbox = QSpinBox()
        self.death_penalty_time_spinbox.setLocale(english_locale)
        self.death_penalty_time_spinbox.setRange(0, 30)
        self.death_penalty_time_spinbox.setValue(5)
        self.penalty_time_row_label = QLabel(_("ecliptica_tab.death_penalty_time") + ":")
        self.damage_layout.addRow(self.penalty_time_row_label, self.death_penalty_time_spinbox)

        self.damage_group.setLayout(self.damage_layout)
        self.layout.addRow(self.damage_group)

        # 内部状态
        self._damage = {Channel.A: 0.0, Channel.B: 0.0}
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._death_penalty_task = None
        self._last_boss_lock_ts = 0.0
        self._last_osc_values = {}

        # 恢复持久化设置后再连接信号
        self.restore_persisted_settings()
        self._update_slider_labels()
        self._refresh_status_label()
        self._refresh_info_labels()

        for slider in (
            self.damage_scale_slider,
            self.damage_reduction_slider,
            self.damage_strength_slider,
            self.death_penalty_strength_slider,
        ):
            slider.valueChanged.connect(self._update_slider_labels)
            slider.valueChanged.connect(lambda _value, s=slider: self.show_tooltip(s))
        self.damage_strength_slider.valueChanged.connect(self._apply_damage_strength)
        self.channel_a_checkbox.toggled.connect(lambda checked: self._on_channel_toggled(Channel.A, checked))
        self.channel_b_checkbox.toggled.connect(lambda checked: self._on_channel_toggled(Channel.B, checked))

        # 设置防抖保存
        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(500)
        self._persist_timer.timeout.connect(self.persist_settings)
        for slider in (
            self.damage_scale_slider,
            self.damage_reduction_slider,
            self.damage_strength_slider,
            self.death_penalty_strength_slider,
        ):
            slider.valueChanged.connect(self._schedule_persist)
        self.death_penalty_time_spinbox.valueChanged.connect(self._schedule_persist)
        for cb in (
            self.channel_a_checkbox,
            self.channel_b_checkbox,
            self.ignore_lobby_checkbox,
            self.boss_boost_checkbox,
            self.boss_lock_checkbox,
            self.boss_kill_reset_checkbox,
            self.osc_sync_checkbox,
        ):
            cb.toggled.connect(self._schedule_persist)
        self.osc_sync_checkbox.toggled.connect(lambda _checked: self._sync_ecliptica_osc())

        # 每秒伤害衰减定时器
        self.damage_timer = QTimer(self)
        self.damage_timer.timeout.connect(self.reduce_damage)

        # 日志监听器
        self.log_watcher = log_watcher if log_watcher is not None else EclipticaLogWatcher(parent=self)
        self.log_watcher.event_received.connect(self.handle_ecliptica_event)
        self.log_watcher.context_updated.connect(self._on_context_updated)
        self.log_watcher.status_changed.connect(self._on_watcher_status_changed)

    # ==================== 设置持久化 ====================

    def restore_persisted_settings(self):
        try:
            saved = self.main_window.settings.get(self.SETTINGS_KEY)
        except AttributeError:
            return
        if not isinstance(saved, dict):
            return

        def restore_int(widget, key):
            value = saved.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                widget.setValue(max(widget.minimum(), min(widget.maximum(), int(value))))

        restore_int(self.damage_scale_slider, "damage_scale")
        restore_int(self.damage_reduction_slider, "damage_reduction")
        restore_int(self.damage_strength_slider, "damage_strength")
        restore_int(self.death_penalty_strength_slider, "death_penalty_strength")
        restore_int(self.death_penalty_time_spinbox, "death_penalty_time")

        for key, checkbox in (
            ("channel_a", self.channel_a_checkbox),
            ("channel_b", self.channel_b_checkbox),
            ("ignore_lobby", self.ignore_lobby_checkbox),
            ("boss_boost", self.boss_boost_checkbox),
            ("boss_lock", self.boss_lock_checkbox),
            ("boss_kill_reset", self.boss_kill_reset_checkbox),
            ("osc_sync", self.osc_sync_checkbox),
        ):
            if isinstance(saved.get(key), bool):
                checkbox.setChecked(saved[key])

    def _schedule_persist(self, *_args):
        self._persist_timer.start()

    def persist_settings(self):
        try:
            self.main_window.settings[self.SETTINGS_KEY] = {
                "damage_scale": self.damage_scale_slider.value(),
                "damage_reduction": self.damage_reduction_slider.value(),
                "damage_strength": self.damage_strength_slider.value(),
                "death_penalty_strength": self.death_penalty_strength_slider.value(),
                "death_penalty_time": self.death_penalty_time_spinbox.value(),
                "channel_a": self.channel_a_checkbox.isChecked(),
                "channel_b": self.channel_b_checkbox.isChecked(),
                "ignore_lobby": self.ignore_lobby_checkbox.isChecked(),
                "boss_boost": self.boss_boost_checkbox.isChecked(),
                "boss_lock": self.boss_lock_checkbox.isChecked(),
                "boss_kill_reset": self.boss_kill_reset_checkbox.isChecked(),
                "osc_sync": self.osc_sync_checkbox.isChecked(),
            }
            if hasattr(self.main_window, "save_settings"):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存 Ecliptica 设置失败: {e}")

    # ==================== UI 辅助 ====================

    def _update_slider_labels(self, *_args):
        scale = self.damage_scale_slider.value() / 100.0
        self.damage_scale_label.setText(f"{_('ecliptica_tab.damage_scale')}: {scale:.2f}x")
        self.damage_reduction_label.setText(
            f"{_('ecliptica_tab.damage_reduction')}: {self.damage_reduction_slider.value()} / 20"
        )
        self.damage_strength_label.setText(
            f"{_('ecliptica_tab.damage_strength')}: {self.damage_strength_slider.value()} / 200"
        )
        self.death_penalty_strength_label.setText(
            f"{_('ecliptica_tab.death_penalty')}: {self.death_penalty_strength_slider.value()} / 100"
        )

    def _refresh_status_label(self):
        prefix = _("ecliptica_tab.log_status") + ": "
        state = self._watcher_state
        if state == "watching_active":
            room = self._watcher_detail or "Ecliptica"
            self.status_label.setText(prefix + _("ecliptica_tab.status_active").format(room=room))
            self.status_label.setStyleSheet("color: green; font-weight: bold;")
        elif state == "watching_idle":
            room = self._watcher_detail or _("ecliptica_tab.unknown")
            self.status_label.setText(prefix + _("ecliptica_tab.status_idle").format(room=room))
            self.status_label.setStyleSheet("color: #d48806;")
        elif state == "waiting":
            self.status_label.setText(prefix + _("ecliptica_tab.status_waiting"))
            self.status_label.setStyleSheet("color: orange;")
        else:
            self.status_label.setText(prefix + _("ecliptica_tab.status_stopped"))
            self.status_label.setStyleSheet("color: gray;")

    def _format_mode_text(self) -> str:
        if self._mode == "boss" and self._boss_name:
            return f"Boss: {self._boss_name}"
        if self._mode == "stage":
            stage = self._stage_name or "-"
            return f"{_('ecliptica_tab.stage')}: {stage}"
        if self._mode == "intermission":
            return _("ecliptica_tab.mode_intermission")
        if self._mode == "lobby":
            return _("ecliptica_tab.mode_lobby")
        if self._mode == "spectator":
            return _("ecliptica_tab.mode_spectator")
        return f"{_('ecliptica_tab.stage')}: -"

    def _refresh_info_labels(self):
        mode_text = self._format_mode_text()
        if self._player_class:
            mode_text = f"{mode_text}  ({self._player_class})"
        self.stage_label.setText(mode_text)

        lock_tag = f"  [{_('ecliptica_tab.boss_locked')}]" if self._boss_locked_me else ""
        self.combat_label.setText(
            f"{_('ecliptica_tab.taken')}: {self._total_damage_taken}  |  "
            f"{_('ecliptica_tab.dealt')}: {self._total_damage_dealt}{lock_tag}"
        )
        hit_text = self._last_hit_text or "-"
        self.last_hit_label.setText(f"{_('ecliptica_tab.last_hit')}: {hit_text}")
        self._sync_ecliptica_osc()

    def _sync_progress_bar(self):
        channels = self.target_channels()
        if channels:
            peak = max(self._damage[ch] for ch in channels)
        else:
            peak = max(self._damage.values())
        self.damage_progress_bar.setValue(int(round(max(0.0, min(100.0, peak)))))
        self._sync_ecliptica_osc()

    def _sync_ecliptica_osc(self):
        """将当前 Ecliptica 状态同步为 VRChat Avatar OSC 参数（不碰 ChatBox）"""
        if not getattr(self, "osc_sync_checkbox", None) or not self.osc_sync_checkbox.isChecked():
            return
        controller = getattr(self.main_window, "controller", None)
        osc_client = getattr(controller, "osc_client", None) if controller is not None else None
        if osc_client is None:
            return

        dmg_norm = round(self.damage_progress_bar.value() / 100.0, 4)
        payload = {
            f"{_ECLIPTICA_OSC_PREFIX}/InWorld": bool(self._watcher_state == "watching_active"),
            f"{_ECLIPTICA_OSC_PREFIX}/InCombat": bool(self._mode in ("stage", "boss")),
            f"{_ECLIPTICA_OSC_PREFIX}/Boss": bool(self._mode == "boss"),
            f"{_ECLIPTICA_OSC_PREFIX}/BossLocked": bool(self._boss_locked_me),
            f"{_ECLIPTICA_OSC_PREFIX}/Damage": dmg_norm,
        }
        for address, value in payload.items():
            if self._last_osc_values.get(address) == value:
                continue
            try:
                osc_client.send_message(address, value)
                self._last_osc_values[address] = value
            except Exception as e:
                logger.debug(f"Ecliptica OSC 参数发送失败 {address}: {e}")

    def show_tooltip(self, slider):
        value = slider.value()
        slider_range = slider.maximum() - slider.minimum()
        if slider_range <= 0:
            return
        slider_pos = (value - slider.minimum()) / slider_range * slider.width()
        global_pos = slider.mapToGlobal(slider.rect().topLeft())
        text = f"{value / 100.0:.2f}x" if slider is self.damage_scale_slider else f"{value}"
        QToolTip.showText(
            QPoint(int(global_pos.x() + slider_pos - 15), global_pos.y() - 40),
            text,
            slider,
        )

    # ==================== 通道与强度下发 ====================

    def target_channels(self):
        channels = []
        if self.channel_a_checkbox.isChecked():
            channels.append(Channel.A)
        if self.channel_b_checkbox.isChecked():
            channels.append(Channel.B)
        return channels

    def _active_controller(self):
        controller = getattr(self.main_window, "controller", None)
        if controller is None or not getattr(self.main_window, "app_status_online", False):
            return None
        if not controller.last_strength or getattr(controller, "emergency_active", False):
            return None
        if not controller.enable_ton_commands:
            for channel in self._last_sent:
                if self._last_sent[channel] is not None:
                    self._last_sent[channel] = _RESEND
            return None
        return controller

    @property
    def death_penalty_active(self):
        return self._death_penalty_task is not None and not self._death_penalty_task.done()

    def damage_to_strength(self, damage_percent, channel_limit):
        strength = math.floor(0.01 * damage_percent * self.damage_strength_slider.value())
        return max(0, min(strength, channel_limit))

    def _apply_damage_strength(self, *_args):
        if not self.enable_checkbox.isChecked() or self.death_penalty_active:
            return
        controller = self._active_controller()
        if controller is None or controller.fire_mode_active:
            return
        for channel in self.target_channels():
            limit = controller.channel_limit(channel)
            if limit is None:
                continue
            target = self.damage_to_strength(self._damage[channel], limit)
            last = self._last_sent[channel]
            if last == target:
                continue
            if last is None and target == 0:
                continue
            self._send_strength(controller, channel, target)

    def _send_strength(self, controller, channel, target):
        self._last_sent[channel] = target

        async def send():
            ok = await controller.add_command(
                CommandType.TON_COMMAND,
                channel,
                StrengthOperationType.SET_TO,
                target,
                f"ecliptica_damage_{channel.name}",
            )
            if ok is False and self._last_sent.get(channel) == target:
                self._last_sent[channel] = _RESEND

        asyncio.ensure_future(send())

    def _on_channel_toggled(self, channel, checked):
        if checked:
            self._sync_progress_bar()
            self._apply_damage_strength()
            return
        controller = self._active_controller()
        if controller is not None and self._last_sent[channel] not in (None, 0):
            self._send_strength(controller, channel, 0)
        self._damage[channel] = 0.0
        self._last_sent[channel] = None
        self._sync_progress_bar()

    # ==================== 开关与日志事件处理 ====================

    def toggle_linkage(self, enabled):
        if enabled:
            logger.info("启用 Ecliptica 实时日志联动")
            self.log_watcher.start()
            self.damage_timer.start(1000)
        else:
            logger.info("关闭 Ecliptica 实时日志联动")
            self.stop_linkage()

    def stop_linkage(self):
        self.log_watcher.stop()
        self.damage_timer.stop()
        self._cancel_death_penalty()
        self._boss_locked_me = False
        self._last_osc_values.clear()
        self.reset_damage(force=True)
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._refresh_info_labels()

    def _on_context_updated(self, ctx):
        if ctx.get("player"):
            self._player_name = ctx["player"]
        self._mode = ctx.get("mode", "idle") or "idle"
        self._stage_name = ctx.get("stage", "") or ""
        self._player_class = ctx.get("player_class", "") or ""
        self._boss_name = ctx.get("boss", "") or ""
        self._boss_locked_me = False
        self._refresh_info_labels()

    def _on_watcher_status_changed(self, state, detail):
        self._watcher_state = state
        self._watcher_detail = detail
        self._refresh_status_label()

    def _is_non_combat_filtered(self) -> bool:
        if self._mode == "spectator":
            return True
        if self.ignore_lobby_checkbox.isChecked() and self._mode in ("lobby", "intermission"):
            return True
        return False

    def _is_boss_object(self, obj_name: str) -> bool:
        low_obj = (obj_name or "").lower()
        if not low_obj:
            return False
        if self._boss_name:
            base = self._boss_name.lower()
            if base in low_obj:
                return True
        return "boss" in low_obj

    def handle_ecliptica_event(self, event: EclipticaEvent):
        if not self.enable_checkbox.isChecked():
            return

        kind = event.kind
        data = event.data

        if kind == "world_enter":
            if not data.get("is_ecliptica"):
                self._reset_session_state(cancel_death=True, mode="idle")
            else:
                self._reset_session_state(cancel_death=True, mode="lobby")
            return

        if kind == "world_leave":
            self._reset_session_state(cancel_death=True, mode="idle")
            return

        if kind == "auth_player":
            self._player_name = data.get("player", self._player_name)
            return

        if kind == "stage":
            prev_mode = self._mode
            self._mode = "stage"
            self._stage_name = data.get("stage", "")
            self._player_class = data.get("player_class", self._player_class)
            self._boss_name = ""
            self._boss_locked_me = False
            if prev_mode in ("idle", "lobby", "spectator"):
                self._total_damage_taken = 0
                self._total_damage_dealt = 0
                self._last_hit_text = ""
            self._refresh_info_labels()
            return

        if kind == "boss_fight":
            self._mode = "boss"
            self._boss_name = data.get("boss", "")
            self._boss_locked_me = False
            self._refresh_info_labels()
            return

        if kind == "boss_dead":
            dead_name = data.get("boss", "")
            is_final = bool(data.get("is_final", False))
            if dead_name == self._boss_name or is_final:
                self._boss_locked_me = False
                self._boss_name = ""
                self._mode = "lobby" if is_final else "stage"
                self._last_hit_text = _("ecliptica_tab.boss_killed").format(boss=dead_name or "Boss")
                if self.boss_kill_reset_checkbox.isChecked() and not self.death_penalty_active:
                    self.reset_damage()
                self._refresh_info_labels()
            return

        if kind == "intermission":
            self._mode = "intermission"
            self._boss_name = ""
            self._boss_locked_me = False
            if not self.death_penalty_active:
                self.reset_damage()
            self._refresh_info_labels()
            return

        if kind == "lobby":
            self._mode = "lobby"
            self._stage_name = ""
            self._boss_name = ""
            self._boss_locked_me = False
            if not self.death_penalty_active:
                self.reset_damage()
            self._refresh_info_labels()
            return

        if kind == "spectator":
            self._mode = "spectator"
            self._boss_locked_me = False
            if not self.death_penalty_active:
                self.reset_damage()
            self._refresh_info_labels()
            return

        if kind == "damage_dealt":
            if not self._is_non_combat_filtered():
                self._total_damage_dealt += int(data.get("amount", 0))
                self._refresh_info_labels()
            return

        if kind == "ownership":
            obj_name = data.get("object", "")
            player_name = data.get("player", "")
            if self._mode == "boss" and self._is_boss_object(obj_name):
                locked_me = bool(self._player_name and player_name == self._player_name)
                was_locked = self._boss_locked_me
                self._boss_locked_me = locked_me
                if locked_me and not was_locked and self.boss_lock_checkbox.isChecked():
                    now = time.monotonic()
                    if (now - self._last_boss_lock_ts) >= 3.0:
                        self._last_boss_lock_ts = now
                        self._last_hit_text = _("ecliptica_tab.boss_lock_hit")
                        self.accumulate_damage(12.0, channels=self.target_channels())
                self._refresh_info_labels()
            return

        if kind == "damage_taken":
            if self._is_non_combat_filtered():
                return
            amount = float(data.get("amount", 0.0))
            if amount <= 0:
                return
            source = str(data.get("source", "unknown"))
            self._total_damage_taken += int(round(amount))
            self._last_hit_text = f"{source} -{int(round(amount))}"
            self._refresh_info_labels()

            scaled = amount * (self.damage_scale_slider.value() / 100.0)
            if self._mode == "boss" and self.boss_boost_checkbox.isChecked():
                scaled *= 1.25
            self.accumulate_damage(scaled, channels=self.target_channels())
            return

        if kind == "death":
            if self._is_non_combat_filtered():
                return
            self._boss_locked_me = False
            self._last_hit_text = _("ecliptica_tab.player_dead")
            self._refresh_info_labels()
            self.start_death_penalty()
            return

    def _reset_session_state(self, cancel_death: bool, mode: str):
        if cancel_death:
            self._cancel_death_penalty()
        self._mode = mode
        self._stage_name = ""
        self._boss_name = ""
        self._boss_locked_me = False
        self._total_damage_taken = 0
        self._total_damage_dealt = 0
        self._last_hit_text = ""
        self.reset_damage(force=True)
        self._refresh_info_labels()

    # ==================== 伤害累计与衰减 ====================

    def accumulate_damage(self, value: float, channels=None):
        if value <= 0 or self.death_penalty_active:
            return
        targets = self.target_channels() if channels is None else list(channels)
        if not targets:
            return
        for ch in targets:
            self._damage[ch] = min(100.0, self._damage[ch] + value)
        self._sync_progress_bar()
        self._apply_damage_strength()

    def reduce_damage(self):
        if self.death_penalty_active:
            return
        step = float(self.damage_reduction_slider.value())
        if step <= 0:
            self._apply_damage_strength()
            return
        changed = False
        for ch in (Channel.A, Channel.B):
            if self._damage[ch] > 0:
                self._damage[ch] = max(0.0, self._damage[ch] - step)
                changed = True
        if changed:
            self._sync_progress_bar()
        self._apply_damage_strength()

    def reset_damage(self, force: bool = False):
        self._damage = {Channel.A: 0.0, Channel.B: 0.0}
        self._sync_progress_bar()
        controller = self._active_controller()
        if controller is None:
            return
        for channel in (Channel.A, Channel.B):
            last = self._last_sent[channel]
            if last in (None, 0):
                continue
            if force or channel in self.target_channels():
                self._send_strength(controller, channel, 0)

    # ==================== 死亡惩罚与急停 ====================

    def start_death_penalty(self):
        if self.death_penalty_active:
            logger.debug("Ecliptica 死亡惩罚进行中，忽略重复死亡事件")
            return
        self._death_penalty_task = asyncio.ensure_future(self.trigger_death_penalty())

    async def trigger_death_penalty(self):
        penalty_strength = self.death_penalty_strength_slider.value()
        penalty_time = self.death_penalty_time_spinbox.value()
        channels = self.target_channels()
        logger.warning(
            f"Ecliptica 触发死亡惩罚: 强度={penalty_strength}, 时间={penalty_time}s, "
            f"通道={[c.name for c in channels]}"
        )
        for ch in channels:
            self._damage[ch] = 100.0
        self._sync_progress_bar()

        controller = self._active_controller()
        try:
            if controller is not None and channels and penalty_time > 0:
                for channel in channels:
                    self._last_sent[channel] = penalty_strength
                await controller.handle_ton_death(
                    penalty_strength, penalty_time, channels=channels, restore_strength=0
                )
                for channel in channels:
                    self._last_sent[channel] = 0
            elif penalty_time > 0:
                await asyncio.sleep(penalty_time)
        finally:
            self._damage = {Channel.A: 0.0, Channel.B: 0.0}
            self._sync_progress_bar()

    def _cancel_death_penalty(self):
        if self.death_penalty_active:
            self._death_penalty_task.cancel()
        self._death_penalty_task = None

    def on_emergency_stop(self):
        """急停：取消死亡惩罚、清零累计伤害并释放通道接管"""
        self._cancel_death_penalty()
        self._boss_locked_me = False
        self._damage = {Channel.A: 0.0, Channel.B: 0.0}
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._sync_progress_bar()
        self._refresh_info_labels()

    # ==================== 国际化 ====================

    def update_ui_texts(self):
        self.damage_group.setTitle(_("ecliptica_tab.title"))
        self.enable_checkbox.setText(_("ecliptica_tab.enable"))
        self.channels_row_label.setText(_("ecliptica_tab.channels") + ":")
        self.ignore_lobby_checkbox.setText(_("ecliptica_tab.ignore_lobby"))
        self.boss_boost_checkbox.setText(_("ecliptica_tab.boss_boost"))
        self.boss_lock_checkbox.setText(_("ecliptica_tab.boss_lock"))
        self.boss_kill_reset_checkbox.setText(_("ecliptica_tab.boss_kill_reset"))
        self.osc_sync_checkbox.setText(_("ecliptica_tab.osc_sync"))
        self.accumulated_row_label.setText(_("ecliptica_tab.accumulated_damage") + ":")
        self.penalty_time_row_label.setText(_("ecliptica_tab.death_penalty_time") + ":")
        self._update_slider_labels()
        self._refresh_status_label()
        self._refresh_info_labels()
