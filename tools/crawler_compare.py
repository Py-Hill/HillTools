# -*- coding: utf-8 -*-
"""文本对比组页面（属于「其他工具」一级标签）。

JSON对比 / 文本对比

交互布局：左侧原文、右侧对照、底部差异清单三块都用分隔条连接，可以自由
拖拽改变宽高。差异不只在底部表格里列出来，而是直接高亮在两侧带行号的
编辑器中；点底部任意一条差异会滚动定位到对应的左右行。
"""

import json
import re

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QTextCursor, QTextFormat
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

import app_theme
from widgets import Card, HintLabel, LineNumberedEdit, PageHeader
from tools import crawler_core as core
from tools.panel_base import ToolPanel, refresh_badge


class DiffCodeEdit(LineNumberedEdit):
    """带行号、支持差异行底纹与侧边色条的纯文本编辑器。

    底纹用 ExtraSelection 的 FullWidthSelection，只改背景不动文字颜色；
    行号栏由 LineNumberedEdit 提供，这里再叠一层差异色点/色条。
    """

    def __init__(self, placeholder="", parent=None):
        super().__init__(parent)
        font = QFont(app_theme.FONT_MONO)
        font.setPointSize(10)
        self.setFont(font)
        self.setPlaceholderText(placeholder)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setTabChangesFocus(False)
        self._line_tags = {}

    def text(self):
        return self.toPlainText()

    def set_text(self, value):
        self.setPlainText("" if value is None else str(value))

    def has_tags(self):
        return bool(self._line_tags)

    def set_line_tags(self, tags):
        """设置差异行：{0 起的行下标: delete / insert / replace / accent}。"""
        self._line_tags = {
            int(index): tag for index, tag in (tags or {}).items()
            if int(index) >= 0
        }
        self._refresh_tag_selections()
        self.line_number_area.update()
        self.viewport().update()

    def _tag_color(self, tag):
        return {
            "delete": app_theme.COLOR_DANGER,
            "insert": app_theme.COLOR_SUCCESS,
            "replace": app_theme.COLOR_WARN,
            "accent": app_theme.COLOR_ACCENT,
        }.get(tag, app_theme.COLOR_ACCENT)

    def _refresh_tag_selections(self):
        dark = app_theme.current_theme() == app_theme.THEME_DARK
        selections = []
        for index, tag in self._line_tags.items():
            block = self.document().findBlockByNumber(index)
            if not block.isValid():
                continue
            color = QColor(self._tag_color(tag))
            color.setAlpha(62 if dark else 70)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = QTextCursor(block)
            selection.format.setBackground(color)
            selection.format.setProperty(QTextFormat.FullWidthSelection, True)
            selections.append(selection)
        self.setExtraSelections(selections)

    def refresh_theme(self):
        super().refresh_theme()
        self._refresh_tag_selections()
        self.line_number_area.update()

    def paint_line_numbers(self, event):
        """重画行号：有差异的行先铺一层淡底色，再在左侧画一条亮色指示条。"""
        painter = QPainter(self.line_number_area)
        painter.fillRect(event.rect(), QColor(app_theme.COLOR_WINDOW))

        current = self.textCursor().blockNumber()
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        top = (self.blockBoundingGeometry(block)
               .translated(self.contentOffset()).top())
        height = self.blockBoundingRect(block).height()
        bottom = top + height

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                tag = self._line_tags.get(number)
                line_height = self.fontMetrics().height()
                if tag:
                    tint = QColor(self._tag_color(tag))
                    tint.setAlpha(44)
                    painter.fillRect(0, int(top),
                                     self.line_number_area.width(),
                                     int(height), tint)
                    bar = QColor(self._tag_color(tag))
                    bar.setAlpha(235)
                    painter.fillRect(3, int(top) + 2, 3,
                                     max(2, int(height) - 4), bar)
                if tag:
                    pen_color = self._tag_color(tag)
                elif number == current:
                    pen_color = app_theme.COLOR_TEXT
                else:
                    pen_color = app_theme.COLOR_TEXT_FAINT
                painter.setPen(QColor(pen_color))
                painter.drawText(
                    0, int(top),
                    self.line_number_area.width() - 6,
                    line_height,
                    Qt.AlignRight, str(number + 1),
                )
            block = block.next()
            top = bottom
            height = self.blockBoundingRect(block).height()
            bottom = top + height
            number += 1

    def goto_line(self, line_number):
        """滚到 1 起的行号并把光标放过去；无效行号安全忽略。"""
        if line_number is None:
            return False
        block = self.document().findBlockByNumber(max(0, int(line_number) - 1))
        if not block.isValid():
            return False
        self.setTextCursor(QTextCursor(block))
        self.ensureCursorVisible()
        return True


class TwoPanePanel(ToolPanel):
    """对比类工具基类：左 / 右 / 底三块可拖拽调整，差异直接画在两栏里。"""

    input_titles = ("左侧", "右侧")
    DEFAULT_PLACEHOLDER = "粘贴两侧内容后点击「开始对比」，差异会直接高亮在左右两侧。"

    def _build_base(self, title, desc):
        # 覆写父类布局：对比类工具是左右双输入 + 底部差异清单，
        # 不再调 QWidget.__init__ —— ToolPanel.__init__ 已经初始化过了。
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(10)

        header = PageHeader(title, desc, self)
        self.header = header
        self.build_actions(header)
        layout.addWidget(header)

        self.options_card = Card(self, padding=10, spacing=6)
        self.build_options(self.options_card)
        layout.addWidget(self.options_card)

        self._setting_text = False
        self._has_result = False
        self._scroll_guard = False
        self._jump_lines = []
        self.result_table = None

        self.top_splitter = QSplitter(Qt.Horizontal)
        self.top_splitter.setObjectName("CompareSplitter")
        self.top_splitter.setHandleWidth(10)
        self.top_splitter.setChildrenCollapsible(False)
        self.top_splitter.setStretchFactor(0, 1)
        self.top_splitter.setStretchFactor(1, 1)
        left_card, self.left_edit = self._make_input(self.input_titles[0])
        right_card, self.right_edit = self._make_input(self.input_titles[1])
        for card in (left_card, right_card):
            card.setMinimumWidth(230)
        self.top_splitter.addWidget(left_card)
        self.top_splitter.addWidget(right_card)
        self.top_splitter.setSizes([460, 460])

        self.result_card = Card(self, padding=12, spacing=8)
        self.result_card.setMinimumHeight(120)
        result_head = QHBoxLayout()
        result_head.setSpacing(8)
        self.summary_label = QLabel("—")
        self.summary_label.setObjectName("SectionTitle")
        self.result_hint = QLabel("拖拽分隔条调整区域 · 点击差异定位")
        self.result_hint.setObjectName("Hint")
        result_head.addWidget(self.summary_label)
        result_head.addStretch(1)
        result_head.addWidget(self.result_hint)
        self.result_card.body.addLayout(result_head)
        self._show_result_placeholder(self.DEFAULT_PLACEHOLDER)

        self.main_splitter = QSplitter(Qt.Vertical)
        self.main_splitter.setObjectName("CompareSplitter")
        self.main_splitter.setHandleWidth(10)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self.top_splitter)
        self.main_splitter.addWidget(self.result_card)
        self.main_splitter.setStretchFactor(0, 3)
        self.main_splitter.setStretchFactor(1, 2)
        self.main_splitter.setSizes([420, 235])
        layout.addWidget(self.main_splitter, 1)

        # 手柄提示：告诉用户这三块不是固定死的
        self.top_splitter.handle(1).setToolTip("拖拽调整左右两栏的宽度")
        self.main_splitter.handle(1).setToolTip("拖拽调整编辑区与差异清单的高度")

        self.left_edit.verticalScrollBar().valueChanged.connect(
            lambda value: self._sync_scroll(
                self.left_edit.verticalScrollBar(),
                self.right_edit.verticalScrollBar(), value))
        self.right_edit.verticalScrollBar().valueChanged.connect(
            lambda value: self._sync_scroll(
                self.right_edit.verticalScrollBar(),
                self.left_edit.verticalScrollBar(), value))
        self.left_edit.textChanged.connect(self._on_editor_changed)
        self.right_edit.textChanged.connect(self._on_editor_changed)

        # 跟 ToolPanel 一样不在页底画状态行，信息交给窗口状态栏
        self.status_label = None

    def _make_input(self, title):
        card = Card(self, padding=12, spacing=7)
        label = QLabel(title)
        label.setObjectName("SectionTitle")
        editor = DiffCodeEdit("在此粘贴内容…")
        card.body.addWidget(label)
        card.body.addWidget(editor, 1)
        return card, editor

    # ---------------- 三块区域联动 ----------------
    def _sync_scroll(self, source, target, value):
        """左右行号视图尽量保持同一进度；两边行数不同也能大致对齐。"""
        if self._scroll_guard:
            return
        self._scroll_guard = True
        try:
            source_max = source.maximum()
            target_max = target.maximum()
            mapped = (int(round(value * target_max / source_max))
                      if source_max > 0 else 0)
            target.setValue(mapped)
        finally:
            self._scroll_guard = False

    def _jump_to_lines(self, left_line, right_line):
        """左/右行号是 1 起；None 表示该侧没有对应行。"""
        if left_line is not None:
            self.left_edit.goto_line(left_line)
        if right_line is not None:
            self.right_edit.goto_line(right_line)

    def _jump_to_diff(self, row):
        if 0 <= row < len(self._jump_lines):
            left_line, right_line = self._jump_lines[row]
            self._jump_to_lines(left_line, right_line)

    # ---------------- 结果区 ----------------
    def _clear_result_content(self):
        """只清差异内容，保留第 0 项的表头行（summary_label + hint）。"""
        while self.result_card.body.count() > 1:
            item = self.result_card.body.takeAt(self.result_card.body.count() - 1)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.result_table = None

    def _show_result_placeholder(self, text, tone="normal"):
        self._clear_result_content()
        label = QLabel(text)
        label.setObjectName("DiffPlaceholder")
        label.setProperty("tone", tone)
        label.setAlignment(Qt.AlignCenter)
        label.setWordWrap(True)
        self.result_card.body.addWidget(label, 1)
        return label

    def _set_summary(self, text, color=None):
        self.summary_label.setText(text)
        self.summary_label.setStyleSheet(
            ("color: %s;" % color) if color else "")

    def _reset_results(self, placeholder=None, tone="normal"):
        """清掉差异高亮与底部结果，回到重新对比前的状态。"""
        self._has_result = False
        self._jump_lines = []
        self.left_edit.set_line_tags({})
        self.right_edit.set_line_tags({})
        self._set_summary("—")
        if hasattr(self, "badge"):
            refresh_badge(self.badge, "—")
        if hasattr(self, "stats_label"):
            self.stats_label.setText("—")
        self._show_result_placeholder(placeholder or self.DEFAULT_PLACEHOLDER, tone)

    def _on_editor_changed(self):
        if self._setting_text or not self._has_result:
            return
        self._reset_results("内容已修改，点击「开始对比」刷新差异。")

    def _set_text_guarded(self, setter):
        """程序化改编辑器内容（格式化/交换/清空）时别触发“结果已过期”。"""
        previous = self._setting_text
        self._setting_text = True
        try:
            setter()
        finally:
            self._setting_text = previous

    def _reset_after_swap(self):
        self._reset_results("已交换左右内容，点击「开始对比」重新比对。")

    def _reset_after_clear(self):
        self._reset_results()
        self.set_status("已清空")

    def copy_output(self):
        """对比类工具没有单一输出框，改为说明如何恢复/复制。"""
        self.set_status("对比类工具请用「交换左右」调整后重新对比")


class JsonDiffPage(TwoPanePanel):
    """JSON 对比：结构化差异 + 并排格式化高亮视图。"""

    input_titles = ("左侧 JSON", "右侧 JSON")

    def __init__(self):
        super().__init__(
            "JSON对比",
            "逐节点比对两侧 JSON 结构；对比时自动格式化并高亮差异行。",
        )

    def build_actions(self, header):
        header.add_button("开始对比", self.do_compare, "primary")
        header.add_button("交换左右", self.swap)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        row = QHBoxLayout()
        self.badge = QLabel("—")
        self.badge.setObjectName("Badge")
        row.addWidget(self.badge)
        row.addStretch(1)
        card.body.addLayout(row)

    def do_compare(self):
        left = self.left_edit.text()
        right = self.right_edit.text()
        if not left.strip() or not right.strip():
            self.set_status("两侧都要填内容才能对比")
            return
        try:
            left_obj = json.loads(left)
            right_obj = json.loads(right)
            diffs = core.json_diff(left, right)
        except Exception as error:
            self.left_edit.set_line_tags({})
            self.right_edit.set_line_tags({})
            self._has_result = False
            self._jump_lines = []
            refresh_badge(self.badge, "解析失败", "danger")
            self._set_summary("对比失败", app_theme.COLOR_DANGER)
            self._show_result_placeholder("JSON 解析失败：%s" % error, "danger")
            self.set_status(f"✗ {error}")
            return

        # 把两侧统一格式化成带缩进的文本（保留原键顺序），行号与语义路径
        # 才能对得上，并排高亮也才有意义。空格的差异本来就不是 JSON 差异。
        formatted_left = json.dumps(left_obj, ensure_ascii=False, indent=4)
        formatted_right = json.dumps(right_obj, ensure_ascii=False, indent=4)
        self._set_text_guarded(lambda: (
            self.left_edit.set_text(formatted_left),
            self.right_edit.set_text(formatted_right),
        ))
        self.render_diffs(diffs)

    def _nearest_line(self, mapping, path):
        """把 $.a.length 或缺失子键退到最近的已存在祖先节点行号（0 起）。"""
        current = path or "$"
        while current not in mapping:
            if current == "$":
                return mapping.get("$")
            parent = re.sub(r"(?:\.[^.\[]+|\[\d+\])$", "", current)
            if parent == current:
                break
            current = parent
        return mapping.get(current)

    def render_diffs(self, diffs):
        self.left_edit.set_line_tags({})
        self.right_edit.set_line_tags({})
        self._jump_lines = []

        if not diffs:
            refresh_badge(self.badge, "两侧 JSON 内容一致", "ok")
            self._set_summary("✓ 两侧 JSON 完全一致", app_theme.COLOR_SUCCESS)
            self._show_result_placeholder(
                "两侧 JSON 语义完全一致，没有需要处理的差异。", "ok")
            self._has_result = True
            self.set_status("对比完成，没有差异")
            return

        try:
            left_obj = json.loads(self.left_edit.text())
            right_obj = json.loads(self.right_edit.text())
        except Exception:
            left_map, right_map = {}, {}
        else:
            # 注意不能写 if left_obj is not None：顶层 JSON 可能就是 null
            left_map = core.json_line_map(left_obj)
            right_map = core.json_line_map(right_obj)

        left_tags = {}
        right_tags = {}
        targets = []
        for diff in diffs:
            path = diff["path"]
            kind = diff["kind"]
            left_exact = left_map.get(path)
            right_exact = right_map.get(path)

            if kind == "左侧独有":
                if left_exact is not None:
                    left_tags[left_exact] = "delete"
            elif kind == "右侧独有":
                if right_exact is not None:
                    right_tags[right_exact] = "insert"
            elif kind == "长度不同":
                left_line = self._nearest_line(left_map, path)
                right_line = self._nearest_line(right_map, path)
                if left_line is not None:
                    left_tags[left_line] = "delete"
                if right_line is not None:
                    right_tags[right_line] = "insert"
            else:
                # 值不同 / 类型不同：左右都存在该路径
                if left_exact is not None:
                    left_tags[left_exact] = "delete"
                if right_exact is not None:
                    right_tags[right_exact] = "insert"

            left_jump = left_exact if left_exact is not None else self._nearest_line(left_map, path)
            right_jump = right_exact if right_exact is not None else self._nearest_line(right_map, path)
            targets.append((
                left_jump + 1 if left_jump is not None else None,
                right_jump + 1 if right_jump is not None else None,
            ))

        self.left_edit.set_line_tags(left_tags)
        self.right_edit.set_line_tags(right_tags)
        self._jump_lines = targets

        refresh_badge(self.badge, f"共 {len(diffs)} 处不一致", "danger")
        self._set_summary(f"共发现 {len(diffs)} 处不一致", app_theme.COLOR_DANGER)

        table = QTableWidget(len(diffs), 4)
        table.setHorizontalHeaderLabels(["差异路径", "类型", "左侧值", "右侧值"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.setColumnWidth(1, 90)
        for index, item in enumerate(diffs):
            table.setItem(index, 0, mono_cell(item["path"], app_theme.COLOR_ACCENT))
            table.setItem(index, 1, cell(item["kind"]))
            table.setItem(index, 2, mono_cell(item["left"], app_theme.COLOR_DANGER))
            table.setItem(index, 3, mono_cell(item["right"], app_theme.COLOR_SUCCESS))
        table.cellClicked.connect(lambda row, _col: self._jump_to_diff(row))
        self._clear_result_content()
        self.result_table = table
        self.result_card.body.addWidget(table, 1)
        self._has_result = True
        self.set_status(f"对比完成，{len(diffs)} 处不一致")
        if targets:
            table.selectRow(0)
            self._jump_to_diff(0)

    def swap(self):
        left = self.left_edit.text()
        right = self.right_edit.text()
        self._set_text_guarded(lambda: (
            self.left_edit.set_text(right),
            self.right_edit.set_text(left),
        ))
        self._reset_after_swap()
        self.set_status("已交换左右内容")

    def clear_all(self):
        self._set_text_guarded(lambda: (
            self.left_edit.clear(),
            self.right_edit.clear(),
        ))
        self._reset_after_clear()


class TextDiffPage(TwoPanePanel):
    """文本逐行对比：并排行号 + 原文高亮 + 可点击的差异清单。"""

    input_titles = ("原始文本", "对比文本")

    def __init__(self):
        super().__init__(
            "文本对比",
            "逐行比对，左侧改动标红、右侧改动标绿；可拖动三块区域并点击差异定位。",
        )

    def build_actions(self, header):
        header.add_button("开始对比", self.do_compare, "primary")
        header.add_button("交换左右", self.swap)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.case_check = self.make_check("忽略大小写", False, self.do_compare)
        self.space_check = self.make_check("忽略行首尾空白", False, self.do_compare)
        self.add_row(card, self.case_check, self.space_check)
        # HintLabel 没有内容时自动收起，不白占一行
        self.stats_label = HintLabel()
        card.body.addWidget(self.stats_label)

    def do_compare(self):
        left = self.left_edit.text()
        right = self.right_edit.text()
        if not left and not right:
            self.set_status("先填入要对比的两段文本")
            return

        aligned = core.text_diff_aligned(
            left, right,
            self.case_check.isChecked(),
            self.space_check.isChecked(),
        )
        counts = {"equal": 0, "delete": 0, "insert": 0, "replace": 0}
        left_tags = {}
        right_tags = {}
        diff_rows = []
        for item in aligned:
            tag = item["tag"]
            counts[tag] += 1
            if tag == "equal":
                continue
            left_no = item["left_no"]
            right_no = item["right_no"]
            if left_no is not None:
                left_tags[left_no - 1] = "delete"
            if right_no is not None:
                right_tags[right_no - 1] = "insert"
            diff_rows.append(item)

        self.stats_label.setText(
            f"相同 {counts['equal']} 行 · 删除 {counts['delete']} 行 · "
            f"新增 {counts['insert']} 行 · 修改 {counts['replace']} 行"
        )
        self.left_edit.set_line_tags(left_tags)
        self.right_edit.set_line_tags(right_tags)
        self._jump_lines = [
            (item["left_no"], item["right_no"]) for item in diff_rows
        ]

        if not diff_rows:
            self._set_summary("✓ 两侧内容一致", app_theme.COLOR_SUCCESS)
            self._show_result_placeholder("两侧文本逐行一致，没有差异。", "ok")
            self._has_result = True
            self.set_status(f"对比完成，共 {len(aligned)} 行，内容一致")
            return

        self._set_summary(f"共 {len(diff_rows)} 行存在差异", app_theme.COLOR_DANGER)
        self._clear_result_content()
        table = QTableWidget(len(diff_rows), 5)
        table.setHorizontalHeaderLabels(["类型", "左行", "右行", "左侧内容", "右侧内容"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        table.setColumnWidth(0, 64)
        table.setColumnWidth(1, 54)
        table.setColumnWidth(2, 54)

        style = {
            "delete": ("删除", app_theme.COLOR_DANGER),
            "insert": ("新增", app_theme.COLOR_SUCCESS),
            "replace": ("修改", app_theme.COLOR_WARN),
        }
        for index, item in enumerate(diff_rows):
            label, color = style[item["tag"]]
            table.setItem(index, 0, colored_cell(label, color))
            table.setItem(index, 1, cell(item["left_no"] if item["left_no"] is not None else "—"))
            table.setItem(index, 2, cell(item["right_no"] if item["right_no"] is not None else "—"))
            left_missing = item["left_no"] is None
            right_missing = item["right_no"] is None
            table.setItem(
                index, 3,
                mono_cell("—" if left_missing else item["left"],
                          app_theme.COLOR_TEXT_DIM if left_missing else app_theme.COLOR_DANGER),
            )
            table.setItem(
                index, 4,
                mono_cell("—" if right_missing else item["right"],
                          app_theme.COLOR_TEXT_DIM if right_missing else app_theme.COLOR_SUCCESS),
            )
        table.cellClicked.connect(lambda row, _col: self._jump_to_diff(row))
        self.result_table = table
        self.result_card.body.addWidget(table, 1)
        self._has_result = True
        self.set_status(f"对比完成，{len(diff_rows)} 行差异（共 {len(aligned)} 行）")
        table.selectRow(0)
        self._jump_to_diff(0)

    def swap(self):
        left = self.left_edit.text()
        right = self.right_edit.text()
        self._set_text_guarded(lambda: (
            self.left_edit.set_text(right),
            self.right_edit.set_text(left),
        ))
        self._reset_after_swap()
        self.set_status("已交换左右内容")

    def clear_all(self):
        self._set_text_guarded(lambda: (
            self.left_edit.clear(),
            self.right_edit.clear(),
        ))
        self._reset_after_clear()


# ============================================================
# 表格单元格助手
# ============================================================


def cell(text):
    item = QTableWidgetItem("" if text is None else str(text))
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


def colored_cell(text, color):
    item = cell(text)
    item.setForeground(QColor(color))
    return item


def mono_cell(text, color=None):
    item = cell(text)
    font = QFont(app_theme.FONT_MONO)
    font.setPointSize(9)
    item.setFont(font)
    if color:
        item.setForeground(QColor(color))
    item.setToolTip("" if text is None else str(text))
    return item
