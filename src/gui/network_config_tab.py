from PySide6.QtWidgets import (QWidget, QGroupBox, QFormLayout, QComboBox, QSpinBox,
                               QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QLineEdit, 
                               QCheckBox, QSizePolicy)
from PySide6.QtCore import Qt, QLocale
from PySide6.QtGui import QPixmap
from PySide6.QtCore import QTimer
import logging
import asyncio
import requests

from config import get_active_ip_addresses, save_settings
from pydglab_ws import DGLabWSServer, RetCode, StrengthData, FeedbackButton
from dglab_controller import DGLabController, PANIC_OSC_ADDRESS
from qasync import asyncio
from pythonosc import osc_server, dispatcher, udp_client
from i18n import translate as _, language_signals, LANGUAGES, get_current_language, set_language
from osc_debug import OSCDebugDisplayManager
from osc_presets import OSCLiveCaptureStore
from services.ogb_enabled_service import OGBEnabledService
from dglab_bluetooth import BluetoothDGClient, BluetoothDGClientV2, bleak_available
from gui.bluetooth_panel import BluetoothPanel

import functools # Use the built-in functools module
import sys
import os
import qrcode
import io
from PySide6.QtGui import QPixmap

from concurrent.futures import ThreadPoolExecutor
import re

logger = logging.getLogger(__name__)

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# 公网 IPv4 探测源（探测期间强制 IPv4 套接字，国内外混合覆盖直连与代理多出口）
PUBLIC_IPV4_ENDPOINTS = (
    ("ipip.net", "http://myip.ipip.net"),
    ("3322.net", "https://ip.3322.net"),
    ("ipify", "https://api4.ipify.org"),
    ("ident.me", "https://v4.ident.me"),
    ("icanhazip", "https://ipv4.icanhazip.com"),
    ("ip.sb", "https://api-ipv4.ip.sb/ip"),
)

class NetworkConfigTab(QWidget):
    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        self.original_qrcode_pixmap = None  # 保存原始二维码图像
        self._server_task = None
        self._server_started = False
        self._server_stopping = False
        self._server_error = None

        # 主布局使用QHBoxLayout
        # 创建主布局（垂直布局）
        self.main_layout = QVBoxLayout(self)

        # 创建内容布局（水平布局，包含配置和二维码）
        self.content_layout = QHBoxLayout()

        # 创建左侧配置布局（垂直布局）
        self.config_layout = QVBoxLayout()

        self.setLayout(self.main_layout)

        # 创建网络配置组
        self.network_config_group = QGroupBox(str(_("network_tab.title")))
        self.form_layout = QFormLayout()

        # 连接方式：WebSocket（扫码）或蓝牙直连
        self.connection_mode_combo = QComboBox()
        self.connection_mode_combo.setLocale(
            QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)
        )
        self.connection_mode_combo.addItem(str(_("network_tab.mode_websocket")), 'websocket')
        self.connection_mode_combo.addItem(str(_("network_tab.mode_bluetooth")), 'bluetooth')
        self.connection_mode_combo.addItem(str(_("network_tab.mode_bluetooth_v2")), 'bluetooth_v2')
        saved_mode = self.main_window.settings.get('connection_mode', 'websocket')
        for i in range(self.connection_mode_combo.count()):
            if self.connection_mode_combo.itemData(i) == saved_mode:
                self.connection_mode_combo.setCurrentIndex(i)
                break
        self.connection_mode_combo.currentIndexChanged.connect(self.on_connection_mode_changed)
        self.form_layout.addRow(str(_("network_tab.connection_mode")) + ":", self.connection_mode_combo)

        # 网卡选择
        self.ip_combobox = QComboBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.ip_combobox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        active_ips = get_active_ip_addresses()
        for interface, ip in active_ips.items():
            self.ip_combobox.addItem(f"{interface}: {ip}")
        self.form_layout.addRow(str(_("network_tab.interface")) + ":", self.ip_combobox)

        # 端口选择
        self.port_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.port_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.port_spinbox.setRange(1024, 65535)
        self.port_spinbox.setValue(self.main_window.settings['port'])  # Set the default or loaded value
        self.form_layout.addRow(str(_("network_tab.websocket_port")) + ":", self.port_spinbox)

        # 自动发现为默认模式；固定接收端口仅供显式选择的手动模式使用。
        self.osc_auto_checkbox = QCheckBox(str(_("network_tab.osc_auto")))
        self.osc_auto_checkbox.setChecked(self.main_window.settings.get('osc_auto', True))
        self.form_layout.addRow(str(_("network_tab.osc_mode")) + ":", self.osc_auto_checkbox)

        # OSC端口选择
        self.osc_port_spinbox = QSpinBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.osc_port_spinbox.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.osc_port_spinbox.setRange(1024, 65535)
        self.osc_port_spinbox.setValue(self.main_window.settings['osc_port'])  # Set the default or loaded value
        self.form_layout.addRow(str(_("network_tab.osc_port")) + ":", self.osc_port_spinbox)
        self.osc_status_label = QLabel()
        self.osc_status_label.setTextFormat(Qt.PlainText)
        self.osc_status_label.setWordWrap(True)
        self.form_layout.addRow(str(_("network_tab.osc_status")) + ":", self.osc_status_label)

        # 创建远程地址控制布局
        self.remote_address_layout = QHBoxLayout()
        
        # 创建开启异地复选框
        self.enable_remote_checkbox = QCheckBox(str(_("network_tab.enable_remote")))
        self.enable_remote_checkbox.setChecked(self.main_window.settings.get('enable_remote', False))
        self.enable_remote_checkbox.stateChanged.connect(self.on_remote_enabled_changed)
        
        # 远程地址输入框（默认显示文本框；检测到多个公网 IPv4 时切换为可编辑下拉框）
        self.remote_address_edit = QLineEdit()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.remote_address_edit.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.remote_address_edit.setText(self.main_window.settings.get('remote_address', ''))
        self.remote_address_edit.setEnabled(self.enable_remote_checkbox.isChecked())
        self.remote_address_edit.textChanged.connect(self.on_remote_address_changed)
        # 添加提示文本
        self.remote_address_edit.setPlaceholderText(_("network_tab.please_enter_valid_ip"))

        self.remote_address_combo = QComboBox()
        self.remote_address_combo.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        if hasattr(self.remote_address_combo, 'setEditable'):
            self.remote_address_combo.setEditable(True)
        if hasattr(self.remote_address_combo, 'lineEdit') and self.remote_address_combo.lineEdit() is not None:
            self.remote_address_combo.lineEdit().setPlaceholderText(_("network_tab.please_enter_valid_ip"))
        self.remote_address_combo.setEnabled(self.enable_remote_checkbox.isChecked())
        self._remote_combo_mode = False
        self.remote_address_combo.setVisible(False)
        if hasattr(self.remote_address_combo, 'currentTextChanged'):
            self.remote_address_combo.currentTextChanged.connect(self._on_remote_combo_changed)
        
        # 获取公网地址按钮
        self.get_public_ip_button = QPushButton(str(_("network_tab.get_public_ip")))
        self.get_public_ip_button.clicked.connect(self.get_public_ip)
        self.get_public_ip_button.setEnabled(self.enable_remote_checkbox.isChecked())
        
        # 将控件添加到布局
        self.remote_address_layout.addWidget(self.enable_remote_checkbox)
        self.remote_address_layout.addWidget(self.remote_address_edit, 1)
        self.remote_address_layout.addWidget(self.remote_address_combo, 1)
        self.remote_address_layout.addWidget(self.get_public_ip_button)
        
        self.form_layout.addRow(str(_("network_tab.remote_address")) + ":", self.remote_address_layout)

        # 创建 dispatcher 和地址处理器字典
        self.dispatcher = dispatcher.Dispatcher()
        self.osc_debug_manager = OSCDebugDisplayManager()
        self.osc_capture_store = OSCLiveCaptureStore()
        self.dispatcher.set_default_handler(self._handle_osc_default_capture)
        self.osc_address_handlers = {}  # 自定义 OSC 地址的处理器
        self.panel_control_handlers = {}  # 面板控制 OSC 地址的处理器
        self.sps_control_handlers = {}  # SPS/OGB OSC 地址的处理器
        self.oscquery_service = None
        self.ogb_enabled_service = None
        self._osc_transport = None
        self._osc_protocol = None
        self._mappings_connected = False
        self._osc_status_timer = QTimer(self)
        self._osc_status_timer.setInterval(1000)
        self._osc_status_timer.timeout.connect(self.refresh_osc_status)

        # 添加客户端连接状态标签
        self.connection_status_label = QLabel(str(_("network_tab.offline")))
        self.connection_status_label.setAlignment(Qt.AlignCenter)  # 设置内容居中
        self.connection_status_label.setStyleSheet("""
            QLabel {
                background-color: red;
                color: white;
                border-radius: 5px;  /* 圆角 */
                padding: 5px;
            }
        """)
        self.connection_status_label.adjustSize()  # 调整大小以适应内容
        self.form_layout.addRow(str(_("network_tab.status")) + ":", self.connection_status_label)

        # 启动按钮
        self.start_button = QPushButton(str(_("network_tab.connect")))
        self.start_button.setStyleSheet("background-color: green; color: white;")  # 设置按钮初始为绿色
        self.start_button.clicked.connect(self.start_server_button_clicked)
        self.form_layout.addRow(self.start_button)

        self.network_config_group.setLayout(self.form_layout)

        # 将网络配置组添加到左侧配置布局，撑满左侧高度（与右侧等高）
        self.config_layout.addWidget(self.network_config_group, 1)

        # 创建语言设置区域
        self.language_layout = QHBoxLayout()
        self.language_label = QLabel(str(_("main.settings.language")) + ":")
        self.language_combo = QComboBox()
        # 强制使用英文区域设置，避免数字显示为繁体中文
        self.language_combo.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        for lang_code, lang_name in LANGUAGES.items():
            self.language_combo.addItem(lang_name, lang_code)

        # 设置当前语言
        current_language = self.main_window.settings.get('language') or get_current_language()
        for i in range(self.language_combo.count()):
            if self.language_combo.itemData(i) == current_language:
                self.language_combo.setCurrentIndex(i)
                break

        # 连接语言选择变更信号，直接生效
        self.language_combo.currentTextChanged.connect(self.on_language_changed)

        self.language_layout.addWidget(self.language_label)
        self.language_layout.addWidget(self.language_combo)
        self.language_layout.addSpacing(16)
        self.minimize_to_tray_checkbox = QCheckBox(str(_("tray.minimize_to_tray")))
        self.minimize_to_tray_checkbox.setChecked(bool(self.main_window.settings.get('minimize_to_tray', True)))
        self.minimize_to_tray_checkbox.toggled.connect(self.on_minimize_to_tray_changed)
        self.language_layout.addWidget(self.minimize_to_tray_checkbox)
        self.language_layout.addStretch()  # 添加弹性空间

        # 将左侧配置布局添加到内容布局（与右侧 1:1 分栏）
        self.content_layout.addLayout(self.config_layout, 1)

        # 右侧区域：WebSocket 模式下显示二维码，蓝牙模式下显示蓝牙直连面板
        self.qrcode_label = QLabel(self)
        self.qrcode_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.qrcode_label.setAlignment(Qt.AlignCenter)  # 居中显示
        self.qrcode_label.setMinimumSize(300, 300)  # 设置最小可显示尺寸
        self.content_layout.addWidget(self.qrcode_label, 1)

        self.bluetooth_panel = BluetoothPanel(self.main_window, self._create_bluetooth_client)
        self.bluetooth_panel.on_client_ready = self._on_bluetooth_client_ready
        self.bluetooth_panel.on_client_lost = self._on_bluetooth_client_lost
        self.bluetooth_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.bluetooth_panel.setMinimumSize(300, 300)
        self.content_layout.addWidget(self.bluetooth_panel, 1)

        # 将内容布局与底部语言设置添加到主布局，使左右两栏底边完全对齐
        self.main_layout.addLayout(self.content_layout, 1)
        self.main_layout.addLayout(self.language_layout)

        # Apply loaded settings to the UI components
        self.apply_settings_to_ui()

        # Save settings whenever network configuration is changed
        self.ip_combobox.currentTextChanged.connect(self.save_network_settings)
        self.port_spinbox.valueChanged.connect(self.save_network_settings)
        self.osc_port_spinbox.valueChanged.connect(self.save_network_settings)
        self.osc_auto_checkbox.toggled.connect(self.on_osc_mode_changed)
        self.remote_address_edit.textChanged.connect(self.save_network_settings) # 新增远程地址保存

        # 监听语言变更信号以更新UI
        language_signals.language_changed.connect(self.update_ui_texts)
        self._update_osc_mode_visibility()
        self._update_mode_visibility()
        self.refresh_osc_status()
        self._update_start_button()

    def apply_settings_to_ui(self):
        """Apply the loaded settings to the UI elements."""
        # Find the correct index for the loaded interface and IP
        for i in range(self.ip_combobox.count()):
            interface_ip = self.ip_combobox.itemText(i).split(": ")
            if len(interface_ip) == 2:
                interface, ip = interface_ip
                if interface == self.main_window.settings['interface'] and ip == self.main_window.settings['ip']:
                    self.ip_combobox.setCurrentIndex(i)
                    logger.info("set to previous used network interface")
                    break

    def save_network_settings(self):
        """Save network settings to the settings.yml file."""
        selected_interface_ip = self.ip_combobox.currentText().split(": ")
        if len(selected_interface_ip) == 2:
            selected_interface, selected_ip = selected_interface_ip
            selected_port = self.port_spinbox.value()
            osc_port = self.osc_port_spinbox.value()
            remote_address = self.remote_address_edit.text()
            
            # 验证远程地址格式
            if remote_address and not self.validate_ip_address(remote_address):
                logger.warning(f"无效的远程IP地址格式: {remote_address}")
                return
                
            enable_remote = self.enable_remote_checkbox.isChecked()
            self.main_window.settings['interface'] = selected_interface
            self.main_window.settings['ip'] = selected_ip
            self.main_window.settings['port'] = selected_port
            self.main_window.settings['osc_auto'] = self.osc_auto_checkbox.isChecked()
            self.main_window.settings['osc_port'] = osc_port
            self.main_window.settings['remote_address'] = remote_address
            self.main_window.settings['enable_remote'] = enable_remote

            save_settings(self.main_window.settings)
            logger.info("Network settings saved.")

    def on_minimize_to_tray_changed(self, checked: bool):
        self.main_window.settings['minimize_to_tray'] = bool(checked)
        save_settings(self.main_window.settings)

    def on_language_changed(self):
        """处理语言选择变更，直接生效"""
        selected_language = self.language_combo.currentData()
        if selected_language:
            # 更新设置
            self.main_window.settings['language'] = selected_language

            # 保存设置到文件
            save_settings(self.main_window.settings)

            # 设置当前语言 - 这将触发语言变更信号
            set_language(selected_language)

            logger.info(f"Language changed to {LANGUAGES.get(selected_language, selected_language)} ({selected_language})")

    def start_server_button_clicked(self):
        """启动/断开按钮被点击后的处理逻辑"""
        if self._server_is_busy() and self._server_started and not self._server_stopping:
            self.stop_server()
        else:
            self.start_server()

    def stop_server(self):
        """主动断开 WebSocket / 停止当前网络服务并释放资源"""
        if not self._server_is_busy():
            return
        logger.info("正在断开网络连接并停止服务...")
        self._server_stopping = True
        self._server_task.cancel()
        self._update_start_button()

    def _server_is_busy(self):
        return self._server_task is not None and not self._server_task.done()

    def _update_start_button(self):
        busy = self._server_is_busy()
        bluetooth_mode = self._is_bluetooth_mode()
        remote_enabled = self.enable_remote_checkbox.isChecked()
        remote_address = self.remote_address_edit.text()
        valid = bluetooth_mode or (bool(self.ip_combobox.currentText()) and (
            not remote_enabled or self.validate_ip_address(remote_address)
        ))
        can_disconnect = busy and self._server_started and not self._server_stopping
        self.start_button.setEnabled(can_disconnect or (not busy and valid))
        if can_disconnect:
            text_key = "network_tab.disconnect"
            color = "#d9534f"
        elif busy:
            text_key = "network_tab.starting"
            color = "grey"
        else:
            text_key = "network_tab.start_failed" if self._server_error else "network_tab.connect"
            color = "grey" if not valid else "red" if self._server_error else "green"
        self.start_button.setText(str(_(text_key)))
        self.start_button.setStyleSheet(f"background-color: {color}; color: white;")

        for widget in (self.ip_combobox, self.port_spinbox, self.osc_auto_checkbox,
                       self.osc_port_spinbox, self.enable_remote_checkbox,
                       self.connection_mode_combo):
            widget.setEnabled(not busy)
        self.remote_address_edit.setEnabled(not busy and remote_enabled and not bluetooth_mode)
        self.remote_address_combo.setEnabled(not busy and remote_enabled and not bluetooth_mode)
        self.get_public_ip_button.setEnabled(not busy and remote_enabled and not bluetooth_mode)

    def _update_osc_mode_visibility(self):
        manual = not self.osc_auto_checkbox.isChecked()
        self.osc_port_spinbox.setVisible(manual)
        self.form_layout.labelForField(self.osc_port_spinbox).setVisible(manual)

    def on_osc_mode_changed(self, _checked):
        self._update_osc_mode_visibility()
        self.save_network_settings()
        self.refresh_osc_status()

    def refresh_osc_status(self):
        service = self.oscquery_service
        if service and service.is_running:
            ports = str(_("network_tab.osc_auto_ports")).format(
                http_port=service.http_port, osc_port=service.osc_port
            )
            if service.vrc_discovered:
                host, port = service.get_vrc_client().endpoint
                target = str(_("network_tab.osc_vrc_target")).format(host=host, port=port)
            else:
                target = str(_("network_tab.osc_waiting"))
            text = f"{ports}\n{target}"
        elif self._osc_transport:
            host, port = self._osc_transport.get_extra_info("sockname")[:2]
            text = str(_("network_tab.osc_manual_ports")).format(host=host, port=port)
        elif self._server_error:
            text = str(_("network_tab.server_error")).format(error=self._server_error)
        elif self._server_is_busy():
            text = str(_("network_tab.starting"))
        else:
            text = str(_("network_tab.osc_not_started"))
        self.osc_status_label.setText(text)

    def _report_server_error(self, error):
        self._server_error = str(error)
        error_message = str(_("network_tab.server_error")).format(error=error)
        logger.error(error_message)
        self.main_window.log_viewer_tab.log_text_edit.append(f"ERROR: {error_message}")

    def _server_task_finished(self, task):
        if task is not self._server_task:
            return
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._report_server_error(exc)
        self._server_task = None
        self._server_started = False
        self._server_stopping = False
        self._osc_status_timer.stop()
        self._update_start_button()
        self.refresh_osc_status()

    def start_server(self):
        """启动连接（WebSocket 服务端或蓝牙直连）"""
        if self._server_is_busy():
            return
        bluetooth_mode = self._is_bluetooth_mode()
        # 验证远程地址（如果启用，仅 WebSocket 模式）
        if not bluetooth_mode and self.enable_remote_checkbox.isChecked():
            remote_address = self.remote_address_edit.text()
            if not self.validate_ip_address(remote_address):
                self._update_start_button()
                return
        if not bluetooth_mode and not self.ip_combobox.currentText():
            self._update_start_button()
            return

        if bluetooth_mode:
            selected_ip = '127.0.0.1'
            selected_port = 0
            logger.info("正在启动蓝牙直连模式")
        else:
            selected_ip = self.ip_combobox.currentText().split(": ")[-1]
            selected_port = self.port_spinbox.value()
            logger.info("正在启动 WebSocket 服务器，监听地址: %s:%s，OSC 模式: %s",
                        selected_ip, selected_port,
                        "自动发现" if self.osc_auto_checkbox.isChecked() else f"手动 {self.osc_port_spinbox.value()}")
        osc_port = None if self.osc_auto_checkbox.isChecked() else self.osc_port_spinbox.value()
        self._server_error = None
        self._server_started = False
        self._server_stopping = False
        try:
            loop = asyncio.get_running_loop()
            self._server_task = loop.create_task(self.run_server(selected_ip, selected_port, osc_port))
            self._server_task.add_done_callback(self._server_task_finished)
            self._osc_status_timer.start()
        except Exception as exc:
            self._report_server_error(exc)
        self._update_start_button()
        self.refresh_osc_status()

    async def run_server(self, ip: str, port: int, osc_port: int | None):
        """运行服务器并启动OSC服务器"""
        controller = None
        osc_client = None
        try:
            if self._is_bluetooth_mode():
                # 蓝牙模式的清理在 run_bluetooth_mode 内部完成，
                # 这里不把 controller 回填到局部变量，避免 finally 重复关闭。
                await self.run_bluetooth_mode(osc_port)
                return

            async with DGLabWSServer(ip, port, 60, compression=None) as server:
                if hasattr(server, "add_connection_callback"):
                    server.add_connection_callback("new_connect", self._enable_ws_tcp_nodelay)
                client = server.new_local_client()
                logger.info("WebSocket 客户端已初始化")

                # Generate QR code
                remote_address = self.remote_address_edit.text()
                if self.enable_remote_checkbox.isChecked():
                    url = client.get_qrcode(f"ws://{remote_address}:{port}")
                    logger.info(f"使用远程地址生成二维码: ws://{remote_address}:{port}")
                else:
                    url = client.get_qrcode(f"ws://{ip}:{port}")
                    logger.info(f"使用本地地址生成二维码: ws://{ip}:{port}")
                
                qrcode_image = self.generate_qrcode(url)
                self.update_qrcode(qrcode_image)

                # OSC 服务 + 控制器初始化（蓝牙模式复用同一套逻辑）
                controller, osc_client = await self._attach_controller(client, osc_port)
                self._server_started = True
                self._update_start_button()
                self.refresh_osc_status()

                # Start the data processing loop
                async for data in client.data_generator():
                    if isinstance(data, StrengthData):
                        logger.info(f"接收到数据包 - A通道: {data.a}, B通道: {data.b}")
                        controller.last_strength = data
                        controller.data_updated_event.set()  # 数据更新，触发开火操作的后续事件
                        controller.app_status_online = True
                        self.main_window.app_status_online = True
                        self.update_connection_status(controller.app_status_online)
                        controller.sync_osc_feedback()
                        # Update UI components related to strength data
                        self.main_window.controller_settings_tab.update_channel_strength_labels(data)
                    elif isinstance(data, FeedbackButton):
                        logger.info(f"App 触发了反馈按钮：{data.name}")
                    elif data == RetCode.CLIENT_DISCONNECTED:
                        logger.info("App 已断开连接，你可以尝试重新扫码进行连接绑定")
                        controller.app_status_online = False
                        self.main_window.app_status_online = False
                        self.update_connection_status(controller.app_status_online)
                        controller.sync_osc_feedback()
                        await client.rebind()
                        logger.info("重新绑定成功")
                        controller.app_status_online = True
                        self.update_connection_status(controller.app_status_online)
                        controller.sync_osc_feedback()
                        # 重连成功后重置波形更新时间，强制下一次循环重新发送波形
                        controller.pulse_last_update_time = {} 
                        # 同步UI状态到控制器
                        self.main_window.controller_settings_tab.sync_from_controller()
                    else:
                        logger.info(f"获取到状态码：{RetCode}")

                # OSCQuery/UDP 资源在 finally 中清理
        except Exception as exc:
            self._report_server_error(exc)
        finally:
            try:
                if self.ogb_enabled_service:
                    await self.ogb_enabled_service.stop()
            finally:
                self.ogb_enabled_service = None
                try:
                    if controller:
                        await controller.close()
                finally:
                    try:
                        if self.oscquery_service:
                            await self.oscquery_service.stop()
                    finally:
                        self.oscquery_service = None
                        if self._osc_transport:
                            self._osc_transport.close()
                            self._osc_transport = None
                            self._osc_protocol = None
                        if osc_port is not None and osc_client:
                            osc_client.close()
                        if controller:
                            if self.main_window.controller is controller:
                                self.main_window.controller = None
                            self._clear_osc_mappings()
                            self.update_connection_status(False)
                        self._server_started = False
                        self._server_stopping = False
                        self._osc_status_timer.stop()
                        self.original_qrcode_pixmap = None
                        self.qrcode_label.clear()
                        self._update_start_button()
                        self.refresh_osc_status()



    # ============ 连接模式：WebSocket / 蓝牙直连 ============

    def _current_mode(self) -> str:
        """当前连接方式：'websocket'、'bluetooth'（V3）或 'bluetooth_v2'（V2）"""
        return self.connection_mode_combo.currentData() or 'websocket'

    def _is_bluetooth_mode(self) -> bool:
        return self._current_mode() in ('bluetooth', 'bluetooth_v2')

    def on_connection_mode_changed(self, _index=None):
        """切换连接方式时更新可见控件并保存设置"""
        self.main_window.settings['connection_mode'] = self._current_mode()
        save_settings(self.main_window.settings)
        self._update_mode_visibility()
        self._update_start_button()
        self.refresh_osc_status()

    def _offline_status_text(self) -> str:
        if self._is_bluetooth_mode():
            return str(_("network_tab.offline_bluetooth"))
        return str(_("network_tab.offline"))

    def _update_mode_visibility(self):
        """蓝牙模式下隐藏 WebSocket 专属控件，WebSocket 模式下隐藏蓝牙面板"""
        mode = self._current_mode()
        bluetooth_mode = mode in ('bluetooth', 'bluetooth_v2')
        if bluetooth_mode:
            self.bluetooth_panel.set_protocol_version('v2' if mode == 'bluetooth_v2' else 'v3')
        self.bluetooth_panel.setVisible(bluetooth_mode)
        self.qrcode_label.setVisible(not bluetooth_mode)
        # 蓝牙模式下由下方「连接设备」一步启动 OSC 与控制器，不再显示重复的绿色连接按钮
        self.start_button.setVisible(not bluetooth_mode)

        websocket_rows = (
            self.ip_combobox,
            self.port_spinbox,
            self.remote_address_layout,
        )
        for field in websocket_rows:
            self._set_form_row_visible(field, not bluetooth_mode)
        if not bluetooth_mode:
            use_combo = bool(getattr(self, '_remote_combo_mode', False))
            self.remote_address_edit.setVisible(not use_combo)
            self.remote_address_combo.setVisible(use_combo)

        if bluetooth_mode:
            # 蓝牙模式下二维码区域没有意义，清空提示
            self.qrcode_label.clear()
        if not getattr(self.main_window, 'app_status_online', False):
            self.connection_status_label.setText(self._offline_status_text())

    def _set_form_row_visible(self, field, visible: bool):
        """隐藏/显示 QFormLayout 中的一整行（Qt 6.4+ 提供 setRowVisible）"""
        setter = getattr(self.form_layout, 'setRowVisible', None)
        if setter is not None:
            try:
                setter(field, visible)
                return
            except (TypeError, RuntimeError):
                pass

        # 旧版本回退：手动隐藏标签与字段控件
        label = self.form_layout.labelForField(field)
        if label is not None:
            label.setVisible(visible)

        if hasattr(field, 'setVisible'):
            field.setVisible(visible)
        elif isinstance(field, QHBoxLayout):
            for index in range(field.count()):
                item = field.itemAt(index)
                widget = item.widget()
                if widget is not None:
                    widget.setVisible(visible)
        elif isinstance(field, QWidget):
            field.setVisible(visible)

    async def _attach_controller(self, client, osc_port: int | None):
        """启动 OSC 服务并把 client 挂到 DGLabController，返回 (controller, osc_client)"""
        if osc_port is None:
            from services.oscquery_service import OSCQueryService
            self.oscquery_service = OSCQueryService("DG-LAB-VRCOSC")
            dynamic_osc_port = await self.oscquery_service.start(self.dispatcher)
            osc_client = self.oscquery_service.get_vrc_client()
            logger.info(f"OSCQuery 服务已启动 - 监听 127.0.0.1:{dynamic_osc_port}，等待 VRChat 自动发现")
        else:
            # 显式手动模式；仅允许本机 VRChat 访问。
            osc_server_instance = osc_server.AsyncIOOSCUDPServer(
                ("127.0.0.1", osc_port), self.dispatcher, asyncio.get_running_loop()
            )
            osc_transport, osc_protocol = await osc_server_instance.create_serve_endpoint()
            logger.info(f"使用固定端口模式 - OSC 服务器监听 127.0.0.1:{osc_port}")
            self._osc_transport = osc_transport  # 保存引用以便清理
            self._osc_protocol = osc_protocol
            osc_client = udp_client.SimpleUDPClient("127.0.0.1", 9000)

        controller = DGLabController(client, osc_client, self.main_window)
        self._attached_client = client
        self.main_window.controller = controller
        logger.info("DGLabController 已初始化")

        self.ogb_enabled_service = OGBEnabledService(osc_client)
        self.ogb_enabled_service.start()
        logger.info("OGB_ENABLED 兼容心跳已启动")

        # After controller initialization, bind settings and signals
        if hasattr(self.main_window, 'bind_controller_signals'):
            self.main_window.bind_controller_signals(controller)
        self.main_window.controller_settings_tab.bind_controller_settings()
        self.main_window.sps_config_tab.apply_bindings_to_controller()
        # 确保UI状态与控制器状态同步
        self.main_window.controller_settings_tab.sync_from_controller()

        # 连接 addresses_updated 信号到 update_osc_mappings 方法
        if not self._mappings_connected:
            self.main_window.osc_parameters_tab.addresses_updated.connect(self.update_osc_mappings)
            self._mappings_connected = True
        # 初始化 OSC 映射，包括面板控制和自定义地址
        self._clear_osc_mappings()
        self.update_osc_mappings(controller)
        self.main_window.sps_config_tab.schedule_auto_refresh("osc_started", delay_ms=1000)

        return controller, osc_client

    async def run_bluetooth_mode(self, osc_port: int | None):
        """蓝牙直连模式：等待设备连接，连接后挂上控制器并保持运行

        设备断开后不断开控制器，继续等待面板重新连接，
        这样 OSC 映射、波形设置等上层状态都不必重建。
        """
        logger.info("使用蓝牙直连模式，等待设备连接...")
        self.qrcode_label.clear()
        self.bluetooth_panel.setVisible(True)

        connected = asyncio.Event()
        self._bluetooth_connected_event = connected

        client = self.bluetooth_panel.ensure_client()
        client.set_connected_callback(lambda: self._bluetooth_event(connected))

        controller = None
        osc_client = None
        try:
            while True:
                if not getattr(client, 'is_connected', False):
                    connected.clear()
                    await connected.wait()

                if controller is None:
                    controller, osc_client = await self._attach_controller(client, osc_port)
                    self._wire_bluetooth_strength(client, controller)
                    # 控制器已就绪，但没连上设备前不能算上线
                    self._server_started = True
                    self._update_start_button()
                    self.refresh_osc_status()

                # 蓝牙只在强度变化时回 B1，主动推一次快照，
                # 让控制器的 last_strength / 滑动条范围立即就绪。
                await client.emit_current_strength()
                self._mark_bluetooth_online(True)

                # 一直等到设备断开
                while getattr(client, 'is_connected', False):
                    await asyncio.sleep(0.5)

                logger.info("蓝牙设备已断开，等待重新连接")
                self._mark_bluetooth_online(False)
                if controller is not None:
                    controller.app_status_online = False
                    controller.sync_osc_feedback()
        finally:
            if controller is not None:
                await controller.close()
                if self.main_window.controller is controller:
                    self.main_window.controller = None
                # 外层 run_server 的 controller 局部变量仍是 None，
                # 因此 OSC 映射与在线状态必须在这里收回，避免残留指向已关闭的控制器。
                self._clear_osc_mappings()
                self.update_connection_status(False)
            try:
                if self.ogb_enabled_service:
                    await self.ogb_enabled_service.stop()
            except Exception as exc:  # noqa: BLE001
                logger.error(f"停止 OGB 心跳失败: {exc}")
            finally:
                self.ogb_enabled_service = None
            try:
                if self.oscquery_service:
                    await self.oscquery_service.stop()
            except Exception as exc:  # noqa: BLE001
                logger.error(f"停止 OSCQuery 服务失败: {exc}")
            finally:
                self.oscquery_service = None
            if self._osc_transport:
                self._osc_transport.close()
                self._osc_transport = None
                self._osc_protocol = None
            if osc_client is not None:
                try:
                    osc_client.close()
                except Exception:  # noqa: BLE001
                    pass
            self._mark_bluetooth_online(False)

    def _wire_bluetooth_strength(self, client, controller):
        """把蓝牙强度回调接到控制器/UI（等价于 WebSocket 的 StrengthData 分支）

        回调里不捕获 controller，而是每次都取 main_window.controller，
        这样设备重连、控制器被重建之后回调依然指向有效实例。
        """
        self._attached_client = client
        if getattr(self, '_wired_bluetooth_client', None) is client:
            return
        self._wired_bluetooth_client = client

        async def on_strength(data):
            if self._attached_client is not client:
                return
            active = self.main_window.controller
            if active is None:
                return
            logger.debug(f"蓝牙强度更新 - A={data.a}, B={data.b}")
            active.last_strength = data
            active.data_updated_event.set()
            active.app_status_online = True
            self.main_window.app_status_online = True
            self.update_connection_status(True)
            self.main_window.controller_settings_tab.update_channel_strength_labels(data)
            battery = getattr(client, 'battery_level', 0)
            if battery:
                self.bluetooth_panel.update_battery(battery)
            active.sync_osc_feedback(battery_level=battery if battery else None)

        client.set_strength_callback(on_strength)

        if hasattr(client, 'set_battery_callback'):
            low_battery_notified = {'sent': False}

            async def on_battery(level):
                if self._attached_client is not client:
                    return
                active = self.main_window.controller
                if active is None:
                    return
                active.sync_osc_feedback(battery_level=level)
                if 0 < level <= 20:
                    if not low_battery_notified['sent'] and active.enable_chatbox_status:
                        low_battery_notified['sent'] = True
                        await active.send_strength_status()
                else:
                    low_battery_notified['sent'] = False

            client.set_battery_callback(on_battery)

    def auto_connect_bluetooth_on_startup(self) -> bool:
        """如果处于蓝牙模式且开启了“启动时自动连接”并记住过设备，则自动启动并连接"""
        settings = getattr(self.main_window, 'settings', {}) or {}
        mode = self._current_mode()
        if mode not in ('bluetooth', 'bluetooth_v2'):
            return False
        if not settings.get('bluetooth_auto_connect', False):
            return False
        addr_key = 'bluetooth_v2_address' if mode == 'bluetooth_v2' else 'bluetooth_address'
        name_key = 'bluetooth_v2_name' if mode == 'bluetooth_v2' else 'bluetooth_name'
        if not settings.get(addr_key):
            return False
        if not bleak_available():
            logger.warning("已启用启动自动连接，但未安装 bleak，跳过")
            return False
        logger.info(f"启动时自动连接上次蓝牙设备: {settings.get(name_key) or settings.get(addr_key)}")
        if not self._server_is_busy():
            self.start_server()
        self.bluetooth_panel.connect_device()
        return True

    def _mark_bluetooth_online(self, online: bool):
        self.main_window.app_status_online = online
        self.update_connection_status(online)

    async def _bluetooth_event(self, event: asyncio.Event):
        event.set()

    def _create_bluetooth_client(self):
        """由面板或蓝牙模式创建 pydglab 兼容的蓝牙客户端（按当前模式分流 V3 / V2）"""
        settings = self.main_window.settings
        client_cls = BluetoothDGClientV2 if self._current_mode() == 'bluetooth_v2' else BluetoothDGClient
        return client_cls(
            limits_a=int(settings.get('bluetooth_limit_a', 200)),
            limits_b=int(settings.get('bluetooth_limit_b', 200)),
            freq_balance=int(settings.get('bluetooth_freq_balance', 100)),
            strength_balance=int(settings.get('bluetooth_strength_balance', 100)),
        )

    async def _on_bluetooth_client_ready(self, client):
        """面板连接成功后自动启动 OSC/控制器服务，或唤醒蓝牙模式的等待循环"""
        event = getattr(self, '_bluetooth_connected_event', None)
        if event is not None:
            event.set()
        if self._current_mode() in ('bluetooth', 'bluetooth_v2') and not self._server_is_busy():
            logger.info("蓝牙设备已连接，自动启动 OSC 服务与控制器")
            self.start_server()

    async def _on_bluetooth_client_lost(self):
        """用户手动断开蓝牙：停止蓝牙控制循环并释放 OSC 服务，以便重新切换连接方式"""
        self._mark_bluetooth_online(False)
        if self._server_is_busy() and self._current_mode() in ('bluetooth', 'bluetooth_v2'):
            logger.info("手动断开蓝牙，停止 OSC 服务并解锁连接方式切换")
            self._server_task.cancel()

    def generate_qrcode(self, data: str):
        """生成二维码并转换为PySide6可显示的QPixmap"""
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=16, border=2)
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill='black', back_color='white')

        buffer = io.BytesIO()
        img.save(buffer, format='PNG')
        buffer.seek(0)

        qimage = QPixmap()
        qimage.loadFromData(buffer.read(), 'PNG')

        return qimage

    def update_qrcode(self, qrcode_pixmap):
        """更新二维码并保存原始图像"""
        self.original_qrcode_pixmap = qrcode_pixmap
        self.scale_qrcode()
        logger.info("二维码已更新")

    def scale_qrcode(self):
        """根据当前标签尺寸缩放二维码"""
        if self.original_qrcode_pixmap and not self.original_qrcode_pixmap.isNull():
            scaled_pixmap = self.original_qrcode_pixmap.scaled(
                self.qrcode_label.size(),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation
            )
            self.qrcode_label.setPixmap(scaled_pixmap)


    def resizeEvent(self, event):
        """优化窗口缩放处理"""
        # 先执行父类的resize事件处理
        super().resizeEvent(event)
        # 延迟执行二维码缩放以保证尺寸计算准确
        QTimer.singleShot(0, self.scale_qrcode)

    @staticmethod
    def _enable_ws_tcp_nodelay(_client_id, websocket):
        """对新接入的 WebSocket 连接开启 TCP_NODELAY，避免小包被 Nagle 算法延迟"""
        import socket
        transport = getattr(websocket, "transport", None)
        sock = transport.get_extra_info("socket") if transport is not None else None
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

    def update_connection_status(self, is_online):
        """根据设备连接状态更新标签的文本和颜色"""
        was_online = bool(getattr(self.main_window, 'app_status_online', False))
        self.main_window.app_status_online = is_online
        if is_online:
            self.connection_status_label.setText(str(_("network_tab.online")))
            self.connection_status_label.setStyleSheet("""
                QLabel {
                    background-color: green;
                    color: white;
                    border-radius: 5px;  /* 圆角 */
                    padding: 5px;
                }
            """)
            # 启用 DGLabController 设置
            self.main_window.controller_settings_tab.controller_group.setEnabled(True)  # 启用控制器设置
            self.main_window.controller_settings_tab.command_types_group.setEnabled(True)  # 启用命令类型控制
            self.main_window.ton_damage_system_tab.damage_group.setEnabled(True)
            rushdown_tab = getattr(self.main_window, 'rushdown_tab', None)
            if rushdown_tab is not None:
                rushdown_tab.damage_group.setEnabled(True)
            ecliptica_tab = getattr(self.main_window, 'ecliptica_tab', None)
            if ecliptica_tab is not None:
                ecliptica_tab.damage_group.setEnabled(True)
            cheese_tab = getattr(self.main_window, 'cheese_shocking_tab', None)
            if cheese_tab is not None:
                cheese_tab.damage_group.setEnabled(True)
            # 仅在离线->在线跃迁时同步整页 UI，避免每次收到强度回报都反复刷新
            if not was_online:
                self.main_window.controller_settings_tab.sync_from_controller()
        else:
            self.connection_status_label.setText(self._offline_status_text())
            self.connection_status_label.setStyleSheet("""
                QLabel {
                    background-color: red;
                    color: white;
                    border-radius: 5px;  /* 圆角 */
                    padding: 5px;
                }
            """)
            # 禁用 DGLabController 设置
            self.main_window.controller_settings_tab.controller_group.setEnabled(False)  # 禁用控制器设置
            self.main_window.controller_settings_tab.command_types_group.setEnabled(False)  # 禁用命令类型控制
            self.main_window.ton_damage_system_tab.damage_group.setEnabled(False)
            rushdown_tab = getattr(self.main_window, 'rushdown_tab', None)
            if rushdown_tab is not None:
                rushdown_tab.damage_group.setEnabled(False)
            ecliptica_tab = getattr(self.main_window, 'ecliptica_tab', None)
            if ecliptica_tab is not None:
                ecliptica_tab.damage_group.setEnabled(False)
            cheese_tab = getattr(self.main_window, 'cheese_shocking_tab', None)
            if cheese_tab is not None:
                cheese_tab.damage_group.setEnabled(False)
        self.connection_status_label.adjustSize()  # 根据内容调整标签大小
        if hasattr(self.main_window, 'refresh_tray_ui'):
            self.main_window.refresh_tray_ui()

    def update_osc_mappings(self, controller=None):
        if controller is None:
            controller = self.main_window.controller
        if controller is None:
            return
        self._update_osc_mappings(controller)

    def _clear_osc_mappings(self):
        for handlers in (self.osc_address_handlers, self.panel_control_handlers, self.sps_control_handlers):
            for address, registered in handlers.items():
                for handler in registered if isinstance(registered, list) else [registered]:
                    self.dispatcher.unmap(address, handler)
            handlers.clear()

    def _update_osc_mappings(self, controller):
        # 首先，移除之前的自定义 OSC 地址映射
        for address, handlers in self.osc_address_handlers.items():
            for handler in handlers:
                self.dispatcher.unmap(address, handler)
        self.osc_address_handlers.clear()

        # 添加新的自定义 OSC 地址映射
        osc_addresses = self.main_window.get_osc_addresses()
        for addr in osc_addresses:
            address = addr['address']
            if not address:
                continue
            channels = addr['channels']
            # 确保有映射范围参数
            mapping_ranges = addr.get('mapping_ranges', {
                'A': {'min': 0, 'max': 100},
                'B': {'min': 0, 'max': 100}
            })
            deadzone = float(addr.get('deadzone', 0)) / 100.0
            curve = addr.get('curve', 'linear')
            handler = functools.partial(self.handle_osc_message_task_pb_with_channels, 
                                        controller=controller, 
                                        channels=channels,
                                        mapping_ranges=mapping_ranges,
                                        deadzone=deadzone,
                                        curve=curve)
            self.dispatcher.map(address, handler)
            self.osc_address_handlers.setdefault(address, []).append(handler)
        logger.info("OSC dispatcher mappings updated with custom addresses.")

        # 确保面板控制的 OSC 地址映射被添加（如果尚未添加）
        if not self.panel_control_handlers:
            self.add_panel_control_mappings(controller)
        if not self.sps_control_handlers:
            self.add_sps_control_mappings(controller)

    def add_panel_control_mappings(self, controller):
        # 添加面板控制功能的 OSC 地址映射
        panel_addresses = [
            "/avatar/parameters/SoundPad/Button/*",
            "/avatar/parameters/SoundPad/Volume",
            "/avatar/parameters/SoundPad/Page",
            "/avatar/parameters/SoundPad/PanelControl",
            PANIC_OSC_ADDRESS,  # 游戏内急停
        ]
        for address in panel_addresses:
            handler = functools.partial(self.handle_osc_message_task_pad, controller=controller)
            self.dispatcher.map(address, handler)
            self.panel_control_handlers[address] = handler
        logger.info("OSC dispatcher mappings updated with panel control addresses.")

    def add_sps_control_mappings(self, controller):
        sps_addresses = [
            "/avatar/parameters/OGB/*/*/*",
            "/avatar/change",
        ]
        for address in sps_addresses:
            if address == "/avatar/change":
                handler = functools.partial(self.handle_avatar_change_task, controller=controller)
            else:
                handler = functools.partial(self.handle_osc_message_task_sps, controller=controller)
            self.dispatcher.map(address, handler)
            self.sps_control_handlers[address] = handler
        logger.info("OSC dispatcher mappings updated with SPS/OGB addresses.")

    def handle_osc_message_task_pad(self, address, *args, controller):
        """将OSC命令传递给控制器队列处理机制"""
        logger.info(f"收到OSC消息 (面板控制): {address} {args}")
        self._feed_osc_debug(address, args)
        asyncio.create_task(controller.handle_osc_message_pad(address, *args))

    def handle_osc_message_task_pb_with_channels(
        self, address, *args, controller, channels, mapping_ranges=None, deadzone=0.0, curve='linear'
    ):
        """将OSC命令传递给控制器队列处理机制，带通道信息、映射范围、死区与曲线"""
        if not args:
            return
        # 确保channels参数格式统一
        channel_list = []
        if isinstance(channels, dict):
            # 将字典格式 {'A': True, 'B': False} 转换为列表格式 ['A']
            if channels.get('A', False):
                channel_list.append('A')
            if channels.get('B', False):
                channel_list.append('B')
        elif isinstance(channels, list):
            # 如果已经是列表格式，直接使用
            channel_list = channels
        
        logger.info(f"收到OSC消息 (参数绑定): {address} {args} 通道: {channel_list}")
        self._feed_osc_debug(address, args)
        asyncio.create_task(
            controller.handle_osc_message_pb(
                address,
                args[0],
                channels=channel_list,
                mapping_ranges=mapping_ranges,
                deadzone=deadzone,
                curve=curve,
            )
        )

    def handle_osc_message_task_sps(self, address, *args, controller):
        """将 OGB/SPS OSC 参数传递给控制器聚合处理。"""
        logger.debug(f"收到OSC消息 (SPS): {address} {args}")
        self._feed_osc_debug(address, args)
        asyncio.create_task(controller.handle_osc_message_sps(address, *args))

    def _handle_osc_default_capture(self, address, *args):
        """捕获未映射的 VRChat OSC 地址，供 OSC 参数配置页实时选取（不写高频日志）"""
        store = getattr(self, 'osc_capture_store', None)
        if store is not None:
            store.record(address, args)

    def _feed_osc_debug(self, address, args):
        """把收到的OSC消息喂给调试浮层与实时地址捕获器"""
        store = getattr(self, 'osc_capture_store', None)
        if store is not None:
            store.record(address, args)
        mgr = getattr(self, 'osc_debug_manager', None)
        if mgr is not None:
            try:
                mgr.add_or_update_debug_item(address, list(args))
            except Exception as e:
                logger.debug(f"OSC调试浮层更新失败: {e}")

    def toggle_osc_debug_overlay(self, enabled: bool):
        """开关OSC调试浮层"""
        self.osc_debug_manager.set_enabled(enabled)
        logger.info(f"OSC调试浮层: {'开启' if enabled else '关闭'}")

    def handle_avatar_change_task(self, address, *args, controller):
        """Avatar 切换后延迟重新读取 OSCQuery 参数树。"""
        logger.info("检测到 VRChat Avatar 变化，准备重新探测 SPS 区域")
        if self.ogb_enabled_service:
            self.ogb_enabled_service.send_now()
        self.main_window.sps_config_tab.schedule_auto_refresh("avatar_changed", delay_ms=1200)

    def update_ui_texts(self):
        """更新所有UI文本为当前语言"""
        # 更新分组框标题
        self.network_config_group.setTitle(str(_("network_tab.title")))

        # 更新表单标签 - 使用更可靠的方式来识别标签
        # 我们知道表单的结构，所以可以直接通过行索引来更新
        for i in range(self.form_layout.rowCount()):
            label_item = self.form_layout.itemAt(i, QFormLayout.LabelRole)
            field_item = self.form_layout.itemAt(i, QFormLayout.FieldRole)

            if label_item and label_item.widget():
                label_widget = label_item.widget()

                if isinstance(label_widget, QLabel):
                    # 通过字段类型来识别标签，而不是依赖文本内容
                    if field_item and field_item.widget():
                        field_widget = field_item.widget()
                        if field_widget == self.connection_mode_combo:
                            label_widget.setText(str(_("network_tab.connection_mode")) + ":")
                        elif field_widget == self.ip_combobox:
                            label_widget.setText(str(_("network_tab.interface")) + ":")
                        elif field_widget == self.port_spinbox:
                            label_widget.setText(str(_("network_tab.websocket_port")) + ":")
                        elif field_widget == self.osc_port_spinbox:
                            label_widget.setText(str(_("network_tab.osc_port")) + ":")
                        elif field_widget == self.osc_auto_checkbox:
                            label_widget.setText(str(_("network_tab.osc_mode")) + ":")
                        elif field_widget == self.osc_status_label:
                            label_widget.setText(str(_("network_tab.osc_status")) + ":")
                        elif field_widget == self.connection_status_label:
                            label_widget.setText(str(_("network_tab.status")) + ":")
                    # 处理布局类型的字段（如remote_address_layout）
                    elif field_item and field_item.layout():
                        field_layout = field_item.layout()
                        if field_layout == self.remote_address_layout:
                            label_widget.setText(str(_("network_tab.remote_address")) + ":")

        # 更新状态标签 - 直接根据当前状态更新，不依赖现有文本
        if hasattr(self.main_window, 'app_status_online') and self.main_window.app_status_online:
            self.connection_status_label.setText(str(_("network_tab.online")))
        else:
            self.connection_status_label.setText(self._offline_status_text())

        # 更新按钮文本
        self._update_start_button()
        self.refresh_osc_status()

        # 更新连接方式下拉框文本
        self.connection_mode_combo.setItemText(0, str(_("network_tab.mode_websocket")))
        self.connection_mode_combo.setItemText(1, str(_("network_tab.mode_bluetooth")))
        self.connection_mode_combo.setItemText(2, str(_("network_tab.mode_bluetooth_v2")))
        self.bluetooth_panel.update_ui_texts()
        self._update_mode_visibility()

        # 更新语言标签
        self.language_label.setText(str(_("main.settings.language")) + ":")
        self.minimize_to_tray_checkbox.setText(str(_("tray.minimize_to_tray")))

        # 更新复选框和按钮文本
        self.enable_remote_checkbox.setText(str(_("network_tab.enable_remote")))
        self.osc_auto_checkbox.setText(str(_("network_tab.osc_auto")))
        self.get_public_ip_button.setText(str(_("network_tab.get_public_ip")))
        self.remote_address_edit.setPlaceholderText(_("network_tab.please_enter_valid_ip"))
        if hasattr(self.remote_address_combo, 'lineEdit') and self.remote_address_combo.lineEdit() is not None:
            self.remote_address_combo.lineEdit().setPlaceholderText(_("network_tab.please_enter_valid_ip"))

    def on_remote_enabled_changed(self, state):
        """处理开启异地复选框状态变化"""
        is_enabled = bool(state)
        self.on_remote_address_changed(self.remote_address_edit.text())
        # 保存设置
        self.main_window.settings['enable_remote'] = is_enabled
        self.save_network_settings()

    def _fetch_public_ipv4_candidates(self):
        """强制走 IPv4 并发探测多个国内外接口，返回去重后的 [(ip, [source_names])] 列表。"""
        import socket
        import urllib3.util.connection as urllib3_cn

        def _query(item):
            label, url = item
            try:
                resp = requests.get(url, timeout=3)
                if resp.status_code == 200:
                    match = _IPV4_RE.search(resp.text or "")
                    if match:
                        candidate = match.group(0)
                        if self.validate_ip_address(candidate):
                            return label, candidate
            except Exception as exc:
                logger.debug(f"公网 IPv4 探测失败 ({label}): {exc}")
            return label, None

        results = []
        orig_gai_family = urllib3_cn.allowed_gai_family
        urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
        try:
            with ThreadPoolExecutor(max_workers=len(PUBLIC_IPV4_ENDPOINTS)) as pool:
                for label, ip in pool.map(_query, PUBLIC_IPV4_ENDPOINTS):
                    if ip:
                        results.append((label, ip))
        finally:
            urllib3_cn.allowed_gai_family = orig_gai_family

        grouped = {}
        for label, ip in results:
            grouped.setdefault(ip, []).append(label)
        return list(grouped.items())

    def _on_remote_combo_changed(self, text: str):
        """下拉选择或编辑公网 IPv4 时同步到 remote_address_edit（保持单一数据源）"""
        if self.remote_address_edit.text() != text:
            self.remote_address_edit.setText(text)

    def _apply_public_ip(self, ip: str):
        self._remote_combo_mode = False
        self.remote_address_combo.setVisible(False)
        self.remote_address_edit.setVisible(True)
        self.remote_address_edit.setText(ip)
        logger.info(f"已获取公网 IPv4: {ip}")
        self.save_network_settings()

    def _show_public_ip_picker(self, candidates):
        """检测到多个不同公网 IPv4 时，将输入框切换为纯 IP 下拉选择框。"""
        ips = [ip for ip, _sources in candidates]
        self.remote_address_combo.blockSignals(True)
        self.remote_address_combo.clear()
        for ip in ips:
            self.remote_address_combo.addItem(ip)
        self.remote_address_combo.setCurrentIndex(0)
        self.remote_address_combo.blockSignals(False)

        self._remote_combo_mode = True
        self.remote_address_edit.setVisible(False)
        self.remote_address_combo.setVisible(True)
        self.remote_address_edit.setText(ips[0])
        self.save_network_settings()

    def get_public_ip(self):
        """获取公网 IPv4 地址（单结果直接填入，多结果展开菜单选择）"""
        candidates = self._fetch_public_ipv4_candidates()
        if not candidates:
            error_msg = "获取公网 IPv4 失败：所有探测接口均不可用或未返回有效 IPv4"
            logger.error(error_msg)
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "错误", error_msg)
            return

        if len(candidates) == 1:
            self._apply_public_ip(candidates[0][0])
            return

        logger.info(f"检测到 {len(candidates)} 个公网 IPv4，展开选择菜单: {[ip for ip, _ in candidates]}")
        self._show_public_ip_picker(candidates)

    def validate_ip_address(self, ip_str: str) -> bool:
        """验证IP地址格式是否正确"""
        try:
            # 分割IP地址
            parts = ip_str.split('.')
            # 检查是否为4段
            if len(parts) != 4:
                return False
            # 检查每段是否为0-255的整数
            for part in parts:
                if not part.isdigit():
                    return False
                num = int(part)
                if num < 0 or num > 255:
                    return False
            return True
        except (AttributeError, TypeError):
            return False

    def on_remote_address_changed(self, text: str):
        """处理远程地址输入变化"""
        enable_remote = self.enable_remote_checkbox.isChecked()
        
        # 当启用远程连接时才进行验证
        if enable_remote and text:
            is_valid = self.validate_ip_address(text)
            # IP地址格式无效时显示红色边框
            if not is_valid:
                err_style = """
                    QLineEdit, QComboBox {
                        border: 1px solid red;
                        padding: 2px;
                    }
                """
                self.remote_address_edit.setStyleSheet(err_style)
                self.remote_address_combo.setStyleSheet(err_style)
            else:
                # IP地址格式有效时恢复正常边框
                self.remote_address_edit.setStyleSheet("")
                self.remote_address_combo.setStyleSheet("")
                # 保存设置
                self.save_network_settings()
        else:
            # 未启用远程连接或地址为空时恢复正常状态
            self.remote_address_edit.setStyleSheet("")
            self.remote_address_combo.setStyleSheet("")
        self._update_start_button()
