# -*- coding: utf-8 -*-
"""各工具页共用的界面零件。

这些工具都是「左边输入、右边输出、中间一排按钮」的形态，
把重复的布局与交互收在这里，各工具页面只关心自己的算法。
"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

import app_theme
from widgets import Card, PageHeader


class CodeEdit(QPlainTextEdit):
    """等宽字体文本框，输入输出都用它。"""

    def __init__(self, placeholder="", read_only=False, parent=None):
        super().__init__(parent)
        font = QFont(app_theme.FONT_MONO)
        font.setPointSize(10)
        self.setFont(font)
        self.setPlaceholderText(placeholder)
        self.setReadOnly(read_only)
        self.setProperty("readOnly", "true" if read_only else "false")
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setTabChangesFocus(False)

    def text(self):
        return self.toPlainText()

    def set_text(self, value):
        self.setPlainText("" if value is None else str(value))


class ToolPanel(QWidget):
    """工具页骨架：页头 + 一块操作条 + 左右分栏的输入输出。

    子类通常只覆写 build_actions / build_options 并实现 run()。
    """

    status_changed = pyqtSignal(str)

    def __init__(self, title, desc, parent=None):
        super().__init__(parent)
        self._build_base(title, desc)

    def _build_base(self, title, desc):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        # 8 而不是 12：页头、选项条、输入输出区、状态行之间有四道间距，
        # 每道省 4px 就是 16px 还给正文
        layout.setSpacing(8)

        header = PageHeader(title, desc, self)
        self.header = header
        self.build_actions(header)
        layout.addWidget(header)

        self.options_card = Card(self, padding=10, spacing=6)
        self.build_options(self.options_card)
        self.options_card.setVisible(self.options_card.body.count() > 0)
        layout.addWidget(self.options_card)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)

        self.input_edit = CodeEdit("在此粘贴内容…")
        self.output_edit = CodeEdit("结果会显示在这里", read_only=True)
        # 输出区默认就是一个只读文本框；子类可覆写 build_output_widget
        # 换成堆叠面板（例如 JSON 格式化页的「树视图 / 文本视图」）。
        self.output_widget, self.output_pane = self.build_output_widget()
        self.input_pane = self._wrap_pane("输入", self.input_edit)
        self.splitter = splitter
        splitter.addWidget(self.input_pane)
        splitter.addWidget(self._wrap_pane("输出", self.output_widget))
        # 默认给输出区多一点：JSON 树的可视范围更值钱
        splitter.setSizes([420, 700])
        layout.addWidget(splitter, 1)

        # 页底不画状态行。窗口最底下那条状态栏本来就在显示同一段文字
        # （见 main._wrap_status），这里再画一行等于把同一句话说两遍，
        # 而且要占掉 25px —— 那一行紧挨着输入输出区，正是最该省的地方。
        # 子类若真要一条独立的行，自己建 self.status_label 即可。
        self.status_label = None

    def _wrap_pane(self, title, editor):
        card = Card(self, padding=10, spacing=6)
        label = QLabel(title)
        label.setObjectName("SectionTitle")
        card.body.addWidget(label)
        card.body.addWidget(editor, 1)
        return card

    # ---------------- 子类扩展点 ----------------
    def build_actions(self, header):
        """页头右侧按钮。默认给「执行 / 复制结果 / 清空」。"""
        header.add_button("执行", self.run, "primary")
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        """操作条里的选项控件。默认什么都不加。"""

    def build_output_widget(self):
        """返回 (放进输出卡片的控件, 该控件本身)。

        默认直接返回只读文本框。子类若返回别的容器，
        需要保证 self.output_edit 仍然指向其中的文本框，
        因为 done() / fail() / copy_output() 都依赖它。
        """
        return self.output_edit, self.output_edit

    # ---------------- 通用动作 ----------------
    def run(self):
        raise NotImplementedError

    def set_status(self, text):
        # status_label 默认不存在（见 _build_base 末尾），有才更新
        if self.status_label is not None:
            self.status_label.setText(text)
        self.status_changed.emit(text)

    def copy_output(self):
        text = self.output_edit.text()
        if not text:
            self.set_status("没有可复制的内容")
            return
        QApplication.clipboard().setText(text)
        self.set_status("已复制到剪贴板")

    def clear_all(self):
        self.input_edit.clear()
        self.output_edit.clear()
        self.set_status("已清空")

    def on_show(self):
        pass

    # ---------------- 便捷方法 ----------------
    def fail(self, message):
        self.output_edit.set_text("")
        self.set_status(f"✗ {message}")

    def done(self, text, message="完成"):
        self.output_edit.set_text(text)
        self.set_status(f"✓ {message}")

    def add_row(self, card, *widgets):
        """往选项卡片里加一行水平排布的控件。"""
        row = QHBoxLayout()
        row.setSpacing(8)
        for widget in widgets:
            if isinstance(widget, str):
                label = QLabel(widget)
                label.setObjectName("FieldLabel")
                row.addWidget(label)
            else:
                row.addWidget(widget)
        row.addStretch(1)
        card.body.addLayout(row)
        return row

    def make_combo(self, items, callback=None):
        combo = QComboBox()
        combo.addItems(items)
        if callback:
            combo.currentIndexChanged.connect(callback)
        return combo

    def make_check(self, text, checked=False, callback=None):
        box = QCheckBox(text)
        box.setChecked(checked)
        if callback:
            box.stateChanged.connect(callback)
        return box


BADGE_NAMES = {
    "ok": "BadgeOk",
    "warn": "BadgeWarn",
    "danger": "BadgeDanger",
}


def badge_object_name(kind):
    """状态小标签的种类 -> objectName。"""
    return BADGE_NAMES.get(kind, "Badge")


def make_badge(text, kind="normal"):
    """状态小标签：normal / ok / warn / danger。"""
    label = QLabel(text)
    label.setObjectName(badge_object_name(kind))
    return label


def refresh_badge(label, text, kind="normal"):
    """改标签文字与配色；objectName 变了要重新 polish 才会生效。"""
    label.setText(text)
    label.setObjectName(badge_object_name(kind))
    label.style().unpolish(label)
    label.style().polish(label)
