# -*- coding: utf-8 -*-
"""任务管理器：进程列表 / 搜索 / 关键词批量结束。

采集分两级：快扫描每 2 秒取廉价字段，慢扫描每 10 秒在独立线程补
状态、线程数、句柄数（这些字段要打开进程句柄，400+ 进程约 4 秒）。
"""

import os
import subprocess
import threading
import time

import psutil
from PyQt5.QtCore import QItemSelectionModel, Qt, QTimer, pyqtSignal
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
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago, human_bytes, human_time, now_text, seconds_to_text, text_of
from widgets import Card, PageHeader, make_chip, make_item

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


# 需要打开进程句柄的字段很慢（400 个进程约 4 秒），放到独立线程低频补采
DETAIL_REFRESH_SECONDS = 15
# 每处理几条就短暂让出 GIL，否则 400+ 进程连续扫描会让界面停顿半秒左右
SCAN_YIELD_EVERY = 4
SCAN_YIELD_SECONDS = 0.001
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


def scan_fast(cache, memory_total):
    """快速扫描：只取廉价字段，供高频刷新使用。

    cache 复用 psutil.Process 对象：只有复用同一对象，
    cpu_percent() 才能算出两次调用之间的真实占用率。
    oneshot() 让同一进程的多个字段共用一次句柄打开，实测省 30% 时间。
    """
    seen = []
    cpu_count = psutil.cpu_count() or 1
    for index, proc in enumerate(psutil.process_iter()):
        if index % SCAN_YIELD_EVERY == 0:
            time.sleep(SCAN_YIELD_SECONDS)
        try:
            with proc.oneshot():
                pid = proc.pid
                create_time = proc.create_time()
                entry = cache.get(pid)
                if entry is None or entry["create_time"] != create_time:
                    proc.cpu_percent()  # 第一次调用只是打点，返回 0
                    entry = {
                        "proc": proc,
                        "create_time": create_time,
                    }
                    entry.update(SLOW_FIELDS_PLACEHOLDER)
                    entry.update(CPU_PLACEHOLDER)
                    cache[pid] = entry
                cpu_percent = proc.cpu_percent()
                # 首个采样点只是打点，这一轮的值没有参考意义
                entry["cpu_ready"] = entry["cpu_ready"] or entry["cpu"] is not None
                entry["cpu"] = cpu_percent
                memory_info = proc.memory_info()
                entry["name"] = proc.name()
                entry["rss"] = memory_info.rss if memory_info else 0
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        except Exception:
            continue
        seen.append(pid)

    # 清理已经消失的进程，避免缓存无限膨胀
    for pid in list(cache.keys()):
        if pid not in seen:
            cache.pop(pid, None)

    # 这里只返回快字段；状态/线程数/句柄数/命令行/路径/用户由后台慢扫描补，
    # 否则 400 个进程第一次打开要等 4 秒以上，点一下就像卡死了。
    return rows_from_cache(cache, seen, memory_total, cpu_count)


def rows_from_cache(cache, pids, memory_total, cpu_count=None):
    """把缓存里的进程整理成表格行。"""
    cpu_count = cpu_count or psutil.cpu_count() or 1
    now = time.time()
    own = own_process_tree()
    rows = []
    for pid in pids:
        entry = cache.get(pid)
        if entry is None:
            continue
        name = entry.get("name", "?")
        rss = entry.get("rss", 0)
        cpu_percent = entry.get("cpu")
        rows.append(
            {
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
                "username": entry["username"] or "-",
                "create_time": entry["create_time"],
                "uptime": seconds_to_text(now - entry["create_time"]),
                "cmdline": entry["cmdline"] or "-",
                "exe": entry["exe"],
                "protected": is_protected(name),
                "self": pid in own,
            }
        )
    return rows


def scan_entries_detail(entries, cache, deadline=None):
    """补齐一批进程的状态、线程数、句柄数。

    和 scan_fast 可能并行（两者改的是不同字段）。期间进程会退出、PID 会被复用，
    所以取值和写回分两步，写回前确认这条 entry 还是 cache 里当前的那一条。
    deadline 是 time.monotonic() 时间点，超过就提前收工，剩下的留给后台慢扫描。
    """
    for index, entry in enumerate(entries):
        if index % SCAN_YIELD_EVERY == 0:
            time.sleep(SCAN_YIELD_SECONDS)
        if deadline is not None and time.monotonic() > deadline:
            return
        proc = entry["proc"]
        if cache.get(proc.pid) is not entry:
            continue
        need_heavy = entry.get("status") == SLOW_FIELDS_PLACEHOLDER["status"]
        try:
            with proc.oneshot():
                status = proc.status()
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


UI_SIGNALS = None


class TaskManagerPage(QWidget):
    """进程查看 / 搜索 / 一键结束。"""

    rows_ready = pyqtSignal(list)
    kill_done = pyqtSignal(list)
    detail_scanned = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache = {}
        self.rows = []
        # pid -> 表格行号。注意这是「过滤+排序后的显示顺序」下标，
        # 不能拿去索引 self.rows（那是采集顺序），两者的顺序并不一致。
        self.row_index = {}
        # pid -> 行数据对象。要按 pid 取行数据时用这个，
        # 不要再拿 row_index 去套 self.rows，那样会取到别的进程。
        self.rows_by_pid = {}
        self.scanning = False
        self.detail_scanning = False
        self.warming = False       # 启动后预热快扫描时，先不渲染也不补慢字段
        self.sort_column = 3
        self.sort_order = Qt.DescendingOrder
        self.worker_thread = None  # 主窗口关窗时要 join 的采集线程
        self.worker_threads = []   # 快扫和慢扫可能同时在跑，都要记下来
        self.alive = True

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

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([c[1] for c in COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSortIndicator(3, Qt.DescendingOrder)
        self.table.horizontalHeader().sortIndicatorChanged.connect(self._on_sort_changed)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_menu)
        self.table.doubleClicked.connect(lambda _: self.kill_selected())
        for index, (_, _, width, _) in enumerate(COLUMNS):
            if index == len(COLUMNS) - 1:
                self.table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                self.table.setColumnWidth(index, width)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Interactive)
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
        if self.rows and self.table.rowCount() == 0:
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
            rows = scan_fast(self.cache, psutil.virtual_memory().total)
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
        self._render()
        # 还有没拿到明细的进程（首次启动、刚拉起的新进程）就立刻补一轮，
        # 不用等 10 秒的定时器，否则那些行会一直停在「读取中」。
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
        self._render()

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
        self._render()

    def _visible_rows(self):
        keyword = self.search_input.text().strip().lower()
        hide_system = self.hide_system_box.isChecked()
        only_selected = self.only_selected_box.isChecked()
        selected = self.selected_pids()
        result = []
        for row in self.rows:
            if hide_system and str(row["exe"]).lower().startswith("c:\\windows"):
                continue
            if only_selected and row["pid"] not in selected:
                continue
            if keyword:
                haystack = f"{row['name']} {row['pid']} {row['username']} {row['cmdline']}".lower()
                if keyword not in haystack:
                    continue
            result.append(row)
        return result

    def _render(self):
        """原地刷新表格：已有行只改单元格文本，不重建控件，避免闪烁与滚动跳动。"""
        column_key = COLUMNS[self.sort_column][0]
        rows = sort_rows(self._visible_rows(), column_key, self.sort_order == Qt.DescendingOrder)
        selected = self.selected_pids()
        previous_index = self.row_index
        self.row_index = {}
        self.rows_by_pid = {row["pid"]: row for row in rows}

        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        if self.table.rowCount() != len(rows):
            self.table.setRowCount(len(rows))
        for position, row in enumerate(rows):
            self.row_index[row["pid"]] = position
            self._fill_row(position, row, selected, previous_index)
        self.table.setUpdatesEnabled(True)
        self._sync_selection(selected)

        self.summary_label.setText(
            f"共 {len(self.rows)} 个进程 · 当前显示 {len(rows)} 个 · 已选中 {len(selected)} 个"
        )

    def _fill_row(self, position, row, selected, previous_index):
        """填一行数据；行号没变就只更新文字，变了才整体重写。"""
        pid_item = self.table.item(position, 0)
        same_row = (
            pid_item is not None
            and pid_item.data(Qt.UserRole + 1) == row["pid"]
            and previous_index.get(row["pid"]) == position
        )
        for column, (key, _, _, align) in enumerate(COLUMNS):
            text, sort_value, color, tooltip = self.cell_payload(row, key)
            item = self.table.item(position, column) if same_row else None
            if item is None:
                item = make_item(text, sort_value, color=color, tooltip=tooltip, align=align)
                if key == "pid":
                    item.setData(Qt.UserRole + 1, row["pid"])
                self.table.setItem(position, column, item)
                continue
            if item.text() != text:
                item.setText(text)
            item.setData(Qt.UserRole, sort_value)
            if color:
                item.setForeground(QColor(color))
            if tooltip:
                item.setToolTip(tooltip)

    def cell_payload(self, row, key):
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

    def _sync_selection(self, selected):
        """刷新会清掉选中状态，这里按 PID 还原回去。"""
        if not selected or not self.row_index:
            return
        model = self.table.model()
        selection = self.table.selectionModel()
        selection.clearSelection()
        first_row = -1
        for pid in selected:
            position = self.row_index.get(pid)
            if position is None:
                continue
            selection.select(
                model.index(position, 0),
                QItemSelectionModel.Select | QItemSelectionModel.Rows,
            )
            if first_row == -1:
                first_row = position
        if first_row >= 0:
            selection.setCurrentIndex(model.index(first_row, 0),
                                      QItemSelectionModel.NoUpdate)

    # ---------------- 选择 ----------------
    def selected_pids(self):
        selection = self.table.selectionModel()
        if selection is None:
            return set()
        pids = set()
        for index in selection.selectedRows():
            item = self.table.item(index.row(), 0)
            if item is not None and item.data(Qt.UserRole + 1) is not None:
                pids.add(int(item.data(Qt.UserRole + 1)))
        return pids

    def selected_rows(self):
        result = []
        for pid in self.selected_pids():
            row = self._find_row(pid)
            if row:
                result.append(row)
        return result

    def _find_row(self, pid):
        """按 pid 取行数据。

        必须走 rows_by_pid 而不是「row_index[pid] 去索引 self.rows」：
        row_index 是显示顺序（过滤+排序后）的下标，self.rows 是采集顺序，
        两者顺序不同，混用会返回另一个进程的行 —— 那会导致结束错进程。
        """
        return self.rows_by_pid.get(pid)

    def _apply_filter(self):
        self._render()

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
        result = []
        for row in self.rows:
            haystack = f"{row['name']} {row['cmdline']}".lower()
            if needle in haystack:
                result.append(row)
        return result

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
        self.row_index.clear()
        self.reload()

    # ---------------- 右键菜单 ----------------
    def _on_table_menu(self, position):
        item = self.table.itemAt(position)
        if item is None:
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
