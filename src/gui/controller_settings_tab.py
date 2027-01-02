from PySide6.QtWidgets import (QWidget, QGroupBox, QFormLayout, QLabel, QSlider,
                               QCheckBox, QComboBox, QSpinBox, QHBoxLayout, QToolTip, QLineEdit)
from PySide6.QtCore import Qt, QTimer, QPoint, QLocale
import asyncio
import logging

from services.device_types import Channel, StrengthOperationType
from pulse_data import PULSE_NAME, register_imported_pulse
from pulse_file.importer import dedupe_name
from command_types import CommandType
from i18n import translate as _

logger = logging.getLogger(__name__)

class ControllerSettingsTab(QWidget):
    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window

        self.dg_controller = None
        self._signal_connections = []

        self.layout = QFormLayout(self)
        self.setLayout(self.layout)

        # 控制器参数设置
        self.controller_group = QGroupBox(_("controller_tab.title"))
        self.controller_group.setEnabled(False)  # 默认禁用
        self.controller_form = QFormLayout()

        # 添加 A 通道滑动条和标签
        self.a_channel_label = QLabel(f"A {_('controller_tab.intensity')}: 0 / 100")  # 默认显示
        self.a_channel_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.a_channel_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.a_channel_slider.setRange(0, 100)  # 默认范围
        self.a_channel_slider.valueChanged.connect(self.set_a_channel_strength)
        self.a_channel_slider.sliderPressed.connect(self.disable_a_channel_updates)  # 用户开始拖动时禁用外部更新
        self.a_channel_slider.sliderReleased.connect(self.enable_a_channel_updates)  # 用户释放时重新启用外部更新
        self.a_channel_slider.valueChanged.connect(lambda: self.show_tooltip(self.a_channel_slider))  # 实时显示提示
        self.controller_form.addRow(self.a_channel_label)
        self.controller_form.addRow(self.a_channel_slider)

        # 添加 B 通道滑动条和标签
        self.b_channel_label = QLabel(f"B {_('controller_tab.intensity')}: 0 / 100")  # 默认显示
        self.b_channel_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.b_channel_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.b_channel_slider.setRange(0, 100)  # 默认范围
        self.b_channel_slider.valueChanged.connect(self.set_b_channel_strength)
        self.b_channel_slider.sliderPressed.connect(self.disable_b_channel_updates)  # 用户开始拖动时禁用外部更新
        self.b_channel_slider.sliderReleased.connect(self.enable_b_channel_updates)  # 用户释放时重新启用外部更新
        self.b_channel_slider.valueChanged.connect(lambda: self.show_tooltip(self.b_channel_slider))  # 实时显示提示
        self.controller_form.addRow(self.b_channel_label)
        self.controller_form.addRow(self.b_channel_slider)

        # 控制滑动条外部更新的状态标志
        self.allow_a_channel_update = True
        self.allow_b_channel_update = True

        # ChatBox状态开关 + 精简/变化发送/进度条/电量选项
        chatbox_layout = QHBoxLayout()
        self.enable_chatbox_status_checkbox = QCheckBox(_("controller_tab.enable_chatbox"))
        self.enable_chatbox_status_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.enable_chatbox_status_checkbox)
        self.chatbox_compact_checkbox = QCheckBox(_("controller_tab.chatbox_compact"))
        self.chatbox_compact_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.chatbox_compact_checkbox)
        self.chatbox_only_on_change_checkbox = QCheckBox(_("controller_tab.chatbox_only_on_change"))
        self.chatbox_only_on_change_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.chatbox_only_on_change_checkbox)
        self.chatbox_progress_bar_checkbox = QCheckBox(_("controller_tab.chatbox_progress_bar"))
        self.chatbox_progress_bar_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.chatbox_progress_bar_checkbox)
        self.chatbox_show_battery_checkbox = QCheckBox(_("controller_tab.chatbox_show_battery"))
        self.chatbox_show_battery_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.chatbox_show_battery_checkbox)
        chatbox_layout.addStretch()
        self.controller_form.addRow(chatbox_layout)

        self.chatbox_template_label = QLabel(_("controller_tab.chatbox_template") + ":")
        self.chatbox_template_edit = QLineEdit()
        self.chatbox_template_edit.setPlaceholderText(_("controller_tab.chatbox_template_placeholder"))
        self.controller_form.addRow(self.chatbox_template_label, self.chatbox_template_edit)

        # 波形模式选择
        self.pulse_mode_a_combobox = QComboBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.pulse_mode_a_combobox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.pulse_mode_b_combobox = QComboBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.pulse_mode_b_combobox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        for pulse_name in PULSE_NAME:
            self.pulse_mode_a_combobox.addItem(pulse_name)
            self.pulse_mode_b_combobox.addItem(pulse_name)
        self.pulse_mode_a_label = QLabel(f"A {_('controller_tab.waveform')}:")
        self.pulse_mode_b_label = QLabel(f"B {_('controller_tab.waveform')}:")
        self.controller_form.addRow(self.pulse_mode_a_label, self.pulse_mode_a_combobox)
        self.controller_form.addRow(self.pulse_mode_b_label, self.pulse_mode_b_combobox)

        # 强度步长
        self.strength_step_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.strength_step_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.strength_step_spinbox.setRange(0, 100)
        self.strength_step_spinbox.setValue(30)
        self.strength_step_label = QLabel(_("controller_tab.strength_step") + ":")
        self.controller_form.addRow(self.strength_step_label, self.strength_step_spinbox)

        # 调节强度步长
        self.adjust_strength_step_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.adjust_strength_step_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.adjust_strength_step_spinbox.setRange(0, 100)
        self.adjust_strength_step_spinbox.setValue(5)
        self.adjust_strength_step_label = QLabel(_("controller_tab.adjust_step") + ":")
        self.controller_form.addRow(self.adjust_strength_step_label, self.adjust_strength_step_spinbox)

        # 空闲自动归零（分钟，0=关闭）
        self.idle_timeout_spinbox = QSpinBox()
        self.idle_timeout_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.idle_timeout_spinbox.setRange(0, 120)
        self.idle_timeout_spinbox.setValue(0)
        self.idle_timeout_label = QLabel(_("controller_tab.idle_timeout") + ":")
        self.controller_form.addRow(self.idle_timeout_label, self.idle_timeout_spinbox)

        self.controller_group.setLayout(self.controller_form)
        self.layout.addRow(self.controller_group)

        # 命令类型控制组
        self.command_types_group = QGroupBox(_("controller_tab.command_sources"))
        self.command_types_group.setEnabled(False)  # 默认禁用
        self.command_types_form = QFormLayout()

        # 创建命令类型控制复选框
        self.enable_gui_commands_checkbox = QCheckBox(_("controller_tab.enable_gui_control"))
        self.enable_gui_commands_checkbox.setChecked(True)
        self.command_types_form.addRow(self.enable_gui_commands_checkbox)

        # 创建水平布局，包含面板控制复选框和当前通道显示
        panel_layout = QHBoxLayout()
        
        # 添加面板控制复选框
        self.enable_panel_commands_checkbox = QCheckBox(_("controller_tab.enable_soundpad"))
        self.enable_panel_commands_checkbox.setChecked(True)
        panel_layout.addWidget(self.enable_panel_commands_checkbox)
        
        # 添加当前选择通道显示标签
        self.current_channel_label = QLabel(_("controller_tab.current_panel") + ": " + _("controller_tab.not_set"))
        panel_layout.addWidget(self.current_channel_label)
        panel_layout.addStretch()

        # 将水平布局添加到主布局
        self.command_types_form.addRow(panel_layout)

        # 将交互命令拆分为A/B通道独立控制
        interaction_layout = QHBoxLayout()
        
        self.enable_interaction_commands_a_checkbox = QCheckBox(f"A {_('controller_tab.interaction_control')}")
        self.enable_interaction_commands_a_checkbox.setChecked(True)
        interaction_layout.addWidget(self.enable_interaction_commands_a_checkbox)
        
        self.enable_interaction_commands_b_checkbox = QCheckBox(f"B {_('controller_tab.interaction_control')}")
        self.enable_interaction_commands_b_checkbox.setChecked(True)
        interaction_layout.addWidget(self.enable_interaction_commands_b_checkbox)
        
        self.command_types_form.addRow(_("controller_tab.enable_interaction") + ":", interaction_layout)

        self.enable_ton_commands_checkbox = QCheckBox(_("controller_tab.enable_game_integration"))
        self.enable_ton_commands_checkbox.setChecked(True)
        self.command_types_form.addRow(self.enable_ton_commands_checkbox)

        self.command_types_group.setLayout(self.command_types_form)
        self.layout.addRow(self.command_types_group)

        # 启动时从 settings.yml 恢复已导入的波形
        self.restore_imported_pulses()

        # 恢复上次保存的控制器设置（必须在导入波形之后，波形索引才有效）
        self.restore_persisted_settings()

        # Connect UI to controller update methods
        self.strength_step_spinbox.valueChanged.connect(self.update_strength_step)
        self.adjust_strength_step_spinbox.valueChanged.connect(self.update_adjust_strength_step)
        self.pulse_mode_a_combobox.currentIndexChanged.connect(self.update_pulse_mode_a)
        self.pulse_mode_b_combobox.currentIndexChanged.connect(self.update_pulse_mode_b)
        self.enable_chatbox_status_checkbox.stateChanged.connect(self.update_chatbox_status)
        self.chatbox_compact_checkbox.stateChanged.connect(self.update_chatbox_compact)
        self.chatbox_only_on_change_checkbox.stateChanged.connect(self.update_chatbox_only_on_change)
        self.chatbox_progress_bar_checkbox.stateChanged.connect(self.update_chatbox_progress_bar)
        self.chatbox_show_battery_checkbox.stateChanged.connect(self.update_chatbox_show_battery)
        self.chatbox_template_edit.textChanged.connect(self.update_chatbox_template)
        self.idle_timeout_spinbox.valueChanged.connect(self.update_idle_timeout)
        
        # 连接命令类型控制复选框
        self.enable_gui_commands_checkbox.stateChanged.connect(self.update_gui_commands_state)
        self.enable_panel_commands_checkbox.stateChanged.connect(self.update_panel_commands_state)
        self.enable_interaction_commands_a_checkbox.stateChanged.connect(self.update_interaction_commands_a_state)
        self.enable_interaction_commands_b_checkbox.stateChanged.connect(self.update_interaction_commands_b_state)
        self.enable_ton_commands_checkbox.stateChanged.connect(self.update_ton_commands_state)

        # 任何设置变化都延迟写入 settings.yml（合并连续变化，避免频繁写盘）
        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(500)
        self._persist_timer.timeout.connect(self.persist_settings)
        for spinbox in (self.strength_step_spinbox, self.adjust_strength_step_spinbox, self.idle_timeout_spinbox):
            spinbox.valueChanged.connect(self._schedule_persist)
        for combobox in (self.pulse_mode_a_combobox, self.pulse_mode_b_combobox):
            combobox.currentIndexChanged.connect(self._schedule_persist)
        for checkbox in self._persisted_checkboxes().values():
            checkbox.stateChanged.connect(self._schedule_persist)
        self.chatbox_template_edit.textChanged.connect(self._schedule_persist)

    # ==================== 设置持久化 ====================

    SETTINGS_KEY = 'controller'

    def _persisted_checkboxes(self):
        return {
            'enable_chatbox': self.enable_chatbox_status_checkbox,
            'chatbox_compact': self.chatbox_compact_checkbox,
            'chatbox_only_on_change': self.chatbox_only_on_change_checkbox,
            'chatbox_progress_bar': self.chatbox_progress_bar_checkbox,
            'chatbox_show_battery': self.chatbox_show_battery_checkbox,
            'enable_gui_commands': self.enable_gui_commands_checkbox,
            'enable_panel_commands': self.enable_panel_commands_checkbox,
            'enable_interaction_a': self.enable_interaction_commands_a_checkbox,
            'enable_interaction_b': self.enable_interaction_commands_b_checkbox,
            'enable_ton_commands': self.enable_ton_commands_checkbox,
        }

    def restore_persisted_settings(self):
        """从 settings.yml 恢复控制器设置（在连接信号之前调用，不会触发保存）"""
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

        restore_int(self.strength_step_spinbox, 'fire_strength_step')
        restore_int(self.adjust_strength_step_spinbox, 'adjust_strength_step')
        restore_int(self.idle_timeout_spinbox, 'idle_timeout_minutes')

        for key, combobox in (('pulse_mode_a', self.pulse_mode_a_combobox),
                              ('pulse_mode_b', self.pulse_mode_b_combobox)):
            value = saved.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < combobox.count():
                combobox.setCurrentIndex(value)

        for key, checkbox in self._persisted_checkboxes().items():
            value = saved.get(key)
            if isinstance(value, bool):
                checkbox.setChecked(value)
        template_val = saved.get('chatbox_template')
        if isinstance(template_val, str):
            self.chatbox_template_edit.setText(template_val)
        logger.info("已恢复上次保存的控制器设置")

    def _schedule_persist(self, *_args):
        self._persist_timer.start()

    def persist_settings(self):
        """把当前控制器设置写入 settings.yml"""
        try:
            data = {
                'fire_strength_step': self.strength_step_spinbox.value(),
                'adjust_strength_step': self.adjust_strength_step_spinbox.value(),
                'idle_timeout_minutes': self.idle_timeout_spinbox.value(),
                'pulse_mode_a': self.pulse_mode_a_combobox.currentIndex(),
                'pulse_mode_b': self.pulse_mode_b_combobox.currentIndex(),
            }
            for key, checkbox in self._persisted_checkboxes().items():
                data[key] = checkbox.isChecked()
            data['chatbox_template'] = self.chatbox_template_edit.text()
            self.main_window.settings[self.SETTINGS_KEY] = data
            if hasattr(self.main_window, 'save_settings'):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存控制器设置失败: {e}")

    def refresh_pulse_lists(self):
        """自定义波形增删改后，同步刷新 A/B 波形下拉框并保持有效选中项"""
        cur_a = self.pulse_mode_a_combobox.currentIndex()
        cur_b = self.pulse_mode_b_combobox.currentIndex()
        for combobox, prev_idx in (
            (self.pulse_mode_a_combobox, cur_a),
            (self.pulse_mode_b_combobox, cur_b),
        ):
            combobox.blockSignals(True)
            try:
                combobox.clear()
                for pulse_name in PULSE_NAME:
                    combobox.addItem(pulse_name)
                if PULSE_NAME:
                    combobox.setCurrentIndex(max(0, min(prev_idx, len(PULSE_NAME) - 1)))
            finally:
                combobox.blockSignals(False)

        if self.main_window.controller is not None and PULSE_NAME:
            self.main_window.controller.pulse_mode_a = self.pulse_mode_a_combobox.currentIndex()
            self.main_window.controller.pulse_mode_b = self.pulse_mode_b_combobox.currentIndex()

    def restore_imported_pulses(self):
        """启动时从 settings.yml 恢复导入波形"""
        try:
            imported = self.main_window.settings.get('imported_pulses', [])
        except AttributeError:
            return
        for item in imported:
            try:
                name = item['name']
                operations = [((tuple(f), tuple(s))) for f, s in item['operations']]
                final_name = dedupe_name(name, PULSE_NAME)
                index = register_imported_pulse(final_name, operations)
                for combobox in (self.pulse_mode_a_combobox, self.pulse_mode_b_combobox):
                    combobox.addItem(final_name)
                logger.info(f"恢复导入波形: {final_name} ({len(operations)} 步)")
            except Exception as e:
                logger.error(f"恢复导入波形失败: {e}")

    @staticmethod
    def _set_widget_silently(widget, setter, *args):
        """静默更新控件值，确保 blockSignals 总是成对恢复"""
        widget.blockSignals(True)
        try:
            setter(*args)
        finally:
            widget.blockSignals(False)

    def _disconnect_controller_signals(self):
        for signal, slot in self._signal_connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._signal_connections.clear()

    def _connect_controller_signals(self, controller):
        self._disconnect_controller_signals()
        signals = getattr(controller, 'signals', None)
        if signals is None:
            return
        pairs = (
            (signals.fire_step_changed, self._on_controller_fire_step_changed),
            (signals.pulse_mode_changed, self._on_controller_pulse_mode_changed),
            (signals.chatbox_status_changed, self._on_controller_chatbox_status_changed),
            (signals.interaction_mode_changed, self._on_controller_interaction_mode_changed),
            (signals.selected_channel_changed, self.update_current_channel_display),
        )
        for signal, slot in pairs:
            signal.connect(slot)
            self._signal_connections.append((signal, slot))

    def _on_controller_fire_step_changed(self, value):
        self._set_widget_silently(self.strength_step_spinbox, self.strength_step_spinbox.setValue, value)

    def _on_controller_pulse_mode_changed(self, channel, pulse_index):
        combobox = self.pulse_mode_a_combobox if channel == Channel.A else self.pulse_mode_b_combobox
        if 0 <= pulse_index < combobox.count():
            self._set_widget_silently(combobox, combobox.setCurrentIndex, pulse_index)

    def _on_controller_chatbox_status_changed(self, enabled):
        self._set_widget_silently(
            self.enable_chatbox_status_checkbox, self.enable_chatbox_status_checkbox.setChecked, bool(enabled)
        )

    def _on_controller_interaction_mode_changed(self, channel, enabled):
        checkbox = (
            self.enable_interaction_commands_a_checkbox
            if channel == Channel.A
            else self.enable_interaction_commands_b_checkbox
        )
        self._set_widget_silently(checkbox, checkbox.setChecked, bool(enabled))

    def bind_controller_settings(self):
        """将GUI设置与DGLabController变量绑定，并订阅控制器状态变更信号"""
        if self.main_window.controller:
            self.dg_controller = self.main_window.controller
            self._connect_controller_signals(self.dg_controller)
            self.dg_controller.fire_mode_strength_step = self.strength_step_spinbox.value()
            self.dg_controller.adjust_strength_step = self.adjust_strength_step_spinbox.value()
            self.dg_controller.pulse_mode_a = self.pulse_mode_a_combobox.currentIndex()
            self.dg_controller.pulse_mode_b = self.pulse_mode_b_combobox.currentIndex()
            self.dg_controller.enable_chatbox_status = self.enable_chatbox_status_checkbox.isChecked()
            self.dg_controller.chatbox_compact_mode = self.chatbox_compact_checkbox.isChecked()
            self.dg_controller.chatbox_only_on_change = self.chatbox_only_on_change_checkbox.isChecked()
            self.dg_controller.chatbox_progress_bar = self.chatbox_progress_bar_checkbox.isChecked()
            self.dg_controller.chatbox_show_battery = self.chatbox_show_battery_checkbox.isChecked()
            self.dg_controller.chatbox_custom_template = self.chatbox_template_edit.text()
            self.dg_controller.idle_timeout_minutes = self.idle_timeout_spinbox.value()
            # 急停锁定状态在控制器重建（如设备重连）后保持
            self.dg_controller.emergency_active = bool(getattr(self.main_window, 'emergency_latched', False))
            
            # 绑定命令类型控制状态
            self.dg_controller.enable_gui_commands = self.enable_gui_commands_checkbox.isChecked()
            self.dg_controller.enable_panel_commands = self.enable_panel_commands_checkbox.isChecked()
            self.dg_controller.enable_interaction_commands = (self.enable_interaction_commands_a_checkbox.isChecked() or 
                                                            self.enable_interaction_commands_b_checkbox.isChecked())
            self.dg_controller.enable_ton_commands = self.enable_ton_commands_checkbox.isChecked()
            
            # 同步交互模式状态变量
            self.dg_controller.enable_interaction_mode_a = self.enable_interaction_commands_a_checkbox.isChecked()
            self.dg_controller.enable_interaction_mode_b = self.enable_interaction_commands_b_checkbox.isChecked()
            
            # 同步更新通道状态模型
            if hasattr(self.dg_controller, 'channel_states'):
                if Channel.A in self.dg_controller.channel_states:
                    self.dg_controller.channel_states[Channel.A]["mode"] = "interaction" if self.dg_controller.enable_interaction_mode_a else "panel"
                if Channel.B in self.dg_controller.channel_states:
                    self.dg_controller.channel_states[Channel.B]["mode"] = "interaction" if self.dg_controller.enable_interaction_mode_b else "panel"
            
            logger.info(f"DGLabController 参数已绑定，A通道交互模式：{self.dg_controller.enable_interaction_mode_a}，B通道交互模式：{self.dg_controller.enable_interaction_mode_b}")
        else:
            logger.warning("Controller is not initialized yet.")
            
    def sync_from_controller(self):
        """从控制器恢复UI状态，确保UI和后端状态一致"""
        if self.main_window.controller:
            controller = self.main_window.controller
            
            # 阻止信号触发的更新循环 - 阻断各个控件的信号，而不是整个tab
            self.enable_gui_commands_checkbox.blockSignals(True)
            self.enable_panel_commands_checkbox.blockSignals(True)
            self.enable_interaction_commands_a_checkbox.blockSignals(True)
            self.enable_interaction_commands_b_checkbox.blockSignals(True)
            self.enable_ton_commands_checkbox.blockSignals(True)
            self.enable_chatbox_status_checkbox.blockSignals(True)
            self.strength_step_spinbox.blockSignals(True)
            self.adjust_strength_step_spinbox.blockSignals(True)
            self.pulse_mode_a_combobox.blockSignals(True)
            self.pulse_mode_b_combobox.blockSignals(True)
            
            # 同步命令类型控制复选框状态
            self.enable_gui_commands_checkbox.setChecked(controller.enable_gui_commands)
            self.enable_panel_commands_checkbox.setChecked(controller.enable_panel_commands)
            self.enable_interaction_commands_a_checkbox.setChecked(controller.enable_interaction_mode_a)
            self.enable_interaction_commands_b_checkbox.setChecked(controller.enable_interaction_mode_b)
            self.enable_ton_commands_checkbox.setChecked(controller.enable_ton_commands)
            
            # 同步其他控制设置
            self.enable_chatbox_status_checkbox.setChecked(controller.enable_chatbox_status)
            self.strength_step_spinbox.setValue(controller.fire_mode_strength_step)
            self.adjust_strength_step_spinbox.setValue(controller.adjust_strength_step)
            self.pulse_mode_a_combobox.setCurrentIndex(controller.pulse_mode_a)
            self.pulse_mode_b_combobox.setCurrentIndex(controller.pulse_mode_b)
            
            # 恢复信号
            self.enable_gui_commands_checkbox.blockSignals(False)
            self.enable_panel_commands_checkbox.blockSignals(False)
            self.enable_interaction_commands_a_checkbox.blockSignals(False)
            self.enable_interaction_commands_b_checkbox.blockSignals(False)
            self.enable_ton_commands_checkbox.blockSignals(False)
            self.enable_chatbox_status_checkbox.blockSignals(False)
            self.strength_step_spinbox.blockSignals(False)
            self.adjust_strength_step_spinbox.blockSignals(False)
            self.pulse_mode_a_combobox.blockSignals(False)
            self.pulse_mode_b_combobox.blockSignals(False)
            
            logger.info("已从控制器同步UI状态")

    # Controller update methods
    def update_strength_step(self, value):
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.fire_mode_strength_step = value
            logger.info(f"Updated strength step to {value}")
            # 使用统一的命令处理
            asyncio.run_coroutine_threadsafe(
                controller.send_value_to_vrchat("/avatar/parameters/SoundPad/Volume", 0.01*value),
                asyncio.get_event_loop()
            )

    def update_pulse_mode_a(self, index):
        """更新 A 通道脉冲模式"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.pulse_mode_a = index
            logger.info(f"更新 A 通道脉冲模式为 {PULSE_NAME[index]}")
            # 脉冲模式已更新，会在下一次周期任务中自动应用

    def update_pulse_mode_b(self, index):
        """更新 B 通道脉冲模式"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.pulse_mode_b = index
            logger.info(f"更新 B 通道脉冲模式为 {PULSE_NAME[index]}")
            # 脉冲模式已更新，会在下一次周期任务中自动应用

    def update_chatbox_status(self, state):
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_chatbox_status = bool(state)
            logger.info(f"ChatBox status enabled: {controller.enable_chatbox_status}")

    def update_chatbox_compact(self, state):
        if self.main_window.controller:
            self.main_window.controller.chatbox_compact_mode = bool(state)
            self.main_window.controller._last_chatbox_text = None
            logger.info(f"ChatBox compact mode: {self.main_window.controller.chatbox_compact_mode}")

    def update_chatbox_only_on_change(self, state):
        if self.main_window.controller:
            self.main_window.controller.chatbox_only_on_change = bool(state)
            self.main_window.controller._last_chatbox_text = None

    def update_chatbox_progress_bar(self, state):
        if self.main_window.controller:
            self.main_window.controller.chatbox_progress_bar = bool(state)
            self.main_window.controller._last_chatbox_text = None

    def update_chatbox_show_battery(self, state):
        if self.main_window.controller:
            self.main_window.controller.chatbox_show_battery = bool(state)
            self.main_window.controller._last_chatbox_text = None

    def update_chatbox_template(self, text):
        if self.main_window.controller:
            self.main_window.controller.chatbox_custom_template = text
            self.main_window.controller._last_chatbox_text = None

    def update_idle_timeout(self, minutes):
        if self.main_window.controller:
            self.main_window.controller.idle_timeout_minutes = minutes
            logger.info(f"空闲自动归零已设为 {minutes} 分钟")

    def set_a_channel_strength(self, value):
        """根据滑动条的值设定 A 通道强度"""
        if self.main_window.controller and self.allow_a_channel_update:
            controller = self.main_window.controller
            asyncio.create_task(controller.add_command(
                CommandType.GUI_COMMAND,
                Channel.A,
                StrengthOperationType.SET_TO,
                value,
                "gui_slider_a"
            ))
            self.a_channel_slider.setToolTip(f"SET A 通道强度: {value}")

    def set_b_channel_strength(self, value):
        """根据滑动条的值设定 B 通道强度"""
        if self.main_window.controller and self.allow_b_channel_update:
            controller = self.main_window.controller
            asyncio.create_task(controller.add_command(
                CommandType.GUI_COMMAND,
                Channel.B,
                StrengthOperationType.SET_TO,
                value,
                "gui_slider_b"
            ))
            self.b_channel_slider.setToolTip(f"SET B 通道强度: {value}")

    def disable_a_channel_updates(self):
        """禁用 A 通道的外部更新"""
        self.allow_a_channel_update = False

    def enable_a_channel_updates(self):
        """启用 A 通道的外部更新"""
        self.allow_a_channel_update = True
        self.set_a_channel_strength(self.a_channel_slider.value())  # 用户释放时，更新设备

    def disable_b_channel_updates(self):
        """禁用 B 通道的外部更新"""
        self.allow_b_channel_update = False

    def enable_b_channel_updates(self):
        """启用 B 通道的外部更新"""
        self.allow_b_channel_update = True
        self.set_b_channel_strength(self.b_channel_slider.value())  # 用户释放时，更新设备

    def show_tooltip(self, slider):
        """显示滑动条当前值的工具提示在滑块上方"""
        value = slider.value()

        # 获取滑块的位置
        slider_min = slider.minimum()
        slider_max = slider.maximum()
        slider_range = slider_max - slider_min
        slider_length = slider.width()  # 滑条的总长度

        # 计算滑块的位置
        slider_pos = (value - slider_min) / slider_range * slider_length

        # 滑块的位置转换为全局坐标，并计算显示位置
        global_pos = slider.mapToGlobal(slider.rect().topLeft())
        tooltip_x = global_pos.x() + slider_pos - 15  # 调整 tooltip 水平位置，使其居中
        tooltip_y = global_pos.y() - 40  # 调整 tooltip 垂直位置，使其显示在滑块上方

        # 显示提示框
        QToolTip.showText(QPoint(tooltip_x, tooltip_y), f"{value}", slider)

    def update_current_channel_display(self, channel_name):
        """Update the current panel channel display"""
        if channel_name:
            self.current_channel_label.setText(_("controller_tab.current_panel") + f": {channel_name}")
        else:
            self.current_channel_label.setText(_("controller_tab.current_panel") + ": " + _("controller_tab.not_set"))

    def update_channel_strength_labels(self, strength_data):
        logger.debug(f"通道状态已更新 - A通道强度: {strength_data.a}, B通道强度: {strength_data.b}")
        if self.main_window.controller and self.main_window.controller.last_strength:
            # 仅当允许外部更新时更新 A 通道滑动条
            if self.allow_a_channel_update:
                self.a_channel_slider.blockSignals(True)
                self.a_channel_slider.setRange(0, self.main_window.controller.last_strength.a_limit)  # 根据限制更新范围
                self.a_channel_slider.setValue(self.main_window.controller.last_strength.a)
                self.a_channel_slider.blockSignals(False)
                self.a_channel_label.setText(
                    f"A {_('controller_tab.channel_intensity')}: {self.main_window.controller.last_strength.a} {_('controller_tab.intensity_limit')}: {self.main_window.controller.last_strength.a_limit}  {_('controller_tab.waveform')}: {PULSE_NAME[self.main_window.controller.pulse_mode_a]}")

            # 仅当允许外部更新时更新 B 通道滑动条
            if self.allow_b_channel_update:
                self.b_channel_slider.blockSignals(True)
                self.b_channel_slider.setRange(0, self.main_window.controller.last_strength.b_limit)  # 根据限制更新范围
                self.b_channel_slider.setValue(self.main_window.controller.last_strength.b)
                self.b_channel_slider.blockSignals(False)
                self.b_channel_label.setText(
                    f"B {_('controller_tab.channel_intensity')}: {self.main_window.controller.last_strength.b} {_('controller_tab.intensity_limit')}: {self.main_window.controller.last_strength.b_limit}  {_('controller_tab.waveform')}: {PULSE_NAME[self.main_window.controller.pulse_mode_b]}")


    # 命令类型控制方法
    def update_gui_commands_state(self, state):
        """更新GUI命令启用状态"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_gui_commands = bool(state)
            logger.info(f"GUI命令已{'启用' if state else '禁用'}")
            
    def update_panel_commands_state(self, state):
        """更新面板命令启用状态"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_panel_commands = bool(state)
            logger.info(f"面板命令已{'启用' if state else '禁用'}")
            
    def update_interaction_commands_a_state(self, state):
        """更新A通道交互命令启用状态"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_interaction_mode_a = bool(state)  # 更新为新的交互模式状态变量
            controller.invalidate_sps_target(Channel.A)
            # 更新总体交互命令状态
            controller.enable_interaction_commands = (bool(state) or self.enable_interaction_commands_b_checkbox.isChecked())
            
            # 更新通道状态模型
            if hasattr(controller, 'channel_states') and Channel.A in controller.channel_states:
                controller.channel_states[Channel.A]["mode"] = "interaction" if bool(state) else "panel"
                
            logger.info(f"A通道交互命令已{'启用' if state else '禁用'}")
    
    def update_interaction_commands_b_state(self, state):
        """更新B通道交互命令启用状态"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_interaction_mode_b = bool(state)  # 更新为新的交互模式状态变量
            controller.invalidate_sps_target(Channel.B)
            # 更新总体交互命令状态
            controller.enable_interaction_commands = (self.enable_interaction_commands_a_checkbox.isChecked() or bool(state))
            
            # 更新通道状态模型
            if hasattr(controller, 'channel_states') and Channel.B in controller.channel_states:
                controller.channel_states[Channel.B]["mode"] = "interaction" if bool(state) else "panel"
                
            logger.info(f"B通道交互命令已{'启用' if state else '禁用'}")
    
    def update_ton_commands_state(self, state):
        """更新游戏联动命令启用状态"""
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.enable_ton_commands = bool(state)
            cheese = getattr(self.main_window, "cheese_shocking_tab", None)
            if not state and cheese is not None:
                cheese._stop_active_shocks()
            logger.info(f"游戏联动命令已{'启用' if state else '禁用'}")

    def update_adjust_strength_step(self, value):
        if self.main_window.controller:
            controller = self.main_window.controller
            controller.adjust_strength_step = value
            logger.info(f"更新调节强度步进为 {value}")

    def update_ui_texts(self):
        """更新所有UI文本为当前语言"""
        # 更新分组框标题
        self.controller_group.setTitle(_("controller_tab.title"))
        self.command_types_group.setTitle(_("controller_tab.command_sources"))
        
        # 更新标签和复选框文本
        self.a_channel_label.setText(f"A {_('controller_tab.intensity')}: {self.a_channel_slider.value() if self.a_channel_slider else 0} / 100")
        self.b_channel_label.setText(f"B {_('controller_tab.intensity')}: {self.b_channel_slider.value() if self.b_channel_slider else 0} / 100")
        
        self.enable_chatbox_status_checkbox.setText(_("controller_tab.enable_chatbox"))
        self.chatbox_compact_checkbox.setText(_("controller_tab.chatbox_compact"))
        self.chatbox_only_on_change_checkbox.setText(_("controller_tab.chatbox_only_on_change"))
        self.chatbox_progress_bar_checkbox.setText(_("controller_tab.chatbox_progress_bar"))
        self.chatbox_show_battery_checkbox.setText(_("controller_tab.chatbox_show_battery"))
        self.chatbox_template_label.setText(_("controller_tab.chatbox_template") + ":")
        self.chatbox_template_edit.setPlaceholderText(_("controller_tab.chatbox_template_placeholder"))
        self.pulse_mode_a_label.setText(f"A {_('controller_tab.waveform')}:")
        self.pulse_mode_b_label.setText(f"B {_('controller_tab.waveform')}:")
        self.strength_step_label.setText(_("controller_tab.strength_step") + ":")
        self.adjust_strength_step_label.setText(_("controller_tab.adjust_step") + ":")
        self.idle_timeout_label.setText(_("controller_tab.idle_timeout") + ":")
        
        # 更新命令控制复选框文本
        self.enable_gui_commands_checkbox.setText(_("controller_tab.enable_gui_control"))
        self.enable_panel_commands_checkbox.setText(_("controller_tab.enable_soundpad"))
        
        # 更新当前通道显示
        current_text = self.current_channel_label.text()
        if ":" in current_text:
            channel_name = current_text.split(":", 1)[1].strip()
            if channel_name and channel_name != _("controller_tab.not_set"):
                self.current_channel_label.setText(_("controller_tab.current_panel") + f": {channel_name}")
            else:
                self.current_channel_label.setText(_("controller_tab.current_panel") + ": " + _("controller_tab.not_set"))
        
        # 更新交互控制标签和复选框
        self.enable_interaction_commands_a_checkbox.setText(f"A {_('controller_tab.interaction_control')}")
        self.enable_interaction_commands_b_checkbox.setText(f"B {_('controller_tab.interaction_control')}")
        
        # 更新交互控制标签
        for i in range(self.command_types_form.rowCount()):
            label_item = self.command_types_form.itemAt(i, QFormLayout.LabelRole)
            if label_item and label_item.widget():
                label_widget = label_item.widget()
                if isinstance(label_widget, QLabel) and label_widget.text().startswith("启用交互"):
                    # 创建新的水平布局
                    interaction_layout = QHBoxLayout()
                    interaction_layout.addWidget(self.enable_interaction_commands_a_checkbox)
                    interaction_layout.addWidget(self.enable_interaction_commands_b_checkbox)
                    
                    self.command_types_form.removeRow(i)
                    self.command_types_form.insertRow(i, _("controller_tab.enable_interaction") + ":", interaction_layout)
                    break
        
        self.enable_ton_commands_checkbox.setText(_("controller_tab.enable_game_integration"))
