# -*- coding: utf-8 -*-
"""启动项管理：查看开机自启项，可临时禁用、恢复或彻底删除。

界面按**来源类别**分页（启动项 / 计划任务），每行带程序小图标、当前状态和
一个「允许启用 / 禁止启用」下拉 —— 跟火绒那个启动项管理一个样子。

禁用走「备份后移除」而不是改注册表值：Run 键没有禁用状态，只能删；
先备份才能保证恢复能精确还原。备份在项目 data\\startup_disabled.json。

「建议」列只有一条真实判断依据：目标文件已经不在了 → 建议删除。
火绒那列背后是云端程序库，本工具不联网，不编造这类结论。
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
from tools import startup_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, FileIconCache, PageHeader, make_item

# 列宽要算着来：窗口最小 1000px、减去侧栏 228 和折叠条 18，内容区约 754px，
# 再减页面左右边距 48 和卡片内边距，表格实际只有 640 上下。
# 固定列加起来必须留出足够空间给命令列，否则它会先被压成一条线 ——
# 上一版固定列共 620px，命令列只剩 27px，什么都看不见。
COLUMNS = [
    ("name", "名称", 200, Qt.AlignLeft),
    ("command", "命令 / 路径", 200, Qt.AlignLeft),     # Stretch，宽度只是初值
    ("state", "当前状态", 86, Qt.AlignCenter),
    ("advice", "建议", 82, Qt.AlignCenter),
    ("action", "设置启用方式", 122, Qt.AlignCenter),
]

# 页签按来源类别分，顺序跟火绒一致。三类本质上都是「开机之后自己会跑的东西」，
# 只是载体不同；服务虽然另有独立的服务管理工具，但从"管理开机自启"这个
# 视角看把它们分开反而不方便（用户会疑惑为什么这里看不到服务）。
TAB_GROUPS = [
    ("启动项", ("registry", "folder")),
    ("服务项", ("service",)),
    ("计划任务", ("task",)),
]

KIND_NAMES = {
    "registry": "注册表",
    "folder": "启动文件夹",
    "task": "计划任务",
    "service": "服务",
}

ICON_SIZE = 20


class StartupPage(QWidget):
    """启动项管理页。"""

    # 扫描与提权操作都在后台线程做，结果用信号送回主线程 ——
    # 直接在 GUI 线程里跑会让界面冻结（PowerShell 枚举要好几百毫秒，
    # 提权还要等用户点 UAC，那是"程序卡死"的直接原因）。
    scanned = pyqtSignal(list, list)      # (启用项, 已禁用项)
    scan_failed = pyqtSignal(str)
    operation_done = pyqtSignal(bool, str, str)   # (成功, 错误, 成功后的状态文案)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []          # 扫描到的启用项
        self.disabled = []       # 本工具禁用的（备份里的）
        self.rows = []           # 当前页签正在显示的行，每项是 (item, enabled)
        self.icons = FileIconCache(ICON_SIZE)
        self.reloading = False
        self.busy = False        # 有提权操作在跑，挡住重复点击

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
        layout.setSpacing(14)

        header = PageHeader(
            "启动项管理",
            "查看开机自动运行的程序，可临时禁用（随时能恢复）或彻底删除",
            self,
        )
        self.refresh_button = header.add_button("重新扫描", self.reload, "primary")
        layout.addWidget(header)

        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_tabs(), 1)

        self.status_label = QLabel("正在扫描启动项…")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_toolbar(self):
        card = Card(self, padding=10, spacing=6)

        first = QHBoxLayout()
        first.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索名称、命令、来源…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.render)
        first.addWidget(self.search_edit, 1)

        # 默认勾上：平时看的是「现在到底开了些什么」，
        # 已经禁掉的混在里面反而干扰判断
        self.show_disabled_check = QCheckBox("显示已禁用的")
        self.show_disabled_check.setChecked(False)
        self.show_disabled_check.setToolTip("把本工具禁用的项目也列出来，方便一键恢复")
        self.show_disabled_check.stateChanged.connect(self.render)
        first.addWidget(self.show_disabled_check)

        self.count_badge = make_badge("—")
        first.addWidget(self.count_badge)
        card.body.addLayout(first)

        second = QHBoxLayout()
        second.setSpacing(8)
        self.admin_badge = make_badge("—")
        second.addWidget(self.admin_badge)

        self.restore_all_button = QPushButton("恢复全部禁用项")
        self.restore_all_button.setObjectName("Chip")
        self.restore_all_button.setToolTip("把本工具禁用的项目全部恢复启用")
        self.restore_all_button.clicked.connect(self.restore_all)
        second.addWidget(self.restore_all_button)

        second.addStretch(1)

        self.path_label = QLabel("")
        self.path_label.setObjectName("Hint")
        self.path_label.setToolTip("被禁用的项目备份在这里，恢复时从这儿取回")
        second.addWidget(self.path_label)
        card.body.addLayout(second)
        return card

    def _build_tabs(self):
        card = Card(self, padding=0)

        self.tabs = QTabWidget()
        self.tables = []
        for title, _ in TAB_GROUPS:
            table = self._make_table()
            self.tabs.addTab(table, title)
            self.tables.append(table)
        self.tabs.currentChanged.connect(lambda _: self.render())
        card.body.addWidget(self.tabs)
        return card

    def _make_table(self):
        table = QTableWidget(0, len(COLUMNS))
        table.setHorizontalHeaderLabels([column[1] for column in COLUMNS])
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
        # 双击当成「切换启用方式」，跟点下拉一个效果
        table.itemDoubleClicked.connect(lambda _: self.toggle_selected())
        # 带图标要留出一点行高，默认 26px 会显得很挤
        table.verticalHeader().setDefaultSectionSize(34)

        header = table.horizontalHeader()
        for index, (_, _, width, _) in enumerate(COLUMNS):
            header.setSectionResizeMode(index, QHeaderView.Fixed)
            table.setColumnWidth(index, width)
        # 命令列吃掉剩余宽度；窗口再窄也不能压过它自己那点可用空间，
        # 所以名称列也给了最小宽度（由 setMinimumSectionSize 兜底）
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        # 默认最小列宽 30px 会让固定列在窄窗口下被压扁到没法看
        header.setMinimumSectionSize(80)
        return table

    # ---------------- 数据 ----------------
    def reload(self):
        """重新扫描。**放到后台线程**，否则界面会冻住。

        枚举要走 PowerShell（25 个计划任务）和 psutil（300 个服务），
        实测几百毫秒到一两秒；原来同步跑在 GUI 线程里，删完一项刷新时
        整个窗口就不响应了，看起来像卡死。
        """
        if self.reloading:
            return
        self.reloading = True
        self.refresh_button.setEnabled(False)
        self.set_status("正在扫描启动项…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            items = core.list_all()
            disabled = core.load_disabled()
        except Exception as error:
            self.scan_failed.emit(str(error))
            return
        self.scanned.emit(items, disabled)

    def _on_scanned(self, items, disabled):
        self.items = items
        self.disabled = disabled
        self.reloading = False
        self.refresh_button.setEnabled(True)
        self.update_admin_badge()
        self.render()

    def _on_scan_failed(self, message):
        self.items = []
        self.reloading = False
        self.refresh_button.setEnabled(True)
        self.set_status(f"扫描失败：{message}")
        self.render()

    def update_admin_badge(self):
        """提示当前权限：改 HKLM 和计划任务需要管理员。"""
        if core.is_admin():
            refresh_badge(self.admin_badge, "管理员权限", "ok")
        else:
            need = sum(1 for item in self.items if core.needs_admin(item))
            if need:
                refresh_badge(
                    self.admin_badge,
                    f"普通权限 · {need} 项需要管理员", "warn")
            else:
                refresh_badge(self.admin_badge, "普通权限", "normal")

    def tab_kinds(self, index=None):
        index = self.tabs.currentIndex() if index is None else index
        if 0 <= index < len(TAB_GROUPS):
            return TAB_GROUPS[index][1]
        return ()

    def collect_rows(self, index):
        """当前页签该显示的行：[(item, enabled)]。

        已禁用的项默认不显示 —— 它们不在系统里生效了，混在启用项中间
        会把"现在开机到底跑什么"这件事搅浑。勾上「显示已禁用的」才列出来。
        """
        kinds = self.tab_kinds(index)
        # 已禁用列表里的条目对应的系统项不该再出现一次 —— 计划任务被禁用后
        # 系统枚举里照样看得到（State=已禁用），不去重就会一行在"启用中"、
        # 一行在"已禁用"，还能对同一件事操作两遍。
        #
        # 键必须带 name：注册表项的 path 是**键路径**，同一个 Run 键下所有项
        # 共用一条 path，只用 (kind, path) 会把该键下的项全部误删。
        backed_up = {(item.kind, item.path, item.name) for item in self.disabled}
        rows = []
        for item in self.items:
            if item.kind in kinds and self.matches(item) \
                    and (item.kind, item.path, item.name) not in backed_up:
                rows.append((item, True))
        if self.show_disabled_check.isChecked():
            for item in self.disabled:
                if item.kind in kinds and self.matches(item):
                    rows.append((item, False))
        rows.sort(key=lambda pair: (not pair[1], pair[0].name.lower()))
        return rows

    def matches(self, item):
        keyword = self.search_edit.text().strip().lower()
        if not keyword:
            return True
        haystack = " ".join([
            item.name, item.command, item.location, item.scope,
            KIND_NAMES.get(item.kind, ""),
        ]).lower()
        return keyword in haystack

    def current_table(self):
        index = self.tabs.currentIndex()
        return self.tables[index] if 0 <= index < len(self.tables) else None

    def current_item(self):
        table = self.current_table()
        if table is None:
            return None
        row = table.currentRow()
        if 0 <= row < len(self.rows):
            return self.rows[row][0]
        return None

    def current_enabled(self):
        table = self.current_table()
        if table is None:
            return None
        row = table.currentRow()
        if 0 <= row < len(self.rows):
            return self.rows[row][1]
        return None

    # ---------------- 渲染 ----------------
    def render(self):
        index = self.tabs.currentIndex()
        self.rows = self.collect_rows(index)

        table = self.current_table()
        for position, (_, kinds) in enumerate(TAB_GROUPS):
            count = len(self.collect_rows(position))
            self.tabs.setTabText(position, f"{TAB_GROUPS[position][0]}（{count}）")

        if table is not None:
            self.fill_table(table, self.rows)

        total = len(self.items) + len(self.disabled)
        text = "%d 项" % total
        if self.search_edit.text().strip():
            text += " · 匹配 %d" % len(self.rows)
        if self.disabled:
            text += " · 已禁用 %d" % len(self.disabled)
        refresh_badge(self.count_badge, text,
                      "warn" if self.disabled else "normal")

        self.restore_all_button.setEnabled(bool(self.disabled))
        self.path_label.setText(f"禁用备份：{core.disabled_file()}")
        self.set_status(
            f"共 {total} 项"
            + ("（%d 项已禁用）" % len(self.disabled) if self.disabled else "")
        )

    def fill_table(self, table, rows):
        table.setUpdatesEnabled(False)
        table.setRowCount(len(rows))
        for position, (item, enabled) in enumerate(rows):
            self._fill_row(table, position, item, enabled)
        table.setUpdatesEnabled(True)

    def _fill_row(self, table, row, item, enabled):
        # 计划任务和服务没有"命令行里那个 exe"，没法判断文件在不在
        missing = (not item.exists()
                   if item.kind not in ("task", "service") else False)

        # 名称列带程序图标。文件缺失时图标多半是空的，照样留一格宽度，
        # 免得各行文字左边界参差不齐
        tip = "%s\n%s" % (item.name, KIND_NAMES.get(item.kind, item.location))
        if core.needs_admin(item) and not core.is_admin():
            tip += "\n需要管理员权限才能修改（当前：%s）" % item.location
        name_item = make_item(
            item.name, sort_value=item.name.lower(),
            color=app_theme.COLOR_TEXT if enabled else app_theme.COLOR_TEXT_DIM,
            tooltip=tip, align=Qt.AlignLeft | Qt.AlignVCenter)
        icon = self.icons.icon(item.icon_source())
        if not icon.isNull():
            name_item.setIcon(icon)
        table.setItem(row, 0, name_item)

        command = item.command or (item.extra and "（计划任务）") or "—"
        table.setItem(row, 1, make_item(
            command, sort_value=command.lower(),
            color=app_theme.COLOR_TEXT_DIM if enabled else app_theme.COLOR_TEXT_FAINT,
            tooltip=command, align=Qt.AlignLeft | Qt.AlignVCenter))

        if not enabled:
            state, color, tip = "已禁用", app_theme.COLOR_WARN, "点右侧下拉可恢复"
        elif missing:
            state, color, tip = "文件缺失", app_theme.COLOR_DANGER, "目标文件已不存在"
        elif item.kind == "service":
            state, color, tip = "已启用", app_theme.COLOR_SUCCESS, "服务 · 自动启动"
        elif item.kind == "task":
            # 计划任务现在不再只收登录/开机触发的，运行状态如实显示
            state, color, tip = "已启用", app_theme.COLOR_SUCCESS, (
                "计划任务 · " + (item.extra or "就绪"))
        else:
            state, color, tip = "已启用", app_theme.COLOR_SUCCESS, "开机自动运行"
        table.setItem(row, 2, make_item(
            state, sort_value=state, color=color, tooltip=tip,
            align=Qt.AlignCenter))

        # 「建议」只说有实据的事：目标文件没了才建议删。
        # 火绒那列背后是云端程序库，本工具不联网，不编这种结论。
        if missing:
            advice, advice_color = "建议删除", app_theme.COLOR_DANGER
        elif not enabled:
            advice, advice_color = "保持现状", app_theme.COLOR_TEXT_DIM
        else:
            advice, advice_color = "保持现状", app_theme.COLOR_TEXT_DIM
        table.setItem(row, 3, make_item(
            advice, sort_value=advice, color=advice_color,
            align=Qt.AlignCenter))

        table.setCellWidget(row, 4, self._make_action_combo(item, enabled))

    def _make_action_combo(self, item, enabled):
        """「设置启用方式」下拉：允许启用 / 禁止启用。

        HKLM 下的项和计划任务要管理员权限，但**不用整程序以管理员运行** ——
        选中后会临时弹一次 UAC，干完就退。所以这里照常可点，只是提示一下。
        """
        combo = QComboBox()
        combo.addItem("允许启用")
        combo.addItem("禁止启用")
        combo.setCurrentIndex(0 if enabled else 1)

        if core.needs_admin(item) and not core.is_admin():
            combo.setToolTip(
                "这一项位于 %s，修改时会弹出一次管理员权限确认。\n"
                "确认后只做这一件事，不会让整个程序带着管理员权限运行。"
                % item.location)
        else:
            combo.setToolTip("选择后立即生效，禁用前会再确认一次")

        combo.activated.connect(
            lambda index, one=item, was=enabled: self._on_action_chosen(one, was, index))
        return combo

    def _on_action_chosen(self, item, enabled, index):
        """下拉里选了「允许启用 / 禁止启用」。

        无论成功、失败还是用户取消了 UAC，之后都重扫一次列表：下拉是
        按行放的控件，不重扫就会停在跟实际状态不符的值上 ——
        「看着禁用了其实没禁」最容易误导人。
        """
        want_enabled = index == 0
        if want_enabled == enabled:
            return
        # 操作完成后由 _on_operation_done 统一重扫，这里不用再调 reload
        if want_enabled:
            started = self.restore_item(item)
        else:
            started = self.disable_item(item)
        if not started:
            # 用户取消、或上一个操作还没完成：下拉框要摆回真实状态
            self.render()

    # ---------------- 动作 ----------------
    def toggle_selected(self):
        """双击：启用中的禁用，已禁用的恢复。"""
        item = self.current_item()
        if item is None:
            self.set_status("先选中一条")
            return
        if self.current_enabled():
            self.disable_item(item)
        else:
            self.restore_item(item)

    def _elevation_note(self, item):
        """这一项改动会不会弹 UAC，用来给确认框补一句预期。"""
        if core.needs_admin(item) and not core.is_admin():
            return ("\n\n这一步需要管理员权限，确认后会弹出一次 UAC，"
                    "\n同意后只执行这一件事，不会让整个程序带管理员权限。")
        return ""

    def disable_item(self, item):
        """禁用。返回是否真的改掉了。"""
        message = f"确定禁用「{item.name}」吗？\n\n"
        if item.kind == "registry":
            message += "它会在启动时不再运行，原值已备份，随时可以恢复。"
        elif item.kind == "folder":
            message += "文件会被移到本工具的备份目录，随时可以恢复。"
        elif item.kind == "service":
            message += "会禁用对应的服务（下次开机不再自动启动），随时可以恢复。"
        else:
            message += "会禁用对应的计划任务，随时可以恢复。"
        message += self._elevation_note(item)
        if QMessageBox.question(
            self, "禁用启动项", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return False

        return self._run_operation(
            "禁用失败", core.disable_item, (item, self.disabled),
            f"✓ 已禁用「{item.name}」，勾上「显示已禁用的」可恢复")

    def restore_item(self, item):
        """恢复启用。返回是否真的改掉了。"""
        return self._run_operation("恢复失败", core.enable_item,
                                   (item, self.disabled),
                                   f"✓ 已恢复「{item.name}」")

    def _run_operation(self, title, worker, args, success_text):
        """在后台线程执行一个改动操作。

        **不能在 GUI 线程里直接调 core.disable_item**：需要提权时会走到
        ShellExecuteExW + WaitForSingleObject，那会把主线程卡在等待上，
        UAC 框还没点，窗口就已经不响应了 —— 用户看到的就是"程序卡死"。
        """
        if self.busy:
            self.set_status("上一个操作还没完成，请稍候…")
            return False
        self.busy = True
        self.refresh_button.setEnabled(False)
        self.set_status(f"{title.replace('失败', '')}中…")

        def run():
            try:
                ok, error = worker(*args)
            except Exception as exc:                # 兜底，别让线程静默死掉
                ok, error = False, "操作出错：%s" % exc
            if ok:
                self.operation_done.emit(True, "", success_text)
            else:
                self.operation_done.emit(False, error or "", "")

        threading.Thread(target=run, daemon=True).start()
        return True

    def _on_operation_done(self, ok, error, success_text):
        self.busy = False
        self.refresh_button.setEnabled(True)
        if not ok:
            self._report_failure("操作失败", error)
        elif success_text:
            self.set_status(success_text)
        # 无论成败都重扫：失败时要把下拉/列表摆回真实状态
        self.reload()

    def _report_failure(self, title, error):
        """失败提示。「已取消 UAC」不算错误，不该弹警告框吓人。"""
        if "取消" in error:
            self.set_status("已取消：" + error)
            return
        QMessageBox.warning(self, title, error)
        self.set_status(f"{title}：{error}")

    def disable_selected(self):
        item = self.current_item()
        if item is None:
            self.set_status("先选中要禁用的启动项")
            return
        self.disable_item(item)

    def restore_selected(self):
        item = self.current_item()
        if item is None:
            return
        self.restore_item(item)

    def restore_all(self):
        if not self.disabled:
            self.set_status("没有已禁用的启动项")
            return
        items = list(self.disabled)
        # 提示会不会一次性提权 —— 批量恢复合并成**一次** UAC，不是每条弹一次
        needs = any(core.needs_admin(item) for item in items) and not core.is_admin()
        note = ("\n\n其中有需要管理员权限的项，确认后只会弹出一次 UAC。"
                if needs else "")
        if QMessageBox.question(
            self, "全部恢复",
            f"恢复全部 {len(items)} 个已禁用的启动项？{note}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        self._run_operation("恢复失败", core.enable_items,
                            (items, self.disabled),
                            f"已恢复 {len(items)} 项")

    def delete_selected(self):
        item = self.current_item()
        if item is None:
            self.set_status("先选中要删除的启动项")
            return

        extra = ""
        if self.current_enabled() is False:
            extra = "\n（它当前已被禁用，删除后备份也会一并清掉）"
        extra += self._elevation_note(item)
        if QMessageBox.question(
            self, "彻底删除",
            f"彻底删除「{item.name}」？\n\n这个操作不可撤销。{extra}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        was_disabled = self.current_enabled() is False
        disabled = self.disabled

        def remove():
            # 已禁用的注册表项/启动文件夹项，原来那个值或文件早就不在了
            # （被移到了备份里），再按原位置删会报「已经不存在」，
            # 导致备份永远清不掉。这种情况直接清备份就行。
            if was_disabled and item.kind in ("registry", "folder"):
                core.discard_backup(item, disabled)
                return True, ""
            ok, error = core.delete_item(item)
            if not ok:
                return ok, error
            # 删掉的是已禁用项时，备份也要一并清掉
            if was_disabled:
                core.discard_backup(item, disabled)
            return True, ""

        self._run_operation("删除失败", remove, (),
                            f"✓ 已彻底删除「{item.name}」")

    def open_location(self):
        item = self.current_item()
        if item is None:
            self.set_status("先选中一条")
            return
        ok, error = core.open_location(item)
        self.set_status("✓ 已在资源管理器中定位" if ok else f"打开失败：{error}")

    def copy_command(self):
        item = self.current_item()
        if item is None:
            return
        text = item.command or item.path
        QApplication.clipboard().setText(text)
        self.set_status("✓ 已复制命令")

    def copy_name(self):
        item = self.current_item()
        if item is None:
            return
        QApplication.clipboard().setText(item.name)
        self.set_status("✓ 已复制名称")

    def show_menu(self, table, position):
        """右键菜单。作用对象是**光标下那一行**，不是"当前行"。

        这两者不一定相同：右键点到滚动条旁、空白处，或者列表还没点过时，
        currentRow() 可能停在别的行上。以前用 current_item()，右键删 A
        实际删的是当前选中的 B —— 这种错位最伤，删掉的东西还找不回来。
        """
        row = table.rowAt(position.y())
        if row < 0:
            return
        table.setCurrentCell(row, 0)
        item = self.current_item()
        if item is None:
            return
        locked = core.needs_admin(item) and not core.is_admin()

        menu = QMenu(self)
        if self.current_enabled() is False:
            toggle = menu.addAction("恢复启用", self.restore_selected)
        else:
            toggle = menu.addAction("禁用", self.disable_selected)

        menu.addSeparator()
        menu.addAction("在资源管理器中定位", self.open_location)
        menu.addAction("复制命令", self.copy_command)
        menu.addAction("复制名称", self.copy_name)
        menu.addSeparator()
        menu.addAction("彻底删除", self.delete_selected)

        # 需要管理员权限的项**不置灰**：选完之后会自动弹一次 UAC 提权，
        # 用户不需要为此重开程序。只是提前说一声，免得 UAC 框弹出来时意外。
        if locked:
            hint = menu.addAction("（点选后会弹出一次管理员权限确认）")
            hint.setEnabled(False)

        menu.exec_(table.viewport().mapToGlobal(position))

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        # 切回来时如果一条都没扫到（比如上次失败），重新扫一次
        if not self.items:
            QTimer.singleShot(0, self.reload)

    def stop(self):
        """关窗前调用。后台线程是 daemon，进程退出会被直接掐掉；
        这里只是把界面上的"忙"状态复位，避免关窗时还有回调在排队。"""
        self.reloading = False
        self.busy = False
