# -*- coding: utf-8 -*-
"""全局热键：Win32 RegisterHotKey + Qt 原生事件过滤。

Qt 没有跨平台的全局热键，这里直接调系统 API：热键注册到主窗口的
HWND，WM_HOTKEY 消息由 QAbstractNativeEventFilter 截获后转成 Qt 信号，
所以窗口不在前台、甚至最小化到托盘时热键依然有效。

注册失败（被别的程序占用是最常见的原因）只返回 False，不抛异常。
"""

import ctypes
import time
from ctypes import wintypes

from PyQt5.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal

# 同一条 WM_HOTKEY 在 Qt 下可能被投递多次（实测收到过两条），
# 这里按 id 做时间窗去重，保证用户按一次只触发一次。
DUPLICATE_WINDOW_MS = 250

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

HOTKEY_ID_BASE = 0xA000   # 应用自定义热键 id 的起点
LAST_ERROR_ALREADY_REGISTERED = 1409

user32 = ctypes.windll.user32
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT,
                                  wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

MODIFIER_NAMES = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "cmd": MOD_WIN,
}

# 主键名 -> 虚拟键码。字母数字走 ord()，这里只收特殊键。
VK_NAMES = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}
for index in range(1, 13):
    VK_NAMES[f"f{index}"] = 0x6F + index


def parse_hotkey(text):
    """把 "Ctrl+Alt+S" 解析成 (modifiers, vk)，格式不对返回 None。"""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if len(parts) < 2:
        return None
    modifiers = 0
    for part in parts[:-1]:
        if part not in MODIFIER_NAMES:
            return None
        modifiers |= MODIFIER_NAMES[part]
    if not modifiers:
        return None

    key = parts[-1]
    if key in VK_NAMES:
        vk = VK_NAMES[key]
    elif len(key) == 1 and (key.isalpha() or key.isdigit()):
        vk = ord(key.upper())
    else:
        return None
    return modifiers | MOD_NOREPEAT, vk


class NativeEventFilter(QAbstractNativeEventFilter):
    """截获 WM_HOTKEY，转成管理器上的 Qt 信号。"""

    def __init__(self, manager):
        super().__init__()
        self.manager = manager

    def nativeEventFilter(self, event_type, message):
        # event_type 是 QByteArray，不能直接和 bytes 比，先转成 bytes
        kind = bytes(event_type)
        if kind in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                if msg.message == WM_HOTKEY:
                    self.manager.dispatch(int(msg.wParam))
            except Exception:
                pass
        return False, 0


class HotkeyManager(QObject):
    """热键管理器：register() 注册，pressed 信号带注册时给的 id。

    需要挂在一个已经有原生窗口的控件上 —— 传 NULL 注册到线程队列时
    Qt 收不到消息，所以必须拿真实 HWND。
    """

    pressed = pyqtSignal(int)

    def __init__(self, widget, parent=None):
        super().__init__(parent)
        self.widget = widget
        self.registered = {}      # id -> 热键文本
        self.last_fired = {}      # id -> 上次触发时间，用于去重
        self.next_id = HOTKEY_ID_BASE
        self.filter = NativeEventFilter(self)
        from PyQt5.QtWidgets import QApplication

        QApplication.instance().installNativeEventFilter(self.filter)

    def dispatch(self, hotkey_id):
        """收到系统热键消息：去重后发信号。"""
        if hotkey_id not in self.registered:
            return
        now = time.monotonic() * 1000
        if now - self.last_fired.get(hotkey_id, -1e9) < DUPLICATE_WINDOW_MS:
            return
        self.last_fired[hotkey_id] = now
        self.pressed.emit(hotkey_id)

    def register(self, hotkey):
        """注册一个热键，返回 id；失败返回 0。"""
        parsed = parse_hotkey(hotkey)
        if parsed is None:
            return 0
        modifiers, vk = parsed
        handle = wintypes.HWND(int(self.widget.winId()))
        hotkey_id = self.next_id
        if not user32.RegisterHotKey(handle, hotkey_id, modifiers, vk):
            return 0
        self.next_id += 1
        self.registered[hotkey_id] = hotkey
        return hotkey_id

    def unregister(self, hotkey_id):
        if hotkey_id not in self.registered:
            return
        handle = wintypes.HWND(int(self.widget.winId()))
        user32.UnregisterHotKey(handle, hotkey_id)
        self.registered.pop(hotkey_id, None)

    def unregister_all(self):
        for hotkey_id in list(self.registered):
            self.unregister(hotkey_id)
        # 事件过滤器是装在 QApplication 上的；不摘掉的话窗口销毁后
        # 应用还握着一个指向已释放对象的过滤器。
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self.filter)
