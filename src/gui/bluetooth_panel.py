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
    QCheckBox,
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

LOW_BATTERY_THRESHOLD = 20
AUTO_RECONNECT_INTERVAL = 5.0


def _device_label(device) -> str:
    if 'rssi' in device and device['rssi'] is not None:
        return f"{device['name']} ({device['address']})  RSSI {device['rssi']}"
    return f"{device['name']} ({device['address']})"


class BluetoothPanel(QGroupBox):
    """蓝牙设备发现与连接面板"""

    def __init__(self, main_window, client_factory: Callable[[], "object"]) -> None:
        super().__init__(str(_("bluetooth.title")))
        self.main_window = main_window
        self._client_factory = client_factory
        self._client = None
        self._devices: List[dict] = []
        self._task: Optional[asyncio.Task] = None
        self._reconnect_task: Optional[asyncio.Task] = None
        self._manual_disconnect = False
        self._low_battery_warned = False
        self._protocol_version: str = 'v3'

        # 外部回调（由 NetworkConfigTab 设置）
        self.on_client_ready: Optional[Callable[[object], Awaitable[None]]] = None
        self.on_client_lost: Optional[Callable[[], Awaitable[None]]] = None

        layout = QVBoxLayout()

        device_row = QHBoxLayout()
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(180)
        device_row.addWidget(self.device_combo, 1)

        self.scan_button = QPushButton(str(_("bluetooth.scan")))
        self.scan_button.clicked.connect(self.scan_devices)
        device_row.addWidget(self.scan_button)
        layout.addLayout(device_row)

        action_row = QHBoxLayout()
        self.connect_button = QPushButton(str(_("bluetooth.connect")))
        self.connect_button.setStyleSheet(
            "QPushButton { background-color: green; color: white; }"
            "QPushButton:disabled { background-color: #cccccc; color: #666666; }"
        )
        self.connect_button.clicked.connect(self.connect_device)
        action_row.addWidget(self.connect_button, 1)

        self.disconnect_button = QPushButton(str(_("bluetooth.disconnect")))
        self.disconnect_button.setEnabled(False)
        self.disconnect_button.clicked.connect(self.disconnect_device)
        action_row.addWidget(self.disconnect_button, 1)
        layout.addLayout(action_row)

        auto_row = QHBoxLayout()
        self.auto_reconnect_checkbox = QCheckBox(str(_("bluetooth.auto_reconnect")))
        settings = getattr(main_window, 'settings', {}) or {}
        self.auto_reconnect_checkbox.setChecked(bool(settings.get('bluetooth_auto_reconnect', True)))
        self.auto_reconnect_checkbox.toggled.connect(self._on_auto_reconnect_toggled)
        auto_row.addWidget(self.auto_reconnect_checkbox)

        self.auto_connect_checkbox = QCheckBox(str(_("bluetooth.auto_connect")))
        self.auto_connect_checkbox.setChecked(bool(settings.get('bluetooth_auto_connect', False)))
        self.auto_connect_checkbox.toggled.connect(self._on_auto_connect_toggled)
        auto_row.addWidget(self.auto_connect_checkbox)
        auto_row.addStretch()
        layout.addLayout(auto_row)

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
        self.limit_a_label = QLabel(str(_("bluetooth.limit_a")))
        self.limit_b_label = QLabel(str(_("bluetooth.limit_b")))
        limit_row.addWidget(self.limit_a_label)
        limit_row.addWidget(self.limit_a_spinbox)
        limit_row.addWidget(self.limit_b_label)
        limit_row.addWidget(self.limit_b_spinbox)
        self.apply_limit_button = QPushButton(str(_("bluetooth.apply_limit")))
        self.apply_limit_button.clicked.connect(self.apply_limits)
        limit_row.addWidget(self.apply_limit_button)
        limit_row.addStretch()
        layout.addLayout(limit_row)

        # V3 BF 频率平衡 & 强度平衡（0-255，默认 100）
        balance_row = QHBoxLayout()
        self.freq_balance_label = QLabel(str(_("bluetooth.freq_balance")))
        self.freq_balance_spinbox = QSpinBox()
        self.freq_balance_spinbox.setRange(0, 255)
        self.freq_balance_spinbox.setValue(int(settings.get('bluetooth_freq_balance', 100)))
        self.strength_balance_label = QLabel(str(_("bluetooth.strength_balance")))
        self.strength_balance_spinbox = QSpinBox()
        self.strength_balance_spinbox.setRange(0, 255)
        self.strength_balance_spinbox.setValue(int(settings.get('bluetooth_strength_balance', 100)))
        balance_row.addWidget(self.freq_balance_label)
        balance_row.addWidget(self.freq_balance_spinbox)
        balance_row.addWidget(self.strength_balance_label)
        balance_row.addWidget(self.strength_balance_spinbox)
        balance_row.addStretch()
        layout.addLayout(balance_row)

        self.hint_label = QLabel(str(_("bluetooth.hint")))
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: gray;")
        layout.addWidget(self.hint_label)
        layout.addStretch()

        self.setLayout(layout)
        self._restore_last_device(settings)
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

    def set_protocol_version(self, version: str) -> None:
        """切换蓝牙协议版本（'v3' 或 'v2'），未连接时重置缓存客户端并刷新对应记忆设备与可见控件"""
        version = 'v2' if version == 'v2' else 'v3'
        changed = version != self._protocol_version
        self._protocol_version = version

        is_v2 = version == 'v2'
        for w in (
            self.freq_balance_label,
            self.freq_balance_spinbox,
            self.strength_balance_label,
            self.strength_balance_spinbox,
        ):
            w.setVisible(not is_v2)

        if changed:
            if self._client is not None and not getattr(self._client, 'is_connected', False):
                self._client = None
            self._devices = []
            self.device_combo.clear()
            settings = getattr(self.main_window, 'settings', {}) or {}
            self._restore_last_device(settings)
            self._set_status(str(_("bluetooth.disconnected")))

        self.update_ui_texts()

    def _device_setting_keys(self) -> tuple[str, str, str]:
        if self._protocol_version == 'v2':
            return ('bluetooth_v2_address', 'bluetooth_v2_name', 'D-LAB ESTIM01')
        return ('bluetooth_address', 'bluetooth_name', 'DG-LAB V3')

    def _restore_last_device(self, settings: dict) -> None:
        """启动时预填上次连接的蓝牙设备，方便直接点击连接"""
        addr_key, name_key, default_name = self._device_setting_keys()
        address = settings.get(addr_key)
        if not address:
            return
        name = settings.get(name_key) or default_name
        device = {'name': name, 'address': address}
        self._devices = [device]
        self.device_combo.addItem(_device_label(device))

    def _on_auto_reconnect_toggled(self, checked: bool) -> None:
        settings = getattr(self.main_window, 'settings', None)
        if settings is not None:
            settings['bluetooth_auto_reconnect'] = bool(checked)
            from config import save_settings
            save_settings(settings)
        if not checked:
            self._cancel_reconnect()

    def _on_auto_connect_toggled(self, checked: bool) -> None:
        settings = getattr(self.main_window, 'settings', None)
        if settings is not None:
            settings['bluetooth_auto_connect'] = bool(checked)
            from config import save_settings
            save_settings(settings)

    def _cancel_reconnect(self) -> None:
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = None

    def update_battery(self, level: int) -> None:
        if 0 < level <= LOW_BATTERY_THRESHOLD:
            self.battery_label.setText(f"{_('bluetooth.battery')}: {level}% ({_('bluetooth.low_battery')})")
            self.battery_label.setStyleSheet("color: #c0392b; font-weight: bold;")
            if not self._low_battery_warned:
                self._low_battery_warned = True
                logger.warning(f"蓝牙设备电量低: {level}%，请及时充电")
        else:
            self.battery_label.setText(f"{_('bluetooth.battery')}: {level}%")
            self.battery_label.setStyleSheet("")
            self._low_battery_warned = False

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
        scan_key = "bluetooth.scanning_v2" if self._protocol_version == 'v2' else "bluetooth.scanning"
        self._set_status(str(_(scan_key)))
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
        self._manual_disconnect = False
        self._cancel_reconnect()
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
        connected_device = device if isinstance(device, dict) else getattr(client, 'device', None)
        if isinstance(connected_device, dict) and connected_device.get('address'):
            # 未先扫描直接点连接时，把自动发现并连上的设备同步回下拉框，避免界面空白
            if not any(d.get('address') == connected_device['address'] for d in self._devices):
                self._devices.append(connected_device)
                self.device_combo.addItem(_device_label(connected_device))
                self.device_combo.setCurrentIndex(len(self._devices) - 1)
            settings = getattr(self.main_window, 'settings', None)
            if settings is not None:
                addr_key, name_key, default_name = self._device_setting_keys()
                settings[addr_key] = connected_device['address']
                settings[name_key] = connected_device.get('name') or default_name
                from config import save_settings
                save_settings(settings)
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
        self._manual_disconnect = True
        self._cancel_reconnect()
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
        self.battery_label.setStyleSheet("")
        self._low_battery_warned = False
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
        freq_balance = self.freq_balance_spinbox.value()
        strength_balance = self.strength_balance_spinbox.value()
        self._client.set_limits(a_limit, b_limit)
        if hasattr(self._client, 'set_balances'):
            self._client.set_balances(freq_balance, strength_balance)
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
            settings['bluetooth_freq_balance'] = freq_balance
            settings['bluetooth_strength_balance'] = strength_balance
            from config import save_settings
            save_settings(settings)
        self._set_status(str(_("bluetooth.limit_applied")).format(a=a_limit, b=b_limit), ok=True)

    # ============ 内部 ============

    def _ensure_client(self):
        if self._client is None:
            self._client = self._client_factory()
            self._client.set_connected_callback(self._on_connected)
            self._client.set_disconnected_callback(self._on_disconnected)
            if hasattr(self._client, 'set_battery_callback'):
                self._client.set_battery_callback(self._on_battery)
        return self._client

    async def _on_battery(self, level: int) -> None:
        self.update_battery(level)

    def ensure_client(self):
        """供 NetworkConfigTab 复用同一个客户端实例"""
        return self._ensure_client()

    async def _on_connected(self) -> None:
        self._cancel_reconnect()
        self._set_status(str(_("bluetooth.connected")), ok=True)
        self._refresh_buttons()

    async def _on_disconnected(self) -> None:
        self._set_status(str(_("bluetooth.disconnected")), ok=False)
        self.battery_label.setText(f"{_('bluetooth.battery')}: --")
        self.battery_label.setStyleSheet("")
        self._low_battery_warned = False
        self._refresh_buttons()
        if not self._manual_disconnect and self.auto_reconnect_checkbox.isChecked():
            self._start_auto_reconnect()

    def _start_auto_reconnect(self) -> None:
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reconnect_task = loop.create_task(self._auto_reconnect_loop())

    async def _auto_reconnect_loop(self) -> None:
        """意外断线后按间隔尝试重连上次设备"""
        settings = getattr(self.main_window, 'settings', {}) or {}
        addr_key, name_key, default_name = self._device_setting_keys()
        address = settings.get(addr_key)
        device = {'name': settings.get(name_key) or default_name, 'address': address} if address else None
        try:
            while not self._manual_disconnect and self.auto_reconnect_checkbox.isChecked():
                client = self._client
                if client is None or getattr(client, 'is_connected', False):
                    return
                self._set_status(str(_("bluetooth.reconnecting")))
                await asyncio.sleep(AUTO_RECONNECT_INTERVAL)
                if self._manual_disconnect or not self.auto_reconnect_checkbox.isChecked():
                    return
                if getattr(client, 'is_connected', False):
                    return
                try:
                    ok = await client.connect(device)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"蓝牙自动重连失败: {exc}")
                    continue
                if ok:
                    logger.info("蓝牙自动重连成功")
                    self._set_status(str(_("bluetooth.connected")), ok=True)
                    self._refresh_buttons()
                    if self.on_client_ready:
                        await self.on_client_ready(client)
                    return
        except asyncio.CancelledError:
            return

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
        is_v2 = self._protocol_version == 'v2'
        self.setTitle(str(_("bluetooth.title_v2" if is_v2 else "bluetooth.title")))
        self.scan_button.setText(str(_("bluetooth.scan")))
        self.connect_button.setText(str(_("bluetooth.connect")))
        self.disconnect_button.setText(str(_("bluetooth.disconnect")))
        self.auto_reconnect_checkbox.setText(str(_("bluetooth.auto_reconnect")))
        self.auto_connect_checkbox.setText(str(_("bluetooth.auto_connect")))
        self.limit_a_label.setText(str(_("bluetooth.limit_a")))
        self.limit_b_label.setText(str(_("bluetooth.limit_b")))
        self.freq_balance_label.setText(str(_("bluetooth.freq_balance")))
        self.strength_balance_label.setText(str(_("bluetooth.strength_balance")))
        self.apply_limit_button.setText(str(_("bluetooth.apply_limit")))
        if not bleak_available():
            self.hint_label.setText(str(_("bluetooth.missing_dependency")))
        else:
            self.hint_label.setText(str(_("bluetooth.hint_v2" if is_v2 else "bluetooth.hint")))
        battery = getattr(self._client, 'battery_level', 0) if self._client else 0
        self.battery_label.setText(
            f"{_('bluetooth.battery')}: {battery}%" if battery else f"{_('bluetooth.battery')}: --"
        )
