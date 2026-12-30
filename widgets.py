# -*- coding: utf-8 -*-
"""通用界面组件：卡片、统计卡、页头、可排序表格项、键值树、占位页。"""

import math

from PyQt5.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt5.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import app_theme
import ui_motion


def make_sun_icon(size=16, color=None):
    """太阳图标：一个圆 + 八道光芒。用 QPainter 画，不引外部图片。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor(color or app_theme.COLOR_WARN), 1.6))
    painter.setBrush(Qt.NoBrush)

    center = size / 2.0
    radius = size * 0.24
    painter.drawEllipse(QPointF(center, center), radius, radius)

    inner = size * 0.34
    outer = size * 0.46
    for index in range(8):
        # 每 45 度一道光芒；用三角函数算端点，比手写八条线段清楚
        angle = math.radians(index * 45)
        dx, dy = math.cos(angle), math.sin(angle)
        painter.drawLine(
            QPointF(center + dx * inner, center + dy * inner),
            QPointF(center + dx * outer, center + dy * outer),
        )
    painter.end()
    return QIcon(pixmap)


def make_moon_icon(size=16, color=None):
    """月亮图标：一个圆再用背景色挖掉一块，形成弯月。

    用「大圆减圆」而不是画弧线，是为了在不同尺寸下都稳定好看 ——
    弧线的起止角度在小尺寸下很容易糊成一团。
    """
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)

    full = QPainterPath()
    full.addEllipse(QRectF(size * 0.14, size * 0.14, size * 0.72, size * 0.72))
    bite = QPainterPath()
    # 往右上偏移的第二个圆，挖掉后留下的就是右下侧的月牙
    bite.addEllipse(QRectF(size * 0.34, size * 0.06, size * 0.72, size * 0.72))

    painter.fillPath(full.subtracted(bite), QColor(color or app_theme.COLOR_ACCENT))
    painter.end()
    return QIcon(pixmap)


class ThemeToggleButton(QPushButton):
    """主题切换按钮：深色时显示太阳（点了变亮），浅色时显示月亮。

    图标随主题重画 —— 颜色取的是当前主题的强调色，切换后不刷新的话，
    浅色主题下会留着深色主题那版图标，看着像是没切干净。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ThemeToggle")
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setFixedSize(28, 28)
        self.setFocusPolicy(Qt.NoFocus)
        self.refresh()

    def refresh(self):
        """按当前主题换图标与提示文案。"""
        if app_theme.current_theme() == app_theme.THEME_DARK:
            self.setIcon(make_sun_icon())
            self.setToolTip("切换到白天模式")
        else:
            self.setIcon(make_moon_icon())
            self.setToolTip("切换到黑夜模式")


class GlowButton(QPushButton):
    """主操作按钮：悬停时缓慢浮起一层强调色光晕，离开时收起。

    只在第一次悬停时才创建阴影 effect，普通按钮在首屏不需要为它付出
    任何绘制成本。光晕颜色每次绘制都读 app_theme，切主题后不会残留旧色。
    """

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._glow = None
        self._hover_value = 0.0
        self._hover_anim = None

    def _ensure_glow(self):
        if self._glow is not None:
            return
        self._glow = QGraphicsDropShadowEffect(self)
        self._glow.setBlurRadius(0)
        self._glow.setOffset(0, 0)
        self._glow.setColor(QColor(0, 0, 0, 0))
        self.setGraphicsEffect(self._glow)
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(200)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_value)

    def _on_hover_value(self, value):
        self._hover_value = max(0.0, min(1.0, float(value)))
        self._apply_glow()

    def _apply_glow(self):
        if self._glow is None:
            return
        value = self._hover_value
        accent = QColor(app_theme.COLOR_ACCENT)
        accent.setAlpha(int(120 * value))
        self._glow.setColor(accent)
        self._glow.setBlurRadius(26 * value)
        self._glow.setOffset(0, 5 * value)

    def _animate_glow(self, target):
        if not ui_motion.motion_enabled():
            return
        self._ensure_glow()
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_value)
        self._hover_anim.setEndValue(float(target))
        self._hover_anim.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._animate_glow(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._animate_glow(0.0)

    def refresh_theme(self):
        self._apply_glow()


class Card(QFrame):
    """圆角面板容器，右侧内容直接 add 到 self.body。"""

    def __init__(self, parent=None, padding=16, spacing=10):
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding, padding, padding)
        self.body.setSpacing(spacing)


class StatCard(Card):
    """概览统计卡：标题 + 大数字 + 副标题 + 进度条。"""

    def __init__(self, title, value="-", sub="", parent=None):
        super().__init__(parent, padding=14, spacing=4)
        self.setMinimumWidth(190)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.value_label = QLabel(value)
        self.value_label.setObjectName("CardValue")
        self.sub_label = QLabel(sub)
        self.sub_label.setObjectName("CardSub")

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setFixedHeight(6)

        self.body.addWidget(self.title_label)
        self.body.addWidget(self.value_label)
        self.body.addWidget(self.bar)
        self.body.addWidget(self.sub_label)

    def set_value(self, value, percent=None, sub=None, color=None):
        self.value_label.setText(str(value))
        if sub is not None:
            self.sub_label.setText(sub)
        if percent is None:
            self.bar.setVisible(False)
        else:
            self.bar.setVisible(True)
            self.bar.setValue(int(max(0, min(100, percent))))
            chunk = color or app_theme.load_color(percent)
            self.bar.setStyleSheet(
                # 轨道底色跟着主题走，写死深色在白天模式下是一条黑杠
                f"QProgressBar{{background:{app_theme.COLOR_WINDOW};"
                "border:none;border-radius:3px;}"
                f"QProgressBar::chunk{{background:{chunk};border-radius:3px;}}"
            )


class PageHeader(QWidget):
    """每个工具页统一的标题区：左侧标题+描述，右侧放操作按钮。"""

    def __init__(self, title, desc="", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(1)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("PageTitle")
        self.desc_label = QLabel(desc)
        self.desc_label.setObjectName("PageDesc")
        left.addWidget(self.title_label)
        left.addWidget(self.desc_label)

        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(8)
        self._action_buttons = []
        self._active_button = None

        layout.addLayout(left)
        layout.addStretch(1)
        layout.addLayout(self.actions)

    def add_button(self, text, callback=None, variant=None, tooltip=""):
        button = GlowButton(text) if variant == "primary" else QPushButton(text)
        if variant:
            button.setProperty("variant", variant)
        if tooltip:
            button.setToolTip(tooltip)
        if callback:
            button.clicked.connect(callback)
        button.clicked.connect(
            lambda _checked=False, target=button: self.set_active_button(target)
        )
        self._action_buttons.append(button)
        self.actions.addWidget(button)
        return button

    def set_active_button(self, button):
        """高亮最近一次点击的操作按钮，同一组里只保留一个高亮。"""
        if button is self._active_button:
            return
        previous = self._active_button
        self._active_button = button
        for target, active in ((previous, False), (button, True)):
            if target is None:
                continue
            target.setProperty("active", "true" if active else "false")
            # Qt 样式表不会因为动态属性变化自动重算，必须手动摘下再套上
            style = target.style()
            style.unpolish(target)
            style.polish(target)
            target.update()


class HintLabel(QLabel):
    """一行结果提示（「找到 3 处匹配」这类）。

    没有内容时**自动收起**。「—」是「还没有结果」的占位，画出来只是白占一行；
    它通常挂在选项卡片里，那一行要多花 25px 左右，而正下方就是输入输出区。
    所有页面本来就在 setText，所以拦截 setText 比挨个改调用点稳妥。
    """

    EMPTY_TEXTS = ("", "—", "-")

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setObjectName("Hint")
        self.setText(text)

    def setText(self, text):
        super().setText(text)
        self.setVisible(str(text).strip() not in self.EMPTY_TEXTS)


class _LineNumberArea(QWidget):
    """行号栏。本身不画东西，绘制交给编辑器 —— 它才知道每行在哪。"""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor.paint_line_numbers(event)


class LineNumberedEdit(QPlainTextEdit):
    """左侧带行号的纯文本编辑器。

    行号栏做成编辑器旁边的一个独立小控件（QPlainTextEdit 的标准做法），
    而不是塞进文档里 —— 那样会污染复制出来的内容。

    三个信号缺一不可：
        blockCountChanged  行数变了 -> 栏可能要变宽（99 行 -> 100 行）
        updateRequest      滚动/重绘 -> 行号要跟着滚
        cursorPositionChanged  光标移动 -> 高亮当前行号
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.line_number_area = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)
        self._update_area_width()
        self._highlight_current_line()

    # ---------------- 尺寸 ----------------
    def line_number_area_width(self):
        """行号栏要多宽：按最大行号的位数算，99 行和 1000 行宽度不同。"""
        digits = 1
        lines = max(1, self.blockCount())
        while lines >= 10:
            lines //= 10
            digits += 1
        return 12 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_area_width(self, _=None):
        margins = self.viewportMargins()
        self.setViewportMargins(self.line_number_area_width(), margins.top(),
                                margins.right(), margins.bottom())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        rect = self.contentsRect()
        self.line_number_area.setGeometry(
            QRect(rect.left(), rect.top(), self.line_number_area_width(),
                  rect.height()))

    # ---------------- 绘制 ----------------
    def _update_line_number_area(self, rect, dy):
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(
                0, rect.y(), self.line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_area_width()

    def paint_line_numbers(self, event):
        painter = QPainter(self.line_number_area)
        # 底色跟编辑器一致，否则两者之间会有一道明显的色差竖条
        painter.fillRect(event.rect(),
                         QColor(app_theme.COLOR_WINDOW))

        current = self.textCursor().blockNumber()
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        top = (self.blockBoundingGeometry(block)
               .translated(self.contentOffset()).top())
        bottom = top + self.blockBoundingRect(block).height()

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                # 当前行用正文色，其余用淡色 —— 眼睛扫到哪里一眼能看出来
                painter.setPen(QColor(
                    app_theme.COLOR_TEXT if number == current
                    else app_theme.COLOR_TEXT_FAINT))
                painter.drawText(
                    0, int(top),
                    self.line_number_area.width() - 6,
                    self.fontMetrics().height(),
                    Qt.AlignRight, str(number + 1))
            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            number += 1

    def _highlight_current_line(self):
        self.line_number_area.update()

    def refresh_theme(self):
        """换主题后重画。行号颜色是画笔直接给的，不会跟着 QSS 自动变。"""
        self.line_number_area.update()


def make_chip(text, callback, tooltip="", danger=False):
    """工具栏上的小圆角快捷按钮。

    danger=True 用于会带来破坏性后果的按钮（例如批量结束进程），
    hover 时才显示红色告警。
    """
    button = QPushButton(text)
    button.setObjectName("Chip")
    if danger:
        button.setProperty("variant", "danger")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip(tooltip or f"结束所有名称包含「{text}」的进程")
    button.clicked.connect(callback)
    return button


class SortableItem(QTableWidgetItem):
    """按 UserRole 里的原始值排序，界面上显示格式化后的文本。"""

    def __lt__(self, other):
        mine = self.data(Qt.UserRole)
        theirs = other.data(Qt.UserRole)
        if mine is None or theirs is None:
            return super().__lt__(other)
        try:
            return mine < theirs
        except TypeError:
            return str(mine) < str(theirs)


class FileIconCache:
    """按路径取系统的文件图标，带缓存。

    用 QFileIconProvider 而不是自己调 Shell API：它内部就是走
    SHGetFileInfo，.exe 拿到的是程序自己的图标，.lnk 会自动解析到目标程序，
    一条路径一行代码。实测取一次 0.01ms（系统侧有缓存），几十行完全无压力。

    延迟到第一次调用才创建 provider —— 它要 QApplication 已经建好。
    """

    def __init__(self, size=20):
        self.size = size
        self._provider = None
        self._cache = {}

    def icon(self, path):
        """返回该路径的 QIcon；取不到返回空 QIcon（表格里就是不显示图标）。"""
        if not path:
            return QIcon()
        key = path.lower()
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        if self._provider is None:
            from PyQt5.QtWidgets import QFileIconProvider
            self._provider = QFileIconProvider()

        import os
        from PyQt5.QtCore import QFileInfo, QSize
        if not os.path.exists(path):
            # 文件不在时 provider 会给一个"未知文件"的通用图标。那个图标看着
            # 像是个正常程序，容易让人以为启动项还好好的 —— 宁可不显示。
            self._cache[key] = QIcon()
            return self._cache[key]

        icon = self._provider.icon(QFileInfo(path))
        if icon.isNull():
            result = QIcon()
        else:
            # 存小尺寸 pixmap：表格里只显示 20px，留着 256px 的副本白占内存
            result = QIcon(icon.pixmap(QSize(self.size, self.size)))
        self._cache[key] = result
        return result


def make_item(text, sort_value=None, color=None, tooltip=None, mono=False, align=None):
    item = SortableItem(str(text))
    item.setData(Qt.UserRole, sort_value if sort_value is not None else str(text))
    if color:
        item.setForeground(QColor(color))
    if tooltip:
        item.setToolTip(tooltip)
    if mono:
        font = QFont(app_theme.FONT_MONO)
        font.setPointSize(9)
        item.setFont(font)
    if align:
        item.setTextAlignment(align)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


class KeyValueTree(QTreeWidget):
    """两列键值树：一级为分组，二级为「项目 / 值」，双击或右键复制值。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(2)
        self.setHeaderLabels(["项目", "值"])
        self.setAlternatingRowColors(True)
        self.setRootIsDecorated(True)
        self.setUniformRowHeights(True)
        self.setSelectionBehavior(QTreeWidget.SelectRows)
        self.setExpandsOnDoubleClick(False)
        self.header().setSectionResizeMode(0, QHeaderView.Fixed)
        self.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.setColumnWidth(0, 230)

    def set_sections(self, sections):
        """sections: [(分组名, [(项目, 值), ...]), ...]"""
        wanted = self._structure_of(sections)
        if wanted and wanted == self._current_structure():
            # 结构没变，只改值。实时刷新（每 2 秒一次）就是这种情况：
            # 走 clear() 重建会把滚动位置和选中项一起丢掉，
            # 用户刚滑到下面就又被弹回顶部。
            self._update_values(sections)
            return

        expanded = self._expanded_titles()
        scroll = self.verticalScrollBar().value()
        self.clear()
        for title, items in sections:
            group = QTreeWidgetItem(self, [title, ""])
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            group.setForeground(0, QColor(app_theme.COLOR_ACCENT))
            group.setFirstColumnSpanned(False)
            for key, value in items:
                child = QTreeWidgetItem(group, [str(key), str(value)])
                child.setForeground(0, QColor(app_theme.COLOR_TEXT_DIM))
                child.setToolTip(1, str(value))
        if not expanded:
            self.expandAll()
        else:
            for index in range(self.topLevelItemCount()):
                group = self.topLevelItem(index)
                group.setExpanded(expanded.get(group.text(0), True))
        self.verticalScrollBar().setValue(scroll)

    def _structure_of(self, sections):
        """把分组名与项目名抽成结构指纹，用来判断能否原地更新值。"""
        return [(title, [str(key) for key, _ in items]) for title, items in sections]

    def _current_structure(self):
        result = []
        for index in range(self.topLevelItemCount()):
            group = self.topLevelItem(index)
            result.append((group.text(0),
                           [group.child(i).text(0) for i in range(group.childCount())]))
        return result

    def _update_values(self, sections):
        """结构一致时只刷新第二列，滚动位置与选中项都保持不动。"""
        for index, (_, items) in enumerate(sections):
            group = self.topLevelItem(index)
            for child_index, (_, value) in enumerate(items):
                child = group.child(child_index)
                text = str(value)
                if child.text(1) == text:
                    continue
                child.setText(1, text)
                child.setToolTip(1, text)

    def _expanded_titles(self):
        """记住上次哪些分组是展开的，刷新后保持原样。"""
        result = {}
        if self.topLevelItemCount() == 0:
            return result
        for index in range(self.topLevelItemCount()):
            group = self.topLevelItem(index)
            result[group.text(0)] = group.isExpanded()
        return result

    def all_text(self):
        lines = []
        for index in range(self.topLevelItemCount()):
            group = self.topLevelItem(index)
            lines.append(f"【{group.text(0)}】")
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                lines.append(f"  {child.text(0)}: {child.text(1)}")
            lines.append("")
        return "\n".join(lines)


class PlaceholderPage(QWidget):
    """尚未开发的工具占位页。"""

    def __init__(self, name, desc="", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)
        # 存一份出来：主窗口会给「其他工具」那些页面的 header 挂右键菜单，
        # 不看类型只看有没有这个属性。今天这一节 16 个工具都实现了碰不到，
        # 但以后往这一节加个未开发的工具，标题区右键就会没反应。
        self.header = PageHeader(name, desc)
        layout.addWidget(self.header)
        card = Card(padding=40)
        card.body.setAlignment(Qt.AlignCenter)
        icon = QLabel("🚧")
        icon.setAlignment(Qt.AlignCenter)
        icon.setStyleSheet("font-size: 44px;")
        text = QLabel("该工具正在开发中")
        text.setAlignment(Qt.AlignCenter)
        text.setStyleSheet(
            f"color: {app_theme.COLOR_TEXT_DIM}; font-size: 15px; margin-top: 6px;"
        )
        card.body.addWidget(icon)
        card.body.addWidget(text)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        layout.addWidget(card, 1)


class CollapsibleGroup(QWidget):
    """二级可折叠分组：一行标题（带三角指示），下面挂若干按钮。

    侧栏「其他工具」下的 4 个分组用它渲染，默认折叠。
    """

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.title = title
        self.expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)

        self.header = QPushButton()
        self.header.setObjectName("SubNavHeader")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setCheckable(False)
        self.header.clicked.connect(self.toggle)
        layout.addWidget(self.header)

        self.panel = QWidget()
        self.panel.setObjectName("SubNavPanel")
        self.panel_layout = QVBoxLayout(self.panel)
        self.panel_layout.setContentsMargins(0, 0, 0, 2)
        self.panel_layout.setSpacing(1)
        self.panel.setVisible(False)
        layout.addWidget(self.panel)

        self._refresh_header()

    def _refresh_header(self):
        arrow = "▾" if self.expanded else "▸"
        self.header.setText(f"   {arrow}   {self.title}")

    def add_button(self, button):
        self.panel_layout.addWidget(button)

    def toggle(self):
        self.set_expanded(not self.expanded)

    def set_expanded(self, expanded):
        self.expanded = expanded
        self.panel.setVisible(expanded)
        self._refresh_header()

    def set_button_checked_state(self, checked):
        """分组里有按钮被选中时，标题也高亮，收起时也能看出当前在哪。"""
        self.header.setProperty("active", "true" if checked else "false")
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)


class FlowLayout(QLayout):
    """自动折行的流式布局：一行放不下就把下一个控件挪到下一行。

    「其他工具」那一节 16 个标签按 12px 字号估算总宽 1500px 上下，而内容区
    最窄时只有 754px —— 一行一定放不下。固定列数的 QGridLayout 会让长名字
    （curl转请求 这类）在窄窗口直接溢出，横向 QScrollArea 又要滚动才看得全，
    都不合适，所以用这个（Qt 官方的 FlowLayout 写法）。

    heightForWidth 是折行的关键：父布局得先知道「给定宽度下我需要多高」，
    否则只会按单行高度留位置，第二行会被压掉。
    """

    def __init__(self, parent=None, margin=0, h_spacing=8, v_spacing=8):
        super().__init__(parent)
        self.h_spacing = h_spacing
        self.v_spacing = v_spacing
        self.items = []
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _layout(self, rect, apply):
        """排一遍，返回所需高度。apply=False 时只算不摆（heightForWidth 用）。"""
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        x = area.x()
        y = area.y()
        line_height = 0
        for item in self.items:
            hint = item.sizeHint()
            # 这一行已经放了东西，再放就超宽 -> 换行
            if x > area.x() and x + hint.width() > area.right() + 1:
                x = area.x()
                y += line_height + self.v_spacing
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self.h_spacing
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class TabBar(QWidget):
    """浏览器式标签栏：每个标签是本程序里一个页面的实例。

    它挂在页面堆叠**之外**（stack 之上），所以不属于任何一页 ——
    切到别的节时整条隐藏，切回来原样还在，也不会跟着页面一起重建。

    名字按钮用 SegBtn 这个 objectName：它的 :checked 是实心强调色 + 白字，
    多标签并列时一眼能看出当前在哪个；Chip 的 :checked 只是描边加淡底，
    不够醒目。样式是现成的，不用另写。

    信号传的是**标签 id 而不是工具 key**：同一个工具可以开好几个标签，
    key 分不出是哪一个。
    """

    tab_clicked = pyqtSignal(int)
    tab_closed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SectionTabs")
        # 左边距跟页面的 PAGE_MARGIN 对齐，否则标签会贴到窗口边上；
        # 上下压到最小 —— 这条栏是常驻的，每多 1px 都是从正文里抢的
        self.setContentsMargins(24, 8, 24, 2)
        self.flow = FlowLayout(self, h_spacing=8, v_spacing=8)
        self.entries = {}   # 标签 id -> (容器, 名字按钮)

    def sync(self, tabs, current_id):
        """按当前打开的标签刷新。

        id 序列没变就只翻选中态 —— 切页时重建一排按钮既浪费又会闪。
        """
        if [tab["id"] for tab in tabs] != list(self.entries):
            self._rebuild(tabs)
        for tab_id, (_, name) in self.entries.items():
            name.setChecked(tab_id == current_id)

    def _rebuild(self, tabs):
        while self.flow.count():
            item = self.flow.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.entries = {}

        # 同一个工具开了多个标签时编号，否则两个「文本对比」长得一模一样
        seen = {}
        for tab in tabs:
            key = tab["tool"]["key"]
            seen[key] = seen.get(key, 0) + 1
            title = tab["tool"]["name"]
            if seen[key] > 1:
                title = "%s ·%d" % (title, seen[key])

            container = QWidget()
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)

            name = QPushButton(title)
            name.setObjectName("SegBtn")
            name.setCheckable(True)
            # 手动维护互斥：autoExclusive 只对同一个父控件下的兄弟生效，
            # 而这里每个按钮的直接父是容器，靠它不可靠。
            name.setAutoExclusive(False)
            name.setCursor(Qt.PointingHandCursor)
            name.setToolTip(tab["tool"]["desc"])
            # 连 clicked 不连 toggled：sync() 会程序化 setChecked()，
            # toggled 会因此再发一次信号，跟切页逻辑来回打架。
            name.clicked.connect(
                lambda _=False, one=tab["id"]: self.tab_clicked.emit(one))

            close = QPushButton("×")
            close.setObjectName("TabClose")
            close.setFixedSize(20, 20)
            close.setFlat(True)
            close.setFocusPolicy(Qt.NoFocus)   # 免得点完 × 焦点留在按钮上
            close.setCursor(Qt.PointingHandCursor)
            close.setToolTip("关闭这个标签")
            close.clicked.connect(
                lambda _=False, one=tab["id"]: self.tab_closed.emit(one))

            row.addWidget(name)
            row.addWidget(close)
            self.flow.addWidget(container)
            self.entries[tab["id"]] = (container, name)
