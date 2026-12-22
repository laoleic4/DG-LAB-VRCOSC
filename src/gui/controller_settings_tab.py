from PySide6.QtWidgets import (QWidget, QGroupBox, QFormLayout, QLabel, QSlider,
                               QCheckBox, QComboBox, QSpinBox, QHBoxLayout, QToolTip,
                               QPushButton, QFileDialog, QMessageBox, QInputDialog,
                               QApplication)
from PySide6.QtCore import Qt, QTimer, QPoint, QLocale
import math
import asyncio
import logging

from pydglab_ws import Channel, StrengthOperationType
from pulse_data import PULSE_NAME, register_imported_pulse, unregister_imported_pulse, is_imported_pulse, BUILTIN_PULSE_COUNT, PULSE_DATA
from pulse_file.importer import import_pulse_file, dedupe_name
from waveform_share_codec import WaveformShareCodec
from recording import DGRFileManager, PlaybackMode, PlaybackState
from controller_recording import ControllerRecordHandler, ControllerPlaybackHandler
from gui.pulse_preview import PulsePreviewWidget
from osc_debug import OSCDebugDisplayManager
from command_types import CommandType
from i18n import translate as _, language_signals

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

        # ChatBox状态开关 + 精简模式
        chatbox_layout = QHBoxLayout()
        self.enable_chatbox_status_checkbox = QCheckBox(_("controller_tab.enable_chatbox"))
        self.enable_chatbox_status_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.enable_chatbox_status_checkbox)
        self.chatbox_compact_checkbox = QCheckBox(_("controller_tab.chatbox_compact"))
        self.chatbox_compact_checkbox.setChecked(False)
        chatbox_layout.addWidget(self.chatbox_compact_checkbox)
        chatbox_layout.addStretch()
        self.controller_form.addRow(chatbox_layout)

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
        self.controller_form.addRow(f"A {_('controller_tab.waveform')}:", self.pulse_mode_a_combobox)
        self.controller_form.addRow(f"B {_('controller_tab.waveform')}:", self.pulse_mode_b_combobox)

        # 波形预览（仿官方App曲线，随下拉框选择联动）
        self.pulse_preview = PulsePreviewWidget()
        self.controller_form.addRow(self.pulse_preview)

        # 导入 .pulse 波形文件 + 波形分享码
        pulse_import_layout = QHBoxLayout()
        self.import_pulse_button = QPushButton(_("controller_tab.import_pulse"))
        self.import_pulse_button.clicked.connect(self.on_import_pulse)
        pulse_import_layout.addWidget(self.import_pulse_button)
        self.export_share_code_button = QPushButton(_("controller_tab.export_share_code"))
        self.export_share_code_button.clicked.connect(self.on_export_share_code)
        pulse_import_layout.addWidget(self.export_share_code_button)
        self.import_share_code_button = QPushButton(_("controller_tab.import_share_code"))
        self.import_share_code_button.clicked.connect(self.on_import_share_code)
        pulse_import_layout.addWidget(self.import_share_code_button)
        pulse_import_layout.addStretch()
        self.controller_form.addRow(_("controller_tab.imported_waveforms") + ":", pulse_import_layout)

        # 波形录制/回放
        record_layout = QHBoxLayout()
        self.record_start_button = QPushButton(_("controller_tab.record_start"))
        self.record_start_button.clicked.connect(self.on_record_start)
        record_layout.addWidget(self.record_start_button)
        self.record_stop_button = QPushButton(_("controller_tab.record_stop"))
        self.record_stop_button.clicked.connect(self.on_record_stop)
        self.record_stop_button.setEnabled(False)
        record_layout.addWidget(self.record_stop_button)
        self.record_save_button = QPushButton(_("controller_tab.record_save"))
        self.record_save_button.clicked.connect(self.on_record_save)
        self.record_save_button.setEnabled(False)
        record_layout.addWidget(self.record_save_button)
        record_layout.addStretch()
        self.controller_form.addRow(_("controller_tab.recording_group") + ":", record_layout)

        playback_layout = QHBoxLayout()
        self.playback_load_button = QPushButton(_("controller_tab.playback_load"))
        self.playback_load_button.clicked.connect(self.on_playback_load)
        playback_layout.addWidget(self.playback_load_button)
        self.playback_start_button = QPushButton(_("controller_tab.playback_start"))
        self.playback_start_button.clicked.connect(self.on_playback_start)
        self.playback_start_button.setEnabled(False)
        playback_layout.addWidget(self.playback_start_button)
        self.playback_stop_button = QPushButton(_("controller_tab.playback_stop"))
        self.playback_stop_button.clicked.connect(self.on_playback_stop)
        self.playback_stop_button.setEnabled(False)
        playback_layout.addWidget(self.playback_stop_button)
        self.playback_progress_label = QLabel("")
        playback_layout.addWidget(self.playback_progress_label)
        playback_layout.addStretch()
        self.controller_form.addRow(_("controller_tab.playback_group") + ":", playback_layout)

        # 强度步长
        self.strength_step_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.strength_step_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.strength_step_spinbox.setRange(0, 100)
        self.strength_step_spinbox.setValue(30)
        self.controller_form.addRow(_("controller_tab.strength_step") + ":", self.strength_step_spinbox)

        # 调节强度步长
        self.adjust_strength_step_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.adjust_strength_step_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.adjust_strength_step_spinbox.setRange(0, 100)
        self.adjust_strength_step_spinbox.setValue(5)
        self.controller_form.addRow(_("controller_tab.adjust_step") + ":", self.adjust_strength_step_spinbox)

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
        
        # OSC 调试浮层开关
        self.osc_debug_overlay_checkbox = QCheckBox(_("controller_tab.osc_debug_overlay"))
        self.osc_debug_overlay_checkbox.toggled.connect(self.on_toggle_osc_debug)
        panel_layout.addWidget(self.osc_debug_overlay_checkbox)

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

        # 初始化波形预览
        self._update_pulse_preview()

        # Connect UI to controller update methods
        self.strength_step_spinbox.valueChanged.connect(self.update_strength_step)
        self.adjust_strength_step_spinbox.valueChanged.connect(self.update_adjust_strength_step)
        self.pulse_mode_a_combobox.currentIndexChanged.connect(self.update_pulse_mode_a)
        self.pulse_mode_b_combobox.currentIndexChanged.connect(self.update_pulse_mode_b)
        self.pulse_mode_a_combobox.currentIndexChanged.connect(self._update_pulse_preview)
        self.pulse_mode_b_combobox.currentIndexChanged.connect(self._update_pulse_preview)
        self.enable_chatbox_status_checkbox.stateChanged.connect(self.update_chatbox_status)
        self.chatbox_compact_checkbox.stateChanged.connect(self.update_chatbox_compact)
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

    # ==================== 设置持久化 ====================

    SETTINGS_KEY = 'controller'

    def _persisted_checkboxes(self):
        return {
            'enable_chatbox': self.enable_chatbox_status_checkbox,
            'chatbox_compact': self.chatbox_compact_checkbox,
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
            self.main_window.settings[self.SETTINGS_KEY] = data
            if hasattr(self.main_window, 'save_settings'):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存控制器设置失败: {e}")

    def on_toggle_osc_debug(self, checked):
        """开关屏幕左上角的 OSC 消息调试浮层"""
        try:
            self.main_window.network_config_tab.toggle_osc_debug_overlay(checked)
        except AttributeError:
            logger.warning("network_config_tab 尚未初始化，无法开关调试浮层")

    def _update_pulse_preview(self):
        """波形下拉框切换时更新预览图（A通道优先，动画循环播放）"""
        index = self.pulse_mode_a_combobox.currentIndex()
        if index < 0 or index >= len(PULSE_NAME):
            return
        self.pulse_preview.set_pulse_data(PULSE_DATA[PULSE_NAME[index]])
        self.pulse_preview.start_animation()

    # ==================== 波形录制/回放 ====================

    def _ensure_recording_handlers(self):
        """惰性创建录制/回放处理器（依赖控制器实例）"""
        if self.main_window.controller is None:
            return None
        if not hasattr(self, '_record_handler'):
            self._record_handler = ControllerRecordHandler(self.main_window.controller)
            self._playback_handler = ControllerPlaybackHandler(self.main_window.controller)
            self._dgr_manager = DGRFileManager()
            self._playback_handler.set_state_changed_callback(self._on_playback_state_changed)
            self._playback_handler.set_progress_changed_callback(self._on_playback_progress)
            self._current_session = None
        return self._record_handler

    async def _record_tick(self):
        """录制定时循环：每100ms采一个快照"""
        try:
            while True:
                self._record_handler.on_data_sync()
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    def on_record_start(self):
        if self._ensure_recording_handlers() is None:
            QMessageBox.warning(self, _("controller_tab.recording_group"), _("controller_tab.need_controller"))
            return

        async def _start():
            ok = await self._record_handler.start_recording()
            if ok:
                self._record_task = asyncio.create_task(self._record_tick())

        asyncio.ensure_future(_start())
        self.record_start_button.setEnabled(False)
        self.record_stop_button.setEnabled(True)
        self.record_save_button.setEnabled(False)
        logger.info("波形录制开始")

    def on_record_stop(self):
        async def _stop():
            self._current_session = await self._record_handler.stop_recording()
        asyncio.ensure_future(_stop())

        if getattr(self, '_record_task', None):
            self._record_task.cancel()
            self._record_task = None

        self.record_start_button.setEnabled(True)
        self.record_stop_button.setEnabled(False)
        self.record_save_button.setEnabled(True)
        logger.info("波形录制停止")

    def on_record_save(self):
        if not getattr(self, '_current_session', None):
            QMessageBox.warning(self, _("controller_tab.recording_group"), _("controller_tab.no_recording"))
            return

        default_name = "recording_" + str(self._current_session.get_total_snapshots()) + "steps.dgr"
        file_path, _ = QFileDialog.getSaveFileName(
            self, _("controller_tab.record_save"), default_name,
            "DGR (*.dgr);;All Files (*)"
        )
        if not file_path:
            return

        async def _save():
            try:
                await self._dgr_manager.save_recording(self._current_session, file_path)
                logger.info("录制已保存: " + file_path)
            except Exception as e:
                logger.error("保存录制失败: " + str(e))
                QMessageBox.warning(self, _("controller_tab.recording_group"), str(e))

        asyncio.ensure_future(_save())

    def on_playback_load(self):
        if self._ensure_recording_handlers() is None:
            QMessageBox.warning(self, _("controller_tab.playback_group"), _("controller_tab.need_controller"))
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self, _("controller_tab.playback_load"), "",
            "DGR (*.dgr);;All Files (*)"
        )
        if not file_path:
            return

        async def _load():
            try:
                session = await self._dgr_manager.load_recording(file_path)
                ok = await self._playback_handler.load_session(session)
                if ok:
                    self.playback_start_button.setEnabled(True)
                    total = session.get_total_snapshots()
                    self.playback_progress_label.setText("0 / " + str(total))
                    logger.info("回放会话已加载: " + file_path + " (" + str(total) + " 帧)")
                else:
                    QMessageBox.warning(self, _("controller_tab.playback_group"), _("controller_tab.load_failed"))
            except Exception as e:
                logger.error("加载DGR失败: " + str(e))
                QMessageBox.warning(self, _("controller_tab.playback_group"), str(e))

        asyncio.ensure_future(_load())

    def on_playback_start(self):
        async def _start():
            ok = await self._playback_handler.start_playback()
            if ok:
                self.playback_start_button.setEnabled(False)
                self.playback_stop_button.setEnabled(True)
        asyncio.ensure_future(_start())

    def on_playback_stop(self):
        async def _stop():
            await self._playback_handler.stop_playback()
        asyncio.ensure_future(_stop())
        self.playback_start_button.setEnabled(True)
        self.playback_stop_button.setEnabled(False)

    def _on_playback_state_changed(self, old_state, new_state):
        """回放状态变化回调（asyncio 线程触发，用 QTimer 排到 Qt 主线程更新 UI）"""
        logger.info("回放状态: " + old_state.value + " -> " + new_state.value)
        if new_state == PlaybackState.IDLE:
            QTimer.singleShot(0, lambda: (
                self.playback_start_button.setEnabled(True),
                self.playback_stop_button.setEnabled(False),
            ))

    def _on_playback_progress(self, current, total, percentage):
        QTimer.singleShot(0, lambda: self.playback_progress_label.setText(str(current) + " / " + str(total)))

    def on_export_share_code(self):
        """把当前选中的波形编码为分享码并复制到剪贴板"""
        index = self.pulse_mode_a_combobox.currentIndex()
        if index < 0:
            return
        name = PULSE_NAME[index]
        operations = PULSE_DATA[name]
        try:
            code = WaveformShareCodec.encode_pulse(name, operations)
        except ValueError as e:
            QMessageBox.warning(self, _("controller_tab.share_code_failed"), str(e))
            return

        QApplication.clipboard().setText(code)
        logger.info(f"波形分享码已复制: {name} ({len(code)} 字符)")
        QMessageBox.information(
            self, _("controller_tab.export_share_code"),
            _("controller_tab.share_code_copied").format(name=name, length=len(code))
        )

    def on_import_share_code(self):
        """从剪贴板或手动输入的分享码导入波形"""
        # 预填剪贴板内容，若无分享码则留空
        clip = QApplication.clipboard().text() or ""
        prefilled = clip if clip.strip().startswith("DGLAB-PULSE-V1") else ""

        code, ok = QInputDialog.getMultiLineText(
            self, _("controller_tab.import_share_code"),
            _("controller_tab.share_code_prompt"), prefilled
        )
        if not ok or not code.strip():
            return

        parsed = WaveformShareCodec.decode_share_code(code)
        if not parsed.validation.is_valid:
            logger.error(f"分享码无效: {parsed.validation.errors}")
            QMessageBox.warning(self, _("controller_tab.share_code_failed"),
                                chr(10).join(parsed.validation.errors))
            return

        pulse = parsed.pulse_data
        operations = [(tuple(f), tuple(s)) for f, s in pulse.data]

        final_name = dedupe_name(pulse.name or "shared_wave", PULSE_NAME)
        try:
            index = register_imported_pulse(final_name, operations)
        except ValueError as e:
            QMessageBox.warning(self, _("controller_tab.share_code_failed"), str(e))
            return

        for combobox in (self.pulse_mode_a_combobox, self.pulse_mode_b_combobox):
            combobox.blockSignals(True)
            combobox.addItem(final_name)
            combobox.blockSignals(False)

        self._save_imported_pulse(final_name, operations)

        warn_text = chr(10).join(parsed.validation.warnings)
        msg = _("controller_tab.import_ok").format(name=final_name, steps=len(operations))
        if warn_text:
            msg += chr(10) + warn_text
        logger.info(f"从分享码导入波形成功: {final_name} ({len(operations)} 步)")
        QMessageBox.information(self, _("controller_tab.import_share_code"), msg)

    def on_import_pulse(self):
        """选择 .pulse 文件并导入为自定义波形，追加到 A/B 波形下拉框末尾"""
        file_path, _ = QFileDialog.getOpenFileName(
            self, _("controller_tab.import_pulse_dialog"), "",
            _("controller_tab.pulse_file_filter") + " (*.pulse);;All Files (*)"
        )
        if not file_path:
            return

        result = import_pulse_file(file_path)
        if not result.success:
            logger.error(f"导入波形失败 {file_path}: {result.errors}")
            QMessageBox.warning(self, _("controller_tab.import_failed"),
                                chr(10).join(result.errors) or _("controller_tab.import_failed"))
            return

        # 重名自动追加 -2/-3...
        final_name = dedupe_name(result.name, PULSE_NAME)

        try:
            index = register_imported_pulse(final_name, result.operations)
        except ValueError as e:
            QMessageBox.warning(self, _("controller_tab.import_failed"), str(e))
            return

        # 同步追加到两个下拉框
        for combobox in (self.pulse_mode_a_combobox, self.pulse_mode_b_combobox):
            combobox.blockSignals(True)
            combobox.addItem(final_name)
            combobox.blockSignals(False)

        # 持久化（若主窗口支持保存）
        self._save_imported_pulse(final_name, result.operations)

        warn_text = chr(10).join(result.warnings)
        msg = _("controller_tab.import_ok").format(name=final_name, steps=result.duration_steps)
        if warn_text:
            msg += chr(10) + warn_text
        logger.info(f"导入波形成功: {final_name} ({result.duration_steps} 步)")
        QMessageBox.information(self, _("controller_tab.import_pulse"), msg)

    def _save_imported_pulse(self, name, operations):
        """把导入波形写入 settings.yml，重启后自动恢复"""
        try:
            settings = self.main_window.settings
            imported = settings.setdefault('imported_pulses', [])
            imported.append({
                'name': name,
                'operations': [[list(freq), list(strength)] for freq, strength in operations],
            })
            if hasattr(self.main_window, 'save_settings'):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存导入波形失败: {e}")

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
            if channel == Channel.A:
                self._update_pulse_preview()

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
            logger.info(f"ChatBox compact mode: {self.main_window.controller.chatbox_compact_mode}")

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
        logger.info(f"通道状态已更新 - A通道强度: {strength_data.a}, B通道强度: {strength_data.b}")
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
        self.idle_timeout_label.setText(_("controller_tab.idle_timeout") + ":")
        self.import_pulse_button.setText(_("controller_tab.import_pulse"))
        self.export_share_code_button.setText(_("controller_tab.export_share_code"))
        self.import_share_code_button.setText(_("controller_tab.import_share_code"))
        self.record_start_button.setText(_("controller_tab.record_start"))
        self.record_stop_button.setText(_("controller_tab.record_stop"))
        self.record_save_button.setText(_("controller_tab.record_save"))
        self.playback_load_button.setText(_("controller_tab.playback_load"))
        self.playback_start_button.setText(_("controller_tab.playback_start"))
        self.playback_stop_button.setText(_("controller_tab.playback_stop"))
        self.osc_debug_overlay_checkbox.setText(_("controller_tab.osc_debug_overlay"))
        
        # 更新步长标签
        for i in range(self.controller_form.rowCount()):
            label_item = self.controller_form.itemAt(i, QFormLayout.LabelRole)
            if label_item and label_item.widget():
                label_widget = label_item.widget()
                if isinstance(label_widget, QLabel):
                    if label_widget.text().startswith("强度步长"):
                        label_widget.setText(_("controller_tab.strength_step") + ":")
                    elif label_widget.text().startswith("调节步长"):
                        label_widget.setText(_("controller_tab.adjust_step") + ":")
        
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
