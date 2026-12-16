# -*- coding: utf-8 -*-
"""编码嗅探页面。

两种输入：文件（拖进来或选）和文本。
文件模式下能看十六进制、字节统计，也能批量处理一个目录；
文本模式下按多种编码解码，直接对比。
"""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_bytes
from tools import sniff_core as core
from tools.panel_base import CodeEdit, make_badge, refresh_badge
from widgets import Card, KeyValueTree, PageHeader, make_item


class SniffPage(QWidget):
    """编码嗅探。

    解析都是毫秒级的（读文件有 8MB 上限），主线程直接算，不开线程。
    批量模式才可能慢，但那也是逐文件小样本，同样不需要线程。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.batch_files = []       # 批量模式的文件路径
        self.result = None
        self.current_data = b""
        self.current_path = ""
        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(12)

        header = PageHeader(
            "编码嗅探",
            "把文件或一段字节丢进来，判定它是什么编码，并给出候选排行。"
            "支持 BOM、UTF-16/32 布局、XML/HTML 声明与统计模型多路交叉验证。", self)
        self.header = header
        self.result_badge = make_badge("等待输入")
        header.actions.addWidget(self.result_badge)
        header.add_button("打开文件", self.open_file)
        header.add_button("选择目录批量", self.open_folder)
        header.add_button("复制报告", self.copy_report)
        header.add_button("清空", self.clear_all)
        layout.addWidget(header)

        split = QHBoxLayout()
        split.setSpacing(12)
        split.addWidget(self._build_input(), 4)
        split.addWidget(self._build_output(), 6)
        layout.addLayout(split, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_input(self):
        card = Card(self, padding=12, spacing=8)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = QLabel("输入")
        title.setObjectName("SectionTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.source_label = QLabel("—")
        self.source_label.setObjectName("Hint")
        title_row.addWidget(self.source_label)
        card.body.addLayout(title_row)

        self.input_tabs = QTabWidget()
        self.input_tabs.setObjectName("ResultTabs")

        # --- 文件页签 ---
        file_page = QWidget()
        file_box = QVBoxLayout(file_page)
        file_box.setContentsMargins(10, 10, 10, 10)
        file_box.setSpacing(8)

        self.drop_area = QPlainTextEdit()
        self.drop_area.setReadOnly(True)
        self.drop_area.setPlaceholderText(
            "把文件拖到这里，或点右上角「打开文件」\n\n"
            "也可以在下面直接粘贴十六进制字节，如：\n"
            "C4 E3 BA C3 A3 AC 20 68 65 6C 6C 6F")
        self.drop_area.setAcceptDrops(True)
        self.drop_area.setProperty("readOnly", "true")
        file_box.addWidget(self.drop_area, 1)

        hex_row = QHBoxLayout()
        hex_row.setSpacing(8)
        hex_hint = QLabel("十六进制")
        hex_hint.setObjectName("FieldLabel")
        self.hex_edit = CodeEdit("粘贴十六进制字节，用空格或换行分隔…")
        self.hex_edit.setMaximumHeight(90)
        hex_row.addWidget(hex_hint)
        hex_row.addWidget(self.hex_edit, 1)
        file_box.addLayout(hex_row)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        sniff_button = QPushButton("嗅探十六进制")
        sniff_button.setProperty("variant", "primary")
        sniff_button.clicked.connect(self.sniff_hex)
        button_row.addWidget(sniff_button)
        button_row.addStretch(1)
        file_box.addLayout(button_row)

        self.input_tabs.addTab(file_page, "文件 / 字节")

        # --- 文本页签 ---
        text_page = QWidget()
        text_box = QVBoxLayout(text_page)
        text_box.setContentsMargins(10, 10, 10, 10)
        text_box.setSpacing(8)

        hint = QLabel("粘贴文本后点下面的按钮，会按 UTF-8 / GB18030 / Big5 等"
                      "逐个编码转成字节，看哪种解出来最正常。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        text_box.addWidget(hint)

        self.text_edit = CodeEdit("在此粘贴文本…")
        self.text_edit.setAcceptDrops(True)
        text_box.addWidget(self.text_edit, 1)

        text_button_row = QHBoxLayout()
        text_button_row.setSpacing(8)
        probe_button = QPushButton("分析这段文本")
        probe_button.setProperty("variant", "primary")
        probe_button.clicked.connect(self.analyze_text)
        text_button_row.addWidget(probe_button)
        text_button_row.addStretch(1)
        text_box.addLayout(text_button_row)

        self.input_tabs.addTab(text_page, "文本")

        # --- 批量页签 ---
        batch_page = QWidget()
        batch_box = QVBoxLayout(batch_page)
        batch_box.setContentsMargins(10, 10, 10, 10)
        batch_box.setSpacing(8)

        batch_hint = QLabel("点右上角「选择目录批量」选一个目录，"
                            "会逐个识别目录里的文件。适合处理一整批导出数据。")
        batch_hint.setObjectName("Hint")
        batch_hint.setWordWrap(True)
        batch_box.addWidget(batch_hint)

        self.batch_table = QTableWidget(0, 3)
        self.batch_table.setHorizontalHeaderLabels(["文件", "编码", "说明"])
        self.batch_table.verticalHeader().setVisible(False)
        self.batch_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.Stretch)
        self.batch_table.setColumnWidth(0, 180)
        self.batch_table.setColumnWidth(1, 110)
        self.batch_table.itemSelectionChanged.connect(self.on_batch_selected)
        batch_box.addWidget(self.batch_table, 1)

        self.input_tabs.addTab(batch_page, "批量")
        self.input_tabs.currentChanged.connect(self.on_input_tab_changed)

        card.body.addWidget(self.input_tabs, 1)
        return card

    def _build_output(self):
        card = Card(self, padding=0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("ResultTabs")

        self.summary_tree = KeyValueTree()
        self.candidate_table = self._build_candidate_table()
        self.preview_edit = CodeEdit("解码结果预览", read_only=True)
        self.hex_edit_view = CodeEdit("十六进制视图", read_only=True)
        self.bytes_tree = KeyValueTree()
        self.report_edit = CodeEdit("文本报告", read_only=True)

        self.tabs.addTab(self.summary_tree, "结论")
        self.tabs.addTab(self.candidate_table, "候选排行")
        self.tabs.addTab(self.preview_edit, "解码预览")
        self.tabs.addTab(self.hex_edit_view, "十六进制")
        self.tabs.addTab(self.bytes_tree, "字节统计")
        self.tabs.addTab(self.report_edit, "报告")
        card.body.addWidget(self.tabs)
        return card

    def _build_candidate_table(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(10, 10, 10, 10)
        box.setSpacing(8)

        hint = QLabel("双击一行即按该编码重新解码，结果会切到「解码预览」页签。")
        hint.setObjectName("Hint")
        box.addWidget(hint)

        self.candidate_view = QTableWidget(0, 5)
        self.candidate_view.setHorizontalHeaderLabels(
            ["编码", "得分", "坏字节", "判断依据", ""])
        self.candidate_view.verticalHeader().setVisible(False)
        self.candidate_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidate_view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.candidate_view.setAlternatingRowColors(True)
        header = self.candidate_view.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        for index, width in ((0, 170), (1, 70), (2, 80), (4, 60)):
            self.candidate_view.setColumnWidth(index, width)
        self.candidate_view.cellDoubleClicked.connect(self.use_candidate)
        box.addWidget(self.candidate_view, 1)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        use_button = QPushButton("按选中编码解码")
        use_button.clicked.connect(
            lambda: self.use_candidate(self.candidate_view.currentRow(), 0))
        button_row.addWidget(use_button)
        button_row.addStretch(1)
        box.addLayout(button_row)
        return page

    # ---------------- 输入处理 ----------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls()
                 if url.isLocalFile()]
        if not paths:
            return
        if len(paths) == 1 and os.path.isfile(paths[0]):
            self.input_tabs.setCurrentIndex(0)
            self.sniff_file(paths[0])
        else:
            directory = paths[0] if os.path.isdir(paths[0]) else \
                os.path.dirname(paths[0])
            self.scan_directory(directory)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要嗅探的文件", "",
            "所有文件 (*);;文本文件 (*.txt *.csv *.json *.xml *.html *.log *.srt)")
        if not path:
            return
        self.input_tabs.setCurrentIndex(0)
        self.sniff_file(path)

    def open_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "选择要批量扫描的目录")
        if not directory:
            return
        self.input_tabs.setCurrentIndex(2)
        self.scan_directory(directory)

    def sniff_hex(self):
        """把粘贴的十六进制文本转成字节再嗅探。"""
        text = self.hex_edit.text()
        if not text.strip():
            self.set_status("✗ 十六进制内容为空")
            return
        cleaned = text.replace("\n", " ").replace("\r", " ")
        cleaned = cleaned.replace(",", " ").replace("0x", " ").replace("0X", " ")
        parts = [part for part in cleaned.split(" ") if part]
        data = bytearray()
        for part in parts:
            if len(part) > 2:
                self.set_status("✗ 「%s」不是一个字节，最多两位十六进制" % part)
                return
            try:
                data.append(int(part, 16))
            except ValueError:
                self.set_status("✗ 「%s」不是合法的十六进制" % part)
                return
        self.current_path = ""
        self.current_data = bytes(data)
        self.source_label.setText("十六进制输入（%s）" % human_bytes(len(data)))
        self.run_sniff()

    def sniff_file(self, path):
        try:
            data, truncated, size = core.read_file(path)
        except core.SniffError as error:
            self.fail(str(error))
            return
        if not data:
            self.fail("文件是空的")
            return
        self.current_path = path
        self.current_data = data
        note = "（只读了前 %s，文件共 %s）" % (
            human_bytes(len(data)), human_bytes(size)) if truncated else ""
        self.source_label.setText(os.path.basename(path) + note)
        self.drop_area.setPlainText(
            "%s\n大小：%s%s\n\n%s" % (path, human_bytes(size), note,
                                     core.hex_dump(data, 256)))
        self.run_sniff()

    def run_sniff(self):
        try:
            result = core.sniff(self.current_data)
        except core.SniffError as error:
            self.fail(str(error))
            return
        self.result = result
        self.render(result)
        kind = "warn" if result["ambiguous"] else (
            "ok" if result["best"] else "normal")
        refresh_badge(self.result_badge, result["best_label"], kind)
        self.set_status("嗅探完成：%s" % result["best_label"])

    def analyze_text(self):
        """文本模式：把文本按各编码编码成字节，再回头看能不能还原。"""
        self.current_path = ""
        text = self.text_edit.text()
        if not text.strip():
            self.set_status("✗ 文本为空")
            return
        # 文本已经是「解出来的结果」了，所以直接按内容判断语系与字符构成，
        # 再给每个编码试一遍往返转换 —— 能原样转回去的编码才有可能对。
        rows = []
        for name in core.COMMON_ENCODINGS:
            try:
                data = text.encode(name)
            except (UnicodeEncodeError, LookupError):
                continue
            back, quality = core.decode_quality(data, name)
            if back is None:
                continue
            score = core.score_text(back, name)
            rows.append({
                "encoding": name,
                "label": core._encoding_label(name),
                "score": score,
                "bad": quality["bad"],
                "bad_ratio": quality["bad_ratio"],
                "quality": quality,
                "text": back,
                "why": "往返编码后完全一致" if back == text else "往返后有差异",
                "evidence": False,
            })
        if not rows:
            self.set_status("✗ 这段文本没有任何常见编码能表示")
            return
        # 能无损往返的排前面，再按分数排
        rows.sort(key=lambda row: (row["bad_ratio"] > 0, -row["score"]))
        result = {
            "best": rows[0]["encoding"],
            "best_label": rows[0]["label"],
            "evidence": "这段文本能被 %d 种常见编码表示。首选 %s，"
                        "因为用它可以无损往返。" % (len(rows), rows[0]["label"]),
            "text": text,
            "quality": rows[0]["quality"],
            "candidates": rows,
            "is_text": True,
            "ambiguous": False,
            "bom_length": 0,
            "size": len(text),
        }
        self.result = result
        self.current_data = text.encode(rows[0]["encoding"], errors="replace")
        self.source_label.setText("文本输入（%d 字符）" % len(text))
        self.render(result)
        refresh_badge(self.result_badge, result["best_label"], "ok")
        self.set_status("分析完成：%d 种编码可用，首选 %s"
                        % (len(rows), rows[0]["label"]))

    def scan_directory(self, directory):
        """批量扫描一个目录。只处理一层，不递归 —— 扫描整棵树容易失控。"""
        try:
            names = sorted(os.listdir(directory))
        except OSError as error:
            self.fail("读不到目录：%s" % error)
            return
        paths = [os.path.join(directory, name) for name in names
                 if os.path.isfile(os.path.join(directory, name))]
        if not paths:
            self.set_status("✗ 目录里没有文件")
            return
        if len(paths) > app_config.SNIFF_BATCH_LIMIT:
            self.set_status("目录里有 %d 个文件，只处理前 %d 个"
                            % (len(paths), app_config.SNIFF_BATCH_LIMIT))
            paths = paths[:app_config.SNIFF_BATCH_LIMIT]

        self.batch_files = paths
        self.batch_table.setRowCount(len(paths))
        counts = {}
        for index, path in enumerate(paths):
            name = os.path.basename(path)
            try:
                data, _, size = core.read_file(path, 256 * 1024)  # 批量只看头 256KB
                result = core.sniff(data) if data else None
            except (core.SniffError, Exception) as error:
                self.batch_table.setItem(index, 0, make_item(name))
                self.batch_table.setItem(index, 1, make_item("读取失败",
                                                             color=app_theme.COLOR_DANGER))
                self.batch_table.setItem(index, 2, make_item(str(error)))
                continue
            label = result["best_label"] if result else "空文件"
            counts[label] = counts.get(label, 0) + 1
            color = None
            if result and result["ambiguous"]:
                color = app_theme.COLOR_WARN
            elif result and result["best"]:
                color = app_theme.COLOR_SUCCESS
            self.batch_table.setItem(index, 0, make_item(name))
            self.batch_table.setItem(index, 1, make_item(label, color=color))
            self.batch_table.setItem(
                index, 2, make_item("（低置信，内容太短或证据不足）"
                                    if result and result["ambiguous"] else ""))
            self.batch_table.item(index, 0).setData(Qt.UserRole, path)
        self.batch_table.resizeColumnToContents(0)
        self.batch_table.resizeColumnToContents(1)

        summary = "；".join("%s ×%d" % (key, value)
                            for key, value in sorted(counts.items(),
                                                     key=lambda kv: -kv[1]))
        self.set_status("批量完成：%d 个文件。%s" % (len(paths), summary))

    def on_batch_selected(self):
        """点批量结果里的某一行，把那个文件单独展开来看。"""
        row = self.batch_table.currentRow()
        if row < 0 or row >= len(self.batch_files):
            return
        item = self.batch_table.item(row, 0)
        if item is None:
            return
        path = item.data(Qt.UserRole)
        if path:
            self.sniff_file(path)

    def on_input_tab_changed(self, index):
        if index == 2 and not self.batch_files:
            self.set_status("批量模式：点「选择目录批量」选一个目录")

    # ---------------- 渲染 ----------------
    def render(self, result):
        sections = [("判定结果", [
            ("最佳猜测", result["best_label"] or "无法确定"),
            ("编码标识", result["best"] or "—"),
            ("是否文本", "是" if result["is_text"] else "否"),
            ("置信度", "低（存在多个同分候选）" if result["ambiguous"] else "较高"),
            ("BOM 长度", "%d 字节" % result["bom_length"]
             if result["bom_length"] else "无 BOM"),
            ("样本大小", human_bytes(result["size"])),
            ("判断依据", result["evidence"]),
        ])]
        quality = result.get("quality") or {}
        if quality:
            sections.append(("解码质量", [
                ("坏字节数", "%d" % quality.get("bad", 0)),
                ("坏字节占比", "%.3f%%" % (quality.get("bad_ratio", 0) * 100)),
                ("说明", quality.get("reason") or "全部字节都能正确解释"),
            ]))
        self.summary_tree.set_sections(sections)
        self.fill_candidates(result["candidates"])
        self.show_preview(result["text"], result["best_label"])
        self.hex_edit_view.set_text(
            core.hex_dump(self.current_data, app_config.SNIFF_HEX_BYTES)
            if self.current_data else "（无字节）")
        self.bytes_tree.set_sections([("字节统计",
                                       core.byte_statistics(self.current_data))])
        self.report_edit.set_text(self.build_report(result))

    def fill_candidates(self, candidates):
        self.candidate_view.setRowCount(len(candidates))
        for index, row in enumerate(candidates):
            best = index == 0
            color = app_theme.COLOR_SUCCESS if best else None
            self.candidate_view.setItem(
                index, 0, make_item(("★ " if best else "  ") + row["label"],
                                    color=color))
            self.candidate_view.setItem(index, 1,
                                        make_item("%.0f" % row["score"],
                                                  sort_value=row["score"]))
            self.candidate_view.setItem(
                index, 2,
                make_item("无" if not row["bad"] else "%d" % row["bad"],
                          color=None if not row["bad"] else app_theme.COLOR_DANGER))
            self.candidate_view.setItem(index, 3, make_item(row["why"]))
            self.candidate_view.setItem(
                index, 4,
                make_item("有证据" if row.get("evidence") else "",
                          color=app_theme.COLOR_ACCENT))

    def show_preview(self, text, label):
        if not text:
            self.preview_edit.set_text("（没有可预览的解码结果）")
            return
        limit = app_config.SNIFF_PREVIEW_CHARS
        shown = text[:limit]
        suffix = "\n\n… 还有 %d 个字符未显示" % (len(text) - limit) \
            if len(text) > limit else ""
        self.preview_edit.set_text("【按 %s 解码】\n\n%s%s" % (label, shown, suffix))

    def use_candidate(self, row, column):
        """按选中编码重新解码并预览。"""
        item = self.candidate_view.item(row, 0)
        if item is None:
            self.set_status("请先在候选表里选一行")
            return
        label = item.text().replace("★ ", "").strip()
        # 从标签反查编码：候选表里存的是显示名
        encoding = None
        for candidate in (self.result or {}).get("candidates", []):
            if candidate["label"] == label:
                encoding = candidate["encoding"]
                break
        if encoding is None:
            self.set_status("✗ 找不到该候选的编码")
            return
        text, quality = core.decode_quality(self.current_data, encoding)
        if text is None:
            self.set_status("✗ 该编码解不了这份数据")
            return
        self.show_preview(text, label)
        self.bytes_tree.set_sections([
            ("字节统计", core.byte_statistics(self.current_data)),
            ("该编码的解码质量", [
                ("坏字节数", "%d" % quality["bad"]),
                ("坏字节占比", "%.3f%%" % (quality["bad_ratio"] * 100)),
                ("说明", quality["reason"] or "全部字节都能正确解释"),
            ]),
        ])
        self.tabs.setCurrentIndex(2)
        self.set_status("已按 %s 解码（坏字节 %d 个）" % (label, quality["bad"]))

    def build_report(self, result):
        """纯文本报告，方便贴到工单或聊天里。"""
        lines = ["【编码嗅探报告】", ""]
        if self.current_path:
            lines.append("文件：%s" % self.current_path)
        lines.append("样本大小：%s" % human_bytes(result["size"]))
        lines.append("最佳猜测：%s" % (result["best_label"] or "无法确定"))
        lines.append("置信度：%s" % ("低（多个候选同分）" if result["ambiguous"]
                                     else "较高"))
        lines.append("")
        lines.append("判断依据：")
        lines.append("  %s" % result["evidence"])
        lines.append("")
        lines.append("候选排行：")
        for index, row in enumerate(result["candidates"], start=1):
            lines.append("  %d. %-24s 得分 %6.0f  坏字节 %d  %s"
                         % (index, row["label"], row["score"], row["bad"],
                            row["why"]))
        lines.append("")
        lines.append("字节统计：")
        for key, value in core.byte_statistics(self.current_data):
            lines.append("  %s：%s" % (key, value))
        lines.append("")
        lines.append("解码预览（前 500 字符）：")
        lines.append(result["text"][:500] if result["text"] else "（无）")
        return "\n".join(lines)

    def copy_report(self):
        if self.result is None:
            self.set_status("还没有可复制的报告")
            return
        QApplication.clipboard().setText(self.report_edit.text())
        self.set_status("已复制报告")

    def clear_all(self):
        self.result = None
        self.current_data = b""
        self.current_path = ""
        self.batch_files = []
        self.drop_area.clear()
        self.hex_edit.clear()
        self.text_edit.clear()
        self.batch_table.setRowCount(0)
        self.candidate_view.setRowCount(0)
        self.source_label.setText("—")
        for widget in (self.preview_edit, self.hex_edit_view, self.report_edit):
            widget.clear()
        self.summary_tree.clear()
        self.bytes_tree.clear()
        refresh_badge(self.result_badge, "等待输入", "normal")
        self.set_status("已清空")

    def fail(self, message):
        self.set_status("✗ %s" % message)
        refresh_badge(self.result_badge, "失败", "danger")

    def set_status(self, text):
        self.status_label.setText(text)
