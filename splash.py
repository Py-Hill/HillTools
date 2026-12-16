# -*- coding: utf-8 -*-
"""启动画面：圆环转圈 + 进度文字。

初始化放在主线程里分批做，每批之间把控制权还给事件循环，
这样圆环才会真的转起来，而不是整个界面卡住。
"""

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import QApplication, QWidget

import app_config
import app_theme

SPLASH_WIDTH = 420
SPLASH_HEIGHT = 240
RING_DIAMETER = 76
RING_WIDTH = 6
TICK_MS = 30       # 圆环刷新间隔
TICK_STEP = 14     # 每次转过的角度


class SplashWindow(QWidget):
    """启动界面：图标 + 标题 + 旋转圆环 + 当前初始化项。"""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.SplashScreen)
        self.setFixedSize(SPLASH_WIDTH, SPLASH_HEIGHT)
        self.setWindowTitle(app_config.APP_NAME)

        self.angle = 0
        self.percent = 0
        self.message = "正在初始化…"
        self.detail = ""

        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.advance)
        self.center_on_screen()

    def center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        rect = screen.availableGeometry()
        self.move(rect.center().x() - self.width() // 2,
                  rect.center().y() - self.height() // 2)

    # ---------------- 动画 ----------------
    def start_ring(self):
        self.timer.start()

    def stop_ring(self):
        self.timer.stop()

    def advance(self):
        self.angle = (self.angle + TICK_STEP) % 360
        self.update()

    def set_progress(self, percent, message=None, detail=None):
        self.percent = max(0, min(100, percent))
        if message is not None:
            self.message = message
        if detail is not None:
            self.detail = detail
        self.update()

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # 圆角面板
        painter.setPen(QPen(QColor(app_theme.COLOR_BORDER), 1))
        painter.setBrush(QColor(app_theme.COLOR_PANEL))
        painter.drawRoundedRect(1, 1, self.width() - 2, self.height() - 2, 14, 14)

        # 应用图标
        icon = app_theme.make_app_icon(52)
        icon.paint(painter, 26, 26, 52, 52)

        # 标题
        title_font = QFont(app_theme.FONT_FAMILY)
        title_font.setPointSize(17)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor(app_theme.COLOR_TEXT))
        painter.drawText(94, 50, app_config.APP_NAME)

        # 副标题
        small_font = QFont(app_theme.FONT_FAMILY)
        small_font.setPointSize(9)
        painter.setFont(small_font)
        painter.setPen(QColor(app_theme.COLOR_TEXT_FAINT))
        painter.drawText(96, 70, app_config.APP_SLOGAN)

        # 旋转圆环
        left = (self.width() - RING_DIAMETER) // 2
        top = 96
        track = QPen(QColor(app_theme.COLOR_BORDER), RING_WIDTH)
        track.setCapStyle(Qt.RoundCap)
        painter.setPen(track)
        painter.drawArc(left, top, RING_DIAMETER, RING_DIAMETER, 0, 360 * 16)

        # 高亮弧：跨度随进度略增，转动表示仍在工作
        span = 80 + int(self.percent * 1.1)
        pen = QPen(QColor(app_theme.COLOR_ACCENT), RING_WIDTH)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawArc(left, top, RING_DIAMETER, RING_DIAMETER,
                        -self.angle * 16, -min(span, 300) * 16)

        # 当前初始化项
        msg_font = QFont(app_theme.FONT_FAMILY)
        msg_font.setPointSize(10)
        painter.setFont(msg_font)
        painter.setPen(QColor(app_theme.COLOR_TEXT_DIM))
        painter.drawText(0, top + RING_DIAMETER + 14,
                         self.width(), 20, Qt.AlignCenter, self.message)

        # 百分比
        if self.detail:
            painter.setFont(small_font)
            painter.setPen(QColor(app_theme.COLOR_TEXT_FAINT))
            painter.drawText(0, self.height() - 26,
                             self.width(), 18, Qt.AlignCenter, self.detail)

        painter.end()
