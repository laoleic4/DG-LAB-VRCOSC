"""蓝牙直连面板：扫描 / 连接 / 断开 DG-LAB V3 脉冲主机。

只负责设备发现与连接，不涉及 OSC、控制器等业务逻辑；
连接成功后把客户端对象交给 NetworkConfigTab 继续创建控制器。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from i18n import translate as _
from dglab_bluetooth import BluetoothUnavailableError, bleak_available

logger = logging.getLogger(__name__)


def _device_label(device) -> str:
    return f"{device['name']} ({device['address']})  RSSI {device['rssi']}"


class BluetoothPanel(QGroupBox):
    """蓝牙设备发现与连接面板"""

    def __init__(self, main_window, client_factory: Callable[[], "object"]) -> None:
        super().__init__(str(_("bluetooth.title")))
        self.main_window = main_window
        self._client_factory = client_factory
        self._client = None
        self._devices: List[dict] = []
        self._task: Optional[asyncio.Task] = None

        # 外部回调（由 NetworkConfigTab 设置）
        self.on_client_ready: Optional[Callable[[object], Awaitable[None]]] = None
        self.on_client_lost: Optional[Callable[[], Awaitable[None]]] = None

        layout = QVBoxLayout()

        device_row = QHBoxLayout()
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(260)
        device_row.addWidget(self.device_combo, 1)

        self.scan_button = QPushButton(str(_("bluetooth.scan")))
        self.scan_button.clicked.connect(self.scan_devices)
        device_row.addWidget(self.scan_button)
        layout.addLayout(device_row)

        action_row = QHBoxLayout()
        self.connect_button = QPushButton(str(_("bluetooth.connect")))
        self.connect_button.setStyleSheet("background-color: green; color: white;")
        self.connect_button.clicked.connect(self.connect_device)
        action_row.addWidget(self.connect_button)

        self.disconnect_button = QPushButton(str(_("bluetooth.disconnect")))
        self.disconnect_button.setEnabled(False)
        self.disconnect_button.clicked.connect(self.disconnect_device)
        action_row.addWidget(self.disconnect_button)
        action_row.addStretch()
        layout.addLayout(action_row)

        info_row = QHBoxLayout()
        self.status_label = QLabel(str(_("bluetooth.disconnected")))
        self.status_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.battery_label = QLabel(str(_("bluetooth.battery")) + ": --")
        info_row.addWidget(self.status_label, 1)
        info_row.addWidget(self.battery_label)
        layout.addLayout(info_row)

        # 强度软上限：V3 只能通过 BF 指令设置，界面上需要显式入口
        limit_row = QHBoxLayout()
        self.limit_a_spinbox = QSpinBox()
        self.limit_a_spinbox.setRange(0, 200)
        self.limit_b_spinbox = QSpinBox()
        self.limit_b_spinbox.setRange(0, 200)
        settings = getattr(main_window, 'settings', {}) or {}
        self.limit_a_spinbox.setValue(int(settings.get('bluetooth_limit_a', 200)))
        self.limit_b_spinbox.setValue(int(settings.get('bluetooth_limit_b', 200)))
        limit_row.addWidget(QLabel(str(_("bluetooth.limit_a"))))
        limit_row.addWidget(self.limit_a_spinbox)
        limit_row.addWidget(QLabel(str(_("bluetooth.limit_b"))))
        limit_row.addWidget(self.limit_b_spinbox)
        self.apply_limit_button = QPushButton(str(_("bluetooth.apply_limit")))
        self.apply_limit_button.clicked.connect(self.apply_limits)
        limit_row.addWidget(self.apply_limit_button)
        limit_row.addStretch()
        layout.addLayout(limit_row)

        self.hint_label = QLabel(str(_("bluetooth.hint")))
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: gray;")
        layout.addWidget(self.hint_label)

        self.setLayout(layout)
        self._refresh_buttons()

        if not bleak_available():
            self.hint_label.setText(str(_("bluetooth.missing_dependency")))
            self.hint_label.setStyleSheet("color: #c0392b;")
            self.scan_button.setEnabled(False)
            self.connect_button.setEnabled(False)

    # ============ 状态 ============

    @property
    def client(self):
        return self._client

    def is_busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def _refresh_buttons(self) -> None:
        busy = self.is_busy()
        connected = self._client is not None and getattr(self._client, 'is_connected', False)
        self.scan_button.setEnabled(not busy and not connected)
        self.device_combo.setEnabled(not busy and not connected)
        self.connect_button.setEnabled(not busy and not connected)
        self.disconnect_button.setEnabled(not busy and connected)
        self.apply_limit_button.setEnabled(not busy and connected)
    def _set_status(self, text: str, ok: Optional[bool] = None) -> None:
        self.status_label.setText(text)
        if ok is None:
            self.status_label.setStyleSheet("")
        elif ok:
            self.status_label.setStyleSheet("color: green;")
        else:
            self.status_label.setStyleSheet("color: red;")

    def update_battery(self, level: int) -> None:
        self.battery_label.setText(f"{_('bluetooth.battery')}: {level}%")

    # ============ 扫描 ============

    def scan_devices(self) -> None:
        """在事件循环中启动一次异步扫描"""
        if self.is_busy():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._set_status(str(_("bluetooth.no_loop")), ok=False)
            return
        self._task = loop.create_task(self._scan_task())
        self._task.add_done_callback(self._task_done)
        self._set_status(str(_("bluetooth.scanning")))
        self._refresh_buttons()

    async def _scan_task(self) -> None:
        client = self._ensure_client()
        try:
            devices = await client.scan(5.0)
        except BluetoothUnavailableError as exc:
            logger.error(f"蓝牙依赖缺失: {exc}")
            self._set_status(str(_("bluetooth.missing_dependency")), ok=False)
            self.scan_button.setEnabled(False)
            self.connect_button.setEnabled(False)
            return
        except Exception as exc:  # noqa: BLE001 - 蓝牙栈异常种类多
            logger.error(f"蓝牙扫描失败: {exc}")
            self._set_status(str(_("bluetooth.scan_failed")).format(error=exc), ok=False)
            return
        self._devices = list(devices)
        self.device_combo.clear()
        for device in self._devices:
            self.device_combo.addItem(_device_label(device))
        if devices:
            self._set_status(str(_("bluetooth.found")).format(count=len(devices)), ok=True)
        else:
            self._set_status(str(_("bluetooth.none_found")), ok=False)

    # ============ 连接 / 断开 ============

    def connect_device(self) -> None:
        if self.is_busy():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._set_status(str(_("bluetooth.no_loop")), ok=False)
            return
        self._task = loop.create_task(self._connect_task())
        self._task.add_done_callback(self._task_done)
        self._set_status(str(_("bluetooth.connecting")))
        self._refresh_buttons()

    async def _connect_task(self) -> None:
        client = self._ensure_client()
        index = self.device_combo.currentIndex()
        device = self._devices[index] if 0 <= index < len(self._devices) else None
        try:
            ok = await client.connect(device)
        except BluetoothUnavailableError:
            self._set_status(str(_("bluetooth.missing_dependency")), ok=False)
            return
        except Exception as exc:  # noqa: BLE001 - 蓝牙栈异常种类多
            logger.error(f"蓝牙连接失败: {exc}")
            self._set_status(str(_("bluetooth.connect_failed")).format(error=exc), ok=False)
            return

        if not ok:
            self._set_status(str(_("bluetooth.connect_failed")).format(error=''), ok=False)
            return

        self._set_status(str(_("bluetooth.connected")), ok=True)
        if isinstance(device, dict):
            self.main_window.settings['bluetooth_address'] = device['address']
            self.main_window.settings['bluetooth_name'] = device['name']
        if self.on_client_ready:
            await self.on_client_ready(client)

    def disconnect_device(self) -> None:
        if self.is_busy():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._set_status(str(_("bluetooth.no_loop")), ok=False)
            return
        self._task = loop.create_task(self._disconnect_task())
        self._task.add_done_callback(self._task_done)
        self._refresh_buttons()

    async def _disconnect_task(self) -> None:
        client = self._client
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as exc:  # noqa: BLE001
            logger.error(f"蓝牙断开失败: {exc}")
        self._set_status(str(_("bluetooth.disconnected")), ok=False)
        self.battery_label.setText(f"{_('bluetooth.battery')}: --")
        if self.on_client_lost:
            await self.on_client_lost()

    # ============ 强度软上限 ============

    def apply_limits(self) -> None:
        """把界面上的强度上限通过 BF 指令写进设备"""
        if self._client is None or not getattr(self._client, 'is_connected', False):
            self._set_status(str(_("bluetooth.limit_need_connection")), ok=False)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._set_status(str(_("bluetooth.no_loop")), ok=False)
            return
        self._task = loop.create_task(self._apply_limits_task())
        self._task.add_done_callback(self._task_done)
        self._refresh_buttons()

    async def _apply_limits_task(self) -> None:
        a_limit = self.limit_a_spinbox.value()
        b_limit = self.limit_b_spinbox.value()
        self._client.set_limits(a_limit, b_limit)
        try:
            ok = await self._client.apply_device_params()
        except Exception as exc:  # noqa: BLE001
            logger.error(f"设置强度上限失败: {exc}")
            self._set_status(str(_("bluetooth.limit_failed")).format(error=exc), ok=False)
            return

        if not ok:
            self._set_status(str(_("bluetooth.limit_failed")).format(error=''), ok=False)
            return

        settings = getattr(self.main_window, 'settings', None)
        if settings is not None:
            settings['bluetooth_limit_a'] = a_limit
            settings['bluetooth_limit_b'] = b_limit
            from config import save_settings
            save_settings(settings)
        self._set_status(str(_("bluetooth.limit_applied")).format(a=a_limit, b=b_limit), ok=True)

    # ============ 内部 ============

    def _ensure_client(self):
        if self._client is None:
            self._client = self._client_factory()
            self._client.set_connected_callback(self._on_connected)
            self._client.set_disconnected_callback(self._on_disconnected)
        return self._client

    def ensure_client(self):
        """供 NetworkConfigTab 复用同一个客户端实例"""
        return self._ensure_client()

    async def _on_connected(self) -> None:
        self._set_status(str(_("bluetooth.connected")), ok=True)
        self._refresh_buttons()

    async def _on_disconnected(self) -> None:
        self._set_status(str(_("bluetooth.disconnected")), ok=False)
        self._refresh_buttons()

    def _task_done(self, task) -> None:
        if task is self._task:
            self._task = None
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.error(f"蓝牙任务异常: {exc}")
        self._refresh_buttons()

    def update_ui_texts(self) -> None:
        self.setTitle(str(_("bluetooth.title")))
        self.scan_button.setText(str(_("bluetooth.scan")))
        self.connect_button.setText(str(_("bluetooth.connect")))
        self.disconnect_button.setText(str(_("bluetooth.disconnect")))
        self.apply_limit_button.setText(str(_("bluetooth.apply_limit")))
        if not bleak_available():
            self.hint_label.setText(str(_("bluetooth.missing_dependency")))
        else:
            self.hint_label.setText(str(_("bluetooth.hint")))
        battery = getattr(self._client, 'battery_level', 0) if self._client else 0
        self.battery_label.setText(
            f"{_('bluetooth.battery')}: {battery}%" if battery else f"{_('bluetooth.battery')}: --"
        )
