"""波形录制与回放管理标签页

提供托管的 .dgr 录制文件库管理：
- 开始/停止录制（停止后自动保存到 recordings/ 目录并刷新列表）
- .dgr 文件列表（文件名、时长、帧数、创建时间）
- 导入/导出、重命名、删除、刷新
- 回放控制：播放、暂停/继续、停止、循环播放开关、进度条与状态显示
- 急停联动：on_emergency_stop() 立即停止正在进行的回放与录制
"""

import asyncio
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import get_config_file_path
from controller_recording import ControllerPlaybackHandler, ControllerRecordHandler
from i18n import translate as _
from recording import DGRFileManager, PlaybackMode, PlaybackState

logger = logging.getLogger(__name__)


class RecordingTab(QWidget):
    """托管 .dgr 录制与回放管理页面"""

    def __init__(self, main_window, recordings_dir: Optional[Path] = None):
        super().__init__()
        self.main_window = main_window
        self.recordings_dir = Path(recordings_dir) if recordings_dir is not None else Path(
            get_config_file_path("recordings")
        )
        self._dgr_manager = DGRFileManager()
        self._record_handler: Optional[ControllerRecordHandler] = None
        self._playback_handler: Optional[ControllerPlaybackHandler] = None
        self._bound_controller = None
        self._record_task: Optional[asyncio.Task] = None
        self._recording_active: bool = False
        self._loaded_file: Optional[Path] = None
        self._record_elapsed_steps: int = 0

        self._init_ui()
        self.refresh_file_list()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        # ==================== 录制控制组 ====================
        self.record_group = QGroupBox(_("recording_tab.record_group"))
        rec_layout = QHBoxLayout(self.record_group)

        self.start_rec_btn = QPushButton(_("recording_tab.start_record"))
        self.start_rec_btn.setStyleSheet("background-color: #c62828; color: white; font-weight: bold;")
        self.start_rec_btn.clicked.connect(self.start_recording)
        rec_layout.addWidget(self.start_rec_btn)

        self.stop_rec_btn = QPushButton(_("recording_tab.stop_record"))
        self.stop_rec_btn.setEnabled(False)
        self.stop_rec_btn.clicked.connect(self.stop_recording)
        rec_layout.addWidget(self.stop_rec_btn)

        self.rec_status_label = QLabel(_("recording_tab.record_idle"))
        rec_layout.addWidget(self.rec_status_label, 1)

        layout.addWidget(self.record_group)

        # ==================== 文件库列表组 ====================
        self.library_group = QGroupBox(_("recording_tab.library_group"))
        lib_layout = QVBoxLayout(self.library_group)

        self.file_table = QTableWidget(0, 4)
        self._update_table_headers()
        self.file_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.file_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.file_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.file_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.file_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.file_table.setSelectionMode(QTableWidget.SingleSelection)
        self.file_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.file_table.cellDoubleClicked.connect(lambda _r, _c: self.play_selected_file())
        lib_layout.addWidget(self.file_table, 1)

        lib_btn_row = QHBoxLayout()
        self.refresh_btn = QPushButton(_("recording_tab.refresh"))
        self.refresh_btn.clicked.connect(self.refresh_file_list)
        lib_btn_row.addWidget(self.refresh_btn)

        self.import_btn = QPushButton(_("recording_tab.import_file"))
        self.import_btn.clicked.connect(self.import_dgr_file)
        lib_btn_row.addWidget(self.import_btn)

        self.export_btn = QPushButton(_("recording_tab.export_file"))
        self.export_btn.clicked.connect(self.export_selected_file)
        lib_btn_row.addWidget(self.export_btn)

        self.rename_btn = QPushButton(_("recording_tab.rename"))
        self.rename_btn.clicked.connect(self.rename_selected_file)
        lib_btn_row.addWidget(self.rename_btn)

        self.delete_btn = QPushButton(_("recording_tab.delete"))
        self.delete_btn.clicked.connect(self.delete_selected_file)
        lib_btn_row.addWidget(self.delete_btn)

        lib_btn_row.addStretch()
        lib_layout.addLayout(lib_btn_row)
        layout.addWidget(self.library_group, 1)

        # ==================== 回放控制组 ====================
        self.playback_group = QGroupBox(_("recording_tab.playback_group"))
        pb_layout = QVBoxLayout(self.playback_group)

        info_row = QHBoxLayout()
        self.loaded_label = QLabel(_("recording_tab.no_file_selected"))
        info_row.addWidget(self.loaded_label, 1)
        self.progress_label = QLabel("0 / 0")
        info_row.addWidget(self.progress_label)
        pb_layout.addLayout(info_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        pb_layout.addWidget(self.progress_bar)

        pb_btn_row = QHBoxLayout()
        self.play_btn = QPushButton(_("recording_tab.play"))
        self.play_btn.setStyleSheet("background-color: #2e7d32; color: white; font-weight: bold;")
        self.play_btn.clicked.connect(self.play_selected_file)
        pb_btn_row.addWidget(self.play_btn)

        self.pause_btn = QPushButton(_("recording_tab.pause"))
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.toggle_pause_resume)
        pb_btn_row.addWidget(self.pause_btn)

        self.stop_pb_btn = QPushButton(_("recording_tab.stop"))
        self.stop_pb_btn.setEnabled(False)
        self.stop_pb_btn.clicked.connect(self.stop_playback)
        pb_btn_row.addWidget(self.stop_pb_btn)

        self.loop_checkbox = QCheckBox(_("recording_tab.loop"))
        self.loop_checkbox.toggled.connect(self._on_loop_toggled)
        pb_btn_row.addWidget(self.loop_checkbox)

        pb_btn_row.addStretch()
        pb_layout.addLayout(pb_btn_row)
        layout.addWidget(self.playback_group)

    def _update_table_headers(self):
        self.file_table.setHorizontalHeaderLabels([
            _("recording_tab.col_name"),
            _("recording_tab.col_duration"),
            _("recording_tab.col_frames"),
            _("recording_tab.col_created"),
        ])

    # ==================== 处理器绑定 ====================

    def _ensure_handlers(self):
        controller = getattr(self.main_window, "controller", None)
        if controller is None:
            return False
        if self._bound_controller is not controller:
            self._bound_controller = controller
            self._record_handler = ControllerRecordHandler(controller)
            self._playback_handler = ControllerPlaybackHandler(controller)
            self._playback_handler.set_state_changed_callback(self._on_playback_state_changed)
            self._playback_handler.set_progress_changed_callback(self._on_playback_progress)
            mode = PlaybackMode.LOOP if self.loop_checkbox.isChecked() else PlaybackMode.ONCE
            self._playback_handler.set_playback_mode(mode)
        return True

    # ==================== 文件库管理 ====================

    def _ensure_recordings_dir(self) -> Path:
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        return self.recordings_dir

    def refresh_file_list(self):
        """扫描 recordings/ 目录下的全部 .dgr 文件并更新表格"""
        selected_path = self.get_selected_file_path()
        self.file_table.setRowCount(0)
        if not self.recordings_dir.exists():
            return

        files = sorted(
            self.recordings_dir.glob("*.dgr"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        reselect_row = -1
        for row_idx, path in enumerate(files):
            info = self._dgr_manager.get_recording_info(str(path))
            duration_s = (info["duration_ms"] / 1000.0) if info else 0.0
            frames = info["total_snapshots"] if info else 0
            created = (info.get("start_time") or "")[:19].replace("T", " ") if info else ""

            self.file_table.insertRow(row_idx)
            name_item = QTableWidgetItem(path.name)
            name_item.setData(Qt.UserRole, str(path))
            self.file_table.setItem(row_idx, 0, name_item)
            self.file_table.setItem(row_idx, 1, QTableWidgetItem(f"{duration_s:.1f}s"))
            self.file_table.setItem(row_idx, 2, QTableWidgetItem(str(frames)))
            self.file_table.setItem(row_idx, 3, QTableWidgetItem(created))

            if selected_path is not None and path == selected_path:
                reselect_row = row_idx

        if reselect_row >= 0:
            self.file_table.selectRow(reselect_row)
        elif files:
            self.file_table.selectRow(0)

    def get_selected_file_path(self) -> Optional[Path]:
        row = self.file_table.currentRow()
        if row < 0:
            return None
        item = self.file_table.item(row, 0)
        if item is None:
            return None
        raw = item.data(Qt.UserRole)
        return Path(raw) if raw else None

    def import_dgr_file(self):
        file_path, _filter = QFileDialog.getOpenFileName(
            self, _("recording_tab.import_file"), "", "DGR (*.dgr);;All Files (*)"
        )
        if not file_path:
            return
        src = Path(file_path)
        if self._dgr_manager.get_recording_info(str(src)) is None:
            QMessageBox.warning(self, _("recording_tab.library_group"), _("recording_tab.invalid_file"))
            return
        self._ensure_recordings_dir()
        dst = self._unique_target_path(src.name)
        shutil.copy2(src, dst)
        self.refresh_file_list()
        logger.info(f"已导入录制文件: {dst}")

    def export_selected_file(self):
        src = self.get_selected_file_path()
        if src is None or not src.exists():
            return
        dst_str, _filter = QFileDialog.getSaveFileName(
            self, _("recording_tab.export_file"), src.name, "DGR (*.dgr);;All Files (*)"
        )
        if not dst_str:
            return
        shutil.copy2(src, dst_str)
        logger.info(f"已导出录制文件到: {dst_str}")

    def rename_selected_file(self):
        src = self.get_selected_file_path()
        if src is None or not src.exists():
            return
        new_stem, ok = QInputDialog.getText(
            self, _("recording_tab.rename"), _("recording_tab.rename_prompt"), text=src.stem
        )
        if not ok:
            return
        self.rename_file(src, new_stem)

    def rename_file(self, src: Path, new_stem: str) -> Optional[Path]:
        cleaned = "".join(c for c in (new_stem or "").strip() if c not in '<>:"/\\|?*')
        if not cleaned:
            return None
        dst = src.with_name(f"{cleaned}.dgr")
        if dst == src:
            return dst
        if dst.exists():
            QMessageBox.warning(self, _("recording_tab.rename"), _("recording_tab.name_exists"))
            return None
        src.rename(dst)
        self.refresh_file_list()
        logger.info(f"录制文件重命名: {src.name} -> {dst.name}")
        return dst

    def delete_selected_file(self):
        src = self.get_selected_file_path()
        if src is None or not src.exists():
            return
        src.unlink()
        self.refresh_file_list()
        logger.info(f"已删除录制文件: {src.name}")

    def _unique_target_path(self, filename: str) -> Path:
        base = Path(filename).stem
        suffix = Path(filename).suffix or ".dgr"
        candidate = self.recordings_dir / f"{base}{suffix}"
        idx = 2
        while candidate.exists():
            candidate = self.recordings_dir / f"{base}_{idx}{suffix}"
            idx += 1
        return candidate

    # ==================== 录制流程 ====================

    async def _record_tick(self):
        try:
            while self._recording_active:
                if self._record_handler is not None:
                    self._record_handler.on_data_sync()
                    self._record_elapsed_steps += 1
                    sec = self._record_elapsed_steps * 0.1
                    self.rec_status_label.setText(
                        _("recording_tab.recording_progress").format(
                            duration=f"{sec:.1f}", frames=self._record_elapsed_steps
                        )
                    )
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    def start_recording(self):
        if not self._ensure_handlers():
            QMessageBox.warning(self, _("recording_tab.record_group"), _("controller_tab.need_controller"))
            return
        if getattr(self.main_window, "emergency_latched", False):
            QMessageBox.warning(self, _("recording_tab.record_group"), _("pulse_editor.emergency_blocked"))
            return

        async def _start():
            ok = await self._record_handler.start_recording()
            if ok:
                self._recording_active = True
                self._record_elapsed_steps = 0
                self._record_task = asyncio.create_task(self._record_tick())

        asyncio.ensure_future(_start())
        self.start_rec_btn.setEnabled(False)
        self.stop_rec_btn.setEnabled(True)
        self.rec_status_label.setText(_("recording_tab.recording_started"))

    def stop_recording(self):
        self._recording_active = False
        if self._record_task is not None:
            self._record_task.cancel()
            self._record_task = None

        async def _stop_and_save():
            if self._record_handler is None:
                return
            session = await self._record_handler.stop_recording()
            if session and session.snapshots:
                self._ensure_recordings_dir()
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                dst = self._unique_target_path(f"rec_{ts}.dgr")
                try:
                    await self._dgr_manager.save_recording(session, str(dst))
                    self.rec_status_label.setText(
                        _("recording_tab.saved_auto").format(name=dst.name)
                    )
                    self.refresh_file_list()
                except Exception as e:
                    logger.error(f"自动保存录制失败: {e}")
                    self.rec_status_label.setText(str(e))
            else:
                self.rec_status_label.setText(_("recording_tab.record_idle"))

        try:
            asyncio.ensure_future(_stop_and_save())
        except RuntimeError:
            pass
        self.start_rec_btn.setEnabled(True)
        self.stop_rec_btn.setEnabled(False)

    # ==================== 回放流程 ====================

    def _on_loop_toggled(self, checked: bool):
        if self._playback_handler is not None:
            self._playback_handler.set_playback_mode(PlaybackMode.LOOP if checked else PlaybackMode.ONCE)

    def play_selected_file(self):
        if not self._ensure_handlers():
            QMessageBox.warning(self, _("recording_tab.playback_group"), _("controller_tab.need_controller"))
            return
        if getattr(self.main_window, "emergency_latched", False) or getattr(
            self.main_window.controller, "emergency_active", False
        ):
            QMessageBox.warning(self, _("recording_tab.playback_group"), _("pulse_editor.emergency_blocked"))
            return

        path = self.get_selected_file_path()
        if path is None or not path.exists():
            return

        async def _load_and_play():
            try:
                if self._playback_handler.get_playback_state() != PlaybackState.IDLE:
                    await self._playback_handler.stop_playback()
                session = await self._dgr_manager.load_recording(str(path))
                ok = await self._playback_handler.load_session(session)
                if not ok:
                    return
                self._loaded_file = path
                total = session.get_total_snapshots()
                self.loaded_label.setText(f"{path.name} ({total} frames)")
                self.progress_bar.setValue(0)
                self.progress_label.setText(f"0 / {total}")
                self._playback_handler.set_playback_mode(
                    PlaybackMode.LOOP if self.loop_checkbox.isChecked() else PlaybackMode.ONCE
                )
                await self._playback_handler.start_playback()
            except Exception as e:
                logger.error(f"回放失败: {e}")
                QMessageBox.warning(self, _("recording_tab.playback_group"), str(e))

        asyncio.ensure_future(_load_and_play())

    def toggle_pause_resume(self):
        if self._playback_handler is None:
            return
        state = self._playback_handler.get_playback_state()

        async def _toggle():
            if state == PlaybackState.PLAYING:
                await self._playback_handler.pause_playback()
            elif state == PlaybackState.PAUSED:
                await self._playback_handler.resume_playback()

        asyncio.ensure_future(_toggle())

    def stop_playback(self):
        if self._playback_handler is None:
            return

        async def _stop():
            if self._playback_handler.get_playback_state() != PlaybackState.IDLE:
                await self._playback_handler.stop_playback()

        try:
            asyncio.ensure_future(_stop())
        except RuntimeError:
            pass

    def _on_playback_state_changed(self, _old_state: PlaybackState, new_state: PlaybackState):
        def _apply():
            if new_state == PlaybackState.PLAYING:
                self.play_btn.setEnabled(False)
                self.pause_btn.setEnabled(True)
                self.pause_btn.setText(_("recording_tab.pause"))
                self.stop_pb_btn.setEnabled(True)
            elif new_state == PlaybackState.PAUSED:
                self.play_btn.setEnabled(False)
                self.pause_btn.setEnabled(True)
                self.pause_btn.setText(_("recording_tab.resume"))
                self.stop_pb_btn.setEnabled(True)
            else:
                self.play_btn.setEnabled(True)
                self.pause_btn.setEnabled(False)
                self.pause_btn.setText(_("recording_tab.pause"))
                self.stop_pb_btn.setEnabled(False)

        QTimer.singleShot(0, _apply)

    def _on_playback_progress(self, current: int, total: int, percentage: float):
        def _apply():
            self.progress_bar.setValue(int(max(0, min(100, round(percentage)))))
            self.progress_label.setText(f"{current} / {total}")

        QTimer.singleShot(0, _apply)

    def on_emergency_stop(self):
        """急停触发时立即中止录制与回放"""
        if self._recording_active:
            self._recording_active = False
            if self._record_task is not None:
                self._record_task.cancel()
                self._record_task = None
            self.start_rec_btn.setEnabled(True)
            self.stop_rec_btn.setEnabled(False)
        if self._playback_handler is not None:
            self.stop_playback()

    # ==================== 国际化 ====================

    def update_ui_texts(self):
        self.record_group.setTitle(_("recording_tab.record_group"))
        self.start_rec_btn.setText(_("recording_tab.start_record"))
        self.stop_rec_btn.setText(_("recording_tab.stop_record"))
        if not self._recording_active:
            self.rec_status_label.setText(_("recording_tab.record_idle"))
        self.library_group.setTitle(_("recording_tab.library_group"))
        self._update_table_headers()
        self.refresh_btn.setText(_("recording_tab.refresh"))
        self.import_btn.setText(_("recording_tab.import_file"))
        self.export_btn.setText(_("recording_tab.export_file"))
        self.rename_btn.setText(_("recording_tab.rename"))
        self.delete_btn.setText(_("recording_tab.delete"))
        self.playback_group.setTitle(_("recording_tab.playback_group"))
        if self._loaded_file is None:
            self.loaded_label.setText(_("recording_tab.no_file_selected"))
        self.play_btn.setText(_("recording_tab.play"))
        state = self._playback_handler.get_playback_state() if self._playback_handler else PlaybackState.IDLE
        self.pause_btn.setText(
            _("recording_tab.resume") if state == PlaybackState.PAUSED else _("recording_tab.pause")
        )
        self.stop_pb_btn.setText(_("recording_tab.stop"))
        self.loop_checkbox.setText(_("recording_tab.loop"))
