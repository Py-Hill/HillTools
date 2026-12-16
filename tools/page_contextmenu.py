# -*- coding: utf-8 -*-
"""右键菜单管理页：按「在哪右键」分三个页签，每行带图标和开关。

跟启动项管理一个套路：改动走「备份后删除」，需要管理员权限时按需提权。
扫描和操作都放后台线程 —— 枚举 HKCR 要读几百个子键，同步跑会冻界面。
"""

import threading

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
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
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_theme
from tools import contextmenu_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, FileIconCache, PageHeader, make_item

# 合并之后「出现位置」一列要放得下「所有文件（扩展） / 文件夹空白处（扩展） /
# 文件夹（扩展） / 驱动器（扩展）」这种，太窄就全被截断，看不出有哪几处
COLUMNS = [
    ("name", "菜单项名称", 260, Qt.AlignLeft),
    ("source", "出现位置", 290, Qt.AlignLeft),
    ("command", "命令 / 实现", 260, Qt.AlignLeft),
    ("state", "状态", 88, Qt.AlignCenter),
    ("action", "设置", 120, Qt.AlignCenter),
]

ICON_SIZE = 20


class RowGroup:
    """列表里的一行：同一个菜单项在多个位置的注册集合。

    Windows 会把同一条菜单注册到好几个地方 —— 比如「在此处打开
    Powershell 窗口」在 `Directory\\shell`、`Directory\\Background\\shell`、
    `Drive\\shell` 各有一份，命令完全相同。逐条列出来就是三行一模一样的，
    用户根本看不出区别，只是噪音。

    合并的判据是 **(显示名, 可执行程序)** 相同。

    为什么不直接用完整命令行：同一程序在不同位置注册时，参数占位符写法
    会不一样（文件夹处是 `%1`、文件夹空白处是 `%v.`），命令行一字符串
    比较就被拆成两行，可用户看菜单时根本分不出区别 —— 实测 Git GUI、
    PyCharm、Visual Studio 都是这样。
    按 exe 路径比才抓住"是不是同一个程序"这个本质；真的两个不同程序
    就算同名也不会被合并。
    """

    def __init__(self, entries):
        self.entries = list(entries)
        self.primary = self.entries[0]

    @property
    def display(self):
        return self.primary.display

    @property
    def command(self):
        return self.primary.command

    @property
    def group(self):
        return self.primary.group

    @property
    def kind(self):
        return self.primary.kind

    def sources(self):
        """去重后的出现位置，保持稳定顺序。"""
        seen = []
        for entry in self.entries:
            if entry.source not in seen:
                seen.append(entry.source)
        return seen

    def source_text(self):
        sources = self.sources()
        text = " / ".join(sources)
        if len(self.entries) > len(sources):
            text += "（%d 处）" % len(self.entries)
        return text

    def signature(self):
        """合并判据：显示名 + 可执行程序（不是完整命令行，见类注释）。"""
        return (self.group, self.primary.display.lower(),
                self._program().lower())

    def _program(self):
        """这一组对应的程序路径。取不到就退回完整命令。"""
        return self.primary.command_path() or (self.primary.command or "")

    def key(self):
        """用于界面匹配的 key。"""
        return self.signature()

    def icon_source(self):
        return self.primary.icon_source()


def group_entries(entries):
    """把条目按 (显示名, 可执行程序) 合并成 RowGroup 列表。"""
    buckets = {}
    order = []
    for entry in entries:
        program = entry.command_path() or (entry.command or "")
        signature = (entry.group, entry.display.lower(), program.lower())
        if signature not in buckets:
            buckets[signature] = []
            order.append(signature)
        buckets[signature].append(entry)
    return [RowGroup(buckets[sig]) for sig in order]


class ContextMenuPage(QWidget):
    """右键菜单管理页。"""

    scanned = pyqtSignal(list, list)          # (启用项, 已禁用项)
    scan_failed = pyqtSignal(str)
    operation_done = pyqtSignal(bool, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries = []        # 扫到的启用项
        self.disabled = []       # 本工具禁用的
        self.rows = []
        self.icons = FileIconCache(ICON_SIZE)
        self.reloading = False
        self.busy = False

        self.scanned.connect(self._on_scanned)
        self.scan_failed.connect(self._on_scan_failed)
        self.operation_done.connect(self._on_operation_done)

        self._build_ui()

        self.disabled = core.load_disabled()
        self.reload()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(12)

        header = PageHeader(
            "右键菜单管理",
            "管理右键菜单里出现哪些项；关掉的项随时能恢复",
            self,
        )
        self.refresh_button = header.add_button("刷新", self.reload, "primary")
        layout.addWidget(header)

        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_tabs(), 1)

        self.status_label = QLabel("正在扫描右键菜单…")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_toolbar(self):
        card = Card(self, padding=10, spacing=6)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索菜单项名称、位置、命令…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.render)
        row.addWidget(self.search_edit, 1)

        self.show_disabled_check = QCheckBox("显示已关闭的")
        self.show_disabled_check.setToolTip("把本工具关掉的菜单项也列出来，方便恢复")
        self.show_disabled_check.stateChanged.connect(self.render)
        row.addWidget(self.show_disabled_check)

        self.count_badge = make_badge("—")
        row.addWidget(self.count_badge)
        card.body.addLayout(row)

        second = QHBoxLayout()
        second.setSpacing(8)
        self.admin_badge = make_badge("—")
        second.addWidget(self.admin_badge)

        self.restore_all_button = QPushButton("恢复全部")
        self.restore_all_button.setObjectName("Chip")
        self.restore_all_button.setToolTip("把本工具关闭的菜单项全部恢复")
        self.restore_all_button.clicked.connect(self.restore_all)
        second.addWidget(self.restore_all_button)

        second.addStretch(1)
        hint = QLabel("关掉的项采用「备份后移除」，随时可恢复")
        hint.setObjectName("Hint")
        second.addWidget(hint)
        card.body.addLayout(second)
        return card

    def _build_tabs(self):
        card = Card(self, padding=0)
        self.tabs = QTabWidget()
        self.tables = []
        for group in core.MENU_GROUPS:
            table = self._make_table()
            self.tabs.addTab(table, group["title"])
            self.tables.append(table)
        self.tabs.currentChanged.connect(lambda _: self.render())
        card.body.addWidget(self.tabs)
        return card

    def _make_table(self):
        table = QTableWidget(0, len(COLUMNS))
        table.setHorizontalHeaderLabels([c[1] for c in COLUMNS])
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda position, one=table: self.show_menu(one, position))
        table.itemDoubleClicked.connect(lambda _: self.toggle_selected())
        table.verticalHeader().setDefaultSectionSize(34)

        header = table.horizontalHeader()
        for index, (_, _, width, _) in enumerate(COLUMNS):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
            table.setColumnWidth(index, width)
        # 位置列按内容撑开（合并后它经常要放三四个来源），
        # 只有命令列吃剩余空间 —— 命令是能滚动看全的，不用给足
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setMinimumSectionSize(80)
        return table

    # ---------------- 数据 ----------------
    def reload(self):
        if self.reloading:
            return
        self.reloading = True
        self.refresh_button.setEnabled(False)
        self.set_status("正在扫描右键菜单…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            entries = []
            for group in core.MENU_GROUPS:
                entries.extend(core.list_group(group["key"]))
            disabled = core.load_disabled()
        except Exception as error:
            self.scan_failed.emit(str(error))
            return
        self.scanned.emit(entries, disabled)

    def _on_scanned(self, entries, disabled):
        self.entries = entries
        self.disabled = disabled
        self.reloading = False
        self.refresh_button.setEnabled(True)
        self.update_admin_badge()
        self.render()

    def _on_scan_failed(self, message):
        self.entries = []
        self.reloading = False
        self.refresh_button.setEnabled(True)
        self.set_status(f"扫描失败：{message}")
        self.render()

    def update_admin_badge(self):
        if core.is_admin():
            refresh_badge(self.admin_badge, "管理员权限", "ok")
        else:
            refresh_badge(self.admin_badge,
                          "普通权限 · 改动时会弹一次 UAC", "warn")

    def tab_group_key(self, index=None):
        index = self.tabs.currentIndex() if index is None else index
        if 0 <= index < len(core.MENU_GROUPS):
            return core.MENU_GROUPS[index]["key"]
        return ""

    def collect_rows(self, index=None):
        """当前页签要显示的行：[(RowGroup, 状态)]。不传 index 就是当前页签。

        状态是 True / False / None：
            True  组内全部启用
            False 组内全部关闭
            None  部分关闭（同一条菜单有 3 处注册，只关了其中 1 处）
        """
        group = self.tab_group_key(index)
        disabled_keys = {entry.signature() for entry in self.disabled}

        # 先把当前页签的**所有**条目合起来再合并分组，然后逐组判状态。
        # 分成"启用堆 / 关闭堆"各自合并是错的：同一个菜单有 3 处注册、
        # 只关了其中 1 处时，两个堆里都有它，会被拆成两行。
        combined = [entry for entry in self.entries if entry.group == group]
        combined.extend(entry for entry in self.disabled
                        if entry.group == group)

        rows = []
        for row_group in group_entries(combined):
            if not self.matches(row_group):
                continue
            off = sum(1 for entry in row_group.entries
                      if entry.signature() in disabled_keys)
            if off == 0:
                state = True
            elif off == len(row_group.entries):
                state = False
            else:
                state = None       # 部分关闭
            if state is False and not self.show_disabled_check.isChecked():
                continue
            rows.append((row_group, state))

        rows.sort(key=lambda pair: (pair[1] is False, pair[0].display.lower()))
        return rows

    def matches(self, row_group):
        keyword = self.search_edit.text().strip().lower()
        if not keyword:
            return True
        text = " ".join([row_group.display, row_group.source_text(),
                         row_group.command or ""]).lower()
        return keyword in text

    def current_table(self):
        index = self.tabs.currentIndex()
        return self.tables[index] if 0 <= index < len(self.tables) else None

    def current_row(self):
        table = self.current_table()
        return table.currentRow() if table else -1

    def current_entry(self):
        """当前行的合并分组（RowGroup），没有就返回 None。"""
        row = self.current_row()
        if 0 <= row < len(self.rows):
            return self.rows[row][0]
        return None

    def current_enabled(self):
        row = self.current_row()
        if 0 <= row < len(self.rows):
            return self.rows[row][1]
        return None

    # ---------------- 渲染 ----------------
    def render(self):
        for index, group in enumerate(core.MENU_GROUPS):
            count = len(self.collect_rows(index))
            self.tabs.setTabText(index, f"{group['title']}（{count}）")

        self.rows = self.collect_rows()
        table = self.current_table()
        if table is not None:
            self.fill_table(table, self.rows)

        total = len(self.entries) + len(self.disabled)
        # 徽标里报的是"行数"而不是原始条目数 —— 合并之后用户看到的行
        # 才是他心里的"项数"。
        text = "%d 项" % len(self.collect_rows())
        if self.search_edit.text().strip():
            text += " · 匹配 %d" % len(self.rows)
        if self.disabled:
            text += " · 已关闭 %d" % len(self.disabled)
        refresh_badge(self.count_badge, text,
                      "warn" if self.disabled else "normal")

        self.restore_all_button.setEnabled(bool(self.disabled))
        self.set_status(f"共 {self.merged_total()} 项"
                        + ("（%d 处已关闭）" % len(self.disabled)
                           if self.disabled else ""))

    def merged_total(self):
        """全部页签合并后的行数。"""
        return sum(len(group_entries(
            [e for e in self.entries + self.disabled if e.group == g["key"]]))
            for g in core.MENU_GROUPS)

    def fill_table(self, table, rows):
        table.setUpdatesEnabled(False)
        table.setRowCount(len(rows))
        for position, (row_group, state) in enumerate(rows):
            self._fill_row(table, position, row_group, state)
        table.setUpdatesEnabled(True)

    def _fill_row(self, table, row, row_group, state):
        enabled = state is not False
        keys = "\n".join("注册表：" + core.entry_key(entry)
                         for entry in row_group.entries)
        name_item = make_item(
            row_group.display, sort_value=row_group.display.lower(),
            color=app_theme.COLOR_TEXT if enabled else app_theme.COLOR_TEXT_DIM,
            tooltip="%s\n%s" % (row_group.display, keys),
            align=Qt.AlignLeft | Qt.AlignVCenter)
        icon = self.icons.icon(row_group.icon_source())
        if not icon.isNull():
            name_item.setIcon(icon)
        table.setItem(row, 0, name_item)

        table.setItem(row, 1, make_item(
            row_group.source_text(), sort_value=row_group.source_text(),
            color=app_theme.COLOR_JSON_BOOL, align=Qt.AlignLeft | Qt.AlignVCenter))

        command = row_group.command or "—"
        table.setItem(row, 2, make_item(
            command, sort_value=command.lower(),
            color=app_theme.COLOR_TEXT_DIM if enabled else app_theme.COLOR_TEXT_FAINT,
            tooltip=command, align=Qt.AlignLeft | Qt.AlignVCenter))

        if state is True:
            state_text, color = "已开启", app_theme.COLOR_SUCCESS
        elif state is False:
            state_text, color = "已关闭", app_theme.COLOR_WARN
        else:
            state_text, color = "部分关闭", app_theme.COLOR_WARN
        table.setItem(row, 3, make_item(
            state_text, sort_value=state_text, color=color,
            tooltip=("这条菜单注册在 %d 个位置，其中 %d 处已关闭"
                     % (len(row_group.entries),
                        sum(1 for e in row_group.entries
                            if e.signature() in
                            {d.signature() for d in self.disabled})))
            if state is None else "",
            align=Qt.AlignCenter))

        table.setCellWidget(row, 4, self._make_combo(row_group, state))

    def _make_combo(self, row_group, state):
        combo = QComboBox()
        combo.addItem("开启")
        combo.addItem("关闭")
        # 部分关闭时显示"开启"：这一组里至少还有一处是开着的，
        # 用户点"关闭"就是把剩下的也关掉
        combo.setCurrentIndex(0 if state is not False else 1)
        if any(core.needs_admin(entry) for entry in row_group.entries) \
                and not core.is_admin():
            combo.setToolTip("改动时会弹出一次管理员权限确认")
        combo.activated.connect(
            lambda index, one=row_group, was=state:
            self._on_action_chosen(one, was, index))
        return combo

    def _on_action_chosen(self, row_group, state, index):
        want_enabled = index == 0
        # 全部开启时又点"开启"、全部关闭时又点"关闭" —— 都不用做事
        if want_enabled and state is True:
            return
        if not want_enabled and state is False:
            return
        if want_enabled:
            started = self.restore_entry(row_group)
        else:
            started = self.disable_entry(row_group)
        if not started:
            # 用户取消或上一个操作还没完成，下拉框要回到真实状态
            self.render()

    # ---------------- 动作 ----------------
    def toggle_selected(self):
        row_group = self.current_entry()
        if row_group is None:
            self.set_status("先选中一条")
            return
        if self.current_enabled() is True:
            self.disable_entry(row_group)
        else:
            self.restore_entry(row_group)

    def _elevation_note(self, row_group):
        if any(core.needs_admin(entry) for entry in row_group.entries) \
                and not core.is_admin():
            return ("\n\n这一步需要管理员权限，确认后会弹出一次 UAC，"
                    "\n同意后只执行这一件事，不会让整个程序带管理员权限。")
        return ""

    def disable_entry(self, row_group):
        count = len(row_group.entries)
        scope = ("" if count == 1 else
                 f"\n\n它会从 {count} 个位置的右键菜单里一起消失"
                 f"（{'、'.join(row_group.sources())}）。")
        message = (f"确定关闭「{row_group.display}」吗？{scope}\n\n"
                   "原注册表内容已备份，随时可以恢复。")
        message += self._elevation_note(row_group)
        if QMessageBox.question(
            self, "关闭右键菜单项", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return False
        return self._run_operation_rows(
            "关闭失败", self._disable_rows, row_group,
            f"✓ 已关闭「{row_group.display}」")

    def restore_entry(self, row_group):
        return self._run_operation_rows(
            "恢复失败", self._enable_rows, row_group,
            f"✓ 已恢复「{row_group.display}」")

    def _disable_rows(self, row_group):
        """把组内每一条都禁用（合并成一次提权）。"""
        targets = [entry for entry in row_group.entries
                   if not any(entry.signature() == off.signature()
                              for off in self.disabled)]
        if not targets:
            return True, ""
        return core.disable_many(targets, self.disabled)

    def _enable_rows(self, row_group):
        """恢复组内还关着的那几处（合并成一次提权）。"""
        targets = [entry for entry in row_group.entries
                   if any(entry.signature() == off.signature()
                          for off in self.disabled)]
        if not targets:
            return True, ""
        return core.enable_many(targets, self.disabled)

    def _run_operation_rows(self, title, method, row_group, success_text):
        """批量操作要一次提权 —— 组里有 3 处就弹 1 次 UAC，不是 3 次。"""
        if self.busy:
            self.set_status("上一个操作还没完成，请稍候…")
            return False
        self.busy = True
        self.refresh_button.setEnabled(False)
        self.set_status(title.replace("失败", "") + "中…")

        def run():
            try:
                ok, error = method(row_group)
            except Exception as exc:
                ok, error = False, "操作出错：%s" % exc
            self.operation_done.emit(bool(ok), error or "",
                                     success_text if ok else "")

        threading.Thread(target=run, daemon=True).start()
        return True

    def _run_operation(self, title, worker, args, success_text):
        if self.busy:
            self.set_status("上一个操作还没完成，请稍候…")
            return False
        self.busy = True
        self.refresh_button.setEnabled(False)
        self.set_status(title.replace("失败", "") + "中…")

        def run():
            try:
                ok, error = worker(*args)
            except Exception as exc:
                ok, error = False, "操作出错：%s" % exc
            self.operation_done.emit(bool(ok), error or "",
                                     success_text if ok else "")

        threading.Thread(target=run, daemon=True).start()
        return True

    def _on_operation_done(self, ok, error, success_text):
        self.busy = False
        self.refresh_button.setEnabled(True)
        if not ok:
            if "取消" in error:
                self.set_status("已取消：" + error)
            else:
                QMessageBox.warning(self, "操作失败", error)
        elif success_text:
            self.set_status(success_text)
        self.reload()

    def restore_all(self):
        if not self.disabled:
            self.set_status("没有被关闭的菜单项")
            return
        items = list(self.disabled)
        if QMessageBox.question(
            self, "全部恢复",
            f"恢复全部 {len(items)} 个被关闭的菜单项？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        def run_all():
            return core.enable_many(items, self.disabled)

        self._run_operation("恢复失败", run_all, (), f"已恢复 {len(items)} 项")

    def delete_selected(self):
        row_group = self.current_entry()
        if row_group is None:
            return
        extra = ""
        if self.current_enabled() is False:
            extra = "\n（它当前是关闭状态，删除后备份也一并清掉）"
        if len(row_group.entries) > 1:
            extra += ("\n\n这条菜单注册在 %d 个位置，会一起删掉：\n  %s"
                      % (len(row_group.entries),
                         "\n  ".join(row_group.sources())))
        if QMessageBox.question(
            self, "彻底删除",
            f"彻底删除「{row_group.display}」？\n\n这个操作不可撤销。{extra}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        disabled = self.disabled

        def remove():
            # 组内每一条都要删；已关闭的那些连备份一起清掉
            for entry in row_group.entries:
                ok, error = core.remove(entry)
                if not ok:
                    return False, error
                # 部分关闭时组状态是 None，但其中已关闭的那些也要清备份，
                # 否则刷新后它们会以「已关闭」的身份重新出现在列表里。
                if any(entry.signature() == off.signature() for off in disabled):
                    core.discard_backup(entry, disabled)
            return True, ""

        self._run_operation("删除失败", remove, (),
                            f"✓ 已彻底删除「{row_group.display}」")

    def copy_command(self):
        row_group = self.current_entry()
        if row_group is None:
            return
        text = row_group.command or "\n".join(
            core.entry_key(entry) for entry in row_group.entries)
        QApplication.clipboard().setText(text)
        self.set_status("✓ 已复制命令")

    def show_menu(self, table, position):
        row = table.rowAt(position.y())
        if row < 0:
            return
        table.setCurrentCell(row, 0)
        row_group = self.current_entry()
        if row_group is None:
            return

        menu = QMenu(self)
        if self.current_enabled() is False:
            menu.addAction("恢复", self.restore_entry_and_reload)
        else:
            menu.addAction("关闭", self.disable_selected)
        menu.addSeparator()
        menu.addAction("复制命令 / 注册表路径", self.copy_command)
        menu.addSeparator()
        menu.addAction("彻底删除", self.delete_selected)
        menu.exec_(table.viewport().mapToGlobal(position))

    def disable_selected(self):
        row_group = self.current_entry()
        if row_group is None:
            return
        self.disable_entry(row_group)

    def restore_entry_and_reload(self):
        row_group = self.current_entry()
        if row_group is None:
            return
        self.restore_entry(row_group)

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        if not self.entries:
            QTimer.singleShot(0, self.reload)

    def stop(self):
        self.reloading = False
        self.busy = False
