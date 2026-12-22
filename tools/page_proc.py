# -*- coding: utf-8 -*-
"""任务管理器：进程列表 / 搜索 / 关键词批量结束。

采集分两级：快扫描每 2 秒取廉价字段（Windows 下走一次系统调用拿全量快照，
约几毫秒），慢扫描每 30 秒在独立线程补状态、命令行、路径、用户（这些字段
要逐个打开进程句柄，400+ 进程约 3 秒）。
"""

import ctypes
import os
import subprocess
import sys
import threading
import time

import psutil
from PyQt5.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago, human_bytes, human_time, now_text, seconds_to_text, text_of
from widgets import Card, PageHeader, make_chip

STATUS_MAP = {
    psutil.STATUS_RUNNING: "运行中",
    psutil.STATUS_SLEEPING: "睡眠",
    psutil.STATUS_DISK_SLEEP: "磁盘等待",
    psutil.STATUS_STOPPED: "已停止",
    psutil.STATUS_ZOMBIE: "僵尸",
    psutil.STATUS_DEAD: "已结束",
    psutil.STATUS_WAKING: "唤醒中",
    psutil.STATUS_IDLE: "空闲",
    psutil.STATUS_LOCKED: "锁定",
    psutil.STATUS_WAITING: "等待",
    psutil.STATUS_PARKED: "已停放",
    psutil.STATUS_TRACING_STOP: "被跟踪",
}

COLUMNS = [
    ("pid", "PID", 68, Qt.AlignRight),
    ("name", "进程名", 195, Qt.AlignLeft),
    ("status", "状态", 72, Qt.AlignCenter),
    ("cpu", "CPU", 68, Qt.AlignRight),
    ("memory", "内存", 92, Qt.AlignRight),
    ("memory_percent", "占比", 68, Qt.AlignRight),
    ("threads", "线程", 58, Qt.AlignRight),
    ("handles", "句柄", 64, Qt.AlignRight),
    ("username", "用户", 140, Qt.AlignLeft),
    ("create_time", "启动时间", 145, Qt.AlignLeft),
    ("uptime", "已运行", 92, Qt.AlignLeft),
    ("cmdline", "命令行", 360, Qt.AlignLeft),
]

# 列 -> 取值函数，缺失的字段按 None 处理
COLUMN_VALUE = {
    "pid": lambda r: r["pid"],
    "name": lambda r: r["name"].lower(),
    "status": lambda r: r["status"],
    "cpu": lambda r: r["cpu"],
    "memory": lambda r: r["memory"],
    "memory_percent": lambda r: r["memory_percent"],
    "threads": lambda r: r["threads"],
    "handles": lambda r: r["handles"],
    "username": lambda r: r["username"].lower(),
    "create_time": lambda r: r["create_time"],
    "uptime": lambda r: r["create_time"],
    "cmdline": lambda r: r["cmdline"].lower(),
}


def sort_rows(rows, column_key, descending):
    """按列排序，缺值（None）统一沉到最后，不参与升降序。"""

    def sort_key(row):
        value = COLUMN_VALUE[column_key](row)
        if isinstance(value, str):
            return (0, 0, value)
        return (0, 1, float(value or 0))

    missing = [row for row in rows if COLUMN_VALUE[column_key](row) is None]
    present = [row for row in rows if COLUMN_VALUE[column_key](row) is not None]
    present.sort(key=sort_key, reverse=descending)
    return present + missing


def is_protected(name):
    return str(name).strip().lower() in app_config.PROTECTED_PROCESS_NAMES


def is_risky(name):
    """explorer / taskmgr 这类可以结束、但结束会让桌面或任务管理器消失。"""
    return str(name).strip().lower() in app_config.RISKY_PROCESS_NAMES


def own_process_tree():
    """本程序自己的进程树：自己 + 拉起它的 python 启动器 + 所有子孙。

    「python」这个快捷选中的是**进程名子串**，而 HillTools 自己就跑在
    python.exe 上，点一下「结束选中进程」等于把自己关了。右键
    「新建当前窗口」拉起来的窗口也是本程序的子进程，同样不该被带走。

    往上的祖先必须算进来，这一点非常反直觉：venv\\Scripts\\python.exe 那个
    45KB 的启动器壳不是「另一个无关进程」，它带着 job object，**杀掉壳，
    真正跑界面的子进程会跟着一起死**。实测只终止启动器，子进程两秒内就没了
    —— 只保护 os.getpid() 的话，用户点 python 照样看到窗口消失。

    祖先只往上收「本身就是 python 解释器」的那几层，撞见 cmd.exe /
    explorer.exe 就停 —— 再往上摸就会把系统进程也说成"本程序"。

    判据是 PID 关系而不是进程名/路径：改文件名、换解释器、打包成 exe 都不影响。
    """
    pids = {os.getpid()}
    try:
        me = psutil.Process()
        for parent in me.parents():
            name = parent.name().lower()
            # py.exe 是官方的 Python 启动器，性质跟 venv 那个壳一样；
            # 用精确相等而不是前缀匹配，否则会连 pycharm64.exe 一起收进来
            if not (name.startswith("python") or name == "py.exe"):
                break
            pids.add(parent.pid)
        for child in me.children(recursive=True):
            pids.add(child.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
    except Exception:
        pass
    return pids


def display_name(name):
    """系统空闲进程的 CPU 占比其实是「空闲时间」，直接显示容易误判。"""
    if str(name).strip().lower() == "system idle process":
        return "系统空闲进程（值=空闲时间）"
    return name


# 需要打开进程句柄的字段很慢（400 个进程约 3 秒），放到独立线程低频补采。
# 线程数/句柄数已经由快照每 2 秒更新，慢扫描只需要状态和命令行等稳定字段，
# 周期放长一些，减少后台占用。
DETAIL_REFRESH_SECONDS = 30
# 慢扫描不再 sleep 让出：Windows 上 time.sleep(0.001) 实际会睡十几毫秒，
# 400 个进程光「让出」就要多花近 1 秒；Python 的 GIL 切换本身就足以让界面线程穿插执行。
SCAN_YIELD_EVERY = 4
SCAN_YIELD_SECONDS = 0.0
# 慢字段：先放占位，后台线程再补齐；命令行/路径/用户也要打开句柄，同样放这里
SLOW_FIELDS_PLACEHOLDER = {
    "status": "读取中",
    "threads": None,
    "handles": None,
    "cmdline": "",
    "exe": "",
    "username": "",
}
# 新进程的首个 cpu_percent 只能起到打点作用，必须等下一轮才有真实值
CPU_PLACEHOLDER = {"cpu": None, "cpu_ready": False}


# ---------------- Windows 极速进程快照 ----------------
# psutil 在 Windows 上逐进程 OpenProcess，400 个进程要 500ms 以上，还会和
# 界面线程抢 GIL，每 2 秒就能把界面拖顿一下。NtQuerySystemInformation 的
# SystemProcessInformation 一次系统调用返回所有进程的 PID/PPID/线程数/句柄数/
# 内存/CPU 时间，实测 360 个进程只要 ~3ms，比 psutil 快两个数量级。
_SYSTEM_PROCESS_INFORMATION = 5
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
# FILETIME 从 1601-01-01 起算，距 Unix epoch 的秒数
_EPOCH_DIFF_SECONDS = 11644473600.0


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("MaximumLength", ctypes.c_ushort),
        ("Buffer", ctypes.c_void_p),
    ]


class _SystemProcessInformation(ctypes.Structure):
    """SYSTEM_PROCESS_INFORMATION（x64 布局，sizeof == 248）。"""

    _fields_ = [
        ("NextEntryOffset", ctypes.c_uint32),
        ("NumberOfThreads", ctypes.c_uint32),
        ("WorkingSetPrivateSize", ctypes.c_int64),
        ("HardFaultCount", ctypes.c_uint32),
        ("NumberOfThreadsHighWatermark", ctypes.c_uint32),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageName", _UnicodeString),
        ("BasePriority", ctypes.c_int32),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ("HandleCount", ctypes.c_uint32),
        ("SessionId", ctypes.c_uint32),
        ("UniqueProcessKey", ctypes.c_void_p),
        ("PeakVirtualSize", ctypes.c_size_t),
        ("VirtualSize", ctypes.c_size_t),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_uint32),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivatePageCount", ctypes.c_size_t),
        ("ReadOperationCount", ctypes.c_int64),
        ("WriteOperationCount", ctypes.c_int64),
        ("OtherOperationCount", ctypes.c_int64),
        ("ReadTransferCount", ctypes.c_int64),
        ("WriteTransferCount", ctypes.c_int64),
        ("OtherTransferCount", ctypes.c_int64),
    ]


_snapshot_buffer = None
_snapshot_ntdll = None
_snapshot_lock = threading.Lock()


def _query_windows_snapshot():
    """返回 [(pid, ppid, name, threads, handles, rss, create_ft, cpu_time)]。

    不可用或调用失败时返回 None，调用方退回 psutil 路径。
    """
    global _snapshot_buffer, _snapshot_ntdll
    if os.name != "nt" or sys.maxsize <= 2 ** 32:
        return None
    try:
        with _snapshot_lock:
            if _snapshot_ntdll is None:
                ntdll = ctypes.WinDLL("ntdll")
                ntdll.NtQuerySystemInformation.argtypes = [
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.POINTER(ctypes.c_uint32),
                ]
                ntdll.NtQuerySystemInformation.restype = ctypes.c_int32
                _snapshot_ntdll = ntdll
            if _snapshot_buffer is None:
                _snapshot_buffer = ctypes.create_string_buffer(1 << 20)
            while True:
                returned = ctypes.c_uint32(0)
                status = _snapshot_ntdll.NtQuerySystemInformation(
                    _SYSTEM_PROCESS_INFORMATION,
                    _snapshot_buffer,
                    len(_snapshot_buffer),
                    ctypes.byref(returned),
                ) & 0xFFFFFFFF
                if status != _STATUS_INFO_LENGTH_MISMATCH:
                    break
                size = max(len(_snapshot_buffer) * 2, returned.value)
                if size > (64 << 20):
                    return None
                _snapshot_buffer = ctypes.create_string_buffer(size)
            if status != 0:
                return None
            base = ctypes.addressof(_snapshot_buffer)
            offset = 0
            result = []
            while True:
                info = _SystemProcessInformation.from_address(base + offset)
                pid = int(info.UniqueProcessId or 0)
                ppid = int(info.InheritedFromUniqueProcessId or 0)
                name = ""
                if info.ImageName.Buffer and info.ImageName.Length:
                    name = ctypes.wstring_at(
                        info.ImageName.Buffer, info.ImageName.Length // 2)
                result.append((
                    pid,
                    ppid,
                    name,
                    int(info.NumberOfThreads),
                    int(info.HandleCount),
                    int(info.WorkingSetSize),
                    int(info.CreateTime),
                    int(info.UserTime) + int(info.KernelTime),
                ))
                next_offset = int(info.NextEntryOffset)
                if next_offset == 0:
                    break
                offset += next_offset
            return result
    except Exception:
        return None


def scan_fast(cache, memory_total):
    """快速扫描：只取廉价字段，供高频刷新使用。"""
    snapshot = _query_windows_snapshot()
    if snapshot is not None:
        return _scan_fast_snapshot(cache, memory_total, snapshot)
    return _scan_fast_psutil(cache, memory_total)


def _scan_fast_snapshot(cache, memory_total, snapshot):
    seen = []
    now_mono = time.perf_counter()
    cpu_count = psutil.cpu_count() or 1
    for (pid, ppid, raw_name, threads, handles, rss,
         create_ft, cpu_total) in snapshot:
        try:
            if pid == 0:
                name = "System Idle Process"
            elif pid == 4:
                name = raw_name or "System"
            else:
                name = raw_name or "?"
            create_time = create_ft / 10000000.0 - _EPOCH_DIFF_SECONDS
            entry = cache.get(pid)
            if entry is None or entry.get("create_ft") != create_ft:
                entry = {
                    "pid": pid,
                    "proc": None,
                    "create_ft": create_ft,
                    "create_time": create_time,
                }
                entry.update(SLOW_FIELDS_PLACEHOLDER)
                entry["cpu"] = 0.0
                entry["cpu_ready"] = False
                entry["cpu_total"] = cpu_total
                entry["cpu_mono"] = now_mono
                cache[pid] = entry
            else:
                prev_total = entry.get("cpu_total")
                prev_mono = entry.get("cpu_mono")
                if prev_total is not None and prev_mono is not None:
                    wall = (now_mono - prev_mono) * 10000000.0
                    delta = cpu_total - prev_total
                    if wall > 0:
                        entry["cpu"] = max(0.0, delta / wall * 100.0)
                        entry["cpu_ready"] = True
                entry["cpu_total"] = cpu_total
                entry["cpu_mono"] = now_mono
            entry["snapshot"] = True
            entry["name"] = name
            entry["ppid"] = ppid
            entry["rss"] = rss
            entry["threads"] = threads
            entry["handles"] = handles
            entry["create_time"] = create_time
            seen.append(pid)
        except Exception:
            continue

    for pid in list(cache.keys()):
        if pid not in seen:
            cache.pop(pid, None)

    return rows_from_cache(cache, seen, memory_total, cpu_count)


def _scan_fast_psutil(cache, memory_total):
    """非 Windows 或快照失败时的 psutil 回退路径。"""
    seen = []
    cpu_count = psutil.cpu_count() or 1
    for index, proc in enumerate(psutil.process_iter()):
        if SCAN_YIELD_SECONDS and index % SCAN_YIELD_EVERY == 0:
            time.sleep(SCAN_YIELD_SECONDS)
        try:
            with proc.oneshot():
                pid = proc.pid
                create_time = proc.create_time()
                entry = cache.get(pid)
                if entry is None or entry.get("create_time") != create_time:
                    proc.cpu_percent()  # 第一次调用只是打点，返回 0
                    entry = {
                        "pid": pid,
                        "proc": proc,
                        "create_time": create_time,
                    }
                    entry.update(SLOW_FIELDS_PLACEHOLDER)
                    entry.update(CPU_PLACEHOLDER)
                    entry["snapshot"] = False
                    cache[pid] = entry
                entry["proc"] = proc
                cpu_percent = proc.cpu_percent()
                # 首个采样点只是打点，这一轮的值没有参考意义
                entry["cpu_ready"] = entry["cpu_ready"] or entry["cpu"] is not None
                entry["cpu"] = cpu_percent
                memory_info = proc.memory_info()
                entry["name"] = proc.name()
                entry["rss"] = memory_info.rss if memory_info else 0
                try:
                    entry["ppid"] = proc.ppid()
                except Exception:
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        except Exception:
            continue
        seen.append(pid)

    for pid in list(cache.keys()):
        if pid not in seen:
            cache.pop(pid, None)

    return rows_from_cache(cache, seen, memory_total, cpu_count)


def own_pids_from_cache(cache):
    """用快照里的 ppid 关系算本程序进程树，避免每次扫描都跑 psutil.children()。

    psutil 的 children(recursive=True) 要把全系统进程遍历一遍，实测 60ms；
    快照已经带了 PPID，在缓存里按父子关系走一遍只要微秒级。
    """
    my_pid = os.getpid()
    if my_pid not in cache:
        return own_process_tree()
    if any("ppid" not in entry for entry in cache.values()):
        return own_process_tree()

    pids = {my_pid}
    # 祖先链：只收本身就是 python 解释器的几层，撞见 cmd/explorer 就停
    current = my_pid
    visited = set()
    while True:
        entry = cache.get(current)
        if entry is None:
            break
        ppid = entry.get("ppid")
        if not ppid or ppid == current or ppid in visited:
            break
        visited.add(ppid)
        parent = cache.get(ppid)
        parent_name = str(parent.get("name", "")).lower() if parent else ""
        if not (parent_name.startswith("python") or parent_name == "py.exe"):
            break
        pids.add(ppid)
        current = ppid
    # 子孙：按 ppid 建邻接表后 BFS
    children = {}
    for pid, entry in cache.items():
        ppid = entry.get("ppid")
        if ppid is not None:
            children.setdefault(ppid, []).append(pid)
    stack = [my_pid]
    while stack:
        current = stack.pop()
        for child in children.get(current, ()):
            if child not in pids:
                pids.add(child)
                stack.append(child)
    return pids


def rows_from_cache(cache, pids, memory_total, cpu_count=None):
    """把缓存里的进程整理成表格行。"""
    cpu_count = cpu_count or psutil.cpu_count() or 1
    now = time.time()
    own = own_pids_from_cache(cache)
    rows = []
    for pid in pids:
        entry = cache.get(pid)
        if entry is None:
            continue
        try:
            rows.append(
                _build_row(pid, entry, memory_total, cpu_count, now, own))
        except Exception:
            continue
    return rows


def _build_row(pid, entry, memory_total, cpu_count, now, own):
    """构造一行数据；展示文本留到模型真正取用时再算，采集线程只做轻量预处理。"""
    name = entry.get("name", "?")
    rss = entry.get("rss", 0)
    cpu_percent = entry.get("cpu")
    create_time = entry["create_time"]
    username = entry["username"] or "-"
    cmdline = entry["cmdline"] or "-"
    exe = entry["exe"]
    row = {
        "pid": pid,
        "name": name,
        "status": entry["status"],
        "cpu": (cpu_percent / cpu_count)
        if (entry["cpu_ready"] and cpu_percent is not None)
        else None,
        "memory": rss,
        "memory_percent": (rss / memory_total * 100) if memory_total else 0,
        "threads": entry["threads"],
        "handles": entry["handles"],
        "username": username,
        "create_time": create_time,
        "uptime": seconds_to_text(now - create_time),
        "cmdline": cmdline,
        "exe": exe,
        "protected": is_protected(name),
        "self": pid in own,
    }
    name_l = str(name).lower()
    username_l = str(username).lower()
    cmdline_l = str(cmdline).lower()
    row["name_l"] = name_l
    row["username_l"] = username_l
    row["cmdline_l"] = cmdline_l
    row["match_haystack"] = f"{name_l} {cmdline_l}"
    row["haystack"] = f"{name_l} {pid} {username_l} {cmdline_l}"
    row["is_system"] = str(exe).lower().startswith("c:\\windows")
    row["sort_values"] = (
        pid,
        name_l,
        row["status"],
        row["cpu"],
        row["memory"],
        row["memory_percent"],
        row["threads"],
        row["handles"],
        username_l,
        create_time,
        create_time,
        cmdline_l,
    )
    return row


def row_cells(row):
    """懒计算一行 12 列的展示载荷，只对视图真正绘制的行计算。"""
    cells = row.get("cells")
    if cells is None:
        cells = tuple(cell_payload(row, key) for key, _, _, _ in COLUMNS)
        row["cells"] = cells
    return cells


def cell_payload(row, key):
    """返回 (显示文本, 排序值, 颜色, 悬浮提示)。"""
    dim = app_theme.COLOR_TEXT_DIM
    if key == "pid":
        return str(row["pid"]), row["pid"], None, None
    if key == "name":
        tooltip = f"路径：{row['exe'] or '-'}"
        if row["protected"]:
            tooltip += "\n系统关键进程，已禁止结束"
        elif row.get("self"):
            tooltip += "\nHillTools 自己，已禁止结束"
        elif is_risky(row["name"]):
            tooltip += "\n高风险进程：结束后桌面或任务管理器会一起关闭"
        faint = row["protected"] or row.get("self")
        color = app_theme.COLOR_TEXT_FAINT if faint else None
        return display_name(row["name"]), row["name"].lower(), color, tooltip
    if key == "status":
        return row["status"], row["status"], dim, None
    if key == "cpu":
        if row["cpu"] is None:
            return "-", None, dim, "正在等待第二个采样点，稍后显示真实占用率"
        color = app_theme.load_color(row["cpu"])
        return f"{row['cpu']:.1f}", row["cpu"], color, None
    if key == "memory":
        return human_bytes(row["memory"]), row["memory"], None, None
    if key == "memory_percent":
        return f"{row['memory_percent']:.1f}%", row["memory_percent"], None, None
    if key == "threads":
        return text_of(row["threads"]), row["threads"], dim, None
    if key == "handles":
        return text_of(row["handles"]), row["handles"], dim, None
    if key == "username":
        return row["username"], row["username"].lower(), dim, row["username"]
    if key == "create_time":
        return human_time(row["create_time"]), row["create_time"], dim, None
    if key == "uptime":
        return row["uptime"], row["create_time"], dim, None
    return row["cmdline"], row["cmdline"].lower(), dim, row["cmdline"]


def scan_entries_detail(entries, cache, deadline=None):
    """补齐一批进程的状态、线程数、句柄数。

    和 scan_fast 可能并行（两者改的是不同字段）。期间进程会退出、PID 会被复用，
    所以取值和写回分两步，写回前确认这条 entry 还是 cache 里当前的那一条。
    deadline 是 time.monotonic() 时间点，超过就提前收工，剩下的留给后台慢扫描。
    """
    for index, entry in enumerate(entries):
        if SCAN_YIELD_SECONDS and index % SCAN_YIELD_EVERY == 0:
            time.sleep(SCAN_YIELD_SECONDS)
        if deadline is not None and time.monotonic() > deadline:
            return
        proc = entry.get("proc")
        if proc is None:
            # 快照路径的 entry 不预先创建 psutil.Process（构造本身要打开句柄），
            # 慢扫描真正需要时才创建并挂回 entry 复用。
            pid = entry.get("pid")
            if pid is None or cache.get(pid) is not entry:
                continue
            try:
                proc = psutil.Process(pid)
            except Exception:
                if cache.get(pid) is entry:
                    entry["status"] = "读取失败"
                continue
            entry["proc"] = proc
        if cache.get(proc.pid) is not entry:
            continue
        need_heavy = entry.get("status") == SLOW_FIELDS_PLACEHOLDER["status"]
        use_psutil_counts = not entry.get("snapshot")
        try:
            with proc.oneshot():
                status = proc.status()
                if use_psutil_counts:
                    threads = proc.num_threads()
                    handles = proc.num_handles()
                if need_heavy:
                    cmdline = joining_cmdline(proc)
                    exe = safe_call(proc.exe, "")
                    username = safe_call(proc.username, "")
        except Exception:
            if cache.get(proc.pid) is entry:
                entry["status"] = "读取失败"
            continue
        if cache.get(proc.pid) is not entry:
            continue
        entry["status"] = STATUS_MAP.get(status, status or "-")
        if use_psutil_counts:
            entry["threads"] = threads
            entry["handles"] = handles
        if need_heavy:
            entry["cmdline"] = cmdline
            entry["exe"] = exe
            entry["username"] = username


def scan_details(cache, only_pending=False):
    """慢速扫描：补齐明细。

    only_pending=True 只处理还没取到明细的进程（启动初期、刚拉起的新进程），
    比全量扫一遍便宜得多，返回本次处理的进程数。
    """
    if only_pending:
        entries = [
            entry
            for entry in list(cache.values())
            if entry["status"] == SLOW_FIELDS_PLACEHOLDER["status"]
        ]
    else:
        entries = list(cache.values())
    scan_entries_detail(entries, cache)
    return len(entries)


def safe_call(func, default=None):
    """取进程字段时的通用兜底：进程随时可能退出或拒绝访问。"""
    try:
        return func()
    except Exception:
        return default


def joining_cmdline(proc):
    try:
        return " ".join(proc.cmdline())
    except Exception:
        return ""


def lower_current_thread_priority():
    """把后台采集线程调到低于普通优先级，避免抢界面线程的 CPU。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentThread.restype = ctypes.c_void_p
        kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1)
    except Exception:
        pass


class ProcTableModel(QAbstractTableModel):
    """进程表模型：过滤/排序在 Python 列表上完成，视图只渲染可见行。

    原来的 QTableWidget 每次刷新要让界面线程同步改写 400×12 个 item，
    搜索每敲一个字都要整表重填一遍。模型只存行数据，data() 仅在绘制可视
    单元格时调用；过滤用预计算的小写 haystack 做子串判断，排序只在源数据
    变化或列头点击时执行一次。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = []
        self._sorted = []
        self._display = []
        self._display_pids = []
        self._keyword = ""
        self._hide_system = False
        self._only_pids = None
        self._sort_column = 3
        self._sort_desc = True
        self._color_cache = {}

    @property
    def sort_column(self):
        return self._sort_column

    @property
    def sort_descending(self):
        return self._sort_desc

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._display)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            if 0 <= section < len(COLUMNS):
                return COLUMNS[section][1]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self._display[index.row()]
        column = index.column()
        cells = row_cells(row)
        if role == Qt.DisplayRole:
            return cells[column][0]
        if role == Qt.UserRole:
            return cells[column][1]
        if role == Qt.ForegroundRole:
            color = cells[column][2]
            if not color:
                return None
            cached = self._color_cache.get(color)
            if cached is None:
                cached = QColor(color)
                self._color_cache[color] = cached
            return cached
        if role == Qt.ToolTipRole:
            return cells[column][3]
        if role == Qt.TextAlignmentRole:
            return COLUMNS[column][3]
        return None

    def row_at(self, position):
        if 0 <= position < len(self._display):
            return self._display[position]
        return None

    def display_rows(self):
        return self._display

    def source_count(self):
        return len(self._source)

    def set_rows(self, rows):
        self._source = rows
        self._resort()
        self._refilter()

    def set_filter(self, keyword, hide_system, only_pids):
        if (keyword == self._keyword
                and hide_system == self._hide_system
                and only_pids == self._only_pids):
            return
        self._keyword = keyword
        self._hide_system = hide_system
        self._only_pids = only_pids
        self._refilter()

    def set_sort(self, column, descending):
        if column == self._sort_column and descending == self._sort_desc:
            return
        self._sort_column = column
        self._sort_desc = descending
        self._resort()
        self._refilter()

    def sort(self, column, order=Qt.AscendingOrder):
        if column < 0 or column >= len(COLUMNS):
            return
        descending = order == Qt.DescendingOrder
        if column == self._sort_column and descending == self._sort_desc:
            return
        self._sort_column = column
        self._sort_desc = descending
        self._resort()
        self._refilter()

    def _resort(self):
        """源数据变化/换排序列时排一次；过滤只需保留这个顺序，不用重排。"""
        column = self._sort_column
        if column < 0 or column >= len(COLUMNS):
            column = 0
        present = []
        missing = []
        for row in self._source:
            value = row["sort_values"][column]
            if value is None:
                missing.append(row)
            else:
                present.append(row)
        if present:
            reverse = self._sort_desc
            try:
                present.sort(key=lambda row: row["sort_values"][column],
                             reverse=reverse)
            except TypeError:
                present.sort(key=lambda row: str(row["sort_values"][column]),
                             reverse=reverse)
        self._sorted = present + missing

    def _refilter(self):
        rows = self._sorted
        keyword = self._keyword
        if keyword:
            rows = [row for row in rows if keyword in row["haystack"]]
        if self._hide_system:
            rows = [row for row in rows if not row["is_system"]]
        only_pids = self._only_pids
        if only_pids is not None:
            rows = [row for row in rows if row["pid"] in only_pids]
        self._apply_display(rows)

    def _apply_display(self, new_display):
        old_pids = self._display_pids
        new_pids = [row["pid"] for row in new_display]
        if old_pids == new_pids:
            # 行集合与顺序没变（只是数据/过滤条件变了），通知视图重绘即可；
            # 选中状态、当前行和滚动位置都不用动。
            self._display = new_display
            if new_display:
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(len(new_display) - 1, len(COLUMNS) - 1),
                )
            return

        new_positions = {pid: position for position, pid in enumerate(new_pids)}
        old_pids_list = old_pids
        self.layoutAboutToBeChanged.emit()
        persistent = self.persistentIndexList()
        self._display = new_display
        self._display_pids = new_pids
        new_indexes = []
        for index in persistent:
            old_row = index.row()
            new_row = None
            if 0 <= old_row < len(old_pids_list):
                new_row = new_positions.get(old_pids_list[old_row])
            if new_row is None:
                new_indexes.append(QModelIndex())
            else:
                new_indexes.append(self.index(new_row, index.column()))
        self.changePersistentIndexList(persistent, new_indexes)
        self.layoutChanged.emit()


class TaskManagerPage(QWidget):
    """进程查看 / 搜索 / 一键结束。"""

    rows_ready = pyqtSignal(list)
    kill_done = pyqtSignal(list)
    detail_scanned = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache = {}
        self.rows = []
        # pid -> 行数据对象。按 pid 取行数据一律走这个字典，
        # 不要拿显示行号去索引 self.rows（采集顺序与显示顺序不一致）。
        self.rows_by_pid = {}
        self.proc_model = ProcTableModel(self)
        self.scanning = False
        self.detail_scanning = False
        self.warming = False       # 启动后预热快扫描时，先不渲染也不补慢字段
        self.sort_column = 3
        self.sort_order = Qt.DescendingOrder
        self.worker_thread = None  # 主窗口关窗时要 join 的采集线程
        self.worker_threads = []   # 快扫和慢扫可能同时在跑，都要记下来
        self.alive = True
        self._in_filter = False
        self.memory_total = psutil.virtual_memory().total

        self.rows_ready.connect(self._on_rows_ready)
        self.kill_done.connect(self._on_kill_done)
        self.detail_scanned.connect(self._on_detail_scanned)

        self._build_ui()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(app_config.SCAN_INTERVAL_MS)
        self.refresh_timer.timeout.connect(self.reload)

        self.detail_timer = QTimer(self)
        self.detail_timer.setInterval(DETAIL_REFRESH_SECONDS * 1000)
        self.detail_timer.timeout.connect(self.reload_details)
        # 同上：轮询在 on_show 里启动，on_hide 里停掉

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "任务管理器",
            "搜索后一键结束，或点关键词按钮批量清理（匹配进程名与命令行，忽略大小写）",
            self,
        )
        self.kill_button = header.add_button("结束选中进程", self.kill_selected, "danger")
        header.add_button("立即刷新", self.reload)
        layout.addWidget(header)

        toolbar = Card(self, padding=12, spacing=8)
        first_row = QHBoxLayout()
        first_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索进程名 / PID / 用户 / 命令行…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._apply_filter)
        first_row.addWidget(self.search_input, 1)

        self.chip_layout = QHBoxLayout()
        self.chip_layout.setSpacing(6)
        first_row.addLayout(self.chip_layout)
        toolbar.body.addLayout(first_row)

        second_row = QHBoxLayout()
        second_row.setSpacing(14)
        self.auto_refresh_box = QCheckBox("自动刷新")
        self.auto_refresh_box.setChecked(True)
        self.auto_refresh_box.stateChanged.connect(self._toggle_auto_refresh)
        self.hide_system_box = QCheckBox("隐藏系统进程")
        self.hide_system_box.stateChanged.connect(self._apply_filter)
        self.only_selected_box = QCheckBox("只看已选中")
        self.only_selected_box.stateChanged.connect(self._apply_filter)
        second_row.addWidget(self.auto_refresh_box)
        second_row.addWidget(self.hide_system_box)
        second_row.addWidget(self.only_selected_box)
        second_row.addStretch(1)
        self.summary_label = QLabel("正在读取进程列表…")
        self.summary_label.setObjectName("PageDesc")
        second_row.addWidget(self.summary_label)
        toolbar.body.addLayout(second_row)

        for keyword in app_config.DEFAULT_KILL_KEYWORDS:
            button = make_chip(keyword, lambda _=False, k=keyword: self.kill_by_keyword(k),
                               danger=True)
            self.chip_layout.addWidget(button)

        layout.addWidget(toolbar)

        self.table = QTableView(self)
        self.table.setModel(self.proc_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setCornerButtonEnabled(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)

        table_header = self.table.horizontalHeader()
        table_header.setHighlightSections(False)
        table_header.setSectionsClickable(True)
        table_header.setSortIndicatorShown(True)
        self.table.setSortingEnabled(False)
        table_header.setSortIndicator(3, Qt.DescendingOrder)
        self.proc_model.set_sort(3, True)
        self.table.setSortingEnabled(True)
        table_header.sortIndicatorChanged.connect(self._on_sort_changed)

        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_menu)
        self.table.doubleClicked.connect(lambda _: self.kill_selected())
        for index, (_, _, width, _) in enumerate(COLUMNS):
            if index == len(COLUMNS) - 1:
                table_header.setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                self.table.setColumnWidth(index, width)
        table_header.setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        self.warming = False
        self.refresh_timer.start()
        self.detail_timer.start()
        if self.rows and self.proc_model.source_count() == 0:
            # 预热扫描在隐藏状态下只存了数据，显示时先补一次渲染
            self._render()
        # 原来这里还会无条件排一次全量慢扫描（4 秒以上），刚切过来就被
        # 两个重线程一起顶住。新进程由快扫描完成后按需补，不再全量扫。
        if self.rows and self.pending_detail_count(self.rows) \
                and not self.detail_scanning:
            self.reload_details(only_pending=True)
        self.reload()

    def on_hide(self):
        self.refresh_timer.stop()
        self.detail_timer.stop()

    def stop(self):
        """关窗时调用：停掉轮询，并让后台线程不再往已释放的界面发信号。"""
        self.alive = False
        self.refresh_timer.stop()
        self.detail_timer.stop()

    def warm_up(self):
        """主窗口启动后在后台预热一次快扫描。

        第一次点任务管理器时，进程列表已经在缓存里，只需要后台再刷一次，
        不会出现点完等一两秒才出表格的空窗。
        """
        if self.rows or self.scanning or not self.alive:
            return
        self.warming = True
        self.reload()

    # ---------------- 扫描 ----------------
    def reload(self):
        """快扫描只受自身重入保护，不被慢扫描挡住，否则界面会停在首帧数据。"""
        if self.scanning or not self.alive:
            return
        self.scanning = True
        self._start_worker(self._scan_worker)

    def _scan_worker(self):
        lower_current_thread_priority()
        try:
            rows = scan_fast(self.cache, self.memory_total)
        except Exception:
            rows = []
        if self.alive:
            self.rows_ready.emit(rows)

    def _on_rows_ready(self, rows):
        self.rows = rows
        self.scanning = False
        if self.warming:
            # 预热阶段页面还没显示，不渲染，也不启动耗时的慢扫描
            return
        self._apply_rows(rows)
        # 还有没拿到明细的进程（首次启动、刚拉起的新进程）就立刻补一轮，
        # 不用等 30 秒的定时器，否则那些行会一直停在「读取中」。
        if not self.detail_scanning and self.pending_detail_count(rows):
            self.reload_details(only_pending=True)

    def pending_detail_count(self, rows):
        return sum(1 for row in rows if row["status"] == SLOW_FIELDS_PLACEHOLDER["status"])

    def reload_details(self, only_pending=False):
        if self.detail_scanning or not self.alive:
            return
        self.detail_scanning = True
        self._start_worker(self._detail_worker, only_pending)

    def _start_worker(self, target, *args):
        """启动采集线程，并保留引用供关窗时 join。"""
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        self.worker_thread = thread
        self.worker_threads = [one for one in self.worker_threads if one.is_alive()]
        self.worker_threads.append(thread)
        return thread

    def _detail_worker(self, only_pending):
        lower_current_thread_priority()
        try:
            scan_details(self.cache, only_pending)
        except Exception:
            pass
        if self.alive:
            self.detail_scanned.emit(len(self.cache))

    def _on_detail_scanned(self, count):
        self.detail_scanning = False
        # 慢扫描只往 cache 里写字段，立刻触发一次轻量快扫描把明细带出来。
        if self.alive and not self.warming:
            self.reload()

    def _toggle_auto_refresh(self, state):
        if state:
            self.refresh_timer.start()
            self.detail_timer.start()
        else:
            self.refresh_timer.stop()
            self.detail_timer.stop()

    def _on_sort_changed(self, column, order):
        self.sort_column = column
        self.sort_order = order
        descending = order == Qt.DescendingOrder
        if (self.proc_model.sort_column != column
                or self.proc_model.sort_descending != descending):
            self.proc_model.set_sort(column, descending)
        self._update_summary()

    def _visible_rows(self):
        return list(self.proc_model.display_rows())

    def _apply_rows(self, rows):
        self.rows_by_pid = {row["pid"]: row for row in rows}
        self.proc_model.set_rows(rows)
        self._update_summary()

    def _render(self):
        """把当前缓存的 rows 推给模型（兼容旧调用）。"""
        self._apply_rows(self.rows)

    def cell_payload(self, row, key):
        """返回 (显示文本, 排序值, 颜色, 悬浮提示)。"""
        return cell_payload(row, key)

    def _update_summary(self):
        selected_count = len(self.selected_pids())
        self.summary_label.setText(
            f"共 {len(self.rows)} 个进程 · 当前显示 {self.proc_model.rowCount()} 个"
            f" · 已选中 {selected_count} 个"
        )

    def _on_selection_changed(self, *args):
        if self._in_filter:
            return
        if self.only_selected_box.isChecked():
            self._apply_filter()
        else:
            self._update_summary()

    # ---------------- 选择 ----------------
    def selected_pids(self):
        selection = self.table.selectionModel()
        if selection is None:
            return set()
        model = self.proc_model
        pids = set()
        for index in selection.selectedRows(0):
            row = model.row_at(index.row())
            if row is not None:
                pids.add(row["pid"])
        return pids

    def selected_rows(self):
        result = []
        for pid in self.selected_pids():
            row = self._find_row(pid)
            if row:
                result.append(row)
        return result

    def _find_row(self, pid):
        """按 pid 取行数据。"""
        return self.rows_by_pid.get(pid)

    def _apply_filter(self):
        keyword = self.search_input.text().strip().lower()
        hide_system = self.hide_system_box.isChecked()
        only_pids = self.selected_pids() if self.only_selected_box.isChecked() else None
        self._in_filter = True
        try:
            self.proc_model.set_filter(keyword, hide_system, only_pids)
            self._update_summary()
        finally:
            self._in_filter = False

    # ---------------- 结束进程 ----------------
    def kill_selected(self):
        rows = self.selected_rows()
        if not rows:
            self.set_status("尚未选中任何进程")
            return
        self._confirm_and_kill(rows, title="结束选中进程")

    def kill_by_keyword(self, keyword):
        rows = self.match_keyword(keyword)
        if not rows:
            self.set_status(f"没有找到名称或命令行包含「{keyword}」的进程")
            return
        self._confirm_and_kill(rows, title=f"批量结束「{keyword}」")

    def match_keyword(self, keyword):
        """大小写无关，匹配进程名与命令行。"""
        needle = str(keyword).lower()
        return [row for row in self.rows
                if needle in row["match_haystack"]]

    def _confirm_and_kill(self, rows, title):
        # 本程序自己的进程树要单独摘出来。不能只看 row["self"]：结束进程树那条
        # 路会给找不到的子进程现造一行，那行里没有这个字段。这里按 PID 现算，
        # 是所有结束入口共用的同一道闸。
        own = own_process_tree()
        mine = [r for r in rows if r["pid"] in own]
        blocked = [r for r in rows if r["protected"] and r["pid"] not in own]
        allowed = [r for r in rows
                   if not r["protected"] and r["pid"] not in own]
        if not allowed:
            if mine:
                QMessageBox.information(
                    self, title,
                    "待结束的进程都是 HillTools 自己（含它新建的窗口），"
                    "结束它们等于关掉本程序，已跳过。",
                )
                return
            QMessageBox.information(
                self, title,
                "待结束的进程全部是系统关键进程，出于安全考虑已跳过：\n"
                + ", ".join(r["name"] for r in blocked[:app_config.KILL_CONFIRM_LIMIT]),
            )
            return

        preview = "\n".join(
            f"  {r['name']}  (PID {r['pid']})  {human_bytes(r['memory'])}"
            for r in allowed[:app_config.KILL_CONFIRM_LIMIT]
        )
        more = f"\n  … 另有 {len(allowed) - app_config.KILL_CONFIRM_LIMIT} 个进程" \
            if len(allowed) > app_config.KILL_CONFIRM_LIMIT else ""
        skip = f"\n\n已自动跳过 {len(blocked)} 个系统关键进程。" if blocked else ""
        if mine:
            skip += (f"\n\n已自动跳过 {len(mine)} 个 HillTools 自己的进程"
                     f"（{', '.join(r['name'] for r in mine[:3])}）——"
                     "结束它们等于关掉本程序。")

        risky = [r["name"] for r in allowed if is_risky(r["name"])]
        if risky:
            skip += f"\n\n⚠ 其中包含高风险进程：{'、'.join(sorted(set(risky)))}，" \
                    "结束后桌面或任务管理器会一并关闭。"

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(title)
        box.setText(f"确认结束以下 {len(allowed)} 个进程？")
        box.setInformativeText(f"{preview}{more}{skip}\n\n未保存的数据会丢失，操作不可撤销。")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        box.button(QMessageBox.Yes).setText("确认结束")
        box.button(QMessageBox.Cancel).setText("取消")
        if box.exec_() != QMessageBox.Yes:
            return

        self.set_status("正在结束进程…")
        threading.Thread(
            target=self._kill_worker,
            args=([r["pid"] for r in allowed], [r["name"] for r in allowed]),
            daemon=True,
        ).start()

    def _kill_worker(self, pids, names):
        killed = []
        failed = []
        for pid, name in zip(pids, names):
            try:
                process = psutil.Process(pid)
                process.kill()
                killed.append(f"{name} (PID {pid})")
            except psutil.NoSuchProcess:
                killed.append(f"{name} (PID {pid}) 已自行退出")
            except psutil.AccessDenied:
                failed.append(f"{name} (PID {pid}) 权限不足，需要管理员运行")
            except Exception as error:
                failed.append(f"{name} (PID {pid}) {error}")
        self.kill_done.emit([killed, failed])

    def _on_kill_done(self, result):
        killed, failed = result
        message = f"已结束 {len(killed)} 个进程"
        if failed:
            message += f"，{len(failed)} 个失败"
        self.set_status(message + " · " + now_text())
        if failed:
            QMessageBox.warning(
                self, "部分进程未能结束",
                "\n".join(failed[:app_config.KILL_CONFIRM_LIMIT])
                + ("\n…" if len(failed) > app_config.KILL_CONFIRM_LIMIT else "")
                + "\n\n提示：结束其他用户的进程或以管理员身份重新运行本工具。",
            )
        self.cache.clear()  # 强制重建 Process 对象，避免复用已被杀掉的实例
        self.reload()

    # ---------------- 右键菜单 ----------------
    def _on_table_menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        rows = self.selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        action_kill = menu.addAction(f"结束进程（{len(rows)} 个）")
        action_tree = menu.addAction("结束进程及其子进程")
        menu.addSeparator()
        action_copy_pid = menu.addAction("复制 PID")
        action_copy_name = menu.addAction("复制进程名")
        action_copy_cmd = menu.addAction("复制命令行")
        menu.addSeparator()
        action_open = menu.addAction("打开文件所在位置")
        action_props = menu.addAction("查看属性")

        action = menu.exec_(self.table.viewport().mapToGlobal(position))
        if action is None:
            return
        if action == action_kill:
            self._confirm_and_kill(rows, title="结束选中进程")
        elif action == action_tree:
            self.kill_tree(rows)
        elif action == action_copy_pid:
            self._to_clipboard("\n".join(str(r["pid"]) for r in rows))
        elif action == action_copy_name:
            self._to_clipboard("\n".join(r["name"] for r in rows))
        elif action == action_copy_cmd:
            self._to_clipboard("\n".join(r["cmdline"] for r in rows))
        elif action == action_open:
            self._open_location(rows[0])
        elif action == action_props:
            self._show_properties(rows[0])

    def kill_tree(self, rows):
        """连同子进程一起结束。"""
        collected = []
        for row in rows:
            collected.append(row)
            try:
                children = psutil.Process(row["pid"]).children(recursive=True)
            except Exception:
                children = []
            for child in children:
                child_row = self._find_row(child.pid)
                collected.append(child_row or {
                    "pid": child.pid,
                    "name": safe_call(child.name, "?"),
                    "memory": 0,
                    "protected": False,
                })
        unique = {}
        for row in collected:
            unique[row["pid"]] = row
        self._confirm_and_kill(list(unique.values()), title="结束进程树")

    def _open_location(self, row):
        target = row["exe"]
        if not target or not os.path.exists(target):
            self.set_status("该进程没有可用的可执行文件路径")
            return
        subprocess.Popen(["explorer", "/select,", target], creationflags=0x08000000)

    def _show_properties(self, row):
        lines = [
            f"进程名：{row['name']}",
            f"PID：{row['pid']}",
            f"状态：{row['status']}",
            f"内存占用：{human_bytes(row['memory'])}",
            f"用户：{row['username']}",
            f"启动时间：{human_time(row['create_time'])}（{human_ago(row['create_time'])}）",
            f"可执行文件：{row['exe'] or '-'}",
            "",
            f"命令行：{row['cmdline'] or '-'}",
        ]
        QMessageBox.information(self, f"进程属性 · {row['name']}", "\n".join(lines))

    def _to_clipboard(self, text):
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
        self.set_status("已复制到剪贴板")
