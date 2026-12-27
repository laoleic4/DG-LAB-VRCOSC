from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox,
                               QLineEdit, QCheckBox, QLabel, QListWidget, QListWidgetItem,
                               QAbstractItemView, QSlider, QMenu, QDialog, QTableWidget,
                               QTableWidgetItem, QHeaderView, QMessageBox)
from PySide6.QtCore import Qt, Signal, QLocale, QTimer
import copy
import logging
import yaml
import os

from i18n import translate as _
from config import get_config_file_path
from osc_presets import OSC_PRESET_TEMPLATES, get_preset_by_id

logger = logging.getLogger(__name__)

class OSCParametersTab(QWidget):
    addresses_updated = Signal()

    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window

        self.layout = QVBoxLayout()
        self.setLayout(self.layout)

        # List to display OSC addresses
        self.address_list_widget = QListWidget()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.address_list_widget.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.address_list_widget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.layout.addWidget(self.address_list_widget)

        # Buttons to add, remove, import presets, and capture live addresses
        self.button_layout = QHBoxLayout()
        self.add_button = QPushButton(_("osc_tab.add"))
        self.remove_button = QPushButton(_("osc_tab.remove"))
        self.preset_button = QPushButton(_("osc_tab.import_preset"))
        self.capture_button = QPushButton(_("osc_tab.live_capture"))

        self.preset_menu = QMenu(self)
        self._rebuild_preset_menu()
        self.preset_button.setMenu(self.preset_menu)

        self.button_layout.addWidget(self.add_button)
        self.button_layout.addWidget(self.remove_button)
        self.button_layout.addWidget(self.preset_button)
        self.button_layout.addWidget(self.capture_button)
        self.osc_debug_overlay_checkbox = QCheckBox(_("controller_tab.osc_debug_overlay"))
        self.osc_debug_overlay_checkbox.toggled.connect(self.on_toggle_osc_debug)
        self.button_layout.addWidget(self.osc_debug_overlay_checkbox)
        self.layout.addLayout(self.button_layout)

        self.add_button.clicked.connect(self.add_address)
        self.remove_button.clicked.connect(self.remove_address)
        self.capture_button.clicked.connect(self.open_live_capture_dialog)

        # Load existing addresses
        self.addresses = []
        self.load_addresses()

        # Update the UI
        self.update_address_list()

    def add_address(self):
        # 添加新地址到数据模型
        new_address = {
            'address': '', 
            'channels': {'A': False, 'B': False},
            'mapping_ranges': {
                'A': {'min': 0, 'max': 100},
                'B': {'min': 0, 'max': 100}
            },
            'deadzone': 0,
            'curve': 'linear',
        }
        self.addresses.append(new_address)
        
        # 添加到UI
        item = QListWidgetItem()
        self.address_list_widget.addItem(item)
        widget = OSCAddressWidget()
        item.setSizeHint(widget.sizeHint())
        self.address_list_widget.setItemWidget(item, widget)
        widget.addressChanged.connect(self.on_address_changed)
        widget.channelChanged.connect(self.on_channel_changed)
        widget.mapRangeChanged.connect(self.on_map_range_changed)
        self.address_list_widget.setCurrentItem(item)
        
        # 保存并发送更新信号
        self.save_addresses()
        self.addresses_updated.emit()

    def remove_address(self):
        current_row = self.address_list_widget.currentRow()
        if current_row >= 0:
            self.address_list_widget.takeItem(current_row)
            del self.addresses[current_row]
            self.save_addresses()
            self.addresses_updated.emit()

    def on_address_changed(self):
        # 同步 UI 到数据模型，确保二者一致
        self.sync_ui_to_model()
        self.save_addresses()
        self.addresses_updated.emit()

    def on_channel_changed(self):
        # 同步 UI 到数据模型，确保二者一致
        self.sync_ui_to_model()
        self.save_addresses()
        self.addresses_updated.emit()

    def on_map_range_changed(self):
        """处理映射范围变更事件"""
        # 同步 UI 到数据模型，确保二者一致
        self.sync_ui_to_model()
        self.save_addresses()
        self.addresses_updated.emit()

    def sync_ui_to_model(self):
        """同步 UI 到数据模型，重建 self.addresses 列表"""
        new_addresses = []
        
        for i in range(self.address_list_widget.count()):
            item = self.address_list_widget.item(i)
            widget = self.address_list_widget.itemWidget(item)
            
            if widget:
                address = widget.address_edit.text()
                channels = {
                    'A': widget.channel_a_checkbox.isChecked(),
                    'B': widget.channel_b_checkbox.isChecked()
                }
                # 添加映射范围设置
                mapping_ranges = {
                    'A': {
                        'min': widget.get_a_min_value(),
                        'max': widget.get_a_max_value()
                    },
                    'B': {
                        'min': widget.get_b_min_value(),
                        'max': widget.get_b_max_value()
                    }
                }
                new_addresses.append({
                    'address': address,
                    'channels': channels,
                    'mapping_ranges': mapping_ranges,
                    'deadzone': widget.get_deadzone_value(),
                    'curve': widget.get_curve_value(),
                })
        
        # 更新数据模型
        self.addresses = new_addresses

    def update_address_list(self):
        """更新 OSC 地址列表"""
        # 编辑模型必须与可见行一一对应，否则删除未启用的行会错删或越界。
        self.sync_ui_to_model()
        logger.info(f"更新 OSC 地址列表: {len(self.addresses)} 个地址")
        self.addresses_updated.emit()

    def save_addresses(self):
        # Save addresses to a YAML file using unified config path
        config_path = get_config_file_path('osc_addresses.yml')
        try:
            with open(config_path, 'w', encoding='utf-8') as f:
                yaml.dump(self.addresses, f, allow_unicode=True)
            logger.info(f"OSC addresses saved to {config_path}")
        except Exception as e:
            logger.error(f"保存OSC地址配置时出错: {str(e)}")

    def load_addresses(self):
        # 使用统一的配置文件路径处理函数
        config_path = get_config_file_path('osc_addresses.yml')
        logger.info(f"尝试从 {config_path} 加载OSC地址配置")

        try:
            if os.path.exists(config_path):
                with open(config_path, 'r', encoding='utf-8') as f:
                    loaded_data = yaml.safe_load(f)
                    if loaded_data is None or not isinstance(loaded_data, list):
                        logger.warning(f"加载的配置无效，使用默认地址")
                        self.addresses = self.get_default_addresses()
                    else:
                        self.addresses = loaded_data
                        logger.info(f"从文件加载了 {len(self.addresses)} 个OSC地址")
            else:
                logger.info("配置文件不存在，使用默认地址")
                self.addresses = self.get_default_addresses()

            # 将加载的地址更新到UI
            self.populate_address_list()
        except Exception as e:
            logger.error(f"加载OSC地址时出错: {str(e)}")
            self.addresses = self.get_default_addresses()
            self.populate_address_list()

    def get_default_addresses(self):
        """返回默认的OSC地址配置"""
        logger.info("加载默认OSC地址")
        return [
            {'address': '/avatar/parameters/DG-LAB/UpperLeg_L', 'channels': {'A': True, 'B': False}},
            {'address': '/avatar/parameters/DG-LAB/UpperLeg_R', 'channels': {'A': False, 'B': True}},
            {'address': '/avatar/parameters/Tail_Stretch', 'channels': {'A': False, 'B': False}},
        ]

    def populate_address_list(self):
        """将地址列表填充到UI中"""
        # 先清空现有列表
        self.address_list_widget.clear()
        
        # 添加每个地址到列表
        for address_data in self.addresses:
            item = QListWidgetItem()
            self.address_list_widget.addItem(item)
            widget = OSCAddressWidget()
            
            # 设置地址
            widget.address_edit.setText(address_data['address'])
            
            # 处理通道选择状态 - 兼容不同格式的数据
            channels = address_data.get('channels', {})
            if isinstance(channels, dict):
                # 字典格式: {'A': True, 'B': False}
                widget.channel_a_checkbox.setChecked(channels.get('A', False))
                widget.channel_b_checkbox.setChecked(channels.get('B', False))
            elif isinstance(channels, list):
                # 列表格式: ['A', 'B'] 或 ['A']
                widget.channel_a_checkbox.setChecked('A' in channels)
                widget.channel_b_checkbox.setChecked('B' in channels)
            
            # 处理映射范围设置 - 如果数据中有映射范围信息，则应用它
            mapping_ranges = address_data.get('mapping_ranges', {})
            if mapping_ranges and isinstance(mapping_ranges, dict):
                # A 通道映射范围
                if 'A' in mapping_ranges and isinstance(mapping_ranges['A'], dict):
                    a_range = mapping_ranges['A']
                    widget.set_a_min_value(a_range['min'])
                    widget.set_a_max_value(a_range['max'])
                
                # B 通道映射范围
                if 'B' in mapping_ranges and isinstance(mapping_ranges['B'], dict):
                    b_range = mapping_ranges['B']
                    widget.set_b_min_value(b_range['min'])
                    widget.set_b_max_value(b_range['max'])

            widget.set_deadzone_value(address_data.get('deadzone', 0))
            widget.set_curve_value(address_data.get('curve', 'linear'))
            
            # 连接信号
            widget.addressChanged.connect(self.on_address_changed)
            widget.channelChanged.connect(self.on_channel_changed)
            widget.mapRangeChanged.connect(self.on_map_range_changed)
            
            item.setSizeHint(widget.sizeHint())
            self.address_list_widget.setItemWidget(item, widget)
            
            # 更新映射范围控件的可见性
            widget.update_range_visibility()
        
        logger.info(f"UI已更新，显示 {len(self.addresses)} 个OSC地址")

    def get_addresses(self):
        # 仅向映射层提供有效条目，未启用和未填完的行仍保留在编辑器及配置中。
        return [
            {**entry, 'address': entry['address'].strip()}
            for entry in self.addresses
            if entry['address'].strip()
            and (entry['channels'].get('A', False) or entry['channels'].get('B', False))
        ]

    def _rebuild_preset_menu(self):
        self.preset_menu.clear()
        for preset in OSC_PRESET_TEMPLATES:
            action = self.preset_menu.addAction(_(preset["title_key"]))
            preset_id = preset["id"]
            action.triggered.connect(lambda _checked=False, pid=preset_id: self.import_preset(pid))

    def add_address_entry(self, address: str, channels=None, mapping_ranges=None,
                          deadzone: int = 0, curve: str = "linear") -> bool:
        """添加一条具名 OSC 地址（自动按地址去重，返回是否新增）"""
        clean_addr = (address or "").strip()
        if not clean_addr:
            return False
        self.sync_ui_to_model()
        existing = {entry.get("address", "").strip() for entry in self.addresses}
        if clean_addr in existing:
            return False

        entry = {
            'address': clean_addr,
            'channels': copy.deepcopy(channels) if isinstance(channels, dict) else {'A': True, 'B': False},
            'mapping_ranges': copy.deepcopy(mapping_ranges) if isinstance(mapping_ranges, dict) else {
                'A': {'min': 0, 'max': 100},
                'B': {'min': 0, 'max': 100},
            },
            'deadzone': int(deadzone),
            'curve': curve or 'linear',
        }
        self.addresses.append(entry)
        self.populate_address_list()
        self.save_addresses()
        self.addresses_updated.emit()
        return True

    def import_preset(self, preset_id: str, show_message: bool = True) -> int:
        """按预设 ID 批量导入非重复 OSC 地址，返回新增条目数量"""
        preset = get_preset_by_id(preset_id)
        if not preset:
            return 0
        self.sync_ui_to_model()
        existing = {entry.get("address", "").strip() for entry in self.addresses}
        added = 0
        for raw in preset["entries"]:
            addr = raw["address"].strip()
            if addr and addr not in existing:
                self.addresses.append(copy.deepcopy(raw))
                existing.add(addr)
                added += 1
        if added > 0:
            self.populate_address_list()
            self.save_addresses()
            self.addresses_updated.emit()
            logger.info(f"导入 OSC 预设 '{preset_id}'，新增 {added} 条地址")
        if show_message:
            QMessageBox.information(
                self,
                _("osc_tab.import_preset"),
                _("osc_tab.preset_imported").format(count=added),
            )
        return added

    def on_toggle_osc_debug(self, checked):
        """开关屏幕左上角的 OSC 消息调试浮层"""
        net_tab = getattr(self.main_window, 'network_config_tab', None)
        if net_tab is not None and hasattr(net_tab, 'toggle_osc_debug_overlay'):
            net_tab.toggle_osc_debug_overlay(checked)
        else:
            logger.warning("network_config_tab 尚未初始化，无法开关调试浮层")

    def open_live_capture_dialog(self):
        """打开实时 OSC 地址捕获选择器"""
        net_tab = getattr(self.main_window, 'network_config_tab', None)
        capture_store = getattr(net_tab, 'osc_capture_store', None)
        dialog = OSCLiveCaptureDialog(capture_store, self.add_address_entry, parent=self)
        dialog.exec()

    def update_ui_texts(self):
        """更新所有UI文本为当前语言"""
        # 更新按钮文本
        self.add_button.setText(_("osc_tab.add"))
        self.remove_button.setText(_("osc_tab.remove"))
        self.preset_button.setText(_("osc_tab.import_preset"))
        self.capture_button.setText(_("osc_tab.live_capture"))
        self.osc_debug_overlay_checkbox.setText(_("controller_tab.osc_debug_overlay"))
        self._rebuild_preset_menu()
        
        # 更新各个地址项的UI
        for i in range(self.address_list_widget.count()):
            widget = self.address_list_widget.itemWidget(self.address_list_widget.item(i))
            if isinstance(widget, OSCAddressWidget):
                widget.update_ui_texts()


class OSCLiveCaptureDialog(QDialog):
    """实时捕获的 VRChat OSC 地址选取对话框"""

    def __init__(self, capture_store, on_add_callback, parent=None):
        super().__init__(parent)
        self._capture_store = capture_store
        self._on_add_callback = on_add_callback
        self.setWindowTitle(_("osc_tab.capture_title"))
        self.resize(620, 420)

        layout = QVBoxLayout(self)

        hint = QLabel(_("osc_tab.capture_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888888;")
        layout.addWidget(hint)

        filter_row = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(_("osc_tab.capture_filter_placeholder"))
        self.filter_edit.textChanged.connect(self.refresh_table)
        filter_row.addWidget(self.filter_edit, 1)

        self.clear_btn = QPushButton(_("osc_tab.capture_clear"))
        self.clear_btn.clicked.connect(self._on_clear)
        filter_row.addWidget(self.clear_btn)
        layout.addLayout(filter_row)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([
            _("osc_tab.capture_col_address"),
            _("osc_tab.capture_col_value"),
            _("osc_tab.capture_col_count"),
        ])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._on_add_selected())
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.status_label = QLabel("")
        btn_row.addWidget(self.status_label, 1)

        self.add_selected_btn = QPushButton(_("osc_tab.capture_add_selected"))
        self.add_selected_btn.clicked.connect(self._on_add_selected)
        btn_row.addWidget(self.add_selected_btn)

        self.close_btn = QPushButton(_("osc_tab.capture_close"))
        self.close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh_table)
        self._timer.start()
        self.refresh_table()

    def refresh_table(self):
        if self._capture_store is None:
            self.table.setRowCount(0)
            self.status_label.setText(_("osc_tab.capture_empty"))
            return
        selected_addr = self._selected_address()
        rows = self._capture_store.snapshot(self.filter_edit.text())
        self.table.setRowCount(len(rows))
        reselect_row = -1
        for i, entry in enumerate(rows):
            addr = entry["address"]
            if addr == selected_addr:
                reselect_row = i
            self.table.setItem(i, 0, QTableWidgetItem(addr))
            self.table.setItem(i, 1, QTableWidgetItem(str(entry["value"])))
            self.table.setItem(i, 2, QTableWidgetItem(str(entry["count"])))
        if reselect_row >= 0:
            self.table.selectRow(reselect_row)
        self.status_label.setText(
            _("osc_tab.capture_count").format(count=len(rows)) if rows else _("osc_tab.capture_empty")
        )

    def _selected_address(self) -> str:
        row = self.table.currentRow()
        if row < 0:
            return ""
        item = self.table.item(row, 0)
        return item.text() if item else ""

    def _on_add_selected(self):
        addr = self._selected_address()
        if not addr:
            return
        added = self._on_add_callback(addr)
        if added:
            self.status_label.setText(_("osc_tab.capture_added").format(address=addr))
        else:
            self.status_label.setText(_("osc_tab.capture_duplicate").format(address=addr))

    def _on_clear(self):
        if self._capture_store is not None:
            self._capture_store.clear()
        self.refresh_table()

    def closeEvent(self, event):
        self._timer.stop()
        super().closeEvent(event)

class OSCAddressWidget(QWidget):
    addressChanged = Signal()
    channelChanged = Signal()
    mapRangeChanged = Signal()

    def __init__(self):
        super().__init__()
        self.layout = QVBoxLayout()
        self.setLayout(self.layout)
        
        # 地址和通道选择行
        self.address_row = QHBoxLayout()
        self.layout.addLayout(self.address_row)

        self.address_edit = QLineEdit()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.address_edit.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.address_edit.setPlaceholderText(_("osc_tab.address_placeholder"))
        self.address_row.addWidget(self.address_edit)

        self.channel_a_checkbox = QCheckBox("A")
        self.address_row.addWidget(self.channel_a_checkbox)

        self.channel_b_checkbox = QCheckBox("B")
        self.address_row.addWidget(self.channel_b_checkbox)
        
        # A 通道映射范围行
        self.a_range_row = QHBoxLayout()
        self.layout.addLayout(self.a_range_row)
        
        self.a_range_label = QLabel(_("osc_tab.channel_range_a") + ":")
        self.a_range_row.addWidget(self.a_range_label)
        
        # A通道最小值和最大值在同一行
        self.a_min_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.a_min_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.a_min_slider.setRange(0, 100)
        self.a_min_slider.setValue(0)
        self.a_min_slider.setFixedWidth(120)
        self.a_range_row.addWidget(self.a_min_slider)
        
        self.a_min_value_label = QLabel(_("osc_tab.min_value") + ":0%")
        self.a_range_row.addWidget(self.a_min_value_label)
        
        self.a_range_row.addSpacing(10)
        
        self.a_max_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.a_max_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.a_max_slider.setRange(0, 100)
        self.a_max_slider.setValue(100)
        self.a_max_slider.setFixedWidth(120)
        self.a_range_row.addWidget(self.a_max_slider)
        
        self.a_max_value_label = QLabel(_("osc_tab.max_value") + ":100%")
        self.a_range_row.addWidget(self.a_max_value_label)
        
        self.a_range_row.addStretch()
        
        # B 通道映射范围行
        self.b_range_row = QHBoxLayout()
        self.layout.addLayout(self.b_range_row)
        
        self.b_range_label = QLabel(_("osc_tab.channel_range_b") + ":")
        self.b_range_row.addWidget(self.b_range_label)
        
        # B通道最小值和最大值在同一行
        self.b_min_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.b_min_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.b_min_slider.setRange(0, 100)
        self.b_min_slider.setValue(0)
        self.b_min_slider.setFixedWidth(120)
        self.b_range_row.addWidget(self.b_min_slider)
        
        self.b_min_value_label = QLabel(_("osc_tab.min_value") + ":0%")
        self.b_range_row.addWidget(self.b_min_value_label)
        
        self.b_range_row.addSpacing(10)
        
        self.b_max_slider = QSlider(Qt.Horizontal)
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.b_max_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.b_max_slider.setRange(0, 100)
        self.b_max_slider.setValue(100)
        self.b_max_slider.setFixedWidth(120)
        self.b_range_row.addWidget(self.b_max_slider)
        
        self.b_max_value_label = QLabel(_("osc_tab.max_value") + ":100%")
        self.b_range_row.addWidget(self.b_max_value_label)
        
        self.b_range_row.addStretch()

        # 映射曲线与死区行（任一通道启用时显示）
        self.curve_row = QHBoxLayout()
        self.layout.addLayout(self.curve_row)

        self.curve_label = QLabel(_("osc_tab.curve") + ":")
        self.curve_row.addWidget(self.curve_label)

        self.curve_combo = QComboBox()
        self.curve_combo.addItem(_("osc_tab.curve_linear"), "linear")
        self.curve_combo.addItem(_("osc_tab.curve_ease_in"), "ease_in")
        self.curve_combo.addItem(_("osc_tab.curve_ease_out"), "ease_out")
        self.curve_combo.addItem(_("osc_tab.curve_threshold"), "threshold")
        self.curve_row.addWidget(self.curve_combo)

        self.curve_row.addSpacing(10)

        self.deadzone_label = QLabel(_("osc_tab.deadzone") + ":")
        self.curve_row.addWidget(self.deadzone_label)

        self.deadzone_slider = QSlider(Qt.Horizontal)
        self.deadzone_slider.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.deadzone_slider.setRange(0, 50)
        self.deadzone_slider.setValue(0)
        self.deadzone_slider.setFixedWidth(120)
        self.curve_row.addWidget(self.deadzone_slider)

        self.deadzone_value_label = QLabel("0%")
        self.curve_row.addWidget(self.deadzone_value_label)
        self.curve_row.addStretch()
        
        # 连接信号
        self.address_edit.textChanged.connect(self.addressChanged)
        self.channel_a_checkbox.stateChanged.connect(self.on_channel_changed)
        self.channel_b_checkbox.stateChanged.connect(self.on_channel_changed)
        
        self.a_min_slider.valueChanged.connect(self.on_a_min_changed)
        self.a_max_slider.valueChanged.connect(self.on_a_max_changed)
        self.b_min_slider.valueChanged.connect(self.on_b_min_changed)
        self.b_max_slider.valueChanged.connect(self.on_b_max_changed)
        self.curve_combo.currentIndexChanged.connect(self.on_curve_changed)
        self.deadzone_slider.valueChanged.connect(self.on_deadzone_changed)
        
        # 初始状态更新
        self.update_range_visibility()
    
    def on_channel_changed(self):
        self.update_range_visibility()
        self.channelChanged.emit()
    
    def update_range_visibility(self):
        """根据通道选择状态更新映射范围控件的可见性"""
        is_a_visible = self.channel_a_checkbox.isChecked()
        is_b_visible = self.channel_b_checkbox.isChecked()
        
        # A通道控件可见性
        self.a_range_label.setVisible(is_a_visible)
        self.a_min_slider.setVisible(is_a_visible)
        self.a_min_value_label.setVisible(is_a_visible)
        self.a_max_slider.setVisible(is_a_visible)
        self.a_max_value_label.setVisible(is_a_visible)
        
        # B通道控件可见性
        self.b_range_label.setVisible(is_b_visible)
        self.b_min_slider.setVisible(is_b_visible)
        self.b_min_value_label.setVisible(is_b_visible)
        self.b_max_slider.setVisible(is_b_visible)
        self.b_max_value_label.setVisible(is_b_visible)

        # 曲线与死区控件可见性（任一通道启用时显示）
        any_channel = is_a_visible or is_b_visible
        self.curve_label.setVisible(any_channel)
        self.curve_combo.setVisible(any_channel)
        self.deadzone_label.setVisible(any_channel)
        self.deadzone_slider.setVisible(any_channel)
        self.deadzone_value_label.setVisible(any_channel)
        
        # 强制更新布局
        if hasattr(self.layout, 'invalidate') and hasattr(self.layout, 'activate'):
            self.layout.invalidate()
            self.layout.activate()
        
        # 首先更新自身大小
        self.adjustSize()
        
        # 尝试找到父级QListWidget和对应的QListWidgetItem
        # 注意：可能存在多层嵌套的情况
        def find_list_widget_parent(widget):
            if widget is None:
                return None
            if isinstance(widget, QListWidget):
                return widget
            return find_list_widget_parent(widget.parent())
        
        list_widget = find_list_widget_parent(self.parent())
        if list_widget:
            # 查找对应的item并更新其大小
            for i in range(list_widget.count()):
                item = list_widget.item(i)
                if item and list_widget.itemWidget(item) == self:
                    current_size = self.sizeHint()
                    if current_size.isValid():
                        item.setSizeHint(current_size)
                    # 使用QWidget的标准update()方法，不需要参数
                    list_widget.viewport().update()  # 更新列表视图的可视区域
                    break
        
        # 更新几何属性
        self.updateGeometry()
    
    def on_a_min_changed(self, value):
        """A通道最小值变更处理"""
        # 更新标签显示
        self.a_min_value_label.setText(f"{_('osc_tab.min_value')}:{value}%")
        
        # 确保最小值不大于最大值
        if value > self.a_max_slider.value():
            self.a_max_slider.setValue(value)
        
        self.mapRangeChanged.emit()
    
    def on_a_max_changed(self, value):
        """A通道最大值变更处理"""
        # 更新标签显示
        self.a_max_value_label.setText(f"{_('osc_tab.max_value')}:{value}%")
        
        # 确保最大值不小于最小值
        if value < self.a_min_slider.value():
            self.a_min_slider.setValue(value)
        
        self.mapRangeChanged.emit()
    
    def on_b_min_changed(self, value):
        """B通道最小值变更处理"""
        # 更新标签显示
        self.b_min_value_label.setText(f"{_('osc_tab.min_value')}:{value}%")
        
        # 确保最小值不大于最大值
        if value > self.b_max_slider.value():
            self.b_max_slider.setValue(value)
        
        self.mapRangeChanged.emit()
    
    def on_b_max_changed(self, value):
        """B通道最大值变更处理"""
        # 更新标签显示
        self.b_max_value_label.setText(f"{_('osc_tab.max_value')}:{value}%")
        
        # 确保最大值不小于最小值
        if value < self.b_min_slider.value():
            self.b_min_slider.setValue(value)
        
        self.mapRangeChanged.emit()
    
    def on_curve_changed(self, _index):
        self.mapRangeChanged.emit()

    def on_deadzone_changed(self, value):
        self.deadzone_value_label.setText(f"{value}%")
        self.mapRangeChanged.emit()

    def get_deadzone_value(self):
        return self.deadzone_slider.value()

    def set_deadzone_value(self, value):
        try:
            clamped = max(0, min(50, int(value)))
        except (TypeError, ValueError):
            clamped = 0
        self.deadzone_slider.setValue(clamped)
        self.deadzone_value_label.setText(f"{clamped}%")

    def get_curve_value(self):
        return self.curve_combo.currentData() or "linear"

    def set_curve_value(self, curve):
        idx = self.curve_combo.findData(curve)
        self.curve_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def get_a_min_value(self):
        """获取A通道最小值"""
        return self.a_min_slider.value()
    
    def get_a_max_value(self):
        """获取A通道最大值"""
        return self.a_max_slider.value()
    
    def get_b_min_value(self):
        """获取B通道最小值"""
        return self.b_min_slider.value()
    
    def get_b_max_value(self):
        """获取B通道最大值"""
        return self.b_max_slider.value()
    
    def set_a_min_value(self, value):
        """设置A通道最小值"""
        self.a_min_slider.setValue(int(value))
    
    def set_a_max_value(self, value):
        """设置A通道最大值"""
        self.a_max_slider.setValue(int(value))
    
    def set_b_min_value(self, value):
        """设置B通道最小值"""
        self.b_min_slider.setValue(int(value))
    
    def set_b_max_value(self, value):
        """设置B通道最大值"""
        self.b_max_slider.setValue(int(value))

    def update_ui_texts(self):
        """更新所有UI文本为当前语言"""
        # 更新各个地址项的UI
        self.address_edit.setPlaceholderText(_("osc_tab.address_placeholder"))
        self.a_range_label.setText(_("osc_tab.channel_range_a") + ":")
        self.b_range_label.setText(_("osc_tab.channel_range_b") + ":")
        
        # 更新滑块值标签
        a_min_value = self.a_min_slider.value()
        a_max_value = self.a_max_slider.value()
        b_min_value = self.b_min_slider.value()
        b_max_value = self.b_max_slider.value()
        
        self.a_min_value_label.setText(f"{_('osc_tab.min_value')}:{a_min_value}%")
        self.a_max_value_label.setText(f"{_('osc_tab.max_value')}:{a_max_value}%")
        self.b_min_value_label.setText(f"{_('osc_tab.min_value')}:{b_min_value}%")
        self.b_max_value_label.setText(f"{_('osc_tab.max_value')}:{b_max_value}%")

        self.curve_label.setText(_("osc_tab.curve") + ":")
        self.curve_combo.setItemText(0, _("osc_tab.curve_linear"))
        self.curve_combo.setItemText(1, _("osc_tab.curve_ease_in"))
        self.curve_combo.setItemText(2, _("osc_tab.curve_ease_out"))
        self.curve_combo.setItemText(3, _("osc_tab.curve_threshold"))
        self.deadzone_label.setText(_("osc_tab.deadzone") + ":")
