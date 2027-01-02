from PySide6.QtWidgets import (QWidget, QGroupBox, QFormLayout, QCheckBox, QLabel,
                               QProgressBar, QSlider, QSpinBox, QHBoxLayout, QToolTip)
from PySide6.QtCore import Qt, QTimer, QPoint, QLocale
import math
import asyncio
import json
import logging

from services.device_types import Channel, StrengthOperationType
from command_types import CommandType
from i18n import translate as _

from ton_websocket_handler import WebSocketClient

logger = logging.getLogger(__name__)

TON_WEBSOCKET_URL = "ws://localhost:11398"

# _last_sent 的特殊值：发送被丢弃（冷却/禁用），下次必须重发
_RESEND = -1

# 高危特殊回合名称（小写匹配），用于可选的特殊回合倍率加成
SPECIAL_ROUND_TYPES = frozenset({
    "bloodbath",
    "midnight",
    "double trouble",
    "ex",
    "unbound",
    "cracked",
    "alternates",
    "mystic moon",
    "blood moon",
    "twilight",
    "solstice",
    "run",
    "8 pages",
})
SPECIAL_ROUND_MULTIPLIER = 1.25
TEAMMATE_DEATH_DAMAGE = 15
SABOTEUR_ALERT_DAMAGE = 20
PAGE_COLLECT_DAMAGE = 10

# CONNECTED.Args 中仅同步展示/状态类事件，避免重放历史伤害或死亡
_CONNECTED_BUFFERED_SAFE_TYPES = frozenset({
    "ROUND_TYPE",
    "ROUND_ACTIVE",
    "TERRORS",
    "LOCATION",
    "ITEM",
    "OPTED_IN",
    "PAGE_COUNT",
})


class TonDamageSystemTab(QWidget):
    SETTINGS_KEY = 'ton'

    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window

        self.layout = QFormLayout(self)
        self.setLayout(self.layout)

        english_locale = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)

        # Damage System UI
        self.damage_group = QGroupBox(_("ton_tab.title"))
        self.damage_group.setEnabled(False)
        self.damage_layout = QFormLayout()

        self.damage_info_layout = QHBoxLayout()
        # Enable Damage System Checkbox
        self.enable_damage_checkbox = QCheckBox(_("ton_tab.enable"))
        self.enable_damage_checkbox.stateChanged.connect(self.toggle_damage_system)
        self.damage_info_layout.addWidget(self.enable_damage_checkbox)

        # 增加用于显示 DisplayName 的标签
        self.user_display_name = None
        self.display_name_label = QLabel(_("ton_tab.user_display_name") + ": " + _("ton_tab.unknown"))
        self.damage_info_layout.addWidget(self.display_name_label)

        # WebSocket Status Label
        self.websocket_connected = False
        self.websocket_status_label = QLabel(_("ton_tab.websocket_status") + ": " + _("ton_tab.disconnected"))
        self.damage_info_layout.addWidget(self.websocket_status_label)

        self.damage_layout.addRow(self.damage_info_layout)

        # 实时回合状态栏（回合类型 / 地图 / 怪物 / 道具，与顶部行一致均匀分布居中对齐）
        self.round_active = False
        self.current_round_type = ""
        self.is_special_round = False
        self.current_location = ""
        self.current_terrors = ""
        self.current_item = ""
        self.current_page_count = 0
        self._is_saboteur = False

        self.round_status_layout = QHBoxLayout()
        self.round_type_label = QLabel()
        self.location_label = QLabel()
        self.terrors_label = QLabel()
        self.item_pages_label = QLabel()
        for lbl in (
            self.round_type_label,
            self.location_label,
            self.terrors_label,
            self.item_pages_label,
        ):
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color: #666666;")
            self.round_status_layout.addWidget(lbl, 1)
        self.item_pages_label.setVisible(False)
        self.damage_layout.addRow(self.round_status_layout)

        # 扩展事件联动开关
        self.events_layout = QHBoxLayout()
        self.special_round_boost_checkbox = QCheckBox(_("ton_tab.special_round_boost"))
        self.special_round_boost_checkbox.setChecked(True)
        self.teammate_death_checkbox = QCheckBox(_("ton_tab.teammate_death"))
        self.teammate_death_checkbox.setChecked(False)
        self.saboteur_alert_checkbox = QCheckBox(_("ton_tab.saboteur_alert"))
        self.saboteur_alert_checkbox.setChecked(False)
        self.page_pulse_checkbox = QCheckBox(_("ton_tab.page_pulse"))
        self.page_pulse_checkbox.setChecked(False)
        for cb in (
            self.special_round_boost_checkbox,
            self.teammate_death_checkbox,
            self.saboteur_alert_checkbox,
            self.page_pulse_checkbox,
        ):
            self.events_layout.addWidget(cb)
        self.events_layout.addStretch()
        self.events_row_label = QLabel(_("ton_tab.extra_events") + ":")
        self.damage_layout.addRow(self.events_row_label, self.events_layout)

        # 作用通道
        self.channel_layout = QHBoxLayout()
        self.channel_a_checkbox = QCheckBox("A")
        self.channel_a_checkbox.setChecked(True)
        self.channel_b_checkbox = QCheckBox("B")
        self.channel_b_checkbox.setChecked(False)
        self.channel_layout.addWidget(self.channel_a_checkbox)
        self.channel_layout.addWidget(self.channel_b_checkbox)
        self.channel_layout.addStretch()
        self.channels_row_label = QLabel(_("ton_tab.channels") + ":")
        self.damage_layout.addRow(self.channels_row_label, self.channel_layout)

        # Damage Progress Bar
        self.damage_progress_bar = QProgressBar()
        self.damage_progress_bar.setLocale(english_locale)
        self.damage_progress_bar.setRange(0, 100)
        self.damage_progress_bar.setValue(0)
        self.accumulated_row_label = QLabel(_("ton_tab.accumulated_damage") + ":")
        self.damage_layout.addRow(self.accumulated_row_label, self.damage_progress_bar)

        slider_max_width = 450

        # 每秒伤害减免
        self.damage_reduction_layout = QHBoxLayout()
        self.damage_reduction_label = QLabel(_("ton_tab.damage_reduction") + ": 2 / 10")
        self.damage_reduction_slider = QSlider(Qt.Horizontal)
        self.damage_reduction_slider.setLocale(english_locale)
        self.damage_reduction_slider.setRange(0, 10)
        self.damage_reduction_slider.setValue(2)
        self.damage_reduction_slider.setMaximumWidth(slider_max_width)
        self.damage_reduction_layout.addWidget(self.damage_reduction_label)
        self.damage_reduction_layout.addWidget(self.damage_reduction_slider)
        self.damage_reduction_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.damage_reduction_layout)

        # 伤害对应强度上限
        self.damage_strength_layout = QHBoxLayout()
        self.damage_strength_label = QLabel(_("ton_tab.damage_strength") + ": 60 / 200")
        self.damage_strength_slider = QSlider(Qt.Horizontal)
        self.damage_strength_slider.setLocale(english_locale)
        self.damage_strength_slider.setRange(0, 200)
        self.damage_strength_slider.setValue(60)
        self.damage_strength_slider.setMaximumWidth(slider_max_width)
        self.damage_strength_layout.addWidget(self.damage_strength_label)
        self.damage_strength_layout.addWidget(self.damage_strength_slider)
        self.damage_strength_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.damage_strength_layout)

        # 死亡惩罚强度
        self.death_penalty_strength_layout = QHBoxLayout()
        self.death_penalty_strength_label = QLabel(_("ton_tab.death_penalty") + ": 30 / 100")
        self.death_penalty_strength_slider = QSlider(Qt.Horizontal)
        self.death_penalty_strength_slider.setLocale(english_locale)
        self.death_penalty_strength_slider.setRange(0, 100)
        self.death_penalty_strength_slider.setValue(30)
        self.death_penalty_strength_slider.setMaximumWidth(slider_max_width)
        self.death_penalty_strength_layout.addWidget(self.death_penalty_strength_label)
        self.death_penalty_strength_layout.addWidget(self.death_penalty_strength_slider)
        self.death_penalty_strength_layout.setAlignment(Qt.AlignRight)
        self.damage_layout.addRow(self.death_penalty_strength_layout)

        # 死亡惩罚持续时间
        self.death_penalty_time_spinbox = QSpinBox()
        self.death_penalty_time_spinbox.setLocale(english_locale)
        self.death_penalty_time_spinbox.setRange(0, 60)
        self.death_penalty_time_spinbox.setValue(5)
        self.penalty_time_row_label = QLabel(_("ton_tab.death_penalty_time") + ":")
        self.damage_layout.addRow(self.penalty_time_row_label, self.death_penalty_time_spinbox)

        self.damage_group.setLayout(self.damage_layout)
        self.layout.addRow(self.damage_group)

        # 恢复设置后再连接信号，避免恢复过程触发保存
        self.restore_persisted_settings()
        self._update_slider_labels()
        self._update_round_status_label()

        for slider in (self.damage_reduction_slider, self.damage_strength_slider, self.death_penalty_strength_slider):
            slider.valueChanged.connect(self._update_slider_labels)
            slider.valueChanged.connect(lambda _value, s=slider: self.show_tooltip(s))
        self.damage_strength_slider.valueChanged.connect(self._apply_damage_strength)
        self.special_round_boost_checkbox.toggled.connect(self._apply_damage_strength)
        self.channel_a_checkbox.toggled.connect(lambda checked: self._on_channel_toggled(Channel.A, checked))
        self.channel_b_checkbox.toggled.connect(lambda checked: self._on_channel_toggled(Channel.B, checked))

        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(500)
        self._persist_timer.timeout.connect(self.persist_settings)
        for slider in (self.damage_reduction_slider, self.damage_strength_slider, self.death_penalty_strength_slider):
            slider.valueChanged.connect(self._schedule_persist)
        self.death_penalty_time_spinbox.valueChanged.connect(self._schedule_persist)
        for cb in (
            self.channel_a_checkbox,
            self.channel_b_checkbox,
            self.special_round_boost_checkbox,
            self.teammate_death_checkbox,
            self.saboteur_alert_checkbox,
            self.page_pulse_checkbox,
        ):
            cb.toggled.connect(self._schedule_persist)

        # Main Timer for Damage Reduction
        self.damage_timer = QTimer(self)
        self.damage_timer.timeout.connect(self.reduce_damage)

        self.websocket_client = None
        self._websocket_task = None
        self._death_penalty_task = None
        # 每个通道最近一次由 ToN 下发的强度；None 表示 ToN 尚未接管该通道
        self._last_sent = {Channel.A: None, Channel.B: None}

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

        restore_int(self.damage_reduction_slider, 'damage_reduction')
        restore_int(self.damage_strength_slider, 'damage_strength')
        restore_int(self.death_penalty_strength_slider, 'death_penalty_strength')
        restore_int(self.death_penalty_time_spinbox, 'death_penalty_time')
        for key, checkbox in (
            ('channel_a', self.channel_a_checkbox),
            ('channel_b', self.channel_b_checkbox),
            ('special_round_boost', self.special_round_boost_checkbox),
            ('teammate_death', self.teammate_death_checkbox),
            ('saboteur_alert', self.saboteur_alert_checkbox),
            ('page_pulse', self.page_pulse_checkbox),
        ):
            if isinstance(saved.get(key), bool):
                checkbox.setChecked(saved[key])

    def _schedule_persist(self, *_args):
        self._persist_timer.start()

    def persist_settings(self):
        try:
            self.main_window.settings[self.SETTINGS_KEY] = {
                'damage_reduction': self.damage_reduction_slider.value(),
                'damage_strength': self.damage_strength_slider.value(),
                'death_penalty_strength': self.death_penalty_strength_slider.value(),
                'death_penalty_time': self.death_penalty_time_spinbox.value(),
                'channel_a': self.channel_a_checkbox.isChecked(),
                'channel_b': self.channel_b_checkbox.isChecked(),
                'special_round_boost': self.special_round_boost_checkbox.isChecked(),
                'teammate_death': self.teammate_death_checkbox.isChecked(),
                'saboteur_alert': self.saboteur_alert_checkbox.isChecked(),
                'page_pulse': self.page_pulse_checkbox.isChecked(),
            }
            if hasattr(self.main_window, 'save_settings'):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存 ToN 设置失败: {e}")

    # ==================== UI 辅助 ====================

    def _update_slider_labels(self, *_args):
        self.damage_reduction_label.setText(
            f"{_('ton_tab.damage_reduction')}: {self.damage_reduction_slider.value()} / 10")
        self.damage_strength_label.setText(
            f"{_('ton_tab.damage_strength')}: {self.damage_strength_slider.value()} / 200")
        self.death_penalty_strength_label.setText(
            f"{_('ton_tab.death_penalty')}: {self.death_penalty_strength_slider.value()} / 100")

    def show_tooltip(self, slider):
        """显示滑动条当前值的工具提示在滑块上方"""
        value = slider.value()
        slider_range = slider.maximum() - slider.minimum()
        if slider_range <= 0:
            return
        slider_pos = (value - slider.minimum()) / slider_range * slider.width()
        global_pos = slider.mapToGlobal(slider.rect().topLeft())
        QToolTip.showText(QPoint(int(global_pos.x() + slider_pos - 15), global_pos.y() - 40), f"{value}", slider)

    # ==================== 强度下发 ====================

    def target_channels(self):
        channels = []
        if self.channel_a_checkbox.isChecked():
            channels.append(Channel.A)
        if self.channel_b_checkbox.isChecked():
            channels.append(Channel.B)
        return channels

    def _active_controller(self):
        """返回可以接收 ToN 命令的控制器，不满足条件时返回 None"""
        controller = getattr(self.main_window, 'controller', None)
        if controller is None or not getattr(self.main_window, 'app_status_online', False):
            return None
        if not controller.last_strength or getattr(controller, 'emergency_active', False):
            return None
        if not controller.enable_ton_commands:
            # 游戏联动被禁用：放弃接管，重新启用后按当前伤害重新下发
            for channel in self._last_sent:
                if self._last_sent[channel] is not None:
                    self._last_sent[channel] = _RESEND
            return None
        return controller

    @property
    def death_penalty_active(self):
        return self._death_penalty_task is not None and not self._death_penalty_task.done()

    def _update_round_status_label(self):
        unknown = _("ton_tab.unknown")
        round_name = self.current_round_type or _("ton_tab.round_idle")
        if self.is_special_round and self.special_round_boost_checkbox.isChecked():
            round_name = f"{round_name} (x{SPECIAL_ROUND_MULTIPLIER:.2f})"
        self.round_type_label.setText(f"{_('ton_tab.status_round')}: {round_name}")
        self.location_label.setText(f"{_('ton_tab.status_map')}: {self.current_location or unknown}")
        self.terrors_label.setText(f"{_('ton_tab.status_terror')}: {self.current_terrors or unknown}")

        extras = []
        if self.current_item:
            extras.append(f"{_('ton_tab.status_item')}: {self.current_item}")
        if self.current_page_count > 0:
            extras.append(f"{_('ton_tab.status_pages')}: {self.current_page_count}/8")
        if extras:
            self.item_pages_label.setText(" | ".join(extras))
            self.item_pages_label.setVisible(True)
        else:
            self.item_pages_label.setText("")
            self.item_pages_label.setVisible(False)

    def damage_to_strength(self, damage_percent, channel_limit):
        """把累计伤害百分比换算成通道强度（特殊回合按需加成），不超过设备上限"""
        multiplier = (
            SPECIAL_ROUND_MULTIPLIER
            if self.is_special_round and self.special_round_boost_checkbox.isChecked()
            else 1.0
        )
        strength = math.floor(0.01 * damage_percent * self.damage_strength_slider.value() * multiplier)
        return max(0, min(strength, channel_limit))

    def _apply_damage_strength(self, *_args):
        """按当前累计伤害设置所选通道强度；只在目标值变化时下发，避免每秒覆盖其他来源"""
        if not self.enable_damage_checkbox.isChecked() or self.death_penalty_active:
            return
        controller = self._active_controller()
        if controller is None or controller.fire_mode_active:
            return
        damage = self.damage_progress_bar.value()
        for channel in self.target_channels():
            limit = controller.channel_limit(channel)
            if limit is None:
                continue
            target = self.damage_to_strength(damage, limit)
            last = self._last_sent[channel]
            if last == target:
                continue
            if last is None and target == 0:
                continue  # 尚未受伤，不接管通道，避免把其他来源设置的强度清零
            self._send_strength(controller, channel, target)

    def _send_strength(self, controller, channel, target):
        self._last_sent[channel] = target

        async def send():
            ok = await controller.add_command(
                CommandType.TON_COMMAND, channel, StrengthOperationType.SET_TO, target,
                f"ton_damage_{channel.name}")
            if ok is False and self._last_sent.get(channel) == target:
                self._last_sent[channel] = _RESEND

        asyncio.ensure_future(send())

    def _on_channel_toggled(self, channel, checked):
        if checked:
            self._apply_damage_strength()
            return
        # 取消勾选：若 ToN 已把该通道拉高，则归零后释放
        controller = self._active_controller()
        if controller is not None and self._last_sent[channel] not in (None, 0):
            self._send_strength(controller, channel, 0)
        self._last_sent[channel] = None

    # ==================== 伤害系统 ====================

    def toggle_damage_system(self, enabled):
        """Enable or disable the damage system, including WebSocket connection."""
        if enabled:
            logger.info("Enabling damage system and starting WebSocket connection.")
            self.websocket_client = WebSocketClient(TON_WEBSOCKET_URL)
            self.websocket_client.status_update_signal.connect(self.handle_websocket_status_update)
            self.websocket_client.message_received.connect(self.handle_websocket_message)
            self.websocket_client.error_signal.connect(self.handle_websocket_error)
            self._websocket_task = asyncio.ensure_future(self.websocket_client.start_connection())
            self.damage_timer.start(1000)  # Reduce damage every second
        else:
            logger.info("Disabling damage system and closing WebSocket connection.")
            if self.websocket_client:
                self.websocket_client.stop()
                self.websocket_client = None
            if self._websocket_task:
                self._websocket_task.cancel()
                self._websocket_task = None
            self.damage_timer.stop()
            self._cancel_death_penalty()
            self.reset_damage(force=True)
            self._last_sent = {Channel.A: None, Channel.B: None}
            self.websocket_connected = False
            self.websocket_status_label.setText(_("ton_tab.websocket_status") + ": " + _("ton_tab.disconnected"))
            self.websocket_status_label.setStyleSheet("color: red;")

    def reduce_damage(self):
        """每秒按设定值衰减累计伤害，并同步强度"""
        if self.death_penalty_active:
            return
        reduction_strength = self.damage_reduction_slider.value()
        current_value = self.damage_progress_bar.value()
        new_value = max(0, current_value - reduction_strength)
        if new_value != current_value:
            self.damage_progress_bar.setValue(new_value)
            logger.info(f"Damage reduced by {reduction_strength}%. Current damage: {new_value}%")
        self._apply_damage_strength()

    def handle_websocket_message(self, message):
        """Handle incoming WebSocket messages and update status or damage accordingly."""
        logger.debug(f"Received WebSocket message: {message}")

        if isinstance(message, str):
            try:
                message = json.loads(message)
            except json.JSONDecodeError:
                logger.error("Received message is not valid JSON format.")
                return
        if not isinstance(message, dict):
            return

        message_type = message.get("Type")
        if message_type == "DAMAGED":
            damage_value = message.get("Value", 0)
            if isinstance(damage_value, (int, float)) and not isinstance(damage_value, bool):
                self.accumulate_damage(int(damage_value))
        elif message_type == "SAVED":
            if not self.death_penalty_active:
                self.reset_damage()
                logger.info("存档更新，重置强度")
        elif message_type == "ALIVE":
            if not message.get("Value", True):
                self.start_death_penalty()
        elif message_type == "REBORN":
            if message.get("Value") is True and self.death_penalty_active:
                logger.info("检测到 Maxwell 复活，提前解除死亡惩罚")
                self._cancel_death_penalty()
                self.reset_damage(force=True)
        elif message_type == "ROUND_ACTIVE":
            active = bool(message.get("Value", False))
            self.round_active = active
            if not active:
                self._is_saboteur = False
                self.current_page_count = 0
                if not self.death_penalty_active:
                    self.reset_damage()
                    logger.info("ToN 回合结束，重置累计伤害")
            self._update_round_status_label()
        elif message_type == "OPTED_IN":
            if message.get("Value") is False:
                logger.info("ToN 玩家退出本局/回到大厅，安全归零")
                self._cancel_death_penalty()
                self.reset_damage(force=True)
        elif message_type == "ROUND_TYPE":
            cmd = message.get("Command")
            raw_name = str(message.get("Name") or message.get("DisplayName") or "").strip()
            display_name = str(message.get("DisplayName") or raw_name).strip()
            if cmd == 0:
                self.current_round_type = ""
                self.is_special_round = False
                self.current_page_count = 0
                self._is_saboteur = False
                if not self.death_penalty_active:
                    self.reset_damage()
            else:
                self.current_round_type = display_name
                self.is_special_round = raw_name.lower() in SPECIAL_ROUND_TYPES
            self._update_round_status_label()
            self._apply_damage_strength()
        elif message_type == "TERRORS":
            cmd = message.get("Command")
            if cmd == 255:
                self.current_terrors = ""
            else:
                display = str(message.get("DisplayName") or "").strip()
                names = message.get("Names")
                if not display and isinstance(names, list):
                    display = ", ".join(str(n) for n in names if n)
                self.current_terrors = display
            self._update_round_status_label()
        elif message_type == "LOCATION":
            cmd = message.get("Command")
            self.current_location = "" if cmd == 0 else str(message.get("Name") or "").strip()
            self._update_round_status_label()
        elif message_type == "ITEM":
            cmd = message.get("Command")
            self.current_item = str(message.get("Name") or "").strip() if cmd == 1 else ""
            self._update_round_status_label()
        elif message_type == "DEATH":
            if (
                message.get("IsLocal") is False
                and self.round_active
                and self.teammate_death_checkbox.isChecked()
            ):
                logger.info(f"ToN 队友阵亡连带惩罚 (+{TEAMMATE_DEATH_DAMAGE}%): {message.get('Name', '')}")
                self.accumulate_damage(TEAMMATE_DEATH_DAMAGE)
        elif message_type == "IS_SABOTEUR":
            sab = bool(message.get("Value", False))
            if sab and not self._is_saboteur and self.saboteur_alert_checkbox.isChecked():
                logger.info(f"ToN 被附身/成为破坏者提醒 (+{SABOTEUR_ALERT_DAMAGE}%)")
                self.accumulate_damage(SABOTEUR_ALERT_DAMAGE)
            self._is_saboteur = sab
        elif message_type == "PAGE_COUNT":
            val = message.get("Value", 0)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                new_count = max(0, int(val))
                if new_count > self.current_page_count and self.page_pulse_checkbox.isChecked():
                    logger.info(f"ToN 8 Pages 收集第 {new_count} 页 (+{PAGE_COLLECT_DAMAGE}%)")
                    self.accumulate_damage(PAGE_COLLECT_DAMAGE)
                self.current_page_count = new_count
                self._update_round_status_label()
        elif message_type in ("STATS", "CONNECTED"):
            if message.get("DisplayName"):
                self.user_display_name = message.get("DisplayName")
                self.display_name_label.setText(_("ton_tab.user_display_name") + f": {self.user_display_name}")
            if message_type == "CONNECTED" and isinstance(message.get("Args"), list):
                # 仅同步安全的状态快照（地图/回合/怪物/道具），不重放历史伤害或死亡
                for buffered in message["Args"]:
                    if isinstance(buffered, dict) and buffered.get("Type") in _CONNECTED_BUFFERED_SAFE_TYPES:
                        if buffered.get("Type") == "PAGE_COUNT":
                            val = buffered.get("Value", 0)
                            if isinstance(val, (int, float)) and not isinstance(val, bool):
                                self.current_page_count = max(0, int(val))
                                self._update_round_status_label()
                        else:
                            self.handle_websocket_message(buffered)

    def handle_websocket_status_update(self, status):
        """Update WebSocket status label based on connection status."""
        logger.info(f"WebSocket status updated: {status}")
        if status.lower() == "connected":
            self.websocket_connected = True
            self.websocket_status_label.setText(_("ton_tab.websocket_status") + ": " + _("ton_tab.connected"))
            self.websocket_status_label.setStyleSheet("color: green;")
        elif status.lower() == "disconnected":
            self.websocket_connected = False
            text = _("ton_tab.reconnecting") if self.enable_damage_checkbox.isChecked() else _("ton_tab.disconnected")
            self.websocket_status_label.setText(_("ton_tab.websocket_status") + ": " + text)
            self.websocket_status_label.setStyleSheet("color: red;")
        else:
            logger.warning(f"Unexpected WebSocket status: {status}")

    def handle_websocket_error(self, error_message):
        """连接失败时显示错误；客户端会自动重试"""
        logger.warning(f"ToN WebSocket: {error_message}（将自动重试）")
        self.websocket_connected = False
        self.websocket_status_label.setText(
            _("ton_tab.websocket_status") + ": " + _("ton_tab.reconnecting"))
        self.websocket_status_label.setToolTip(error_message)
        self.websocket_status_label.setStyleSheet("color: orange;")

    def accumulate_damage(self, value):
        """累计伤害并立即同步强度"""
        if value <= 0 or self.death_penalty_active:
            return
        current_value = self.damage_progress_bar.value()
        new_value = min(100, current_value + value)
        self.damage_progress_bar.setValue(new_value)
        logger.info(f"Accumulated damage by {value}%. Current damage: {new_value}%")
        self._apply_damage_strength()

    def reset_damage(self, force=False):
        """清零累计伤害；ToN 已接管的通道会被归零"""
        logger.info("Resetting damage accumulation.")
        self.damage_progress_bar.setValue(0)
        controller = self._active_controller()
        if controller is None:
            return
        for channel in (Channel.A, Channel.B):
            last = self._last_sent[channel]
            if last in (None, 0):
                continue
            if force or channel in self.target_channels():
                self._send_strength(controller, channel, 0)

    # ==================== 死亡惩罚 ====================

    def start_death_penalty(self):
        if self.death_penalty_active:
            logger.debug("死亡惩罚进行中，忽略重复的死亡事件")
            return
        self._death_penalty_task = asyncio.ensure_future(self.trigger_death_penalty())

    async def trigger_death_penalty(self):
        """死亡惩罚：所选通道设为惩罚强度，持续指定时间后清零伤害与强度"""
        penalty_strength = self.death_penalty_strength_slider.value()
        penalty_time = self.death_penalty_time_spinbox.value()
        channels = self.target_channels()
        logger.warning(f"Death penalty triggered: Strength={penalty_strength}, Time={penalty_time}s, "
                       f"Channels={[c.name for c in channels]}")
        self.damage_progress_bar.setValue(100)

        controller = self._active_controller()
        try:
            if controller is not None and channels:
                for channel in channels:
                    self._last_sent[channel] = penalty_strength
                await controller.handle_ton_death(
                    penalty_strength, penalty_time, channels=channels, restore_strength=0)
                for channel in channels:
                    self._last_sent[channel] = 0
            else:
                await asyncio.sleep(penalty_time)
        finally:
            self.damage_progress_bar.setValue(0)

    def _cancel_death_penalty(self):
        if self.death_penalty_active:
            self._death_penalty_task.cancel()
        self._death_penalty_task = None

    def on_emergency_stop(self):
        """急停：取消死亡惩罚、清零伤害并放弃对通道的接管（不再发送任何命令）"""
        self._cancel_death_penalty()
        self.damage_progress_bar.setValue(0)
        self._last_sent = {Channel.A: None, Channel.B: None}

    def update_ui_texts(self):
        """更新UI上的所有文本为当前语言"""
        self.damage_group.setTitle(_("ton_tab.title"))
        self.enable_damage_checkbox.setText(_("ton_tab.enable"))
        name = self.user_display_name or _("ton_tab.unknown")
        self.display_name_label.setText(_("ton_tab.user_display_name") + f": {name}")

        if self.websocket_connected:
            self.websocket_status_label.setText(_("ton_tab.websocket_status") + ": " + _("ton_tab.connected"))
        else:
            self.websocket_status_label.setText(_("ton_tab.websocket_status") + ": " + _("ton_tab.disconnected"))

        self.events_row_label.setText(_("ton_tab.extra_events") + ":")
        self.special_round_boost_checkbox.setText(_("ton_tab.special_round_boost"))
        self.teammate_death_checkbox.setText(_("ton_tab.teammate_death"))
        self.saboteur_alert_checkbox.setText(_("ton_tab.saboteur_alert"))
        self.page_pulse_checkbox.setText(_("ton_tab.page_pulse"))
        self.channels_row_label.setText(_("ton_tab.channels") + ":")
        self.accumulated_row_label.setText(_("ton_tab.accumulated_damage") + ":")
        self.penalty_time_row_label.setText(_("ton_tab.death_penalty_time") + ":")
        self._update_slider_labels()
        self._update_round_status_label()
