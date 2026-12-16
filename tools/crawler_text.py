# -*- coding: utf-8 -*-
"""文本解码与正则校验页面（已移到「开发调试」一级标签下）。

文本解码（乱码修复） / 正则校验
"""

from PyQt5.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTextEdit,
)

import app_theme
from tools import crawler_core as core
from tools.panel_base import ToolPanel, refresh_badge
from widgets import HintLabel


class FixEncodePage(ToolPanel):
    """文本解码：修复乱码。"""

    def __init__(self):
        super().__init__(
            "文本解码",
            "修复「UTF-8 被当成 GBK 读」这类乱码；不确定时留空让工具自己猜。",
        )

    def build_actions(self, header):
        header.add_button("自动修复", self.do_fix, "primary")
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        from PyQt5.QtWidgets import QComboBox

        self.from_combo = QComboBox()
        self.from_combo.addItems(["自动识别", "utf-8", "gb18030", "gbk",
                                  "big5", "latin1", "cp1252"])
        self.add_row(card, "原编码（被误读成的编码）", self.from_combo)

        row = QHBoxLayout()
        self.badge = QLabel("—")
        self.badge.setObjectName("Badge")
        row.addWidget(self.badge)
        row.addStretch(1)
        card.body.addLayout(row)

        self.note_label = QLabel("—")
        self.note_label.setObjectName("Hint")
        self.note_label.setWordWrap(True)
        card.body.addWidget(self.note_label)

    def do_fix(self):
        text = self.input_edit.text()
        if not text.strip():
            self.set_status("请粘贴出现乱码的文本")
            return
        choice = self.from_combo.currentText()
        from_encoding = "" if choice == "自动识别" else choice
        try:
            result = core.fix_encoded_text(text, from_encoding)
        except ValueError as error:
            self.fail(str(error))
            return

        self.output_edit.set_text(result["text"])
        if result["to"]:
            refresh_badge(
                self.badge,
                f"{result['from']} → {result['to']} · 置信度 {result['confidence']}",
                "ok" if result["confidence"] == "高" else "warn",
            )
        else:
            refresh_badge(self.badge, "未能识别", "danger")
        self.note_label.setText(result["note"])
        self.set_status("✓ 已尝试修复乱码")


class RegexValidatorPage(ToolPanel):
    """正则校验：实时匹配与分组结果。"""

    def __init__(self):
        super().__init__(
            "正则校验",
            "输入正则与待匹配文本，实时列出匹配项与分组；内置常用正则一键套用。",
        )
        # input_edit 是父类在 build_options 之后才建的，这里才连得上
        self.input_edit.textChanged.connect(self.do_match)

    def build_actions(self, header):
        header.add_button("匹配", self.do_match, "primary")
        header.add_button("生成代码", self.to_code)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        pattern_row = QHBoxLayout()
        pattern_row.setSpacing(8)
        label = QLabel("正则")
        label.setObjectName("FieldLabel")
        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText(r"例如：\d+")
        self.pattern_edit.textChanged.connect(self.do_match)
        pattern_row.addWidget(label)
        pattern_row.addWidget(self.pattern_edit, 1)
        card.body.addLayout(pattern_row)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_label = QLabel("常用")
        preset_label.setObjectName("FieldLabel")
        preset_row.addWidget(preset_label)
        from widgets import make_chip

        for name, pattern in core.REGEX_PRESETS[:6]:
            chip = make_chip(name, lambda _=False, p=pattern: self.apply_preset(p),
                             tooltip=f"套用常用正则：{name}")
            preset_row.addWidget(chip)
        preset_row.addStretch(1)
        card.body.addLayout(preset_row)

        self.case_check = self.make_check("忽略大小写", True, self.do_match)
        self.multi_check = self.make_check("多行模式 ^$", False, self.do_match)
        self.dotall_check = self.make_check("点号匹配换行", False, self.do_match)
        self.add_row(card, self.case_check, self.multi_check, self.dotall_check)

        # HintLabel 没有内容时自动收起，不白占一行
        self.stats_label = HintLabel()
        card.body.addWidget(self.stats_label)

    def apply_preset(self, pattern):
        self.pattern_edit.setText(pattern)

    def do_match(self):
        pattern = self.pattern_edit.text()
        text = self.input_edit.text()
        self.highlight_matches(pattern, text)

        if not pattern:
            self.stats_label.setText("请输入正则表达式")
            self.output_edit.set_text("")
            return
        if not text:
            self.stats_label.setText("请在左侧输入待匹配文本")
            self.output_edit.set_text("")
            return

        matches, error = core.regex_find(
            pattern, text,
            self.case_check.isChecked(),
            self.multi_check.isChecked(),
            self.dotall_check.isChecked(),
        )
        if error:
            self.stats_label.setText(f"✗ {error}")
            self.output_edit.set_text("")
            return
        if not matches:
            self.stats_label.setText("未匹配到结果")
            self.output_edit.set_text("")
            return

        lines = []
        for index, item in enumerate(matches, start=1):
            lines.append(f"[{index}] {item['text']}   (位置 {item['start']}-{item['end']})")
            for name, value in item["groups"]:
                lines.append(f"      {name}: {value}")
            for name, value in item["named"]:
                lines.append(f"      {name}: {value}")
        self.output_edit.set_text("\n".join(lines))
        self.stats_label.setText(f"✓ 找到 {len(matches)} 处匹配")

    def highlight_matches(self, pattern, text):
        """在输入框里给匹配到的内容加底色。

        本方法会在 pattern_edit 的 textChanged 里被调用，此时输入框内容可能
        与传入文本不一致、甚至为空。游标位置必须先按文档长度夹一下，
        否则 setPosition 越界会让 Qt 直接终止进程（不是抛异常）。
        """
        self.input_edit.setExtraSelections([])
        if not pattern or not text:
            return

        matches, error = core.regex_find(
            pattern, text,
            self.case_check.isChecked(),
            self.multi_check.isChecked(),
            self.dotall_check.isChecked(),
        )
        if error or not matches:
            return

        # 以输入框当前真实内容为准，避免和传入文本错位
        document_length = len(self.input_edit.toPlainText())
        if document_length == 0:
            return

        highlight = QTextCharFormat()
        highlight.setBackground(QColor(76, 141, 255, 70))
        highlight.setForeground(QColor(app_theme.COLOR_TEXT))

        extra = []
        for item in matches[:200]:
            start = max(0, min(item["start"], document_length))
            end = max(start, min(item["end"], document_length))
            if start == end:
                continue
            cursor = QTextCursor(self.input_edit.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.KeepAnchor)
            # 注意：ExtraSelection 只挂在 QTextEdit 上，QPlainTextEdit 没有这个属性
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            selection.format = highlight
            extra.append(selection)
        self.input_edit.setExtraSelections(extra)

    def to_code(self):
        pattern = self.pattern_edit.text()
        if not pattern:
            self.set_status("请先输入正则表达式")
            return
        code = core.regex_to_code(
            pattern,
            self.case_check.isChecked(),
            self.multi_check.isChecked(),
            self.dotall_check.isChecked(),
        )
        self.output_edit.set_text(code)
        self.set_status("✓ 已生成 Python 正则代码")

    def copy_output(self):
        text = self.output_edit.text()
        if not text:
            self.set_status("没有可复制的内容")
            return
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
        self.set_status("已复制到剪贴板")

    def clear_all(self):
        self.pattern_edit.clear()
        self.input_edit.clear()
        self.output_edit.clear()
        self.stats_label.setText("—")
        self.set_status("已清空")
