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
from i18n import translate as _
from pydglab_ws import Channel, StrengthOperationType
from rushdown_log_watcher import RushdownEvent, RushdownLogWatcher

logger = logging.getLogger(__name__)

# _last_sent 的特殊值：发送被丢弃（冷却/禁用），下次必须重发
_RESEND = -1

# 无方向性的持续/范围伤害来源（总是作用于全部所选通道）
_OMNI_SOURCES = frozenset({"burn", "gas", "bleed"})


class RushdownTab(QWidget):
    """VRChat RUSHDOWN ([GiboKF]) 实时日志联动页签"""

    SETTINGS_KEY = "rushdown"

    def __init__(self, main_window, log_watcher=None):
        super().__init__()
        self.main_window = main_window

        self.layout = QFormLayout(self)
        self.setLayout(self.layout)

        english_locale = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)

        self.damage_group = QGroupBox(_("rushdown_tab.title"))
        self.damage_group.setEnabled(False)
        self.damage_layout = QFormLayout()

        # 顶部开关与状态行
        self.top_row_layout = QHBoxLayout()
        self.enable_checkbox = QCheckBox(_("rushdown_tab.enable"))
        self.enable_checkbox.stateChanged.connect(self.toggle_linkage)
        self.top_row_layout.addWidget(self.enable_checkbox)

        self._watcher_state = "stopped"
        self._watcher_detail = ""
        self.status_label = QLabel()
        self.top_row_layout.addWidget(self.status_label)
        self.top_row_layout.addStretch()
        self.damage_layout.addRow(self.top_row_layout)

        # 实时游戏信息行（玩家 / 波次 / 血量护甲 / 最近受击）
        self.info_row_layout = QHBoxLayout()
        self._player_name = ""
        self._current_wave = 0
        self._is_boss_wave = False
        self._current_hp = None
        self._current_armor = None
        self._last_hit_text = ""

        self.player_label = QLabel()
        self.vitals_label = QLabel()
        self.last_hit_label = QLabel()
        self.info_row_layout.addWidget(self.player_label)
        self.info_row_layout.addWidget(self.vitals_label)
        self.info_row_layout.addWidget(self.last_hit_label)
        self.info_row_layout.addStretch()
        self.damage_layout.addRow(self.info_row_layout)

        # 作用通道 + 特色开关
        self.channel_layout = QHBoxLayout()
        self.channel_a_checkbox = QCheckBox("A")
        self.channel_a_checkbox.setChecked(True)
        self.channel_b_checkbox = QCheckBox("B")
        self.channel_b_checkbox.setChecked(False)
        self.directional_checkbox = QCheckBox(_("rushdown_tab.directional"))
        self.directional_checkbox.setChecked(False)
        self.heal_reduces_checkbox = QCheckBox(_("rushdown_tab.heal_reduces"))
        self.heal_reduces_checkbox.setChecked(True)
        self.ride_boost_checkbox = QCheckBox(_("rushdown_tab.ride_boost"))
        self.ride_boost_checkbox.setChecked(True)

        self.channel_layout.addWidget(self.channel_a_checkbox)
        self.channel_layout.addWidget(self.channel_b_checkbox)
        self.channel_layout.addSpacing(12)
        self.channel_layout.addWidget(self.directional_checkbox)
        self.channel_layout.addWidget(self.heal_reduces_checkbox)
        self.channel_layout.addWidget(self.ride_boost_checkbox)
        self.channel_layout.addStretch()
        self.channels_row_label = QLabel(_("rushdown_tab.channels") + ":")
        self.damage_layout.addRow(self.channels_row_label, self.channel_layout)

        # 累计伤害进度条
        self.damage_progress_bar = QProgressBar()
        self.damage_progress_bar.setLocale(english_locale)
        self.damage_progress_bar.setRange(0, 100)
        self.damage_progress_bar.setValue(0)
        self.accumulated_row_label = QLabel(_("rushdown_tab.accumulated_damage") + ":")
        self.damage_layout.addRow(self.accumulated_row_label, self.damage_progress_bar)

        slider_max_width = 450

        # 伤害倍率（百分比表示：20% ~ 300%，默认 100% = 1.0x）
        self.damage_scale_layout = QHBoxLayout()
        self.damage_scale_label = QLabel()
        self.damage_scale_slider = QSlider(Qt.Horizontal)
        self.damage_scale_slider.setLocale(english_locale)
        self.damage_scale_slider.setRange(20, 300)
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
        self.penalty_time_row_label = QLabel(_("rushdown_tab.death_penalty_time") + ":")
        self.damage_layout.addRow(self.penalty_time_row_label, self.death_penalty_time_spinbox)

        self.damage_group.setLayout(self.damage_layout)
        self.layout.addRow(self.damage_group)

        # 内部状态
        self._damage = {Channel.A: 0.0, Channel.B: 0.0}
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._death_penalty_task = None
        self._riding = False
        self._last_primary_hit_ts = 0.0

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
            self.directional_checkbox,
            self.heal_reduces_checkbox,
            self.ride_boost_checkbox,
        ):
            cb.toggled.connect(self._schedule_persist)

        # 每秒伤害衰减定时器
        self.damage_timer = QTimer(self)
        self.damage_timer.timeout.connect(self.reduce_damage)

        # 日志监听器
        self.log_watcher = log_watcher if log_watcher is not None else RushdownLogWatcher(parent=self)
        self.log_watcher.event_received.connect(self.handle_rushdown_event)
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
            ("directional", self.directional_checkbox),
            ("heal_reduces", self.heal_reduces_checkbox),
            ("ride_boost", self.ride_boost_checkbox),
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
                "directional": self.directional_checkbox.isChecked(),
                "heal_reduces": self.heal_reduces_checkbox.isChecked(),
                "ride_boost": self.ride_boost_checkbox.isChecked(),
            }
            if hasattr(self.main_window, "save_settings"):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存 RUSHDOWN 设置失败: {e}")

    # ==================== UI 辅助 ====================

    def _update_slider_labels(self, *_args):
        scale = self.damage_scale_slider.value() / 100.0
        self.damage_scale_label.setText(f"{_('rushdown_tab.damage_scale')}: {scale:.2f}x")
        self.damage_reduction_label.setText(
            f"{_('rushdown_tab.damage_reduction')}: {self.damage_reduction_slider.value()} / 20"
        )
        self.damage_strength_label.setText(
            f"{_('rushdown_tab.damage_strength')}: {self.damage_strength_slider.value()} / 200"
        )
        self.death_penalty_strength_label.setText(
            f"{_('rushdown_tab.death_penalty')}: {self.death_penalty_strength_slider.value()} / 100"
        )

    def _refresh_status_label(self):
        prefix = _("rushdown_tab.log_status") + ": "
        state = self._watcher_state
        if state == "watching_active":
            room = self._watcher_detail or "RUSHDOWN"
            self.status_label.setText(prefix + _("rushdown_tab.status_active").format(room=room))
            self.status_label.setStyleSheet("color: green; font-weight: bold;")
        elif state == "watching_idle":
            room = self._watcher_detail or _("rushdown_tab.unknown")
            self.status_label.setText(prefix + _("rushdown_tab.status_idle").format(room=room))
            self.status_label.setStyleSheet("color: #d48806;")
        elif state == "waiting":
            self.status_label.setText(prefix + _("rushdown_tab.status_waiting"))
            self.status_label.setStyleSheet("color: orange;")
        else:
            self.status_label.setText(prefix + _("rushdown_tab.status_stopped"))
            self.status_label.setStyleSheet("color: gray;")

    def _refresh_info_labels(self):
        name = self._player_name or _("rushdown_tab.unknown")
        if self._current_wave > 0:
            wave_str = f"{self._current_wave} (Boss)" if self._is_boss_wave else str(self._current_wave)
        else:
            wave_str = "-"
        self.player_label.setText(
            f"{_('rushdown_tab.player')}: {name}  |  {_('rushdown_tab.wave')}: {wave_str}"
        )
        hp_str = "--" if self._current_hp is None else f"{max(0, int(round(self._current_hp)))}"
        arm_str = "--" if self._current_armor is None else f"{max(0, int(round(self._current_armor)))}"
        ride_suffix = f"  [{_('rushdown_tab.riding')}]" if self._riding else ""
        self.vitals_label.setText(f"HP: {hp_str}  |  Armor: {arm_str}{ride_suffix}")
        hit_text = self._last_hit_text or "-"
        self.last_hit_label.setText(f"{_('rushdown_tab.last_hit')}: {hit_text}")

    def _sync_progress_bar(self):
        channels = self.target_channels()
        if channels:
            peak = max(self._damage[ch] for ch in channels)
        else:
            peak = max(self._damage.values())
        self.damage_progress_bar.setValue(int(round(max(0.0, min(100.0, peak)))))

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

    def resolve_hit_channels(self, yaw, src):
        """根据受击方向与来源决定本次受击作用的通道列表"""
        channels = self.target_channels()
        if (
            not self.directional_checkbox.isChecked()
            or len(channels) < 2
            or yaw is None
            or src in _OMNI_SOURCES
        ):
            return channels
        # 左侧受击(yaw < -15°)主作用于 A，右侧受击(yaw > 15°)主作用于 B，正前/正后双通道
        if -165.0 < yaw < -15.0:
            return [Channel.A]
        if 15.0 < yaw < 165.0:
            return [Channel.B]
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
                f"rushdown_damage_{channel.name}",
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
            logger.info("启用 RUSHDOWN 实时日志联动")
            self.log_watcher.start()
            self.damage_timer.start(1000)
        else:
            logger.info("关闭 RUSHDOWN 实时日志联动")
            self.stop_linkage()

    def stop_linkage(self):
        self.log_watcher.stop()
        self.damage_timer.stop()
        self._cancel_death_penalty()
        self._riding = False
        self.reset_damage(force=True)
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._refresh_info_labels()

    def _on_context_updated(self, ctx):
        if ctx.get("player"):
            self._player_name = ctx["player"]
        self._current_wave = int(ctx.get("wave", 0) or 0)
        self._is_boss_wave = bool(ctx.get("is_boss", False))
        self._refresh_info_labels()

    def _on_watcher_status_changed(self, state, detail):
        self._watcher_state = state
        self._watcher_detail = detail
        self._refresh_status_label()

    def handle_rushdown_event(self, event: RushdownEvent):
        if not self.enable_checkbox.isChecked():
            return

        kind = event.kind
        data = event.data

        if kind == "world_enter":
            if not data.get("is_rushdown"):
                # 离开 RUSHDOWN 地图：立即取消死亡惩罚并归零
                self._cancel_death_penalty()
                self._riding = False
                self.reset_damage(force=True)
                self._current_hp = None
                self._current_armor = None
                self._last_hit_text = ""
                self._refresh_info_labels()
            return

        if kind == "player_join":
            self._player_name = data.get("name", self._player_name)
            if data.get("wave"):
                self._current_wave = data["wave"]
            self._refresh_info_labels()
            return

        if kind == "wave":
            self._current_wave = data.get("wave", self._current_wave)
            self._is_boss_wave = bool(data.get("boss", False))
            if data.get("state") == "run_end":
                self._riding = False
                if not self.death_penalty_active:
                    self.reset_damage()
            self._refresh_info_labels()
            return

        if kind == "hit":
            now = time.monotonic()
            if data.get("fallback") and (now - self._last_primary_hit_ts) < 0.35:
                return
            if not data.get("fallback"):
                self._last_primary_hit_ts = now

            dmg = float(data.get("dmg", 0.0))
            src = str(data.get("src", "unknown"))
            yaw = data.get("yaw")
            self._current_hp = data.get("hp", self._current_hp)
            self._current_armor = data.get("armor", self._current_armor)
            self._last_hit_text = f"{src} -{dmg:.1f}"
            self._refresh_info_labels()

            scaled = dmg * (self.damage_scale_slider.value() / 100.0)
            channels = self.resolve_hit_channels(yaw, src)
            self.accumulate_damage(scaled, channels=channels)
            return

        if kind == "heal":
            add = float(data.get("add", 0.0))
            if "hp" in data:
                self._current_hp = data["hp"]
            self._refresh_info_labels()
            if self.heal_reduces_checkbox.isChecked() and add > 0 and not self.death_penalty_active:
                reduce_amount = add * (self.damage_scale_slider.value() / 100.0)
                changed = False
                for ch in self.target_channels():
                    new_val = max(0.0, self._damage[ch] - reduce_amount)
                    if new_val != self._damage[ch]:
                        self._damage[ch] = new_val
                        changed = True
                if changed:
                    self._sync_progress_bar()
                    self._apply_damage_strength()
            return

        if kind == "ride":
            ev = data.get("ev")
            if ev == "on":
                self._riding = True
                self._refresh_info_labels()
                if self.ride_boost_checkbox.isChecked():
                    self.accumulate_damage(15.0, channels=self.target_channels())
            elif ev == "off":
                self._riding = False
                self._refresh_info_labels()
            elif ev == "bite":
                if data.get("hp") is not None:
                    self._current_hp = data["hp"]
                    self._refresh_info_labels()
            return

        if kind == "death":
            self._riding = False
            self._current_hp = 0.0
            self._refresh_info_labels()
            self.start_death_penalty()
            return

        if kind == "revive":
            self._riding = False
            if data.get("hp") is not None:
                self._current_hp = data["hp"]
            self._refresh_info_labels()
            if not self.death_penalty_active:
                self.reset_damage()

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
        """每秒按设定值衰减累计伤害（被 Boss 扑倒期间暂停衰减）"""
        if self.death_penalty_active or (self._riding and self.ride_boost_checkbox.isChecked()):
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
            logger.debug("RUSHDOWN 死亡惩罚进行中，忽略重复死亡事件")
            return
        self._death_penalty_task = asyncio.ensure_future(self.trigger_death_penalty())

    async def trigger_death_penalty(self):
        penalty_strength = self.death_penalty_strength_slider.value()
        penalty_time = self.death_penalty_time_spinbox.value()
        channels = self.target_channels()
        logger.warning(
            f"RUSHDOWN 触发死亡惩罚: 强度={penalty_strength}, 时间={penalty_time}s, "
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
        self._riding = False
        self._damage = {Channel.A: 0.0, Channel.B: 0.0}
        self._last_sent = {Channel.A: None, Channel.B: None}
        self._sync_progress_bar()
        self._refresh_info_labels()

    # ==================== 国际化 ====================

    def update_ui_texts(self):
        self.damage_group.setTitle(_("rushdown_tab.title"))
        self.enable_checkbox.setText(_("rushdown_tab.enable"))
        self.channels_row_label.setText(_("rushdown_tab.channels") + ":")
        self.directional_checkbox.setText(_("rushdown_tab.directional"))
        self.heal_reduces_checkbox.setText(_("rushdown_tab.heal_reduces"))
        self.ride_boost_checkbox.setText(_("rushdown_tab.ride_boost"))
        self.accumulated_row_label.setText(_("rushdown_tab.accumulated_damage") + ":")
        self.penalty_time_row_label.setText(_("rushdown_tab.death_penalty_time") + ":")
        self._update_slider_labels()
        self._refresh_status_label()
        self._refresh_info_labels()
