import sys
import asyncio
import os
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QTabWidget, QMessageBox, QPushButton,
    QSystemTrayIcon, QMenu,
)
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtCore import Qt
from qasync import QEventLoop
import logging
import version

from config import load_settings, DEFAULT_SETTINGS
from global_hotkey import GlobalHotkey
from logger_config import setup_logging
from i18n import set_language, translate as _, language_signals
from update_handler import UpdateHandler, UpdateDialog
# Import the GUI modules
from gui.network_config_tab import NetworkConfigTab
from gui.controller_settings_tab import ControllerSettingsTab
from gui.pulse_editor_tab import PulseEditorTab
from gui.recording_tab import RecordingTab
from gui.game_integration_tab import GameIntegrationTab
from gui.ton_damage_system_tab import TonDamageSystemTab
from gui.rushdown_tab import RushdownTab
from gui.ecliptica_tab import EclipticaTab
from gui.cheese_shocking_tab import CheeseShockingTab
from gui.log_viewer_tab import LogViewerTab
from gui.osc_parameters import OSCParametersTab
from gui.sps_config_tab import SPSConfigTab
from gui.about_tab import AboutTab

#软件版本
software_version = version.VERSION

setup_logging()
# Configure the logger
logger = logging.getLogger(__name__)

def resource_path(relative_path):
    """ 获取资源的绝对路径，确保开发和打包后都能正常使用。 """
    if hasattr(sys, '_MEIPASS'):  # PyInstaller 打包后的路径
        return os.path.join(sys._MEIPASS, relative_path)
    # 对于开发环境下，从 src 跳到项目根目录，再进入 docs/images
    return os.path.join(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')), relative_path)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        
        # Load settings from file or use defaults
        self.settings = load_settings()
        
        # 设置语言
        if 'language' in self.settings:
            set_language(self.settings['language'])
            
        self.setWindowTitle(_("main.title") + " · WS C / DG-LAB SDK")
        self.setGeometry(300, 300, 900, 470)

        # 设置窗口图标
        self.setWindowIcon(QIcon(resource_path('docs/images/fish-cake.ico')))

        # 初始化更新处理器
        self.update_handler = UpdateHandler(
            current_version = software_version,  
            config = self.settings
        )

        # Set initial controller to None
        self.controller = None
        self.app_status_online = False
        # 急停锁定状态保存在主窗口，设备重连、控制器重建后依然生效
        self.emergency_latched = False
        self._controller_signal_connections = []
        self._force_quit = False
        self._tray_hint_shown = False
        self.tray_icon = None

        # Create the tab widget
        self.tab_widget = QTabWidget()
        self.setCentralWidget(self.tab_widget)

        # Create tabs and pass reference to MainWindow
        self.network_config_tab = NetworkConfigTab(self)
        self.controller_settings_tab = ControllerSettingsTab(self)
        self.pulse_editor_tab = PulseEditorTab(self)
        self.recording_tab = RecordingTab(self)
        self.ton_damage_system_tab = TonDamageSystemTab(self)
        self.rushdown_tab = RushdownTab(self)
        self.ecliptica_tab = EclipticaTab(self)
        self.cheese_shocking_tab = CheeseShockingTab(self)
        self.game_integration_tab = GameIntegrationTab(
            self.ton_damage_system_tab,
            self.rushdown_tab,
            self.ecliptica_tab,
            self.cheese_shocking_tab,
        )
        self.log_viewer_tab = LogViewerTab(self)
        self.osc_parameters_tab = OSCParametersTab(self)
        self.sps_config_tab = SPSConfigTab(self)
        self.about_tab = AboutTab(self)

        # 波形编辑器变更同步刷新控制器设置页下拉框
        self.pulse_editor_tab.pulses_changed.connect(self.controller_settings_tab.refresh_pulse_lists)

        # Add tabs to the tab widget
        self.tab_widget.addTab(self.network_config_tab, _("main.tabs.network"))
        self.tab_widget.addTab(self.controller_settings_tab, _("main.tabs.controller"))
        self.tab_widget.addTab(self.pulse_editor_tab, _("main.tabs.pulse_editor"))
        self.tab_widget.addTab(self.recording_tab, _("main.tabs.recording"))
        self.tab_widget.addTab(self.osc_parameters_tab, _("main.tabs.osc"))
        self.tab_widget.addTab(self.sps_config_tab, _("main.tabs.sps"))
        self.tab_widget.addTab(self.game_integration_tab, _("main.tabs.game_integration"))
        self.tab_widget.addTab(self.log_viewer_tab, _("main.tabs.log"))
        self.tab_widget.addTab(self.about_tab, _('about_tab.title'))

        # 急停按钮（放在选项卡栏右上角，任何页面都可见，且不受连接状态禁用）
        self.emergency_hotkey_text = str(self.settings.get('emergency_hotkey') or DEFAULT_SETTINGS['emergency_hotkey'])
        self.emergency_button = QPushButton()
        self.emergency_button.setCursor(Qt.PointingHandCursor)
        self.emergency_button.clicked.connect(self.on_emergency_button_clicked)
        self.tab_widget.setCornerWidget(self.emergency_button, Qt.TopRightCorner)
        self.setup_emergency_hotkey()
        self.setup_system_tray()
        self.refresh_emergency_ui()

        # Setup logging to the log viewer
        self.app_setup_logging()
        
        # 监听语言变更信号
        language_signals.language_changed.connect(self.update_ui_language)

    def app_setup_logging(self):
        """设置日志系统输出到 QTextEdit 和控制台"""
        logger = logging.getLogger()
        logger.setLevel(logging.INFO)

        # 创建 QTextEditHandler 并添加到日志系统中
        self.log_handler = self.log_viewer_tab.log_handler
        logger.addHandler(self.log_handler)

        # 限制日志框中的最大行数（由 QTextDocument 自动丢弃旧行，避免每次文本变化都遍历删除）
        log_edit = self.log_viewer_tab.log_text_edit
        log_edit.document().setMaximumBlockCount(500)
        log_edit.textChanged.connect(self._scroll_log_to_end)

    def _scroll_log_to_end(self):
        """保持显示最新日志"""
        scrollbar = self.log_viewer_tab.log_text_edit.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    # ==================== 急停 ====================

    def setup_emergency_hotkey(self):
        """注册全局急停快捷键；失败时退回到窗口内快捷键"""
        self.emergency_hotkey = GlobalHotkey(parent=self)
        self.emergency_hotkey.triggered.connect(lambda: self.trigger_emergency_stop("hotkey"))
        self.emergency_hotkey_global = self.emergency_hotkey.register(self.emergency_hotkey_text)
        if not self.emergency_hotkey_global:
            sequence = QKeySequence(self.emergency_hotkey_text)
            if not sequence.isEmpty():
                self.emergency_shortcut = QShortcut(sequence, self)
                self.emergency_shortcut.setContext(Qt.ApplicationShortcut)
                self.emergency_shortcut.activated.connect(lambda: self.trigger_emergency_stop("shortcut"))
                logger.warning(f"全局快捷键不可用，急停快捷键 {self.emergency_hotkey_text} 仅在程序窗口内有效")

    def trigger_emergency_stop(self, source="button"):
        """触发急停：归零并锁定输出，重复触发会再次发送归零指令"""
        self.emergency_latched = True
        self.ton_damage_system_tab.on_emergency_stop()
        self.rushdown_tab.on_emergency_stop()
        self.ecliptica_tab.on_emergency_stop()
        self.cheese_shocking_tab.on_emergency_stop()
        self.recording_tab.on_emergency_stop()
        if self.controller is not None:
            asyncio.ensure_future(self.controller.emergency_stop(source))
        else:
            logger.warning(f"急停已锁定（来源: {source}），当前未连接设备")
        self.refresh_emergency_ui()

    def release_emergency_stop(self):
        """解除急停锁定（强度保持为 0）"""
        self.emergency_latched = False
        if self.controller is not None:
            self.controller.release_emergency()
        else:
            logger.warning("已解除急停")
        self.refresh_emergency_ui()

    def on_emergency_button_clicked(self):
        if self.emergency_latched or (self.controller is not None and self.controller.emergency_active):
            self.release_emergency_stop()
        else:
            self.trigger_emergency_stop("button")

    def bind_controller_signals(self, controller):
        """订阅控制器的状态信号（控制器重建时自动解绑旧连接）"""
        for signal, slot in self._controller_signal_connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._controller_signal_connections.clear()
        signals = getattr(controller, 'signals', None)
        if signals is not None:
            signals.emergency_changed.connect(self.on_controller_emergency)
            self._controller_signal_connections.append((signals.emergency_changed, self.on_controller_emergency))

    def on_controller_emergency(self, active=True, reason="controller"):
        """控制器侧（如游戏内 OSC 参数）触发或解除急停后同步界面状态"""
        self.emergency_latched = bool(active)
        if self.emergency_latched:
            self.ton_damage_system_tab.on_emergency_stop()
            self.rushdown_tab.on_emergency_stop()
            self.ecliptica_tab.on_emergency_stop()
            self.cheese_shocking_tab.on_emergency_stop()
            self.recording_tab.on_emergency_stop()
        self.refresh_emergency_ui()

    def refresh_emergency_ui(self):
        if self.emergency_latched:
            self.emergency_button.setText(_("emergency.release"))
            self.emergency_button.setStyleSheet(
                "QPushButton { background-color: #f0ad4e; color: black; font-weight: bold; padding: 4px 12px; }")
        else:
            self.emergency_button.setText(f"{_('emergency.button')} ({self.emergency_hotkey_text})")
            self.emergency_button.setStyleSheet(
                "QPushButton { background-color: #d9534f; color: white; font-weight: bold; padding: 4px 12px; }")
        tip_key = "emergency.tooltip_global" if getattr(self, 'emergency_hotkey_global', False) else "emergency.tooltip_local"
        self.emergency_button.setToolTip(_(tip_key).format(hotkey=self.emergency_hotkey_text))
        self.refresh_tray_ui()

    # ==================== 系统托盘 ====================

    def setup_system_tray(self):
        """初始化系统托盘图标与右键快捷菜单（含急停/显示/退出）"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = None
            return
        self.tray_icon = QSystemTrayIcon(self.windowIcon(), self)
        self.tray_menu = QMenu(self)

        self.tray_status_action = self.tray_menu.addAction("")
        self.tray_status_action.setEnabled(False)
        self.tray_menu.addSeparator()

        self.tray_toggle_action = self.tray_menu.addAction("")
        self.tray_toggle_action.triggered.connect(self.toggle_window_visibility)

        self.tray_emergency_action = self.tray_menu.addAction("")
        self.tray_emergency_action.triggered.connect(self.on_emergency_button_clicked)

        self.tray_menu.addSeparator()

        self.tray_quit_action = self.tray_menu.addAction("")
        self.tray_quit_action.triggered.connect(self.quit_application)

        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()
        self.refresh_tray_ui()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.restore_from_tray()

    def restore_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.refresh_tray_ui()

    def toggle_window_visibility(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.restore_from_tray()
        self.refresh_tray_ui()

    def refresh_tray_ui(self):
        """同步更新托盘菜单文案、急停状态与悬停提示"""
        if getattr(self, 'tray_icon', None) is None:
            return
        if self.emergency_latched:
            status_text = _("tray.status_emergency")
            emergency_label = _("emergency.release")
        elif self.app_status_online:
            status_text = _("tray.status_online")
            emergency_label = f"{_('emergency.button')} ({self.emergency_hotkey_text})"
        else:
            status_text = _("tray.status_offline")
            emergency_label = f"{_('emergency.button')} ({self.emergency_hotkey_text})"

        battery = getattr(self.controller, 'battery_level', None) if self.controller is not None else None
        if battery is not None:
            status_text = f"{status_text} · {_('bluetooth.battery')}: {battery}%"

        self.tray_status_action.setText(status_text)
        self.tray_toggle_action.setText(
            _("tray.hide_window") if self.isVisible() else _("tray.show_window")
        )
        self.tray_emergency_action.setText(emergency_label)
        self.tray_quit_action.setText(_("tray.quit"))
        self.tray_icon.setToolTip(f"{_('main.title')}\n{status_text}")

    def quit_application(self):
        """从托盘菜单彻底退出程序"""
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event):
        minimize_to_tray = bool(self.settings.get('minimize_to_tray', True))
        if (
            not self._force_quit
            and minimize_to_tray
            and getattr(self, 'tray_icon', None) is not None
            and self.tray_icon.isVisible()
        ):
            event.ignore()
            self.hide()
            self.refresh_tray_ui()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray_icon.showMessage(
                    _("tray.minimized_title"),
                    _("tray.minimized_message"),
                    QSystemTrayIcon.Information,
                    3000,
                )
            return

        for tab in (
            self.controller_settings_tab,
            self.ton_damage_system_tab,
            self.rushdown_tab,
            self.ecliptica_tab,
            self.cheese_shocking_tab,
        ):
            timer = getattr(tab, '_persist_timer', None)
            if timer is not None and timer.isActive():
                timer.stop()
                tab.persist_settings()
        if hasattr(self, 'rushdown_tab'):
            self.rushdown_tab.stop_linkage()
        if hasattr(self, 'ecliptica_tab'):
            self.ecliptica_tab.stop_linkage()
        if hasattr(self, 'cheese_shocking_tab'):
            self.cheese_shocking_tab.stop_linkage()
        if hasattr(self, 'recording_tab'):
            self.recording_tab.on_emergency_stop()
        if getattr(self, 'emergency_hotkey', None) is not None:
            self.emergency_hotkey.unregister()
        if getattr(self, 'tray_icon', None) is not None:
            self.tray_icon.hide()
        super().closeEvent(event)

    def limit_log_lines(self, max_lines=500):
        """限制 QTextEdit 中的最大行数，保留颜色和格式，并保持显示最新日志"""
        self.log_viewer_tab.limit_log_lines(max_lines)

    def update_current_channel_display(self, channel_name):
        """Update current selected channel display."""
        self.controller_settings_tab.update_current_channel_display(channel_name)

    def get_osc_addresses(self):
        return self.osc_parameters_tab.get_addresses()
    

    async def auto_update_check(self):
        result = await self.update_handler.check_update(manual_check=False)
        if result and result["available"]:
            self.show_update_dialog(result["release_info"])

    async def check_update_manual(self):
        """手动检查更新的入口方法"""
        try:
            # 使用async with创建独立任务上下文
            async with asyncio.TaskGroup() as tg:
                task = tg.create_task(self.update_handler.check_update(manual_check=True))
                result = await task
        except ExceptionGroup as e:
            logger.error(f"更新检查异常: {e}")
            return

        if result:
            if result["available"]:
                logger.info("更新可用")
                self.show_update_dialog(result["release_info"])
                
            else:
                QMessageBox.information(self, _('about_tab.check_update'), result["message"])


    def show_update_dialog(self, release_info):
        # Keep qasync's event loop running while the dialog downloads an update.
        if getattr(self, 'update_dialog', None) and self.update_dialog.isVisible():
            self.update_dialog.raise_()
            return
        self.update_dialog = UpdateDialog(self, release_info)
        self.update_dialog.open()

    def save_settings(self):
        """保存配置到文件"""
        # 这里需要实现具体的保存逻辑，根据你的config.py实现
        # 示例：
        from config import save_settings
        save_settings(self.settings)


        
    def update_ui_language(self):
        """更新UI上的所有文本为当前语言"""
        # 更新窗口标题
        self.setWindowTitle(_("main.title") + " · WS C / DG-LAB SDK")
        
        # 更新选项卡标题
        self.tab_widget.setTabText(0, _("main.tabs.network"))
        self.tab_widget.setTabText(1, _("main.tabs.controller"))
        self.tab_widget.setTabText(2, _("main.tabs.pulse_editor"))
        self.tab_widget.setTabText(3, _("main.tabs.recording"))
        self.tab_widget.setTabText(4, _("main.tabs.osc"))
        self.tab_widget.setTabText(5, _("main.tabs.sps"))
        self.tab_widget.setTabText(6, _("main.tabs.game_integration"))
        self.tab_widget.setTabText(7, _("main.tabs.log"))
        self.tab_widget.setTabText(8, _('about_tab.title'))
        self.refresh_emergency_ui()
        
        # 通知各个选项卡更新其UI
        # 通过发送信号或调用各选项卡的更新方法来实现
        if hasattr(self.network_config_tab, 'update_ui_texts'):
            self.network_config_tab.update_ui_texts()
        if hasattr(self.controller_settings_tab, 'update_ui_texts'):
            self.controller_settings_tab.update_ui_texts()
        if hasattr(self.pulse_editor_tab, 'update_ui_texts'):
            self.pulse_editor_tab.update_ui_texts()
        if hasattr(self.recording_tab, 'update_ui_texts'):
            self.recording_tab.update_ui_texts()
        if hasattr(self.game_integration_tab, 'update_ui_texts'):
            self.game_integration_tab.update_ui_texts()
        if hasattr(self.log_viewer_tab, 'update_ui_texts'):
            self.log_viewer_tab.update_ui_texts()
        if hasattr(self.osc_parameters_tab, 'update_ui_texts'):
            self.osc_parameters_tab.update_ui_texts()
        if hasattr(self.sps_config_tab, 'update_ui_texts'):
            self.sps_config_tab.update_ui_texts()
        if hasattr(self.about_tab, 'update_ui_texts'):
            self.about_tab.update_ui_texts()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    window = MainWindow()
    window.show()
    logger.info("Application startup complete")

    # 在事件循环启动后安排自动更新检查与蓝牙自动连接
    async def start_startup_tasks():
        window.network_config_tab.auto_connect_bluetooth_on_startup()
        if window.settings.get('auto_update', False):
            await window.auto_update_check()
    loop.create_task(start_startup_tasks())

    with loop:
        loop.run_forever()
