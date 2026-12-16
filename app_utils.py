# -*- coding: utf-8 -*-
"""通用小工具函数：单位换算、时间格式化、无窗口子进程调用、单实例锁。"""

import ctypes
import subprocess
from ctypes import wintypes
from datetime import datetime

KB = 1024.0
MB = KB * 1024
GB = MB * 1024
TB = GB * 1024


def human_bytes(size):
    """字节数转成人类可读字符串。"""
    size = float(size or 0)
    if size >= TB:
        return f"{size / TB:.2f} TB"
    if size >= GB:
        return f"{size / GB:.2f} GB"
    if size >= MB:
        return f"{size / MB:.1f} MB"
    if size >= KB:
        return f"{size / KB:.1f} KB"
    return f"{int(size)} B"


def human_uptime(seconds):
    """秒数转成 3天4小时12分 这样的中文时长。"""
    seconds = int(seconds or 0)
    day, rest = divmod(seconds, 86400)
    hour, rest = divmod(rest, 3600)
    minute, second = divmod(rest, 60)
    if day:
        return f"{day} 天 {hour} 小时 {minute} 分"
    if hour:
        return f"{hour} 小时 {minute} 分"
    if minute:
        return f"{minute} 分 {second} 秒"
    return f"{second} 秒"


def human_time(timestamp):
    """时间戳转 2026-09-14 16:11:02。"""
    if not timestamp:
        return "-"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def human_ago(timestamp):
    """时间戳转成「3 小时前」这种相对描述。"""
    if not timestamp:
        return "-"
    delta = datetime.now() - datetime.fromtimestamp(timestamp)
    return human_delta(delta)


def human_delta(delta):
    """timedelta 转中文相对时间。"""
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return "刚刚"
    if seconds < 60:
        return f"{seconds} 秒前"
    if seconds < 3600:
        return f"{seconds // 60} 分钟前"
    if seconds < 86400:
        return f"{seconds // 3600} 小时前"
    return f"{seconds // 86400} 天前"


def seconds_to_text(seconds):
    """进程已运行时长。"""
    return human_uptime(seconds)


def run_hidden(command, timeout=15):
    """无窗口执行命令并返回标准输出文本，失败返回空字符串。

    CREATE_NO_WINDOW 防止打包成 exe 后弹出黑框。
    """
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        return proc.stdout.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def powershell_json(script, timeout=20):
    """执行 PowerShell 脚本并把 JSON 转成 Python 对象，失败返回 None。"""
    import json

    # powershell.exe 默认按系统 OEM 代码页输出，中文会被吞掉或变成问号。
    # 在脚本开头强制控制台输出为 UTF-8，下面才能统一按 UTF-8 解码。
    script = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script
    text = run_hidden(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    )
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def as_list(value):
    """PowerShell 单条结果不是列表，统一包成列表。"""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_int(value, default=0):
    """WMI 的数值字段有时是字符串，统一转 int。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def text_of(value, suffix=""):
    """统一把 None / 空串 显示成 '-'。"""
    if value is None or value == "":
        return "-"
    return f"{value}{suffix}"


# ============================================================
# 单实例锁
# ============================================================
# 有些工具会读写项目 data/ 下的共享存档（剪贴板、便签、Frida 脚本、
# 启动项），把它们同时开两个窗口就会互相覆盖 —— 剪贴板那边最严重，两个窗口
# 各写各的，后保存的那份会把另一个人刚记的条目抹掉。所以这类工具只允许开一个。
#
# 用命名互斥体实现：进程一退（哪怕是崩了）系统就自动释放，不会像「锁文件」
# 那样留下一个永远解不开的残留。

ERROR_ALREADY_EXISTS = 183
_SINGLETON_HANDLES = []          # 存着别让句柄被回收，一回收锁就没了

kernel32 = ctypes.windll.kernel32
# 不声明 restype/argtypes 的话，64 位下句柄会被当成 32 位整数截断 ——
# 拿到的是个坏句柄，判重会静默失效。
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                  wintypes.LPCWSTR]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class SingleInstance:
    """按名字判断「这个实例是不是已经开着了」。

        guard = SingleInstance("clipboard")
        if not guard.acquired:
            ...提示用户，把已开的窗口调到前台，然后退出...

    名字加 Local\\ 前缀而不是 Global\\：程序本来就是每个用户各跑各的，
    没必要跨会话，用 Global\\ 还要额外权限。
    """

    def __init__(self, name):
        self.name = "Local\\HillTools_" + name
        self.acquired = False
        self.handle = None
        # 上一次调用留下的错误码不清掉的话，这次会读到陈旧的值 —— 判重就错了
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            # 建不出互斥体（极罕见）时放行，不能因为锁的问题连窗口都不给开
            self.acquired = True
            return
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return
        self.handle = handle
        self.acquired = True
        _SINGLETON_HANDLES.append(handle)

    def release(self):
        """主动放手。一般不调 —— 进程退出时系统会自动回收。"""
        if self.handle:
            kernel32.CloseHandle(self.handle)
            if self.handle in _SINGLETON_HANDLES:
                _SINGLETON_HANDLES.remove(self.handle)
            self.handle = None
        self.acquired = False
