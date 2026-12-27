"""可视化波形编辑器标签页

支持浏览内置波形与自定义波形、按步（100ms）编辑频率（10-240）与四段强度（0-100）、
实时预览动画、复制/新建/保存/删除自定义波形、导入导出 .pulse 与分享码，
以及在已连接且未急停时向 A/B 通道发送当前编辑的波形进行测试。
"""

import asyncio
import logging
from typing import List, Optional, Tuple

from PySide6.QtCore import Qt, Signal, QLocale
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)
from pydglab_ws import Channel

from gui.pulse_preview import PulsePreviewWidget
from i18n import translate as _
from pulse_data import (
    BUILTIN_PULSE_COUNT,
    PULSE_DATA,
    PULSE_NAME,
    is_imported_pulse,
    register_imported_pulse,
    unregister_imported_pulse,
    update_imported_pulse,
)
from pulse_file.importer import dedupe_name, import_pulse_file, split_for_send
from waveform_share_codec import WaveformShareCodec

logger = logging.getLogger(__name__)

PulseOp = Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]

DEFAULT_NEW_OPERATIONS: List[PulseOp] = [
    ((10, 10, 10, 10), (0, 20, 40, 60)),
    ((10, 10, 10, 10), (60, 80, 100, 100)),
    ((10, 10, 10, 10), (100, 80, 60, 40)),
    ((10, 10, 10, 10), (40, 20, 0, 0)),
]


def _clamp_freq(value: int) -> int:
    return max(10, min(240, int(value)))


def _clamp_strength(value: int) -> int:
    return max(0, min(100, int(value)))


class PulseEditorTab(QWidget):
    """可视化波形编辑与管理标签页"""

    pulses_changed = Signal()

    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        self._current_index: int = -1
        self._loading_table: bool = False
        self._preview_playing: bool = False

        self._init_ui()
        self.reload_pulse_list(select_index=0)

    def _init_ui(self):
        root_layout = QVBoxLayout(self)

        splitter = QSplitter(Qt.Horizontal)
        root_layout.addWidget(splitter, 1)

        # ==================== 左侧：波形列表 ====================
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 4, 0)

        self.list_group = QGroupBox(_("pulse_editor.list_title"))
        list_group_layout = QVBoxLayout(self.list_group)

        self.pulse_list = QListWidget()
        self.pulse_list.currentRowChanged.connect(self._on_pulse_selected)
        list_group_layout.addWidget(self.pulse_list, 1)

        # 列表操作按钮（第一行：新建 / 复制 / 删除）
        list_btn_row1 = QHBoxLayout()
        self.new_btn = QPushButton(_("pulse_editor.new"))
        self.new_btn.clicked.connect(self.create_new_pulse)
        list_btn_row1.addWidget(self.new_btn)

        self.clone_btn = QPushButton(_("pulse_editor.clone"))
        self.clone_btn.clicked.connect(self.clone_selected_pulse)
        list_btn_row1.addWidget(self.clone_btn)

        self.delete_btn = QPushButton(_("pulse_editor.delete"))
        self.delete_btn.clicked.connect(self.delete_selected_pulse)
        list_btn_row1.addWidget(self.delete_btn)
        list_group_layout.addLayout(list_btn_row1)

        # 列表操作按钮（第二行：导入 .pulse / 导入分享码 / 导出分享码）
        list_btn_row2 = QHBoxLayout()
        self.import_file_btn = QPushButton(_("pulse_editor.import_file"))
        self.import_file_btn.clicked.connect(self.import_pulse_from_file)
        list_btn_row2.addWidget(self.import_file_btn)

        self.import_code_btn = QPushButton(_("pulse_editor.import_code"))
        self.import_code_btn.clicked.connect(self.import_pulse_from_code)
        list_btn_row2.addWidget(self.import_code_btn)

        self.export_code_btn = QPushButton(_("pulse_editor.export_code"))
        self.export_code_btn.clicked.connect(self.export_selected_code)
        list_btn_row2.addWidget(self.export_code_btn)
        list_group_layout.addLayout(list_btn_row2)

        left_layout.addWidget(self.list_group)
        splitter.addWidget(left_widget)

        # ==================== 右侧：预览与步骤编辑 ====================
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(4, 0, 0, 0)

        self.editor_group = QGroupBox(_("pulse_editor.editor_title"))
        editor_layout = QVBoxLayout(self.editor_group)

        # 名称与元信息行
        meta_row = QHBoxLayout()
        self.name_label = QLabel(_("pulse_editor.name") + ":")
        meta_row.addWidget(self.name_label)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(_("pulse_editor.name_placeholder"))
        meta_row.addWidget(self.name_edit, 1)

        self.info_label = QLabel("")
        self.info_label.setStyleSheet("color: #888888;")
        meta_row.addWidget(self.info_label)
        editor_layout.addLayout(meta_row)

        self.readonly_hint_label = QLabel(_("pulse_editor.builtin_readonly_hint"))
        self.readonly_hint_label.setStyleSheet("color: #d4a017; font-size: 11px;")
        editor_layout.addWidget(self.readonly_hint_label)

        # 波形预览图 + 动画/设备测试按钮
        self.preview_widget = PulsePreviewWidget()
        self.preview_widget.setMinimumHeight(120)
        self.preview_widget.setMaximumHeight(150)
        editor_layout.addWidget(self.preview_widget)

        preview_btn_row = QHBoxLayout()
        self.preview_toggle_btn = QPushButton(_("pulse_editor.preview_play"))
        self.preview_toggle_btn.clicked.connect(self.toggle_preview_animation)
        preview_btn_row.addWidget(self.preview_toggle_btn)

        self.test_a_btn = QPushButton(_("pulse_editor.test_a"))
        self.test_a_btn.clicked.connect(lambda: self.test_play_on_channel(Channel.A))
        preview_btn_row.addWidget(self.test_a_btn)

        self.test_b_btn = QPushButton(_("pulse_editor.test_b"))
        self.test_b_btn.clicked.connect(lambda: self.test_play_on_channel(Channel.B))
        preview_btn_row.addWidget(self.test_b_btn)

        preview_btn_row.addStretch()

        self.save_btn = QPushButton(_("pulse_editor.save"))
        self.save_btn.setStyleSheet("background-color: #2e7d32; color: white; font-weight: bold;")
        self.save_btn.clicked.connect(self.save_current_pulse)
        preview_btn_row.addWidget(self.save_btn)
        editor_layout.addLayout(preview_btn_row)

        # 步骤表格（每行 100ms：频率 + 4 个子脉冲强度）
        self.steps_table = QTableWidget(0, 5)
        self.steps_table.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self._update_table_headers()
        self.steps_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.steps_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.steps_table.setSelectionMode(QTableWidget.SingleSelection)
        self.steps_table.currentCellChanged.connect(self._on_step_row_selected)
        editor_layout.addWidget(self.steps_table, 1)

        # 步骤操作按钮行
        step_btn_row = QHBoxLayout()
        self.add_step_btn = QPushButton(_("pulse_editor.add_step"))
        self.add_step_btn.clicked.connect(self.add_step)
        step_btn_row.addWidget(self.add_step_btn)

        self.dup_step_btn = QPushButton(_("pulse_editor.duplicate_step"))
        self.dup_step_btn.clicked.connect(self.duplicate_step)
        step_btn_row.addWidget(self.dup_step_btn)

        self.move_up_btn = QPushButton(_("pulse_editor.move_up"))
        self.move_up_btn.clicked.connect(lambda: self.move_step(-1))
        step_btn_row.addWidget(self.move_up_btn)

        self.move_down_btn = QPushButton(_("pulse_editor.move_down"))
        self.move_down_btn.clicked.connect(lambda: self.move_step(1))
        step_btn_row.addWidget(self.move_down_btn)

        self.remove_step_btn = QPushButton(_("pulse_editor.remove_step"))
        self.remove_step_btn.clicked.connect(self.remove_step)
        step_btn_row.addWidget(self.remove_step_btn)

        step_btn_row.addStretch()
        editor_layout.addLayout(step_btn_row)

        right_layout.addWidget(self.editor_group)
        splitter.addWidget(right_widget)
        splitter.setSizes([260, 620])

    # ==================== 列表加载与同步 ====================

    def _update_table_headers(self):
        self.steps_table.setHorizontalHeaderLabels([
            _("pulse_editor.col_freq"),
            _("pulse_editor.col_s1"),
            _("pulse_editor.col_s2"),
            _("pulse_editor.col_s3"),
            _("pulse_editor.col_s4"),
        ])

    def _format_list_label(self, index: int, name: str) -> str:
        tag = _("pulse_editor.tag_custom") if is_imported_pulse(index) else _("pulse_editor.tag_builtin")
        return f"[{tag}] {name}"

    def reload_pulse_list(self, select_index: Optional[int] = None):
        """重新从 PULSE_NAME 填充左侧列表"""
        if select_index is None:
            select_index = self._current_index
        self.pulse_list.blockSignals(True)
        self.pulse_list.clear()
        for idx, name in enumerate(PULSE_NAME):
            item = QListWidgetItem(self._format_list_label(idx, name))
            item.setData(Qt.UserRole, idx)
            self.pulse_list.addItem(item)
        self.pulse_list.blockSignals(False)

        if PULSE_NAME:
            target = max(0, min(select_index if select_index >= 0 else 0, len(PULSE_NAME) - 1))
            self.pulse_list.setCurrentRow(target)
            self._on_pulse_selected(target)
        else:
            self._current_index = -1

    def _on_pulse_selected(self, row: int):
        if row < 0 or row >= len(PULSE_NAME):
            self._current_index = -1
            return
        self._current_index = row
        name = PULSE_NAME[row]
        operations = PULSE_DATA.get(name, [])
        custom = is_imported_pulse(row)

        self.name_edit.setText(name)
        self.name_edit.setReadOnly(not custom)
        self.readonly_hint_label.setVisible(not custom)
        self.delete_btn.setEnabled(custom)
        self.save_btn.setText(_("pulse_editor.save") if custom else _("pulse_editor.save_as_copy"))

        self._populate_steps_table(operations)
        self._refresh_preview_and_info()

    def _make_spinbox(self, minimum: int, maximum: int, value: int) -> QSpinBox:
        sb = QSpinBox()
        sb.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        sb.setRange(minimum, maximum)
        sb.setValue(value)
        sb.setAlignment(Qt.AlignCenter)
        sb.valueChanged.connect(self._on_table_value_changed)
        return sb

    def _populate_steps_table(self, operations: List[PulseOp]):
        self._loading_table = True
        try:
            self.steps_table.setRowCount(0)
            for row_idx, op in enumerate(operations):
                freq_tuple, strength_tuple = op
                freq_val = _clamp_freq(freq_tuple[0] if freq_tuple else 10)
                s_vals = [
                    _clamp_strength(strength_tuple[i] if i < len(strength_tuple) else 0)
                    for i in range(4)
                ]
                self.steps_table.insertRow(row_idx)
                self.steps_table.setCellWidget(row_idx, 0, self._make_spinbox(10, 240, freq_val))
                for col in range(4):
                    self.steps_table.setCellWidget(row_idx, col + 1, self._make_spinbox(0, 100, s_vals[col]))
        finally:
            self._loading_table = False

    def collect_operations_from_table(self) -> List[PulseOp]:
        """从步骤表格收集当前的波形数据列表"""
        ops: List[PulseOp] = []
        for row in range(self.steps_table.rowCount()):
            freq_widget = self.steps_table.cellWidget(row, 0)
            freq = _clamp_freq(freq_widget.value() if isinstance(freq_widget, QSpinBox) else 10)
            strengths = []
            for col in range(1, 5):
                sw = self.steps_table.cellWidget(row, col)
                strengths.append(_clamp_strength(sw.value() if isinstance(sw, QSpinBox) else 0))
            ops.append(((freq, freq, freq, freq), tuple(strengths)))
        return ops

    def _on_table_value_changed(self, _value: int):
        if self._loading_table:
            return
        self._refresh_preview_and_info()

    def _on_step_row_selected(self, current_row: int, *_args):
        if not self._preview_playing and current_row >= 0:
            self.preview_widget.set_current_step(current_row)

    def _refresh_preview_and_info(self):
        ops = self.collect_operations_from_table()
        self.preview_widget.set_pulse_data(ops)
        duration_sec = len(ops) * 0.1
        self.info_label.setText(
            _("pulse_editor.steps_info").format(steps=len(ops), duration=f"{duration_sec:.1f}")
        )

    # ==================== 步骤编辑操作 ====================

    def add_step(self):
        row = self.steps_table.currentRow()
        insert_at = row + 1 if row >= 0 else self.steps_table.rowCount()
        self._insert_step_row(insert_at, 10, (50, 50, 50, 50))
        self.steps_table.selectRow(insert_at)
        self._refresh_preview_and_info()

    def duplicate_step(self):
        row = self.steps_table.currentRow()
        ops = self.collect_operations_from_table()
        if not ops:
            self.add_step()
            return
        src_idx = row if 0 <= row < len(ops) else len(ops) - 1
        freq_tuple, strength_tuple = ops[src_idx]
        self._insert_step_row(src_idx + 1, freq_tuple[0], strength_tuple)
        self.steps_table.selectRow(src_idx + 1)
        self._refresh_preview_and_info()

    def move_step(self, delta: int):
        row = self.steps_table.currentRow()
        ops = self.collect_operations_from_table()
        target = row + delta
        if row < 0 or target < 0 or target >= len(ops):
            return
        ops[row], ops[target] = ops[target], ops[row]
        self._populate_steps_table(ops)
        self.steps_table.selectRow(target)
        self._refresh_preview_and_info()

    def remove_step(self):
        if self.steps_table.rowCount() <= 1:
            return
        row = self.steps_table.currentRow()
        if row < 0:
            row = self.steps_table.rowCount() - 1
        self.steps_table.removeRow(row)
        self.steps_table.selectRow(max(0, row - 1))
        self._refresh_preview_and_info()

    def _insert_step_row(self, row_idx: int, freq: int, strengths: Tuple[int, int, int, int]):
        self._loading_table = True
        try:
            self.steps_table.insertRow(row_idx)
            self.steps_table.setCellWidget(row_idx, 0, self._make_spinbox(10, 240, _clamp_freq(freq)))
            for col in range(4):
                self.steps_table.setCellWidget(
                    row_idx, col + 1, self._make_spinbox(0, 100, _clamp_strength(strengths[col]))
                )
        finally:
            self._loading_table = False

    # ==================== 波形 CRUD 与持久化 ====================

    def _persist_custom_pulses(self):
        """将当前全部自定义波形全量写回 main_window.settings['imported_pulses']"""
        try:
            custom_entries = []
            for idx in range(BUILTIN_PULSE_COUNT, len(PULSE_NAME)):
                name = PULSE_NAME[idx]
                ops = PULSE_DATA.get(name, [])
                custom_entries.append({
                    'name': name,
                    'operations': [[list(freq), list(strength)] for freq, strength in ops],
                })
            self.main_window.settings['imported_pulses'] = custom_entries
            if hasattr(self.main_window, 'save_settings'):
                self.main_window.save_settings()
        except Exception as e:
            logger.error(f"保存自定义波形失败: {e}")

    def create_new_pulse(self):
        name = dedupe_name(_("pulse_editor.default_new_name"), PULSE_NAME)
        idx = register_imported_pulse(name, list(DEFAULT_NEW_OPERATIONS))
        self._persist_custom_pulses()
        self.reload_pulse_list(select_index=idx)
        self.pulses_changed.emit()
        logger.info(f"新建自定义波形: {name}")

    def clone_selected_pulse(self):
        if self._current_index < 0 or self._current_index >= len(PULSE_NAME):
            return
        src_name = PULSE_NAME[self._current_index]
        ops = self.collect_operations_from_table() or list(PULSE_DATA.get(src_name, DEFAULT_NEW_OPERATIONS))
        new_name = dedupe_name(f"{src_name}_copy", PULSE_NAME)
        idx = register_imported_pulse(new_name, ops)
        self._persist_custom_pulses()
        self.reload_pulse_list(select_index=idx)
        self.pulses_changed.emit()
        logger.info(f"复制波形: {src_name} -> {new_name}")

    def save_current_pulse(self):
        ops = self.collect_operations_from_table()
        if not ops:
            QMessageBox.warning(self, _("pulse_editor.editor_title"), _("pulse_editor.empty_steps_error"))
            return

        # 内置波形点击保存时自动另存为自定义副本
        if not is_imported_pulse(self._current_index):
            base_name = self.name_edit.text().strip() or "custom_wave"
            new_name = dedupe_name(f"{base_name}_custom", PULSE_NAME)
            idx = register_imported_pulse(new_name, ops)
            self._persist_custom_pulses()
            self.reload_pulse_list(select_index=idx)
            self.pulses_changed.emit()
            logger.info(f"内置波形另存为自定义副本: {new_name} ({len(ops)} 步)")
            return

        new_name = self.name_edit.text().strip()
        if not new_name:
            QMessageBox.warning(self, _("pulse_editor.editor_title"), _("pulse_editor.empty_name_error"))
            return

        try:
            update_imported_pulse(self._current_index, new_name, ops)
        except ValueError as e:
            QMessageBox.warning(self, _("pulse_editor.editor_title"), str(e))
            return

        self._persist_custom_pulses()
        self.reload_pulse_list(select_index=self._current_index)
        self.pulses_changed.emit()
        logger.info(f"保存自定义波形: {new_name} ({len(ops)} 步)")

    def delete_selected_pulse(self):
        if not is_imported_pulse(self._current_index):
            return
        name = PULSE_NAME[self._current_index]
        removed = unregister_imported_pulse(self._current_index)
        self._persist_custom_pulses()
        next_idx = max(0, min(self._current_index, len(PULSE_NAME) - 1))
        self.reload_pulse_list(select_index=next_idx)
        self.pulses_changed.emit()
        logger.info(f"删除自定义波形: {removed} (原名 {name})")

    # ==================== 导入导出 ====================

    def import_pulse_from_file(self):
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            _("controller_tab.import_pulse_dialog"),
            "",
            _("controller_tab.pulse_file_filter") + " (*.pulse);;All Files (*)",
        )
        if not file_path:
            return
        result = import_pulse_file(file_path)
        if not result.success:
            QMessageBox.warning(
                self,
                _("controller_tab.import_failed"),
                "\n".join(result.errors) or _("controller_tab.import_failed"),
            )
            return
        final_name = dedupe_name(result.name, PULSE_NAME)
        idx = register_imported_pulse(final_name, result.operations)
        self._persist_custom_pulses()
        self.reload_pulse_list(select_index=idx)
        self.pulses_changed.emit()
        logger.info(f"在波形编辑器中导入 .pulse: {final_name} ({len(result.operations)} 步)")

    def import_pulse_from_code(self):
        clip = QApplication.clipboard().text() or ""
        prefilled = clip if clip.strip().startswith("DGLAB-PULSE-V1") else ""
        code, ok = QInputDialog.getMultiLineText(
            self,
            _("controller_tab.import_share_code"),
            _("controller_tab.share_code_prompt"),
            prefilled,
        )
        if not ok or not code.strip():
            return
        parsed = WaveformShareCodec.decode_share_code(code)
        if not parsed.validation.is_valid:
            QMessageBox.warning(
                self,
                _("controller_tab.share_code_failed"),
                "\n".join(parsed.validation.errors),
            )
            return
        ops = [(tuple(f), tuple(s)) for f, s in parsed.pulse_data.data]
        final_name = dedupe_name(parsed.pulse_data.name or "shared_wave", PULSE_NAME)
        idx = register_imported_pulse(final_name, ops)
        self._persist_custom_pulses()
        self.reload_pulse_list(select_index=idx)
        self.pulses_changed.emit()
        logger.info(f"在波形编辑器中导入分享码: {final_name} ({len(ops)} 步)")

    def export_selected_code(self):
        ops = self.collect_operations_from_table()
        name = self.name_edit.text().strip() or (
            PULSE_NAME[self._current_index] if 0 <= self._current_index < len(PULSE_NAME) else "wave"
        )
        if not ops:
            return
        try:
            code = WaveformShareCodec.encode_pulse(name, ops)
        except ValueError as e:
            QMessageBox.warning(self, _("controller_tab.share_code_failed"), str(e))
            return
        QApplication.clipboard().setText(code)
        QMessageBox.information(
            self,
            _("controller_tab.export_share_code"),
            _("controller_tab.share_code_copied").format(name=name, length=len(code)),
        )

    # ==================== 预览动画与设备测试 ====================

    def toggle_preview_animation(self):
        if self._preview_playing:
            self._preview_playing = False
            self.preview_widget.stop_animation()
            self.preview_toggle_btn.setText(_("pulse_editor.preview_play"))
        else:
            self._preview_playing = True
            self.preview_widget.start_animation()
            self.preview_toggle_btn.setText(_("pulse_editor.preview_stop"))

    def test_play_on_channel(self, channel: Channel):
        """将当前编辑的波形下发到指定通道测试（不修改强度，遵守急停与在线检查）"""
        controller = getattr(self.main_window, "controller", None)
        if controller is None or not getattr(self.main_window, "app_status_online", False):
            QMessageBox.warning(self, _("pulse_editor.editor_title"), _("pulse_editor.need_connection"))
            return
        if getattr(controller, "emergency_active", False) or getattr(self.main_window, "emergency_latched", False):
            QMessageBox.warning(self, _("pulse_editor.editor_title"), _("pulse_editor.emergency_blocked"))
            return
        ops = self.collect_operations_from_table()
        if not ops:
            return

        async def _send():
            try:
                async with controller.pulse_update_lock:
                    await controller.client.clear_pulses(channel)
                    for chunk in split_for_send(ops):
                        await controller.client.add_pulses(channel, *chunk)
                        await asyncio.sleep(0.05)
                    controller.pulse_last_update_time[channel] = asyncio.get_event_loop().time()
                logger.info(f"测试下发波形到 {channel.name} 通道 ({len(ops)} 步)")
            except Exception as e:
                logger.error(f"测试下发波形失败 ({channel.name}): {e}")

        try:
            asyncio.ensure_future(_send())
        except RuntimeError:
            logger.warning("事件循环未运行，无法发送测试波形")

    # ==================== 国际化 ====================

    def update_ui_texts(self):
        self.list_group.setTitle(_("pulse_editor.list_title"))
        self.editor_group.setTitle(_("pulse_editor.editor_title"))
        self.new_btn.setText(_("pulse_editor.new"))
        self.clone_btn.setText(_("pulse_editor.clone"))
        self.delete_btn.setText(_("pulse_editor.delete"))
        self.import_file_btn.setText(_("pulse_editor.import_file"))
        self.import_code_btn.setText(_("pulse_editor.import_code"))
        self.export_code_btn.setText(_("pulse_editor.export_code"))
        self.name_label.setText(_("pulse_editor.name") + ":")
        self.name_edit.setPlaceholderText(_("pulse_editor.name_placeholder"))
        self.readonly_hint_label.setText(_("pulse_editor.builtin_readonly_hint"))
        self.preview_toggle_btn.setText(
            _("pulse_editor.preview_stop") if self._preview_playing else _("pulse_editor.preview_play")
        )
        self.test_a_btn.setText(_("pulse_editor.test_a"))
        self.test_b_btn.setText(_("pulse_editor.test_b"))
        custom = is_imported_pulse(self._current_index)
        self.save_btn.setText(_("pulse_editor.save") if custom else _("pulse_editor.save_as_copy"))
        self.add_step_btn.setText(_("pulse_editor.add_step"))
        self.dup_step_btn.setText(_("pulse_editor.duplicate_step"))
        self.move_up_btn.setText(_("pulse_editor.move_up"))
        self.move_down_btn.setText(_("pulse_editor.move_down"))
        self.remove_step_btn.setText(_("pulse_editor.remove_step"))
        self._update_table_headers()
        self.reload_pulse_list(select_index=self._current_index)
