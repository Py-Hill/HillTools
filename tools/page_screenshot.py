# -*- coding: utf-8 -*-
"""快捷键截图页：设置 + 取色板历史。

真正的截图交互在 screenshot_overlay 里做全屏遮罩，这页只负责三件事：
唤起截图、改默认保存行为、管理取色板历史。
"""

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QColor, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from tools import screenshot_core as core
from tools.screenshot_overlay import start_capture
from widgets import Card, PageHeader

HOTKEY_TEXT = app_config.GLOBAL_HOTKEYS.get("screenshot", "Ctrl+Shift+A")


def color_icon(hex_color, size=18):
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor(hex_color))
    return QIcon(pixmap)


class ScreenshotPage(QWidget):
    """快捷键截图页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = core.CaptureSettings()
        self.palette_store = core.PaletteStore()

        self._build_ui()
        self.refresh_palette()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "快捷键截图",
            "任意时刻按 %s 唤起：悬停取色、拖动框选、标注、识别文字" % HOTKEY_TEXT,
            self,
        )
        header.add_button("立即截图", self.take_screenshot, "primary")
        layout.addWidget(header)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(self._build_settings(), 2)
        body.addWidget(self._build_palette(), 3)
        layout.addLayout(body, 1)

    def _build_settings(self):
        card = Card(self, padding=16, spacing=12)

        title = QLabel("截图设置")
        title.setObjectName("SectionTitle")
        card.body.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(8)
        label = QLabel("截图完成后：")
        label.setObjectName("FieldLabel")
        row.addWidget(label)

        self.action_combo = QComboBox()
        for code, name in core.ACTIONS:
            self.action_combo.addItem(name, code)
        index = self.action_combo.findData(self.settings.get("default_action"))
        self.action_combo.setCurrentIndex(max(0, index))
        self.action_combo.currentIndexChanged.connect(self._on_action_changed)
        row.addWidget(self.action_combo, 1)
        card.body.addLayout(row)

        tip = QLabel(
            "在遮罩里也可以直接按 Enter 执行这个默认行为，Ctrl+S 保存、"
            "Ctrl+C 复制、Esc 退出。右键：未框选时复制 HEX+RGB 并退出，已框选时丢弃选区。"
        )
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        card.body.addWidget(tip)

        divider = QLabel("")
        divider.setFixedHeight(6)
        card.body.addWidget(divider)

        title2 = QLabel("快捷键")
        title2.setObjectName("SectionTitle")
        card.body.addWidget(title2)

        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        self.hotkey_label = QLabel(HOTKEY_TEXT)
        self.hotkey_label.setObjectName("HotkeyBadge")
        self.hotkey_label.setAlignment(Qt.AlignCenter)
        self.hotkey_label.setMinimumWidth(150)
        self.hotkey_label.setFixedHeight(34)
        self._style_hotkey_badge()
        key_row.addWidget(self.hotkey_label)
        key_row.addStretch(1)
        card.body.addLayout(key_row)

        hint = QLabel(
            "被其他程序占用时热键注册会失败，状态栏会提示；不影响点「立即截图」。"
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        card.body.addWidget(hint)

        divider2 = QLabel("")
        divider2.setFixedHeight(6)
        card.body.addWidget(divider2)

        title3 = QLabel("标注默认样式")
        title3.setObjectName("SectionTitle")
        card.body.addWidget(title3)

        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        size_label = QLabel("文字字号 / 画笔粗细：")
        size_label.setObjectName("FieldLabel")
        size_row.addWidget(size_label)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(8, 96)
        self.size_spin.setValue(int(self.settings.get("text_size")))
        self.size_spin.valueChanged.connect(self._on_size_changed)
        size_row.addWidget(self.size_spin)
        size_row.addStretch(1)
        card.body.addLayout(size_row)

        card.body.addStretch(1)
        return card

    def _build_palette(self):
        card = Card(self, padding=16, spacing=10)

        top = QHBoxLayout()
        title = QLabel("取色板")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("Hint")
        top.addWidget(self.count_label)

        clear_button = QPushButton("清空")
        clear_button.clicked.connect(self.clear_palette)
        top.addWidget(clear_button)
        card.body.addLayout(top)

        self.palette_list = QListWidget()
        self.palette_list.setAlternatingRowColors(True)
        self.palette_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.palette_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.palette_list.customContextMenuRequested.connect(self.show_menu)
        self.palette_list.itemDoubleClicked.connect(self.copy_item)
        card.body.addWidget(self.palette_list, 1)

        hint = QLabel("截图时单击任意位置即可把色值存进这里；双击复制，右键删除。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        card.body.addWidget(hint)
        return card

    def _style_hotkey_badge(self):
        """画成键盘键帽的样子。全局 QSS 没有这个 objectName，只能自带样式。"""
        self.hotkey_label.setStyleSheet(
            "QLabel#HotkeyBadge {"
            "  background: %s; border: 1px solid %s; border-radius: 6px;"
            "  color: %s; font-weight: 600; padding: 4px 12px;"
            "}" % (app_theme.COLOR_WINDOW, app_theme.COLOR_BORDER,
                   app_theme.COLOR_TEXT)
        )

    def refresh_theme(self):
        self._style_hotkey_badge()

    # ---------------- 动作 ----------------
    def take_screenshot(self):
        window = self.window()
        visible = window.isVisible() and not window.isMinimized()

        def done(message):
            if visible:
                window.show()               # show 会恢复隐藏前的最大化状态
                window.raise_()
                window.activateWindow()
            self.set_status(message)
            self.refresh_palette()

        start_capture(
            settings=self.settings,
            palette=self.palette_store,
            on_close=done,
            hide_widget=window if visible else None,
        )

    def _on_action_changed(self, index):
        code = self.action_combo.itemData(index)
        if code:
            self.settings.set("default_action", code)

    def _on_size_changed(self, value):
        self.settings.set("text_size", value)
        self.settings.set("pen_width", max(1, value // 4))

    def refresh_palette(self):
        self.palette_list.clear()
        for hex_color in self.palette_store.colors:
            item = QListWidgetItem(color_icon(hex_color), hex_color)
            item.setData(Qt.UserRole, hex_color)
            item.setToolTip("双击复制 %s" % hex_color)
            self.palette_list.addItem(item)
        self.count_label.setText("%d 个颜色" % len(self.palette_store.colors))

    def copy_item(self, item):
        hex_color = item.data(Qt.UserRole)
        QApplication.clipboard().setText(hex_color)
        self.set_status("✓ 已复制 %s" % hex_color)

    def show_menu(self, position):
        item = self.palette_list.itemAt(position)
        if item is None:
            return
        hex_color = item.data(Qt.UserRole)
        menu = QMenu(self)
        menu.addAction("复制 %s" % hex_color, lambda: self.copy_item(item))
        menu.addSeparator()
        menu.addAction("删除这个颜色", lambda: self.remove_color(hex_color))
        menu.exec_(self.palette_list.viewport().mapToGlobal(position))

    def remove_color(self, hex_color):
        self.palette_store.remove(hex_color)
        self.refresh_palette()
        self.set_status("已删除 %s" % hex_color)

    def clear_palette(self):
        if not self.palette_store.colors:
            return
        self.palette_store.clear()
        self.refresh_palette()
        self.set_status("取色板已清空")

    def set_status(self, text):
        """状态文字交给窗口底部状态栏，页面里不再重复画一行。"""

    # ---------------- 主窗口回调 ----------------
    def on_show(self):
        self.refresh_palette()

    def on_hide(self):
        pass

    def stop(self):
        self.settings.save()
