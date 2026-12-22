"""
global_hotkey.py - Windows 全局快捷键（用于急停）

通过 Win32 RegisterHotKey 注册系统级快捷键，即使程序窗口不在前台（例如正在 VRChat 中）
也能触发。非 Windows 平台或注册失败时 register() 返回 False，由调用方回退到窗口内快捷键。
"""
import ctypes
import logging
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

logger = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIERS = {
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "ALT": MOD_ALT,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
    "META": MOD_WIN,
}

_NAMED_KEYS = {
    "SPACE": 0x20,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "PAUSE": 0x13,
    "BREAK": 0x13,
    "SCROLLLOCK": 0x91,
    "INSERT": 0x2D,
    "INS": 0x2D,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PAGEDOWN": 0x22,
    "PGDOWN": 0x22,
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
}


def parse_hotkey(text):
    """
    把 "Ctrl+Alt+F12" 这样的文本解析为 (modifiers, virtual_key)。
    必须且只能包含一个非修饰键；无法解析时返回 None。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    modifiers = 0
    key = None
    for raw in text.split("+"):
        part = raw.strip().upper()
        if not part:
            return None
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
            continue
        if key is not None:
            return None  # 多个非修饰键
        if part in _NAMED_KEYS:
            key = _NAMED_KEYS[part]
        elif len(part) == 1 and (part.isascii() and part.isalnum()):
            key = ord(part)
        elif part.startswith("F") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            key = 0x70 + int(part[1:]) - 1
        else:
            return None
    if key is None:
        return None
    return modifiers, key


class _HotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, hotkey_id, callback):
        super().__init__()
        self._hotkey_id = hotkey_id
        self._callback = callback

    def nativeEventFilter(self, event_type, message):
        try:
            if bytes(event_type) == b"windows_generic_MSG":
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                    self._callback()
                    return True, 0
        except Exception as e:  # noqa: BLE001 - 过滤器内绝不能抛异常
            logger.debug(f"全局快捷键事件处理失败: {e}")
        return False, 0


class GlobalHotkey(QObject):
    """单个系统级快捷键，按下时发出 triggered 信号"""

    triggered = Signal()

    def __init__(self, hotkey_id=0x4447, parent=None):
        super().__init__(parent)
        self._hotkey_id = hotkey_id
        self._registered = False
        self._filter = None

    @property
    def is_registered(self):
        return self._registered

    def register(self, text):
        """注册快捷键，成功返回 True。重复调用会先注销旧的快捷键。"""
        self.unregister()
        if sys.platform != "win32":
            logger.info("当前平台不支持全局快捷键")
            return False
        parsed = parse_hotkey(text)
        if parsed is None:
            logger.error(f"无法解析快捷键: {text!r}")
            return False
        modifiers, key = parsed
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, self._hotkey_id, modifiers | MOD_NOREPEAT, key):
            logger.warning(f"注册全局快捷键 {text} 失败（可能已被其他程序占用）")
            return False
        app = QCoreApplication.instance()
        if app is None:
            user32.UnregisterHotKey(None, self._hotkey_id)
            return False
        self._filter = _HotkeyEventFilter(self._hotkey_id, self.triggered.emit)
        app.installNativeEventFilter(self._filter)
        self._registered = True
        logger.info(f"已注册全局急停快捷键: {text}")
        return True

    def unregister(self):
        if self._filter is not None:
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._filter)
            self._filter = None
        if self._registered:
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self._hotkey_id)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"注销全局快捷键失败: {e}")
            self._registered = False
