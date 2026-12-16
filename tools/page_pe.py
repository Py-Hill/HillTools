# -*- coding: utf-8 -*-
"""PE 信息查看页面。

左侧选文件（支持拖入）+ 顶部一排概览数字，右侧用页签分块展示：
概览 / 节表 / 导入表 / 导出表 / 资源 / 版本信息 / 安全 / 可疑特征。

解析放在后台线程：大文件（几百 MB）解析要几秒，占着主线程会卡住界面。
"""

import os
import threading

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import app_theme
from tools import pe_core
from tools.panel_base import CodeEdit, make_badge, refresh_badge
from widgets import Card, KeyValueTree, PageHeader, make_item

# 概览卡片显示哪几项（从 basic 里挑）
OVERVIEW_KEYS = ("文件格式", "目标架构", "子系统", "文件大小", "编译时间")

# 可疑特征的级别 -> 徽标样式
FINDING_BADGES = {"可疑": "danger", "注意": "warn", "正常": "ok"}


class PeInfoPage(QWidget):
    """PE 信息查看。"""

    ready = pyqtSignal(dict)      # 后台解析完成
    failed = pyqtSignal(str)      # 后台解析失败

    def __init__(self, parent=None):
        super().__init__(parent)
        self.alive = True
        self.loading = False
        self.worker_thread = None
        self.info = None            # 最近一次的解析结果
        self.path = ""
        self.ready.connect(self.on_ready)
        self.failed.connect(self.on_failed)
        self._build_ui()
        self._clear_all_views()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(12)

        header = PageHeader(
            "PE 信息查看",
            "拖入 exe / dll / sys 文件，或点「选择文件」。查看节表、导入导出、"
            "安全特性与可疑特征。",
            self)
        self.header = header
        self.open_button = header.add_button("选择文件", self.choose_file, "primary")
        self.reload_button = header.add_button("重新解析", self.reload, tooltip="按当前文件重跑一次")
        self.reload_button.setEnabled(False)
        self.copy_button = header.add_button("复制报告", self.copy_report)
        layout.addWidget(header)

        layout.addWidget(self._build_summary())
        layout.addWidget(self._build_tabs(), 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

        # 接收拖入的文件
        self.setAcceptDrops(True)

    def _build_summary(self):
        """概览条：文件名 + 一排关键信息 + 结论徽标。"""
        card = Card(self, padding=14, spacing=8)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.name_label = QLabel("尚未选择文件")
        self.name_label.setObjectName("SectionTitle")
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.name_label, 1)
        self.verdict_badge = make_badge("—")
        row.addWidget(self.verdict_badge)
        card.body.addLayout(row)

        self.path_label = QLabel("拖入文件，或点右上角「选择文件」")
        self.path_label.setObjectName("Hint")
        self.path_label.setWordWrap(True)
        card.body.addWidget(self.path_label)

        # 关键信息用一行小字排开，省得去概览页签里找
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("Hint")
        self.summary_label.setWordWrap(True)
        card.body.addWidget(self.summary_label)
        return card

    def _build_tabs(self):
        card = Card(self, padding=0)
        self.tabs = QTabWidget()

        self.basic_tree = KeyValueTree()
        self.section_table = self._make_table(
            ["节名", "虚拟地址", "虚拟/原始大小", "熵", "权限", "异常"])
        self.import_tree = KeyValueTree()
        self.export_table = self._make_table(["函数名", "序号", "RVA"])
        self.resource_table = self._make_table(["类型", "名称", "语言", "大小"])
        self.version_tree = KeyValueTree()
        self.security_tree = KeyValueTree()
        self.finding_table = self._make_table(["级别", "说明"])

        self.tabs.addTab(self.basic_tree, "概览")
        self.tabs.addTab(self.section_table, "节表")
        self.tabs.addTab(self.import_tree, "导入表")
        self.tabs.addTab(self.export_table, "导出表")
        self.tabs.addTab(self.resource_table, "资源")
        self.tabs.addTab(self.version_tree, "版本信息")
        self.tabs.addTab(self.security_tree, "安全特性")
        self.tabs.addTab(self.finding_table, "可疑特征")
        self.tabs.setObjectName("ResultTabs")

        card.body.addWidget(self.tabs)
        return card

    def _make_table(self, headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(
            len(headers) - 1, QHeaderView.Stretch)
        return table

    # ---------------- 文件选择与拖放 ----------------
    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要分析的文件", self.path or "",
            "可执行文件 (*.exe *.dll *.sys *.ocx *.cpl *.scr *.efi);;所有文件 (*)")
        if not path:
            return
        self.analyze(path)

    def dragEnterEvent(self, event):
        """只接受拖入的本地文件。"""
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return
        path = urls[0].toLocalFile()
        if not path:
            return
        if not os.path.isfile(path):
            self.set_status("只能拖入文件，不能是目录")
            return
        self.analyze(path)
        event.acceptProposedAction()

    # ---------------- 解析 ----------------
    def analyze(self, path):
        """启动后台解析。重入时会忽略新请求，避免连点开一堆线程。"""
        if self.loading:
            self.set_status("正在解析上一个文件，请稍候…")
            return
        self.path = path
        self.loading = True
        self.open_button.setEnabled(False)
        self.reload_button.setEnabled(False)
        self.name_label.setText(os.path.basename(path))
        self.path_label.setText(path)
        self.summary_label.setText("")
        self.set_status("正在解析…")
        refresh_badge(self.verdict_badge, "解析中", "normal")

        self.worker_thread = threading.Thread(
            target=self._worker, args=(path,), daemon=True)
        self.worker_thread.start()

    def _worker(self, path):
        """后台线程：跑解析，结果通过信号回主线程。"""
        try:
            info = pe_core.analyze(path)
        except Exception as error:
            if self.alive:
                self.failed.emit(str(error))
            return
        if self.alive:
            self.ready.emit(info)

    def reload(self):
        if self.path:
            self.analyze(self.path)

    def on_ready(self, info):
        self.info = info
        self.loading = False
        self.open_button.setEnabled(True)
        self.reload_button.setEnabled(True)
        self.render(info)

    def on_failed(self, message):
        self.loading = False
        self.open_button.setEnabled(True)
        self.reload_button.setEnabled(True)
        self.info = None
        self._clear_all_views()
        refresh_badge(self.verdict_badge, "解析失败", "danger")
        self.summary_label.setText(message)
        self.set_status("✗ %s" % message)

    # ---------------- 渲染 ----------------
    def render(self, info):
        basic = dict(info["basic"])
        self.basic_tree.set_sections([("文件头", info["basic"])])

        # 概览条：挑几项横向排开
        parts = ["%s：%s" % (key, basic.get(key, "—"))
                 for key in OVERVIEW_KEYS if key in basic]
        parts.append("节区 %d 个" % len(info["sections"]))
        parts.append("导入 %d 个 DLL" % len(info["imports"]))
        parts.append("导出 %d 项" % len(info["exports"]))
        parts.append("资源 %d 条" % len(info["resources"]))
        self.summary_label.setText("　·　".join(parts))

        self._render_sections(info["sections"])
        self._render_imports(info["imports"])
        self._render_exports(info["exports"])
        self._render_resources(info["resources"])
        self.version_tree.set_sections(
            [("版本信息", info["version"])] if info["version"]
            else [("版本信息", [("说明", "该文件没有版本信息资源")])])
        self.security_tree.set_sections([("安全特性", info["security"])])
        self._render_findings(info["findings"])

        # 顶部徽标给一个总体结论：有「可疑」就红，只有「注意」就黄
        levels = {level for level, _ in info["findings"]}
        if "可疑" in levels:
            refresh_badge(self.verdict_badge, "发现可疑特征", "danger")
        elif "注意" in levels:
            refresh_badge(self.verdict_badge, "有几点需留意", "warn")
        else:
            refresh_badge(self.verdict_badge, "结构正常", "ok")

        self.set_status("解析完成：%s" % info["name"])

    def _render_sections(self, sections):
        rows = pe_core.section_rows(sections)
        self.section_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            name, address, size, ent, flags, blank = row
            self.section_table.setItem(index, 0, make_item(name, mono=True))
            self.section_table.setItem(index, 1, make_item(address, mono=True))
            self.section_table.setItem(index, 2, make_item(size, mono=True))
            # 熵高的节标黄：多半是被压缩或加密过
            color = app_theme.COLOR_WARN if float(ent) >= pe_core.HIGH_ENTROPY else None
            self.section_table.setItem(index, 3, make_item(ent, mono=True, color=color))
            # 可写又可执行的节标红
            flag_color = app_theme.COLOR_DANGER if ("W" in flags and "X" in flags) else None
            self.section_table.setItem(index, 4, make_item(flags, mono=True, color=flag_color))
            self.section_table.setItem(index, 5, make_item(blank or "—"))
        self.section_table.resizeColumnsToContents()

    def _render_imports(self, imports):
        if not imports:
            self.import_tree.set_sections([("导入表", [("说明", "没有导入表")])])
            return
        sections = []
        for dll, names in imports:
            shown = names[:120]
            items = [(name, "") for name in shown]
            if len(names) > len(shown):
                items.append(("…", "还有 %d 个函数未列出" % (len(names) - len(shown))))
            sections.append(("%s（%d 个）" % (dll, len(names)), items))
        self.import_tree.set_sections(sections)

    def _render_exports(self, exports):
        self.export_table.setRowCount(len(exports))
        for index, (name, ordinal, rva) in enumerate(exports):
            self.export_table.setItem(index, 0, make_item(name, mono=True))
            self.export_table.setItem(index, 1, make_item(ordinal))
            self.export_table.setItem(index, 2, make_item("0x%08X" % rva, mono=True))
        self.export_table.resizeColumnsToContents()

    def _render_resources(self, resources):
        self.resource_table.setRowCount(len(resources))
        for index, (type_name, label, lang, size) in enumerate(resources):
            self.resource_table.setItem(index, 0, make_item(type_name))
            self.resource_table.setItem(index, 1, make_item(label, mono=True))
            self.resource_table.setItem(index, 2, make_item(lang))
            self.resource_table.setItem(
                index, 3, make_item(pe_core.human_size(size), sort_value=size))
        self.resource_table.resizeColumnsToContents()

    def _render_findings(self, findings):
        self.finding_table.setRowCount(len(findings))
        for index, (level, text) in enumerate(findings):
            color = {"可疑": app_theme.COLOR_DANGER,
                     "注意": app_theme.COLOR_WARN,
                     "正常": app_theme.COLOR_SUCCESS}.get(level)
            self.finding_table.setItem(index, 0, make_item(level, color=color))
            self.finding_table.setItem(index, 1, make_item(text))
        self.finding_table.resizeColumnsToContents()

    def _clear_all_views(self):
        self.basic_tree.set_sections([("文件头", [("说明", "尚未解析")])])
        self.section_table.setRowCount(0)
        self.import_tree.set_sections([("导入表", [("说明", "尚未解析")])])
        self.export_table.setRowCount(0)
        self.resource_table.setRowCount(0)
        self.version_tree.set_sections([("版本信息", [("说明", "尚未解析")])])
        self.security_tree.set_sections([("安全特性", [("说明", "尚未解析")])])
        self.finding_table.setRowCount(0)

    # ---------------- 报告 ----------------
    def copy_report(self):
        """把当前结果拼成纯文本报告，方便贴给别人看。"""
        if not self.info:
            self.set_status("还没有可复制的报告")
            return
        info = self.info
        lines = ["PE 分析报告：%s" % info["name"], info["path"], ""]
        for title, items in (("概览", info["basic"]),
                             ("安全特性", info["security"]),
                             ("版本信息", info["version"])):
            lines.append("【%s】" % title)
            for key, value in items:
                lines.append("  %s：%s" % (key, value))
            lines.append("")
        lines.append("【节表】")
        for row in pe_core.section_rows(info["sections"]):
            lines.append("  %s  VA=%s  大小=%s  熵=%s  权限=%s %s"
                         % (row[0], row[1], row[2], row[3], row[4], row[5]))
        lines.append("")
        lines.append("【导入表】共 %d 个 DLL" % len(info["imports"]))
        for dll, names in info["imports"]:
            lines.append("  %s（%d 个）" % (dll, len(names)))
        lines.append("")
        lines.append("【导出表】共 %d 项" % len(info["exports"]))
        for name, ordinal, rva in info["exports"]:
            lines.append("  %s  序号=%d  RVA=0x%08X" % (name, ordinal, rva))
        lines.append("")
        lines.append("【可疑特征】")
        for level, text in info["findings"]:
            lines.append("  [%s] %s" % (level, text))

        from PyQt5.QtWidgets import QApplication
        QApplication.clipboard().setText("\n".join(lines))
        self.set_status("已复制分析报告")

    # ---------------- 生命周期 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        if self.info is None and not self.loading:
            self._clear_all_views()

    def stop(self):
        """关窗时调用：阻止后台线程再发信号。"""
        self.alive = False
