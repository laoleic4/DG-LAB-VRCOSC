"""
cheese_shocking_tab.py - 芝士台球 / ShockingManager 系地图联动页签

同时支持：
1. 芝士台球系 VRChat 日志触发（[DGLABCheeseShocking]LocalShocking调用）
2. ShockingManager / Shocking-VRChat 兼容本地 HTTP 接口（默认 127.0.0.1:8800）
"""

import asyncio
import logging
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

from cheese_shocking_bridge import (
    CheeseLogWatcher,
    CheeseShockEvent,
    ShockingHTTPServer,
)
from command_types import CommandType
from i18n import translate as _
from services.device_types import Channel, StrengthOperationType

logger = logging.getLogger(__name__)


class CheeseShockingTab(QWidget):
    """芝士台球 / ShockingManager 系 VRChat 地图联动页签"""

    SETTINGS_KEY = "cheese_shocking"

    def __init__(self, main_window, log_watcher=None, http_server=None):
        super().__init__()
        self.main_window = main_window

        self.layout = QFormLayout(self)
        self.setLayout(self.layout)

        english_locale = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)

        self.damage_group = QGroupBox(_("cheese_tab.title"))
        self.damage_group.setEnabled(False)
        self.damage_layout = QFormLayout()

        # 第 1 行：芝士日志开关 + 日志状态（居中对齐）
        self.log_row_layout = QHBoxLayout()
        self.enable_log_checkbox = QCheckBox(_("cheese_tab.enable_log"))
        self.enable_log_checkbox.stateChanged.connect(self.toggle_log_watcher)
        self.log_row_layout.addWidget(self.enable_log_checkbox, 1)

        self._log_state = "stopped"
        self._log_detail = ""
        self.log_status_label = QLabel()
        self.log_status_label.setAlignment(Qt.AlignCenter)
        self.log_row_layout.addWidget(self.log_status_label, 1)
        self.damage_layout.addRow(self.log_row_layout)

        # 第 2 行：ShockingManager HTTP 开关 + 端口 + 仅限 VRChat UA + HTTP 状态
        self.http_row_layout = QHBoxLayout()
        self.enable_http_checkbox = QCheckBox(_("cheese_tab.enable_http"))
        self.enable_http_checkbox.stateChanged.connect(self.toggle_http_server)
        self.http_row_layout.addWidget(self.enable_http_checkbox)

        self.http_port_label = QLabel(_("cheese_tab.http_port") + ":")
        self.http_port_spinbox = QSpinBox()
        self.http_port_spinbox.setLocale(english_locale)
        self.http_port_spinbox.setRange(1024, 65535)
        self.http_port_spinbox.setValue(8800)
        self.http_row_layout.addSpacing(8)
        self.http_row_layout.addWidget(self.http_port_label)
        self.http_row_layout.addWidget(self.http_port_spinbox)

        self.vrchat_ua_checkbox = QCheckBox(_("cheese_tab.vrchat_ua_only"))
        self.vrchat_ua_checkbox.setChecked(True)
        self.http_row_layout.addSpacing(8)
        self.http_row_layout.addWidget(self.vrchat_ua_checkbox)

        self._http_state = "stopped"
        self._http_detail = ""
        self.http_status_label = QLabel()
        self.http_status_label.setAlignment(Qt.AlignCenter)
        self.http_row_layout.addWidget(self.http_status_label, 1)
        self.damage_layout.addRow(self.http_row_layout)

        # 第 3 行：实时状态行（剩余倒计时 / 最近触发 / 触发次数，均匀分布居中对齐）
        self.info_row_layout = QHBoxLayout()
        self._trigger_count = 0
        self._last_trigger_text = ""

        self.remaining_label = QLabel()
        self.remaining_label.setAlignment(Qt.AlignCenter)
        self.last_trigger_label = QLabel()
        self.last_trigger_label.setAlignment(Qt.AlignCenter)
        self.count_label = QLabel()
        self.count_label.setAlignment(Qt.AlignCenter)
        self.info_row_layout.addWidget(self.remaining_label, 1)
        self.info_row_layout.addWidget(self.last_trigger_label, 1)
        self.info_row_layout.addWidget(self.count_label, 1)
        self.damage_layout.addRow(self.info_row_layout)

        # 第 4 行：允许通道 + 叠加时长 + 上限
        self.channel_layout = QHBoxLayout()
        self.channel_a_checkbox = QCheckBox("A")
        self.channel_a_checkbox.setChecked(True)
        self.channel_b_checkbox = QCheckBox("B")
        self.channel_b_checkbox.setChecked(True)
        self.stack_duration_checkbox = QCheckBox(_("cheese_tab.stack_duration"))
        self.stack_duration_checkbox.setChecked(True)
        self.max_duration_label = QLabel(_("cheese_tab.max_duration") + ":")
        self.max_duration_spinbox = QSpinBox()
        self.max_duration_spinbox.setLocale(english_locale)
        self.max_duration_spinbox.setRange(1, 15)
        self.max_duration_spinbox.setValue(10)

        self.channel_layout.addWidget(self.channel_a_checkbox)
        self.channel_layout.addWidget(self.channel_b_checkbox)
        self.channel_layout.addSpacing(12)
        self.channel_layout.addWidget(self.stack_duration_checkbox)
        self.channel_layout.addSpacing(12)
        self.channel_layout.addWidget(self.max_duration_label)
        self.channel_layout.addWidget(self.max_duration_spinbox)
        self.channel_layout.addStretch()
        self.channels_row_label = QLabel(_("cheese_tab.channels") + ":")
        self.damage_layout.addRow(self.channels_row_label, self.channel_layout)

        # 剩余倒计时进度条
        self.remaining_progress_bar = QProgressBar()
        self.remaining_progress_bar.setLocale(english_locale)
        self.remaining_progress_bar.setRange(0, 100)
        self.remaining_progress_bar.setValue(0)
        self.progress_row_label = QLabel(_("cheese_tab.shock_progress") + ":")
        self.damage_layout.addRow(self.progress_row_label, self.remaining_progress_bar)

        slider_max_width = 450

        # 通道 A 电击强度（0 ~ 200，默认 30）
        self.strength_a_layout = QHBoxLayout()
        self.strength_a_label = QLabel()
        self.strength_a_slider = QSlider(Qt.Horizontal)
        self.strength_a_slider.setLocale(english_locale)
        self.strength_a_slider.setRange(0, 200)
        self.strength_a_slider.setValue(30)
        self.strength_a_slider.setMaximumWidth(slider_max_width)
        self.strength_a_layout.addWidget(self.strength_a_label)
        self.strength_a_layout.addWidget(self.strength_a_slider)
        self.strength_a_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.strength_a_layout)

        # 通道 B 电击强度（0 ~ 200，默认 30）
        self.strength_b_layout = QHBoxLayout()
        self.strength_b_label = QLabel()
        self.strength_b_slider = QSlider(Qt.Horizontal)
        self.strength_b_slider.setLocale(english_locale)
        self.strength_b_slider.setRange(0, 200)
        self.strength_b_slider.setValue(30)
        self.strength_b_slider.setMaximumWidth(slider_max_width)
        self.strength_b_layout.addWidget(self.strength_b_label)
        self.strength_b_layout.addWidget(self.strength_b_slider)
        self.strength_b_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.strength_b_layout)

        self.damage_group.setLayout(self.damage_layout)
        self.layout.addRow(self.damage_group)

        # 内部状态
        self._channel_deadline = {Channel.A: 0.0, Channel.B: 0.0}
        self._active_sent = {Channel.A: False, Channel.B: False}

        # 恢复持久化设置
        self.restore_persisted_settings()
        self._update_slider_labels()
        self._refresh_log_status()
        self._refresh_http_status()
        self._refresh_info_labels()

        for slider in (self.strength_a_slider, self.strength_b_slider):
            slider.valueChanged.connect(self._update_slider_labels)
            slider.valueChanged.connect(lambda _v, s=slider: self.show_tooltip(s))

        # 防抖保存
        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(500)
        self._persist_timer.timeout.connect(self.persist_settings)

        for widget in (
            self.strength_a_slider,
            self.strength_b_slider,
            self.http_port_spinbox,
            self.max_duration_spinbox,
        ):
            widget.valueChanged.connect(self._schedule_persist)
        for cb in (
            self.channel_a_checkbox,
            self.channel_b_checkbox,
            self.stack_duration_checkbox,
            self.vrchat_ua_checkbox,
        ):
            cb.toggled.connect(self._schedule_persist)
        self.vrchat_ua_checkbox.toggled.connect(self._on_vrchat_ua_toggled)

        # 倒计时定时器（200ms 刷新一次剩余时间并自动到期归零）
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(200)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)

        # 芝士日志监听 + ShockingManager HTTP 服务
        self.log_watcher = log_watcher if log_watcher is not None else CheeseLogWatcher(parent=self)
        self.log_watcher.shock_received.connect(self.handle_shock_event)
        self.log_watcher.status_changed.connect(self._on_log_status_changed)

        self.http_server = (
            http_server
            if http_server is not None
            else ShockingHTTPServer(
                status_provider=self._get_http_status_info,
                require_vrchat_ua=self.vrchat_ua_checkbox.isChecked(),
                parent=self,
            )
        )
        self.http_server.shock_received.connect(self.handle_shock_event)
        self.http_server.status_changed.connect(self._on_http_status_changed)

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

        restore_int(self.http_port_spinbox, "http_port")
        restore_int(self.max_duration_spinbox, "max_duration")
        restore_int(self.strength_a_slider, "strength_a")
        restore_int(self.strength_b_slider, "strength_b")

        for key, checkbox in (
            ("channel_a", self.channel_a_checkbox),
            ("channel_b", self.channel_b_checkbox),
            ("stack_duration", self.stack_duration_checkbox),
            ("vrchat_ua_only", self.vrchat_ua_checkbox),
        ):
            if isinstance(saved.get(key), bool):
                checkbox.setChecked(saved[key])

    def _schedule_persist(self, *_args):
        self._persist_timer.start()

    def persist_settings(self):
        try:
            self.main_window.settings[self.SETTINGS_KEY] = {
                "http_port": self.http_port_spinbox.value(),
                "max_duration": self.max_duration_spinbox.value(),
                "strength_a": self.strength_a_slider.value(),
                "strength_b": self.strength_b_slider.value(),
                "channel_a": self.channel_a_checkbox.isChecked(),
                "channel_b": self.channel_b_checkbox.isChecked(),
                "stack_duration": self.stack_duration_checkbox.isChecked(),
                "vrchat_ua_only": self.vrchat_ua_checkbox.isChecked(),
            }
            if hasattr(self.main_window, "save_settings"):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存芝士/ShockingManager 设置失败: {e}")

    # ==================== 状态与 UI 辅助 ====================

    def _get_http_status_info(self) -> dict:
        controller = getattr(self.main_window, "controller", None)
        online = bool(getattr(self.main_window, "app_status_online", False)) and controller is not None
        emergency = bool(getattr(self.main_window, "emergency_latched", False)) or bool(
            getattr(controller, "emergency_active", False)
        )
        strength_a = 0
        strength_b = 0
        if controller is not None and getattr(controller, "last_strength", None):
            strength_a = int(getattr(controller.last_strength, "a", 0))
            strength_b = int(getattr(controller.last_strength, "b", 0))
        return {
            "online": online,
            "emergency": emergency,
            "strength_a": strength_a,
            "strength_b": strength_b,
            "device": "coyotev3",
            "uuid": str(getattr(controller, "client_id", "") or ""),
        }

    def _on_vrchat_ua_toggled(self, checked: bool):
        if self.http_server is not None:
            self.http_server.require_vrchat_ua = bool(checked)

    def _update_slider_labels(self, *_args):
        self.strength_a_label.setText(
            f"{_('cheese_tab.strength_a')}: {self.strength_a_slider.value()} / 200"
        )
        self.strength_b_label.setText(
            f"{_('cheese_tab.strength_b')}: {self.strength_b_slider.value()} / 200"
        )

    def _refresh_log_status(self):
        prefix = _("cheese_tab.log_status") + ": "
        if self._log_state == "watching":
            self.log_status_label.setText(prefix + _("cheese_tab.log_watching"))
            self.log_status_label.setStyleSheet("color: green; font-weight: bold;")
        elif self._log_state == "waiting":
            self.log_status_label.setText(prefix + _("cheese_tab.log_waiting"))
            self.log_status_label.setStyleSheet("color: orange;")
        else:
            self.log_status_label.setText(prefix + _("cheese_tab.status_stopped"))
            self.log_status_label.setStyleSheet("color: gray;")

    def _refresh_http_status(self):
        prefix = _("cheese_tab.http_status") + ": "
        if self._http_state == "running":
            self.http_status_label.setText(
                prefix + _("cheese_tab.http_running").format(port=self._http_detail)
            )
            self.http_status_label.setStyleSheet("color: green; font-weight: bold;")
        elif self._http_state == "error":
            self.http_status_label.setText(
                prefix + _("cheese_tab.http_error").format(error=self._http_detail)
            )
            self.http_status_label.setStyleSheet("color: red;")
        else:
            self.http_status_label.setText(prefix + _("cheese_tab.status_stopped"))
            self.http_status_label.setStyleSheet("color: gray;")

    def _refresh_info_labels(self):
        now = time.monotonic()
        rem = max(0.0, max(self._channel_deadline.values()) - now)
        self.remaining_label.setText(f"{_('cheese_tab.remaining')}: {rem:.1f}s")
        self.last_trigger_label.setText(
            f"{_('cheese_tab.last_trigger')}: {self._last_trigger_text or '-'}"
        )
        self.count_label.setText(f"{_('cheese_tab.trigger_count')}: {self._trigger_count}")

        max_dur = max(1.0, float(self.max_duration_spinbox.value()))
        pct = int(round(min(100.0, (rem / max_dur) * 100.0))) if rem > 0 else 0
        self.remaining_progress_bar.setValue(pct)

    def show_tooltip(self, slider):
        value = slider.value()
        slider_range = slider.maximum() - slider.minimum()
        if slider_range <= 0:
            return
        slider_pos = (value - slider.minimum()) / slider_range * slider.width()
        global_pos = slider.mapToGlobal(slider.rect().topLeft())
        QToolTip.showText(
            QPoint(int(global_pos.x() + slider_pos - 15), global_pos.y() - 40),
            f"{value}",
            slider,
        )

    # ==================== 开关与事件处理 ====================

    def toggle_log_watcher(self, enabled):
        if enabled:
            logger.info("启用芝士台球日志监听")
            self.log_watcher.start()
        else:
            logger.info("关闭芝士台球日志监听")
            self.log_watcher.stop()
            if not self.enable_http_checkbox.isChecked():
                self._stop_active_shocks()

    def toggle_http_server(self, enabled):
        if enabled:
            self.http_server.require_vrchat_ua = self.vrchat_ua_checkbox.isChecked()
            ok = self.http_server.start(self.http_port_spinbox.value())
            self.http_port_spinbox.setEnabled(not ok)
            if not ok:
                self.enable_http_checkbox.blockSignals(True)
                self.enable_http_checkbox.setChecked(False)
                self.enable_http_checkbox.blockSignals(False)
        else:
            self.http_server.stop()
            self.http_port_spinbox.setEnabled(True)
            if not self.enable_log_checkbox.isChecked():
                self._stop_active_shocks()

    def _on_log_status_changed(self, state: str, detail: str):
        self._log_state = state
        self._log_detail = detail
        self._refresh_log_status()

    def _on_http_status_changed(self, state: str, detail: str):
        self._http_state = state
        self._http_detail = detail
        self._refresh_http_status()

    def _active_controller(self, *, releasing=False):
        controller = getattr(self.main_window, "controller", None)
        if controller is None or not getattr(self.main_window, "app_status_online", False):
            return None
        if not controller.last_strength or getattr(controller, "emergency_active", False):
            return None
        if not releasing and not controller.enable_ton_commands:
            return None
        return controller

    def _allowed_channels(self):
        allowed = []
        if self.channel_a_checkbox.isChecked():
            allowed.append(Channel.A)
        if self.channel_b_checkbox.isChecked():
            allowed.append(Channel.B)
        return allowed

    def _resolve_target_channels(self, event: CheeseShockEvent):
        allowed = self._allowed_channels()
        if not allowed:
            return []
        if not event.channels:
            return allowed
        mapping = {"A": Channel.A, "B": Channel.B}
        requested = [mapping[c] for c in event.channels if c in mapping]
        filtered = [ch for ch in requested if ch in allowed]
        return filtered

    def _strength_for_channel(self, channel: Channel, limit: int) -> int:
        raw = self.strength_a_slider.value() if channel == Channel.A else self.strength_b_slider.value()
        return max(0, min(int(raw), int(limit)))

    def _send_strength(self, controller, channel: Channel, target: int, *, releasing=False):
        epoch = getattr(controller, "output_epoch", None)

        async def send():
            if epoch != getattr(controller, "output_epoch", None):
                return
            await controller.add_command(
                CommandType.GAME_RELEASE if releasing else CommandType.TON_COMMAND,
                channel,
                StrengthOperationType.SET_TO,
                target,
                f"cheese_shock_{channel.name}",
            )

        asyncio.ensure_future(send())

    def handle_shock_event(self, event: CheeseShockEvent):
        if event.source == "log" and not self.enable_log_checkbox.isChecked():
            return
        if event.source in ("http_shock", "http_wave") and not self.enable_http_checkbox.isChecked():
            return

        channels = self._resolve_target_channels(event)
        if not channels:
            return

        controller = self._active_controller()
        if controller is None or getattr(controller, "fire_mode_active", False):
            return

        now = time.monotonic()
        max_dur = float(self.max_duration_spinbox.value())
        dur = max(0.5, min(float(event.seconds), max_dur))

        for ch in channels:
            limit = controller.channel_limit(ch)
            if limit is None:
                continue
            rem = max(0.0, self._channel_deadline[ch] - now)
            new_rem = min(max_dur, rem + dur) if self.stack_duration_checkbox.isChecked() else min(max_dur, max(rem, dur))
            self._channel_deadline[ch] = now + new_rem
            target = self._strength_for_channel(ch, limit)
            self._active_sent[ch] = True
            self._send_strength(controller, ch, target)

        self._trigger_count += 1
        ch_names = "+".join(c.name for c in channels)
        src_tag = "HTTP" if event.source.startswith("http") else "LOG"
        self._last_trigger_text = f"[{src_tag}] {ch_names} {dur:.1f}s"
        if not self._countdown_timer.isActive():
            self._countdown_timer.start()
        self._refresh_info_labels()

    def _on_countdown_tick(self):
        now = time.monotonic()
        controller = self._active_controller(releasing=True)
        any_active = False

        for ch in (Channel.A, Channel.B):
            deadline = self._channel_deadline[ch]
            if deadline <= 0.0:
                continue
            if now >= deadline:
                self._channel_deadline[ch] = 0.0
                if self._active_sent[ch]:
                    self._active_sent[ch] = False
                    if controller is not None:
                        self._send_strength(controller, ch, 0, releasing=True)
            else:
                any_active = True

        if not any_active:
            self._countdown_timer.stop()
        self._refresh_info_labels()

    def _stop_active_shocks(self):
        self._countdown_timer.stop()
        controller = self._active_controller(releasing=True)
        for ch in (Channel.A, Channel.B):
            self._channel_deadline[ch] = 0.0
            if self._active_sent[ch]:
                self._active_sent[ch] = False
                if controller is not None:
                    self._send_strength(controller, ch, 0, releasing=True)
        self._refresh_info_labels()

    def stop_linkage(self):
        self.log_watcher.stop()
        self.http_server.stop()
        self.http_port_spinbox.setEnabled(True)
        self._stop_active_shocks()

    def on_emergency_stop(self):
        """急停：立即停止所有计时器与状态"""
        self._countdown_timer.stop()
        self._channel_deadline = {Channel.A: 0.0, Channel.B: 0.0}
        self._active_sent = {Channel.A: False, Channel.B: False}
        self._refresh_info_labels()

    # ==================== 国际化 ====================

    def update_ui_texts(self):
        self.damage_group.setTitle(_("cheese_tab.title"))
        self.enable_log_checkbox.setText(_("cheese_tab.enable_log"))
        self.enable_http_checkbox.setText(_("cheese_tab.enable_http"))
        self.http_port_label.setText(_("cheese_tab.http_port") + ":")
        self.vrchat_ua_checkbox.setText(_("cheese_tab.vrchat_ua_only"))
        self.channels_row_label.setText(_("cheese_tab.channels") + ":")
        self.stack_duration_checkbox.setText(_("cheese_tab.stack_duration"))
        self.max_duration_label.setText(_("cheese_tab.max_duration") + ":")
        self.progress_row_label.setText(_("cheese_tab.shock_progress") + ":")
        self._update_slider_labels()
        self._refresh_log_status()
        self._refresh_http_status()
        self._refresh_info_labels()
