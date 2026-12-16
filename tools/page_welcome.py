# -*- coding: utf-8 -*-
"""首页：启动后默认显示的欢迎页。

它不是工具，所以不在 TOOL_LIST 里、侧栏也不占位 —— 由主窗口在堆栈末尾
单独挂一页，点左上角的 HillTools 就能回到这里。

视觉方向是「墨色与炽橙」：暖墨色底、奶油白文字、珊瑚橙信号。
Hero 自绘渐变与细网格，下面是「常用工具 + 工作台概览」的双栏布局，
最近使用只记录本次会话。进场时 Hero、卡片、快捷入口依次淡入上浮，
快捷卡片悬停会抬起并亮起橙色描边；系统关闭动画时全部直接落到终态。
"""

from PyQt5.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtProperty,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
import cli
import ui_motion
from widgets import Card, FlowLayout

# 常用工具的快捷入口。写成 key 是有意的 —— 名字与图标都从 TOOL_BY_KEY 取，
# 这里改一处就够了，工具改名换图标不用回来同步。
QUICK_TOOL_KEYS = [
    "c_format_json",
    "c_crypto",
    "c_curl2requests",
    "qrcode",
    "note",
    "taskmgr",
]

# 「最近使用」最多记几条
RECENT_LIMIT = 5


def _mix(color_a, color_b, amount):
    """两色线性混合，amount=0 取 a，1 取 b。"""
    amount = max(0.0, min(1.0, float(amount)))
    a, b = QColor(color_a), QColor(color_b)
    return QColor(
        round(a.red() + (b.red() - a.red()) * amount),
        round(a.green() + (b.green() - a.green()) * amount),
        round(a.blue() + (b.blue() - a.blue()) * amount),
    )


def _font(pixel_size, bold=False, emoji=False, family=None):
    """自绘用字体。QSS 的字体栈字符串不能直接传给 QFont。"""
    if family is None:
        family = "Segoe UI Emoji" if emoji else "Microsoft YaHei UI"
    font = QFont(family)
    font.setPixelSize(pixel_size)
    font.setBold(bold)
    return font


class QuickToolCard(QPushButton):
    """首页快捷入口卡片：自绘圆角、图标底座、标题、摘要与悬停动效。"""

    def __init__(self, tool, parent=None):
        super().__init__("", parent)
        self.tool = tool
        self.setObjectName("QuickToolCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(68)
        self.setMinimumWidth(170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setToolTip(tool["desc"])
        self.setAccessibleName("%s：%s" % (tool["name"], tool["desc"]))
        self._hover = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(190)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_changed)

    def sizeHint(self):
        return QSize(236, 68)

    def _on_hover_changed(self, value):
        self._hover = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate_hover(self, target):
        if not ui_motion.motion_enabled():
            self._hover = float(target)
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(float(target))
        self._hover_anim.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._animate_hover(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._animate_hover(0.0)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    def refresh_theme(self):
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)

        hover = self._hover
        background = _mix(app_theme.COLOR_PANEL, app_theme.COLOR_PANEL_HOVER, hover)
        painter.fillPath(path, background)

        if hover > 0.01:
            tint = QColor(app_theme.COLOR_ACCENT)
            tint.setAlpha(int(16 * hover))
            gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
            gradient.setColorAt(0.0, tint)
            transparent = QColor(tint)
            transparent.setAlpha(0)
            gradient.setColorAt(0.72, transparent)
            painter.fillPath(path, gradient)

        if self.isDown():
            press = QColor(app_theme.COLOR_ACCENT)
            press.setAlpha(36)
            painter.fillPath(path, press)

        border = _mix(app_theme.COLOR_BORDER, app_theme.COLOR_ACCENT, hover * 0.85)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        # 图标底座：选中行底色 + 一个跟随悬停亮起的细边
        icon_rect = QRectF(12, (self.height() - 38) / 2.0, 38, 38)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(app_theme.COLOR_ACCENT_DIM))
        painter.drawRoundedRect(icon_rect, 11, 11)
        if hover > 0.01:
            outline = QColor(app_theme.COLOR_ACCENT)
            outline.setAlpha(int(120 * hover))
            painter.setPen(QPen(outline, 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(icon_rect.adjusted(0.5, 0.5, -0.5, -0.5), 10.5, 10.5)
        painter.setPen(QColor(app_theme.COLOR_TEXT))
        painter.setFont(_font(16, emoji=True))
        painter.drawText(icon_rect, Qt.AlignCenter, self.tool["icon"])

        text_left = 62
        text_width = max(24, int(self.width() - text_left - 28))
        name_font = _font(13, bold=True)
        name = QFontMetrics(name_font).elidedText(
            self.tool["name"], Qt.ElideRight, text_width
        )
        painter.setFont(name_font)
        painter.setPen(QColor(app_theme.COLOR_TEXT))
        painter.drawText(
            QRectF(text_left, 11, text_width, 20),
            Qt.AlignLeft | Qt.AlignVCenter,
            name,
        )

        desc_font = _font(11)
        desc = QFontMetrics(desc_font).elidedText(
            self.tool["desc"], Qt.ElideRight, text_width
        )
        desc_color = _mix(app_theme.COLOR_TEXT_DIM, app_theme.COLOR_TEXT_LABEL, hover * 0.65)
        painter.setFont(desc_font)
        painter.setPen(desc_color)
        painter.drawText(
            QRectF(text_left, 32, text_width, 18),
            Qt.AlignLeft | Qt.AlignVCenter,
            desc,
        )

        arrow = QColor(app_theme.COLOR_ACCENT)
        arrow.setAlpha(int(115 + 140 * hover))
        painter.setFont(_font(15, bold=True, family="Segoe UI"))
        painter.setPen(arrow)
        painter.drawText(QRectF(self.width() - 30, 0, 20, self.height()), Qt.AlignCenter, "→")

        if self.hasFocus():
            painter.setPen(QPen(QColor(app_theme.COLOR_ACCENT), 1.8))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1.8, 1.8, -1.8, -1.8), 12.2, 12.2)
        painter.end()


class HeroEmblem(QWidget):
    """Hero 右侧的轨道数字标：一圈扫过的橙弧 + 工具总数。"""

    def __init__(self, total, parent=None):
        super().__init__(parent)
        self.total = total
        self._progress = 1.0
        self._sweep_anim = None
        self.setFixedSize(148, 148)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def _get_progress(self):
        return self._progress

    def _set_progress(self, value):
        self._progress = max(0.0, min(1.0, float(value)))
        self.update()

    progress = pyqtProperty(float, _get_progress, _set_progress)

    def play_sweep(self, duration=820):
        """从 0 扫到 1；减少动画模式下直接画完整圆环。"""
        if self._sweep_anim is not None:
            try:
                self._sweep_anim.stop()
            except RuntimeError:
                pass
        if not ui_motion.motion_enabled():
            self._set_progress(1.0)
            return
        self._set_progress(0.0)
        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(self._set_progress)
        self._sweep_anim = anim
        anim.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        ring = QRectF(14, 14, self.width() - 28, self.height() - 28)
        inner = ring.adjusted(12, 12, -12, -12)

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(app_theme.COLOR_BORDER), 1.1))
        painter.drawEllipse(ring)

        dotted = QPen(QColor(app_theme.COLOR_BORDER), 1.0)
        dotted.setStyle(Qt.DotLine)
        painter.setPen(dotted)
        painter.drawEllipse(inner)

        start_angle = 105 * 16
        span = int(-292 * 16 * self._progress)
        if self._progress > 0.001:
            glow = QColor(app_theme.COLOR_ACCENT)
            glow.setAlpha(38)
            painter.setPen(QPen(glow, 8.0, Qt.SolidLine, Qt.RoundCap))
            painter.drawArc(ring, start_angle, span)
            painter.setPen(QPen(QColor(app_theme.COLOR_ACCENT), 2.8, Qt.SolidLine, Qt.RoundCap))
            painter.drawArc(ring, start_angle, span)

        center_y = self.height() / 2.0
        painter.setPen(QColor(app_theme.COLOR_ACCENT))
        painter.setFont(_font(34, bold=True, family="Segoe UI"))
        painter.drawText(
            QRectF(0, center_y - 32, self.width(), 42),
            Qt.AlignHCenter | Qt.AlignBottom,
            str(self.total),
        )
        label_font = _font(9, bold=True, family="Segoe UI")
        label_font.setLetterSpacing(QFont.AbsoluteSpacing, 1.2)
        painter.setFont(label_font)
        painter.setPen(QColor(app_theme.COLOR_TEXT_DIM))
        painter.drawText(
            QRectF(0, center_y + 10, self.width(), 16),
            Qt.AlignHCenter | Qt.AlignTop,
            "TOOLS / READY",
        )
        painter.end()


class WelcomeHero(QWidget):
    """首页 Hero：自绘渐变底与斜向信号带，子控件放文字与轨道标。"""

    def __init__(self, total, parent=None):
        super().__init__(parent)
        self.setObjectName("WelcomeHero")
        self.setFixedHeight(184)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(28, 18, 24, 18)
        layout.setSpacing(12)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)
        eyebrow = QLabel("DESKTOP WORKBENCH  ·  LOCAL TOOLS")
        eyebrow.setObjectName("HeroEyebrow")
        title = QLabel("你好，这里是 HillTools。")
        title.setObjectName("HeroTitle")
        self.lead = QLabel("%d 件趁手工具，收进一个安静、利落的工作台。" % total)
        self.lead.setObjectName("HeroLead")
        hint = QLabel("从左侧挑选工具，或直接点下面的快捷入口。")
        hint.setObjectName("HeroHint")

        left.addStretch(1)
        left.addWidget(eyebrow)
        left.addSpacing(2)
        left.addWidget(title)
        left.addWidget(self.lead)
        left.addSpacing(1)
        left.addWidget(hint)
        left.addStretch(1)
        layout.addLayout(left, 1)

        self.emblem = HeroEmblem(total, self)
        layout.addWidget(self.emblem, 0, Qt.AlignVCenter)

    def refresh_theme(self):
        self.update()
        self.emblem.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        path = QPainterPath()
        path.addRoundedRect(outer, 22, 22)

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        start = QColor(app_theme.COLOR_HERO_FROM)
        end = QColor(app_theme.COLOR_HERO_TO)
        gradient.setColorAt(0.0, start)
        gradient.setColorAt(0.56, _mix(start, end, 0.55))
        gradient.setColorAt(1.0, end)
        painter.fillPath(path, gradient)

        painter.save()
        painter.setClipPath(path)
        dark = app_theme.current_theme() == app_theme.THEME_DARK

        # 右上角一团暖光：给深色底一点“炉火”，浅色底是晨光
        glow = QColor(app_theme.COLOR_HERO_GLOW)
        glow.setAlpha(92 if dark else 62)
        radius = max(self.width() * 0.5, 260)
        radial = QRadialGradient(QPointF(self.width() * 0.77, self.height() * 0.25), radius)
        radial.setColorAt(0.0, glow)
        glow_end = QColor(glow)
        glow_end.setAlpha(0)
        radial.setColorAt(1.0, glow_end)
        painter.fillRect(self.rect(), radial)

        # 斜向信号带：贯穿右侧的宽色块 + 三条细线
        emblem_x = self.emblem.geometry().x() if self.emblem.width() else self.width() * 0.7
        anchor = max(self.width() * 0.55, emblem_x - 34)
        strip = QPainterPath()
        strip.moveTo(anchor + 24, 0)
        strip.lineTo(anchor + 82, 0)
        strip.lineTo(self.width() + 26, self.height())
        strip.lineTo(self.width() - 42, self.height())
        strip.closeSubpath()
        strip_gradient = QLinearGradient(anchor, 0, self.width(), self.height())
        warm = QColor(app_theme.COLOR_HERO_GLOW)
        warm.setAlpha(34 if dark else 26)
        strip_gradient.setColorAt(0.0, warm)
        fade = QColor(warm)
        fade.setAlpha(3)
        strip_gradient.setColorAt(1.0, fade)
        painter.fillPath(strip, strip_gradient)

        slope = ((self.width() - 42) - (anchor + 24)) / float(self.height())
        for index in range(3):
            line_color = QColor(app_theme.COLOR_HERO_GLOW)
            line_color.setAlpha((44 - index * 10) if dark else (38 - index * 9))
            painter.setPen(QPen(line_color, 0.9))
            top_x = anchor + 38 + index * 17
            painter.drawLine(QPointF(top_x, 0), QPointF(top_x + slope * self.height(), self.height()))

        # 右侧点阵，别让大块渐变显得太平
        dots = QColor(app_theme.COLOR_HERO_GLOW)
        dots.setAlpha(28 if dark else 36)
        painter.setPen(Qt.NoPen)
        painter.setBrush(dots)
        x0 = max(anchor + 4, self.width() - 272)
        y = 14.0
        while y < self.height() - 8:
            x = x0
            while x < self.width() - 6:
                painter.drawEllipse(QPointF(x, y), 0.85, 0.85)
                x += 16.0
            y += 16.0
        painter.restore()

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(app_theme.COLOR_HERO_BORDER), 1.0))
        painter.drawPath(path)
        painter.end()


class MetricTile(QFrame):
    """概览区里的一块数字井：大数字 + 小标题，强调项用橙色。"""

    def __init__(self, caption, value, tone=None, parent=None):
        super().__init__(parent)
        self.setObjectName("MetricTile")
        if tone:
            self.setProperty("tone", tone)
        box = QVBoxLayout(self)
        box.setContentsMargins(13, 10, 13, 9)
        box.setSpacing(0)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("MetricValue")
        if tone:
            self.value_label.setProperty("tone", tone)
        self.caption_label = QLabel(caption)
        self.caption_label.setObjectName("MetricLabel")
        box.addWidget(self.value_label)
        box.addWidget(self.caption_label)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)


class WelcomePage(QWidget):
    """欢迎页：Hero + 常用工具/概览 + 最近使用 + 命令行直达。"""

    # 点快捷入口时发出，主窗口接到后切到那个工具
    open_tool = pyqtSignal(str)
    status_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.recent_keys = []      # 最近用过的工具 key，最近的在最前
        self.quick_cards = []
        self._entrance_token = 0
        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("WelcomeScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("WelcomeContent")
        self.scroll_area.setWidget(self.scroll_content)
        outer.addWidget(self.scroll_area)

        layout = QVBoxLayout(self.scroll_content)
        layout.setContentsMargins(26, 16, 26, 12)
        layout.setSpacing(12)

        self.hero = WelcomeHero(len(app_config.TOOL_LIST), self.scroll_content)
        layout.addWidget(self.hero)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        self.quick_card = self._build_quick()
        self.overview_card = self._build_overview()
        columns.addWidget(self.quick_card, 5)
        columns.addWidget(self.overview_card, 3)
        layout.addLayout(columns)

        self.recent_card = self._build_recent()
        layout.addWidget(self.recent_card)
        self.cli_card = self._build_cli_card()
        layout.addWidget(self.cli_card)
        layout.addStretch(1)

    def _build_overview(self):
        """概览：工具总数 / 已实现 / 开发中 / 版本，排成 2×2 数字井。"""
        total = len(app_config.TOOL_LIST)
        ready = sum(1 for tool in app_config.TOOL_LIST if tool["module"])

        card = Card(self, padding=16, spacing=10)
        card.setMinimumWidth(250)
        header = QHBoxLayout()
        header.setSpacing(8)
        heading = QLabel("工作台概览")
        heading.setObjectName("WelcomeSectionTitle")
        status = QLabel("全部就绪" if ready == total else "%d 项待完善" % (total - ready))
        status.setObjectName("StatusPill")
        header.addWidget(heading)
        header.addStretch(1)
        header.addWidget(status)
        card.body.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(9)
        grid.setVerticalSpacing(9)
        metrics = (
            ("工具总数", str(total), "accent"),
            ("已实现", str(ready), None),
            ("开发中", str(total - ready), None),
            ("版本", app_config.APP_VERSION, None),
        )
        for index, (caption, value, tone) in enumerate(metrics):
            tile = MetricTile(caption, value, tone, card)
            grid.addWidget(tile, index // 2, index % 2)
            grid.setRowStretch(index // 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        card.body.addLayout(grid, 1)
        return card

    def _build_quick(self):
        """常用工具：两列三行的自绘入口卡片。"""
        card = Card(self, padding=16, spacing=10)
        card.setMinimumWidth(360)
        header = QHBoxLayout()
        header.setSpacing(8)
        heading = QLabel("常用工具")
        heading.setObjectName("WelcomeSectionTitle")
        caption = QLabel("点击直达")
        caption.setObjectName("SectionCaption")
        header.addWidget(heading)
        header.addStretch(1)
        header.addWidget(caption)
        card.body.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        column = 0
        row = 0
        for key in QUICK_TOOL_KEYS:
            tool = app_config.TOOL_BY_KEY.get(key)
            if tool is None or not tool["module"]:
                continue          # 工具被删掉或还没开发就跳过，不留死按钮
            button = self._make_quick_card(tool)
            grid.addWidget(button, row, column)
            self.quick_cards.append(button)
            column += 1
            if column == 2:
                column = 0
                row += 1
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        card.body.addLayout(grid)
        return card

    def _make_quick_card(self, tool):
        button = QuickToolCard(tool, self)
        # 用默认参数把 key 固定住，否则循环变量晚绑定会让所有按钮都指向最后一个
        button.clicked.connect(lambda _=False, key=tool["key"]: self._on_open(key))
        return button

    def _build_recent(self):
        """最近使用过的工具。"""
        card = Card(self, padding=16, spacing=8)
        header = QHBoxLayout()
        header.setSpacing(8)
        heading = QLabel("最近使用")
        heading.setObjectName("WelcomeSectionTitle")
        caption = QLabel("只记录本次会话")
        caption.setObjectName("SectionCaption")
        header.addWidget(heading)
        header.addStretch(1)
        header.addWidget(caption)
        card.body.addLayout(header)

        self.recent_hint = QLabel("还没有记录。用过某个工具后，它会出现在这里。")
        self.recent_hint.setObjectName("EmptyHint")
        card.body.addWidget(self.recent_hint)

        self.recent_holder = QWidget()
        self.recent_holder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.recent_row = FlowLayout(self.recent_holder, h_spacing=8, v_spacing=8)
        self.recent_holder.setVisible(False)
        card.body.addWidget(self.recent_holder)
        return card

    def _build_cli_card(self):
        """首页底部：命令行直达。选一个工具就能看到并复制它自己的启动命令。"""
        card = Card(self, padding=16, spacing=0)
        row = QHBoxLayout()
        row.setSpacing(18)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)
        title = QLabel("命令行直达")
        title.setObjectName("WelcomeSectionTitle")
        desc = QLabel("安装一次 ht，之后在任意终端都能只打开一个工具，不用先进主界面。")
        desc.setObjectName("CliDesc")
        desc.setWordWrap(True)
        install = QLabel("首次使用：运行 python scripts\\setup_cli.py，然后新开终端。")
        install.setObjectName("CliInstall")
        install.setWordWrap(True)
        left.addWidget(title)
        left.addWidget(desc)
        left.addWidget(install)
        left.addStretch(1)

        terminal = QFrame()
        terminal.setObjectName("CliTerminal")
        terminal.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        term_layout = QVBoxLayout(terminal)
        term_layout.setContentsMargins(14, 10, 14, 10)
        term_layout.setSpacing(7)

        command_row = QHBoxLayout()
        command_row.setSpacing(9)
        prompt = QLabel("❯")
        prompt.setObjectName("CliPrompt")
        self.cli_combo = QComboBox()
        self.cli_combo.setObjectName("CliSelect")
        self.cli_combo.setCursor(Qt.PointingHandCursor)
        self.cli_combo.setToolTip("选择要在命令行里单独启动的工具")
        self.cli_combo.setAccessibleName("选择命令行启动的工具")
        self.cli_combo.setMinimumWidth(165)
        self.cli_combo.setMaximumWidth(235)
        self.cli_combo.setMaxVisibleItems(12)
        self.cli_tools = cli.runnable_tools()
        for tool in self.cli_tools:
            self.cli_combo.addItem(tool["name"], tool["key"])
        self.cli_combo.currentIndexChanged.connect(self._refresh_cli_command)

        self.cli_command = QLabel("")
        self.cli_command.setObjectName("CliCommand")
        self.cli_command.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.cli_copy = QPushButton("复制")
        self.cli_copy.setObjectName("CliCopy")
        self.cli_copy.setCursor(Qt.PointingHandCursor)
        self.cli_copy.setFocusPolicy(Qt.StrongFocus)
        self.cli_copy.clicked.connect(self._copy_cli_command)

        command_row.addWidget(prompt)
        command_row.addWidget(self.cli_combo)
        command_row.addWidget(self.cli_command, 1)
        command_row.addWidget(self.cli_copy)
        term_layout.addLayout(command_row)

        meta = QLabel(
            "ht <工具名>  ·  ht --tool <工具名>  ·  ht --list 全部工具  ·  ht --help 完整帮助"
        )
        meta.setObjectName("CliMeta")
        meta.setWordWrap(True)
        term_layout.addWidget(meta)

        row.addLayout(left, 3)
        row.addWidget(terminal, 4)
        card.body.addLayout(row)

        # 默认展示最近聊到的对比工具；以后改默认项只要换这个 key。
        default_key = "c_json_diff"
        index = self.cli_combo.findData(default_key)
        if index < 0:
            index = 0
        if index >= 0:
            self.cli_combo.setCurrentIndex(index)
        self._refresh_cli_command()
        return card

    def _refresh_cli_command(self, _index=None):
        key = self.cli_combo.currentData()
        tool = app_config.TOOL_BY_KEY.get(key)
        if tool is None:
            self.cli_command.setText("")
            return
        name = cli.alias_of(key) or cli.short_key(key)
        self.cli_command.setText("ht %s" % name)
        self.cli_copy.setToolTip("复制命令：ht %s" % name)

    def _copy_cli_command(self):
        text = self.cli_command.text()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.cli_copy.setText("已复制")
        self.status_changed.emit("已复制启动命令：%s" % text)
        QTimer.singleShot(1200, lambda: self.cli_copy.setText("复制"))

    # ---------------- 行为 ----------------
    def _on_open(self, key):
        self.open_tool.emit(key)

    def note_used(self, key):
        """记下刚用过的工具，回到首页时会显示出来。

        只记在内存里，不落盘 —— 这是「本次打开用过什么」，
        重启后重新记比较符合直觉，也省掉一个持久化文件。
        """
        if key in self.recent_keys:
            self.recent_keys.remove(key)
        self.recent_keys.insert(0, key)
        del self.recent_keys[RECENT_LIMIT:]

    def _clear_recent_row(self):
        while self.recent_row.count():
            item = self.recent_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _make_recent_button(self, tool):
        button = QPushButton("%s  %s" % (tool["icon"], tool["name"]))
        button.setObjectName("RecentChip")
        button.setCursor(Qt.PointingHandCursor)
        button.setToolTip(tool["desc"])
        button.clicked.connect(lambda _=False, key=tool["key"]: self._on_open(key))
        return button

    def refresh_recent(self):
        """按最近的记录重建按钮行。"""
        self._clear_recent_row()
        tools = [app_config.TOOL_BY_KEY.get(key) for key in self.recent_keys]
        tools = [tool for tool in tools if tool is not None]

        if not tools:
            self.recent_hint.setVisible(True)
            self.recent_holder.setVisible(False)
            return

        self.recent_hint.setVisible(False)
        self.recent_holder.setVisible(True)
        for tool in tools:
            self.recent_row.addWidget(self._make_recent_button(tool))
        self.recent_holder.updateGeometry()

    def on_show(self):
        self.refresh_recent()
        self._entrance_token += 1
        token = self._entrance_token
        # 延到下一轮事件循环：此时 show_welcome 刚切完页，布局已经算好，
        # 动画才能从准确的最终位置开始上浮。
        QTimer.singleShot(0, lambda: self._queue_entrance(token))

    def _queue_entrance(self, token):
        if token != self._entrance_token or not self.isVisible():
            return
        if not ui_motion.motion_enabled():
            self.hero.emblem._set_progress(1.0)
            return

        self.hero.emblem.play_sweep(820)
        ui_motion.reveal(self.hero, delay=0, duration=380, offset=8)
        ui_motion.reveal(self.overview_card, delay=80, duration=340, offset=10)
        for index, card in enumerate(self.quick_cards):
            ui_motion.reveal(card, delay=90 + index * 42, duration=320, offset=8)
        ui_motion.reveal(
            self.recent_card,
            delay=110 + len(self.quick_cards) * 42,
            duration=320,
            offset=8,
        )
        ui_motion.reveal(
            self.cli_card,
            delay=150 + len(self.quick_cards) * 42,
            duration=320,
            offset=8,
        )

    def refresh_theme(self):
        """主题切换：QSS 已经刷新，这里补上自绘部分的 repaint。"""
        self.hero.refresh_theme()
        for card in self.quick_cards:
            card.refresh_theme()
