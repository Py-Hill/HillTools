# -*- coding: utf-8 -*-
"""服务管理：查看 Windows 服务，可启停、改启动类型。

启停与改配置需要管理员权限。普通权限下能查到状态但改不了，
所以界面在启动时就探测一次权限，没权限时按钮置灰并说明原因，
而不是等用户点了才报错。

启停是异步的（StartService 返回时状态还没变完），操作后会轮询等待，
期间按钮显示「正在启动…」并禁用，避免用户连点。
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
from tools import service_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader, StatCard, make_item

COLUMNS = [
    ("name", "服务名", 190, Qt.AlignLeft),
    ("display", "显示名", 280, Qt.AlignLeft),
    ("status", "状态", 90, Qt.AlignCenter),
    ("start_type", "启动类型", 90, Qt.AlignCenter),
    ("pid", "PID", 66, Qt.AlignRight),
    ("user", "登录身份", 130, Qt.AlignLeft),
    ("risk", "风险提示", 200, Qt.AlignLeft),
]

STATUS_FILTERS = ["全部状态", "运行中", "已停止", "已暂停"]
START_FILTERS = ["全部类型", "自动", "手动", "已禁用"]

STATUS_COLORS = {
    "运行中": app_theme.COLOR_SUCCESS,
    "已停止": app_theme.COLOR_TEXT_FAINT,
    "已暂停": app_theme.COLOR_WARN,
}

START_TYPE_COLORS = {
    "自动": app_theme.COLOR_ACCENT,
    "手动": app_theme.COLOR_TEXT_DIM,
    "已禁用": app_theme.COLOR_DANGER,
}


class ServicePage(QWidget):
    """服务管理页。"""

    operation_done = pyqtSignal(bool, str, str)
    services_ready = pyqtSignal(list)
    services_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.services = []
        self.rows = []
        self.admin = False
        self.busy = False           # 正在启停中，避免连点
        self.watching = False
        self._operation_title = "操作失败"
        self.worker_thread = None
        self.reloading = False
        self._reload_announce = True

        self._build_ui()

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(app_config.SERVICE_REFRESH_MS)
        self.refresh_timer.timeout.connect(self.reload)
        QTimer.singleShot(0, self.reload)
        self.operation_done.connect(self._on_operation_done)
        self.services_ready.connect(self._on_services_ready)
        self.services_failed.connect(self._on_services_failed)

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "服务管理",
            "查看 Windows 服务并启停；启停与改启动类型需要管理员权限",
            self,
        )
        self.refresh_button = header.add_button("刷新", self.reload, "primary")
        self.manager_button = header.add_button(
            "打开系统服务管理器", self.open_manager,
            tooltip="有些操作（比如改登录身份）需要系统自带界面")
        layout.addWidget(header)

        layout.addWidget(self._build_stats())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)

        self.status_label = QLabel("正在读取服务列表…")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_stats(self):
        card = Card(self, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(10)

        self.card_total = StatCard("服务总数", "-", "系统已安装的服务", self)
        self.card_running = StatCard("运行中", "-", "正在提供服务", self)
        self.card_auto = StatCard("自动启动", "-", "开机自动运行", self)
        self.card_risky = StatCard("关键服务", "-", "停用会影响系统", self)
        for widget in (self.card_total, self.card_running,
                       self.card_auto, self.card_risky):
            widget.setMinimumWidth(150)
            row.addWidget(widget, 1)
        card.body.addLayout(row)
        return card

    def _build_toolbar(self):
        card = Card(self, padding=12, spacing=8)

        first = QHBoxLayout()
        first.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索服务名、显示名、路径…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.render)
        first.addWidget(self.search_edit, 1)

        self.status_combo = QComboBox()
        self.status_combo.addItems(STATUS_FILTERS)
        self.status_combo.setFixedWidth(110)
        self.status_combo.currentIndexChanged.connect(self.render)
        first.addWidget(self.status_combo)

        self.start_combo = QComboBox()
        self.start_combo.addItems(START_FILTERS)
        self.start_combo.setFixedWidth(110)
        self.start_combo.currentIndexChanged.connect(self.render)
        first.addWidget(self.start_combo)

        self.running_check = QCheckBox("只看运行中")
        self.running_check.stateChanged.connect(self.render)
        first.addWidget(self.running_check)

        self.risky_check = QCheckBox("只看关键服务")
        self.risky_check.setToolTip("停掉会明显影响系统的服务")
        self.risky_check.stateChanged.connect(self.render)
        first.addWidget(self.risky_check)

        self.count_badge = make_badge("—")
        first.addWidget(self.count_badge)
        card.body.addLayout(first)

        # 第二行：操作按钮 + 权限提示
        second = QHBoxLayout()
        second.setSpacing(8)

        self.start_button = QPushButton("启动")
        self.start_button.clicked.connect(self.start_selected)
        second.addWidget(self.start_button)

        self.stop_button = QPushButton("停止")
        self.stop_button.clicked.connect(self.stop_selected)
        second.addWidget(self.stop_button)

        self.restart_button = QPushButton("重启")
        self.restart_button.clicked.connect(self.restart_selected)
        second.addWidget(self.restart_button)

        second.addWidget(self._field("启动类型"))

        self.type_combo = QComboBox()
        self.type_combo.addItems(["自动", "手动", "已禁用"])
        self.type_combo.setFixedWidth(100)
        second.addWidget(self.type_combo)

        self.apply_button = QPushButton("应用")
        self.apply_button.clicked.connect(self.apply_start_type)
        second.addWidget(self.apply_button)

        second.addStretch(1)

        self.admin_badge = make_badge("—")
        self.admin_badge.setToolTip("启停服务和改启动类型都需要管理员权限")
        second.addWidget(self.admin_badge)
        card.body.addLayout(second)
        return card

    def _field(self, text):
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _build_table(self):
        card = Card(self, padding=12, spacing=8)

        top = QHBoxLayout()
        title = QLabel("服务列表")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        hint = QLabel("双击可启动 / 停止")
        hint.setObjectName("Hint")
        top.addWidget(hint)
        card.body.addLayout(top)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([column[1] for column in COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_menu)
        self.table.itemDoubleClicked.connect(lambda _: self.toggle_selected())
        self.table.itemSelectionChanged.connect(self.on_selection_changed)

        header = self.table.horizontalHeader()
        for index, (_, _, width, _) in enumerate(COLUMNS):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
            self.table.setColumnWidth(index, width)
        header.setSectionResizeMode(1, QHeaderView.Stretch)   # 显示名自适应
        card.body.addWidget(self.table, 1)
        return card

    # ---------------- 数据 ----------------
    def reload(self, announce=True):
        """后台读取服务列表；枚举服务大约要 0.3~1 秒，不能卡住切页。"""
        if self.reloading or self.busy:
            return
        self.reloading = True
        self._reload_announce = announce
        if announce:
            self.set_status("正在读取服务列表…")
        thread = threading.Thread(target=self._reload_worker, daemon=True)
        self.worker_thread = thread
        thread.start()

    def _reload_worker(self):
        try:
            services = core.collect_services()
        except Exception as error:
            self.services_failed.emit(str(error))
            return
        self.services_ready.emit(services)

    def _on_services_ready(self, services):
        self.services = services
        self.reloading = False
        self.refresh_button.setEnabled(not self.busy)
        self.admin = core.is_admin()
        self.update_admin_badge()
        self.update_stats()
        self.render()
        if self._reload_announce:
            self.set_status(
                f"✓ 已读取 {len(self.services)} 个服务 · {now_text()}")

    def _on_services_failed(self, message):
        self.reloading = False
        self.refresh_button.setEnabled(not self.busy)
        self.set_status(f"读取失败：{message}")

    def update_admin_badge(self):
        if self.admin:
            refresh_badge(self.admin_badge, "管理员权限 · 可启停", "ok")
        else:
            refresh_badge(self.admin_badge, "普通权限 · 只能查看", "warn")

    def update_stats(self):
        stats = core.summarize(self.services)
        self.card_total.set_value(str(stats["total"]), None, "系统已安装的服务")
        self.card_running.set_value(
            str(stats["running"]), None,
            f"已停止 {stats['stopped']} 个")
        self.card_auto.set_value(
            str(stats["auto"]), None,
            f"手动 {stats['manual']} · 禁用 {stats['disabled']}")
        self.card_risky.set_value(
            str(stats["risky"]), None,
            "停用会明显影响系统" if stats["risky"] else "无",
            color=app_theme.COLOR_WARN if stats["risky"] else None)

    # ---------------- 渲染 ----------------
    def filtered(self):
        status = None if self.status_combo.currentIndex() == 0 \
            else self.status_combo.currentText()
        start_type = None if self.start_combo.currentIndex() == 0 \
            else self.start_combo.currentText()
        return core.filter_services(
            self.services,
            keyword=self.search_edit.text(),
            status=status,
            start_type=start_type,
            only_running=self.running_check.isChecked(),
            only_risky=self.risky_check.isChecked(),
        )

    def render(self):
        self.rows = self.filtered()
        table = self.table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(self.rows))
        for row, service in enumerate(self.rows):
            self._fill_row(row, service)
        table.setUpdatesEnabled(True)

        total = len(self.services)
        refresh_badge(self.count_badge, f"{len(self.rows)} / {total}",
                      "warn" if len(self.rows) != total else "normal")
        self.on_selection_changed()

    def _fill_row(self, row, service):
        table = self.table
        table.setItem(row, 0, make_item(
            service.name, sort_value=service.name.lower(),
            color=app_theme.COLOR_TEXT, mono=True,
            tooltip=service.name, align=Qt.AlignLeft | Qt.AlignVCenter))

        table.setItem(row, 1, make_item(
            service.display_name, sort_value=service.display_name.lower(),
            color=app_theme.COLOR_TEXT_DIM,
            tooltip=service.display_name,
            align=Qt.AlignLeft | Qt.AlignVCenter))

        table.setItem(row, 2, make_item(
            service.status, sort_value=service.status,
            color=STATUS_COLORS.get(service.status, app_theme.COLOR_TEXT_DIM),
            align=Qt.AlignCenter))

        table.setItem(row, 3, make_item(
            service.start_type, sort_value=service.start_type,
            color=START_TYPE_COLORS.get(service.start_type,
                                        app_theme.COLOR_TEXT_DIM),
            align=Qt.AlignCenter))

        table.setItem(row, 4, make_item(
            service.pid or "—", sort_value=service.pid or 0,
            color=app_theme.COLOR_TEXT_FAINT,
            align=Qt.AlignRight | Qt.AlignVCenter))

        table.setItem(row, 5, make_item(
            service.username or "—", sort_value=service.username,
            color=app_theme.COLOR_TEXT_DIM,
            align=Qt.AlignLeft | Qt.AlignVCenter))

        risk = service.risk()
        table.setItem(row, 6, make_item(
            risk or "—", sort_value=risk,
            color=app_theme.COLOR_WARN if risk else app_theme.COLOR_TEXT_FAINT,
            tooltip=risk, align=Qt.AlignLeft | Qt.AlignVCenter))

    # ---------------- 选中与按钮状态 ----------------
    def current_service(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def on_selection_changed(self):
        """按选中项的状态决定哪些按钮可用。"""
        service = self.current_service()
        enabled = service is not None and self.admin and not self.busy
        can_start = enabled and service.can_start()
        can_stop = enabled and service.can_stop()
        can_restart = enabled and (service.running() or service.stopped())

        self.start_button.setEnabled(can_start)
        self.stop_button.setEnabled(can_stop)
        self.restart_button.setEnabled(can_restart)
        self.type_combo.setEnabled(enabled)
        self.apply_button.setEnabled(enabled)

        if service is None:
            return
        # 下拉框对齐到当前服务的启动类型
        index = self.type_combo.findText(service.start_type)
        if index >= 0 and self.type_combo.currentIndex() != index:
            self.type_combo.blockSignals(True)
            self.type_combo.setCurrentIndex(index)
            self.type_combo.blockSignals(False)

        if not self.admin:
            self.set_status(
                f"已选中「{service.display_name}」· "
                "当前是普通权限，启停服务需要以管理员身份运行本工具")

    def set_busy(self, busy, message=""):
        """启停期间锁住界面，避免用户连点。"""
        self.busy = busy
        self.table.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy)
        if busy:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            if message:
                self.set_status(message)
            QApplication.processEvents()
        else:
            QApplication.restoreOverrideCursor()
        self.on_selection_changed()

    # ---------------- 操作 ----------------
    def toggle_selected(self):
        service = self.current_service()
        if service is None:
            return
        if service.can_stop():
            self.stop_selected()
        elif service.can_start():
            self.start_selected()

    def require_admin(self, service):
        """没有管理员权限时给出明确指引，而不是让它失败。"""
        if self.admin:
            return True
        QMessageBox.warning(
            self, "需要管理员权限",
            f"启动、停止服务以及修改启动类型都需要管理员权限。\n\n"
            f"请关掉本工具，右键「以管理员身份运行」后再操作。\n\n"
            f"（当前选中：{service.display_name}）")
        return False

    def start_selected(self):
        service = self.current_service()
        if service is None or not self.require_admin(service):
            return
        self._run_service_operation(
            "启动失败", f"正在启动「{service.display_name}」…",
            core.start_service, service.name,
            f"✓ 已启动「{service.display_name}」")

    def stop_selected(self):
        service = self.current_service()
        if service is None or not self.require_admin(service):
            return

        message = f"停止服务「{service.display_name}」？\n\n"
        risk = service.risk()
        if risk:
            message += f"注意：{risk}。\n\n"
        message += "停止后依赖它的功能会立即失效。"
        if QMessageBox.question(
            self, "停止服务", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        self._run_service_operation(
            "停止失败", f"正在停止「{service.display_name}」…",
            core.stop_service, service.name,
            f"✓ 已停止「{service.display_name}」")

    def restart_selected(self):
        service = self.current_service()
        if service is None or not self.require_admin(service):
            return

        message = f"重启服务「{service.display_name}」？\n\n"
        message += "它会先停止再启动，期间相关功能会短暂中断。"
        risk = service.risk()
        if risk:
            message += f"\n\n注意：{risk}。"
        if QMessageBox.question(
            self, "重启服务", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        self._run_service_operation(
            "重启失败", f"正在重启「{service.display_name}」…",
            core.restart_service, service.name,
            f"✓ 已重启「{service.display_name}」")

    def _run_service_operation(self, title, message, worker, name, success_text):
        """启停会阻塞等待服务状态变化（最多几十秒），放后台线程做。"""
        if self.busy:
            self.set_status("上一个操作还没完成，请稍候…")
            return
        self._operation_title = title
        self.set_busy(True, message)

        def run():
            try:
                ok, error = worker(name)
            except Exception as exc:
                ok, error = False, "操作出错：%s" % exc
            self.operation_done.emit(bool(ok), error or "",
                                     success_text if ok else "")

        thread = threading.Thread(target=run, daemon=True)
        self.worker_thread = thread
        thread.start()

    def _on_operation_done(self, ok, error, success_text):
        self.set_busy(False)
        self.reload(announce=False)
        if not ok:
            QMessageBox.warning(self, self._operation_title, error)
            self.set_status(f"{self._operation_title}：{error}")
        else:
            self.set_status(success_text)

    def apply_start_type(self):
        service = self.current_service()
        if service is None or not self.require_admin(service):
            return
        target = self.type_combo.currentText()
        if target == service.start_type:
            self.set_status("启动类型没变，无需修改")
            return

        message = (f"把「{service.display_name}」的启动类型改为「{target}」？\n\n")
        if target == "已禁用":
            message += "改为已禁用后，它的依赖服务可能也无法启动。"
        elif target == "自动" and service.start_type == "已禁用":
            message += "改为自动后，开机会自动运行它。"

        if QMessageBox.question(
            self, "修改启动类型", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        key = {"自动": "automatic", "手动": "manual", "已禁用": "disabled"}[target]
        ok, error = core.set_start_type(service.name, key)
        if not ok:
            QMessageBox.warning(self, "修改失败", error)
            self.set_status(f"修改失败：{error}")
            return
        self.set_status(f"✓ 已把「{service.display_name}」的启动类型改为「{target}」")
        self.reload()

    def open_manager(self):
        ok, error = core.open_services_manager()
        self.set_status("✓ 已打开系统服务管理器" if ok else f"打开失败：{error}")

    def copy_field(self, field):
        service = self.current_service()
        if service is None:
            return
        values = {
            "name": service.name,
            "display": service.display_name,
            "path": service.binpath,
            "row": "\t".join([
                service.name, service.display_name, service.status,
                service.start_type, str(service.pid or ""), service.username,
            ]),
        }
        QApplication.clipboard().setText(values.get(field, ""))
        self.set_status("✓ 已复制")

    def show_menu(self, position):
        service = self.current_service()
        if service is None:
            return
        menu = QMenu(self)
        if self.admin:
            if service.can_start():
                menu.addAction("启动", self.start_selected)
            if service.can_stop():
                menu.addAction("停止", self.stop_selected)
            if service.running() or service.stopped():
                menu.addAction("重启", self.restart_selected)
            menu.addSeparator()
        else:
            menu.addAction("需要管理员权限才能启停") \
                .setEnabled(False)
            menu.addSeparator()
        menu.addAction("复制服务名", lambda: self.copy_field("name"))
        menu.addAction("复制显示名", lambda: self.copy_field("display"))
        menu.addAction("复制可执行文件路径", lambda: self.copy_field("path"))
        menu.addAction("复制整行", lambda: self.copy_field("row"))
        menu.addSeparator()
        menu.addAction("筛选这个服务",
                       lambda: self.search_edit.setText(service.name))
        menu.exec_(self.table.viewport().mapToGlobal(position))

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        self.watching = True
        self.refresh_timer.start()
        if not self.services:
            self.reload()

    def on_hide(self):
        self.watching = False
        self.refresh_timer.stop()

    def stop(self):
        self.watching = False
        self.refresh_timer.stop()
