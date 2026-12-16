# -*- coding: utf-8 -*-
"""端口与连接：看谁在占用端口、连到了哪里，并可直接结束占用进程。

连接是动态变化的，做成定时刷新；只在页面可见时才轮询，
切到别的工具就停掉，免得后台空转。
"""

import threading

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import now_text
from tools import port_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader, StatCard, make_item

COLUMNS = [
    ("protocol", "协议", 62, Qt.AlignCenter),
    ("local", "本地地址", 210, Qt.AlignLeft),
    ("remote", "对端地址", 210, Qt.AlignLeft),
    ("status", "状态", 100, Qt.AlignCenter),
    ("pid", "PID", 62, Qt.AlignRight),
    ("process", "进程", 165, Qt.AlignLeft),
    ("user", "用户", 100, Qt.AlignLeft),
    ("hint", "端口用途", 150, Qt.AlignLeft),
]

PROTOCOLS = ["全部", "TCP", "UDP"]
STATUS_FILTERS = ["全部状态", "监听中", "已建立", "等待关闭", "无状态"]

# 状态到颜色的映射
STATUS_COLORS = {
    "监听中": app_theme.COLOR_SUCCESS,
    "已建立": app_theme.COLOR_ACCENT,
    "等待关闭": app_theme.COLOR_TEXT_FAINT,
    "无状态": app_theme.COLOR_TEXT_DIM,
}


class PortPage(QWidget):
    """端口与连接页。"""

    connections_ready = pyqtSignal(list)
    connections_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.connections = []
        self.rows = []
        self.watching = False
        self.refresh_timer = None
        self.reloading = False
        self.alive = True
        self.worker_thread = None
        self.connections_ready.connect(self._on_connections_ready)
        self.connections_failed.connect(self._on_connections_failed)

        self._build_ui()

        # 首次采集放在事件循环里跑，避免构造时卡住启动流程
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(app_config.PORT_REFRESH_MS)
        self.refresh_timer.timeout.connect(self.reload)
        QTimer.singleShot(0, self.reload)

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "端口与连接",
            "查看 TCP/UDP 连接与端口占用归属，可直接结束占用端口的进程",
            self,
        )
        self.refresh_button = header.add_button("立即刷新", self.reload, "primary")
        layout.addWidget(header)

        layout.addWidget(self._build_stats())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)

        self.status_label = QLabel("正在采集连接…")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_stats(self):
        """顶部四张统计卡：总数 / 监听 / 已建立 / 需留意。"""
        card = Card(self, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(10)

        self.card_total = StatCard("连接总数", "-", "TCP + UDP", self)
        self.card_listen = StatCard("监听端口", "-", "等待外部连接", self)
        self.card_established = StatCard("已建立", "-", "正在通信", self)
        self.card_risky = StatCard("需留意", "-", "对外暴露的敏感端口", self)
        self.card_total.setMinimumWidth(0)
        for widget in (self.card_total, self.card_listen,
                       self.card_established, self.card_risky):
            widget.setMinimumWidth(150)
            row.addWidget(widget, 1)
        card.body.addLayout(row)
        return card

    def _build_toolbar(self):
        card = Card(self, padding=12, spacing=8)

        first = QHBoxLayout()
        first.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "搜索端口、进程名、PID、IP（例如 8080 或 chrome）")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.render)
        first.addWidget(self.search_edit, 1)

        self.protocol_combo = QComboBox()
        self.protocol_combo.addItems(PROTOCOLS)
        self.protocol_combo.setFixedWidth(90)
        self.protocol_combo.currentIndexChanged.connect(self.render)
        first.addWidget(self.protocol_combo)

        self.status_combo = QComboBox()
        self.status_combo.addItems(STATUS_FILTERS)
        self.status_combo.setFixedWidth(120)
        self.status_combo.currentIndexChanged.connect(self.render)
        first.addWidget(self.status_combo)

        self.listen_check = QCheckBox("只看监听")
        self.listen_check.stateChanged.connect(self.render)
        first.addWidget(self.listen_check)

        self.auto_check = QCheckBox("自动刷新")
        self.auto_check.setChecked(True)
        self.auto_check.stateChanged.connect(self.toggle_auto)
        first.addWidget(self.auto_check)

        self.count_badge = make_badge("—")
        first.addWidget(self.count_badge)
        card.body.addLayout(first)

        # 第二行：端口快查 + 敏感端口提示
        second = QHBoxLayout()
        second.setSpacing(8)
        label = QLabel("端口快查")
        label.setObjectName("FieldLabel")
        second.addWidget(label)

        self.port_edit = QLineEdit()
        self.port_edit.setPlaceholderText("输入端口号")
        self.port_edit.setFixedWidth(110)
        self.port_edit.returnPressed.connect(self.lookup_port)
        second.addWidget(self.port_edit)

        lookup = QPushButton("查占用")
        lookup.setObjectName("Chip")
        lookup.clicked.connect(self.lookup_port)
        second.addWidget(lookup)

        second.addStretch(1)
        self.risk_label = QLabel("")
        self.risk_label.setObjectName("Hint")
        second.addWidget(self.risk_label)
        card.body.addLayout(second)
        return card

    def _build_table(self):
        card = Card(self, padding=12, spacing=8)

        title = QLabel("连接明细")
        title.setObjectName("SectionTitle")
        card.body.addWidget(title)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([column[1] for column in COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_menu)
        self.table.itemDoubleClicked.connect(lambda _: self.copy_row())

        header = self.table.horizontalHeader()
        for index, (_, _, width, _) in enumerate(COLUMNS):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
            self.table.setColumnWidth(index, width)
        # 端口用途列自适应
        header.setSectionResizeMode(7, QHeaderView.Stretch)
        card.body.addWidget(self.table, 1)
        return card

    # ---------------- 采集 ----------------
    def reload(self):
        """后台枚举连接；net_connections + 进程名解析大约要几百毫秒。"""
        if self.reloading or not self.alive:
            return
        self.reloading = True
        thread = threading.Thread(target=self._reload_worker, daemon=True)
        self.worker_thread = thread
        thread.start()

    def _reload_worker(self):
        try:
            connections = core.collect_connections()
        except Exception as error:
            if self.alive:
                self.connections_failed.emit(str(error))
            return
        if self.alive:
            self.connections_ready.emit(connections)

    def _on_connections_ready(self, connections):
        self.connections = connections
        self.reloading = False
        self.update_stats()
        self.render()
        self.set_status(f"✓ 已刷新 · {now_text()}")

    def _on_connections_failed(self, message):
        self.reloading = False
        self.set_status(f"采集失败：{message}")

    def update_stats(self):
        stats = core.summarize(self.connections)
        self.card_total.set_value(str(stats["total"]), None,
                                  f"TCP {stats['tcp']} · UDP {stats['udp']}")
        self.card_listen.set_value(str(stats["listening"]), None,
                                   f"涉及 {stats['process_count']} 个进程")
        self.card_established.set_value(str(stats["established"]), None,
                                        "正在通信的连接")
        risky = stats["risky"]
        self.card_risky.set_value(
            str(risky), None,
            "对外暴露的敏感端口" if risky else "没有对外暴露的敏感端口",
            color=app_theme.COLOR_DANGER if risky else app_theme.COLOR_SUCCESS)

        if risky:
            ports = sorted({c.local_port for c in self.connections
                            if c.is_listening() and c.risk_hint()})
            self.risk_label.setText(
                "敏感端口：" + "、".join(str(p) for p in ports[:6])
                + ("…" if len(ports) > 6 else ""))
        else:
            self.risk_label.setText("")

    # ---------------- 渲染 ----------------
    def filtered(self):
        protocol = None if self.protocol_combo.currentIndex() == 0 \
            else self.protocol_combo.currentText()
        status = None if self.status_combo.currentIndex() == 0 \
            else self.status_combo.currentText()
        return core.filter_connections(
            self.connections,
            keyword=self.search_edit.text(),
            only_listening=self.listen_check.isChecked(),
            protocol=protocol,
            status=status,
        )

    def render(self):
        self.rows = sorted(self.filtered(), key=core.sort_key)
        table = self.table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(self.rows))
        for row, conn in enumerate(self.rows):
            self._fill_row(row, conn)
        table.setUpdatesEnabled(True)

        total = len(self.connections)
        text = f"{len(self.rows)} / {total}"
        refresh_badge(self.count_badge, text,
                      "warn" if len(self.rows) != total else "normal")

    def _fill_row(self, row, conn):
        table = self.table
        table.setItem(row, 0, make_item(
            conn.protocol, sort_value=conn.protocol,
            color=app_theme.COLOR_JSON_BOOL if conn.protocol == "TCP"
            else app_theme.COLOR_JSON_NUMBER,
            align=Qt.AlignCenter))

        table.setItem(row, 1, make_item(
            conn.local_text(), sort_value=conn.local_port,
            color=app_theme.COLOR_TEXT, mono=True,
            tooltip=conn.local_text(), align=Qt.AlignLeft | Qt.AlignVCenter))

        remote = conn.display_remote()
        table.setItem(row, 2, make_item(
            remote, sort_value=conn.remote_port or 0,
            color=app_theme.COLOR_TEXT_DIM if remote == "—" else app_theme.COLOR_TEXT,
            mono=True, tooltip=remote, align=Qt.AlignLeft | Qt.AlignVCenter))

        table.setItem(row, 3, make_item(
            conn.status, sort_value=conn.status,
            color=STATUS_COLORS.get(conn.status, app_theme.COLOR_TEXT_DIM),
            align=Qt.AlignCenter))

        table.setItem(row, 4, make_item(
            conn.pid or "—", sort_value=conn.pid,
            color=app_theme.COLOR_TEXT_DIM, align=Qt.AlignRight | Qt.AlignVCenter))

        table.setItem(row, 5, make_item(
            conn.process_name, sort_value=conn.process_name.lower(),
            color=app_theme.COLOR_TEXT if conn.pid else app_theme.COLOR_TEXT_FAINT,
            tooltip=conn.process_name, align=Qt.AlignLeft | Qt.AlignVCenter))

        table.setItem(row, 6, make_item(
            conn.username or "—", sort_value=conn.username,
            color=app_theme.COLOR_TEXT_DIM, align=Qt.AlignLeft | Qt.AlignVCenter))

        # 端口用途：敏感端口的提示优先，用红字标出来
        hint = conn.risk_hint() or conn.port_hint()
        table.setItem(row, 7, make_item(
            hint or "—", sort_value=hint,
            color=app_theme.COLOR_DANGER if conn.risk_hint()
            else app_theme.COLOR_TEXT_DIM,
            tooltip=hint, align=Qt.AlignLeft | Qt.AlignVCenter))

    # ---------------- 交互 ----------------
    def current_conn(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def lookup_port(self):
        """查某个端口被谁占用。"""
        text = self.port_edit.text().strip()
        if not text:
            self.set_status("先输入要查的端口号")
            return
        if not text.isdigit():
            self.set_status("端口号只能是数字")
            return
        port = int(text)
        if not 1 <= port <= 65535:
            self.set_status("端口号范围是 1 - 65535")
            return

        hits = core.port_usage(self.connections, port)
        if not hits:
            self.set_status(f"端口 {port} 当前没有被占用")
            return

        # 直接过滤出相关行，比弹窗更顺手
        self.search_edit.setText(str(port))
        process = hits[0].process_name
        extra = core.COMMON_PORTS.get(port, "")
        message = f"端口 {port} 被 {len(hits)} 条连接占用（{process}）"
        if extra:
            message += f" · 用途：{extra}"
        self.set_status(message)

    def kill_selected(self):
        conn = self.current_conn()
        if conn is None:
            self.set_status("先选中一条连接")
            return
        if not conn.pid:
            QMessageBox.information(self, "无法结束", "这条连接属于系统进程，不能结束。")
            return

        risk = conn.risk_hint()
        message = (f"结束进程「{conn.process_name}」(PID {conn.pid})？\n\n"
                   f"它会释放端口 {conn.local_port}，"
                   f"但该进程的所有连接都会中断。")
        if risk:
            message += f"\n\n注意：{risk}"
        if QMessageBox.question(
            self, "结束进程", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        ok, detail = core.kill_process(conn.pid)
        if not ok:
            QMessageBox.warning(self, "结束失败", detail)
            self.set_status(f"结束失败：{detail}")
            return
        self.reload()
        self.set_status(f"✓ 已结束「{detail}」，端口 {conn.local_port} 应已释放")

    def copy_row(self):
        """复制整行信息，方便贴给别人排查。"""
        conn = self.current_conn()
        if conn is None:
            return
        text = "\t".join([
            conn.protocol, conn.local_text(), conn.remote_text(), conn.status,
            str(conn.pid), conn.process_name, conn.username,
            conn.risk_hint() or conn.port_hint(),
        ])
        QApplication.clipboard().setText(text)
        self.set_status("✓ 已复制该行信息")

    def copy_local(self):
        conn = self.current_conn()
        if conn is None:
            return
        QApplication.clipboard().setText(conn.local_text())
        self.set_status("✓ 已复制本地地址")

    def copy_remote(self):
        conn = self.current_conn()
        if conn is None:
            return
        QApplication.clipboard().setText(conn.remote_text())
        self.set_status("✓ 已复制对端地址")

    def copy_pid(self):
        conn = self.current_conn()
        if conn is None or not conn.pid:
            return
        QApplication.clipboard().setText(str(conn.pid))
        self.set_status("✓ 已复制 PID")

    def show_menu(self, position):
        conn = self.current_conn()
        if conn is None:
            return
        menu = QMenu(self)
        if conn.pid:
            menu.addAction(f"结束进程 {conn.process_name}",
                           self.kill_selected)
            menu.addSeparator()
        menu.addAction("复制整行", self.copy_row)
        menu.addAction("复制本地地址", self.copy_local)
        menu.addAction("复制对端地址", self.copy_remote)
        if conn.pid:
            menu.addAction("复制 PID", self.copy_pid)
        menu.addSeparator()
        menu.addAction(f"筛选该进程（{conn.process_name}）",
                       lambda: self.search_edit.setText(conn.process_name))
        menu.addAction(f"筛选该端口（{conn.local_port}）",
                       lambda: self.search_edit.setText(str(conn.local_port)))
        menu.exec_(self.table.viewport().mapToGlobal(position))

    # ---------------- 定时器 ----------------
    def toggle_auto(self):
        if self.auto_check.isChecked() and self.watching:
            self.refresh_timer.start()
        elif not self.auto_check.isChecked():
            self.refresh_timer.stop()

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        """页面可见时才轮询。"""
        self.watching = True
        if self.auto_check.isChecked():
            self.refresh_timer.start()
        self.reload()

    def on_hide(self):
        self.watching = False
        self.refresh_timer.stop()

    def stop(self):
        self.alive = False
        self.watching = False
        self.refresh_timer.stop()
