# -*- coding: utf-8 -*-
"""全屏截图遮罩：取色、框选、标注、OCR、翻译、保存。

状态只有两个：
- 还没框选 —— 鼠标悬停实时取色，单击复制色值，拖动开始框选
- 已框选 —— 选区内可以画矩形/椭圆/箭头/画笔/文字，工具栏出现在选区旁边

Esc 任何时候退出。热键唤起时主窗口会先藏起来再截屏，避免把自己拍进去。
"""

import math
import os

from PyQt5.QtCore import QPoint, QRect, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QRegion,
    QPixmap,
)
from PyQt5.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import app_theme
from tools import screenshot_core as core
from tools import translate_core

TOOLS = [
    ("rect", "矩形"),
    ("ellipse", "椭圆"),
    ("arrow", "箭头"),
    ("pen", "画笔"),
    ("text", "文字"),
]

_active_overlay = None

_BADGE_FONT = QFont()


class _OcrWorker(QThread):
    done = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, image, parent=None):
        super().__init__(parent)
        self.image = image

    def run(self):
        try:
            self.done.emit(core.ocr_image(self.image))
        except core.OcrError as error:
            self.failed.emit(str(error))
        except Exception as error:              # 线程里没人接异常
            self.failed.emit("识别失败：%s" % error)


class _TranslateWorker(QThread):
    done = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, text, src, dst, parent=None):
        super().__init__(parent)
        self.text = text
        self.src = src
        self.dst = dst

    def run(self):
        try:
            result = translate_core.translate(self.text, self.src, self.dst)
            self.done.emit(result["text"])
        except Exception as error:
            self.failed.emit(str(error))


class TextDialog(QDialog):
    """OCR 结果：可编辑文字 + 复制 + 翻译。"""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setWindowTitle("识别结果")
        self.resize(560, 420)
        self.worker = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)

        self.edit = QPlainTextEdit(text)
        layout.addWidget(self.edit, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.translate_button = QPushButton("翻译")
        self.translate_button.setProperty("variant", "primary")
        self.translate_button.clicked.connect(self.translate_text)
        row.addWidget(self.translate_button)

        self.swap_button = QPushButton("中→英 / 英→中")
        self.swap_button.clicked.connect(self.toggle_direction)
        row.addWidget(self.swap_button)

        row.addStretch(1)
        copy_button = QPushButton("复制")
        copy_button.clicked.connect(self.copy_text)
        row.addWidget(copy_button)

        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        row.addWidget(close_button)
        layout.addLayout(row)

        self.status = QLabel("")
        self.status.setObjectName("Hint")
        layout.addWidget(self.status)

        self.direction = "auto"
        self.original = text

    def toggle_direction(self):
        self.direction = "en" if self.direction == "auto" else "auto"
        self.status.setText("翻译方向：" + ("自动" if self.direction == "auto" else "指定"))

    def copy_text(self):
        text = self.edit.toPlainText()
        if text.strip():
            QApplication.clipboard().setText(text)
            self.status.setText("✓ 已复制")

    def translate_text(self):
        text = self.edit.toPlainText().strip()
        if not text:
            self.status.setText("没有可翻译的内容")
            return
        if self.worker is not None:
            return
        self.translate_button.setEnabled(False)
        self.status.setText("翻译中…")

        src = self.direction
        dst = "" if src == "auto" else ("en" if src != "en" else "zh-CHS")
        self.worker = _TranslateWorker(text, src, dst, self)
        self.worker.done.connect(self._on_translated)
        self.worker.failed.connect(self._on_translate_failed)
        self.worker.finished.connect(self._clear_worker)
        self.worker.start()

    def _clear_worker(self):
        self.worker = None
        self.translate_button.setEnabled(True)

    def _on_translated(self, text):
        self.edit.setPlainText(text)
        self.status.setText("✓ 已翻译（原文保留在撤销里）")
        self.translate_button.setEnabled(True)

    def _on_translate_failed(self, message):
        self.status.setText("✗ " + message)
        self.translate_button.setEnabled(True)

    def closeEvent(self, event):
        if self.worker is not None:
            self.worker.wait(13000)
        super().closeEvent(event)


class CaptureOverlay(QWidget):
    """全屏截图遮罩。"""

    finished = pyqtSignal()

    HANDLE = 8

    def __init__(self, settings, palette, on_close=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.palette_store = palette
        self.on_close = on_close

        self.image, self.virtual_rect = core.grab_virtual_desktop()
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setGeometry(self.virtual_rect)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)

        self.selection = QRect()
        self.dragging = False
        self.drag_origin = QPoint()
        self.hover_pos = QPoint()
        self.hover_color = QColor()

        self.tool = None
        self.pen_color = QColor(self.settings.get("pen_color"))
        self.pen_width = int(self.settings.get("pen_width"))
        self.text_color = QColor(self.settings.get("text_color"))
        self.text_size = int(self.settings.get("text_size"))

        self.edit_image = None          # 选区大小的透明标注层
        self.undo_stack = []
        self.current_shape = None       # (tool, start, end, points)
        self.ocr_worker = None

        self.toolbar = None
        self._build_hint()

    # ---------------- 界面 ----------------
    def _build_hint(self):
        self.hint = QLabel(self)
        self.hint.setObjectName("CaptureHint")
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.hint.setText(
            "拖动框选 · 单击复制 HEX · 右键复制 HEX+RGB 并退出 · Esc 退出"
        )
        self.hint.adjustSize()

    def _build_toolbar(self):
        if self.toolbar is not None:
            return
        bar = QFrame(self)
        bar.setObjectName("CaptureToolbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        self.tool_buttons = {}
        for name, label in TOOLS:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setObjectName("CaptureTool")
            button.clicked.connect(lambda _checked, n=name: self.set_tool(n))
            layout.addWidget(button)
            self.tool_buttons[name] = button

        self.color_button = QPushButton("颜色")
        self.color_button.setObjectName("CaptureTool")
        self.color_button.clicked.connect(self.pick_color)
        layout.addWidget(self.color_button)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(8, 96)
        self.size_spin.setValue(self.text_size)
        self.size_spin.setToolTip("文字字号 / 画笔粗细")
        self.size_spin.setFixedWidth(58)
        self.size_spin.valueChanged.connect(self._on_size_changed)
        layout.addWidget(self.size_spin)

        undo_button = QPushButton("撤销")
        undo_button.setObjectName("CaptureTool")
        undo_button.clicked.connect(self.undo)
        layout.addWidget(undo_button)

        ocr_button = QPushButton("识图")
        ocr_button.setObjectName("CaptureTool")
        ocr_button.setToolTip("识别选区文字（OCR）")
        ocr_button.clicked.connect(self.run_ocr)
        layout.addWidget(ocr_button)

        translate_button = QPushButton("翻译")
        translate_button.setObjectName("CaptureTool")
        translate_button.setToolTip("识别文字并翻译")
        translate_button.clicked.connect(self.run_ocr_and_translate)
        layout.addWidget(translate_button)

        save_button = QPushButton("保存")
        save_button.setObjectName("CaptureTool")
        save_button.setProperty("accent", True)
        save_button.clicked.connect(self.save_to_file)
        layout.addWidget(save_button)

        copy_button = QPushButton("复制")
        copy_button.setObjectName("CaptureTool")
        copy_button.clicked.connect(self.copy_to_clipboard)
        layout.addWidget(copy_button)

        close_button = QPushButton("关闭")
        close_button.setObjectName("CaptureTool")
        close_button.clicked.connect(self.finish_discard)
        layout.addWidget(close_button)

        bar.adjustSize()
        self.toolbar = bar
        self._style_toolbar()

    def _style_toolbar(self):
        if self.toolbar is None:
            return
        self.toolbar.setStyleSheet(
            "QFrame#CaptureToolbar {"
            "  background: rgba(28, 32, 40, 235);"
            "  border: 1px solid rgba(255,255,255,40);"
            "  border-radius: 8px;"
            "}"
            "QPushButton#CaptureTool {"
            "  background: transparent; border: none; color: #E7EAF0;"
            "  padding: 5px 9px; border-radius: 5px;"
            "}"
            "QPushButton#CaptureTool:hover { background: rgba(255,255,255,28); }"
            "QPushButton#CaptureTool:checked { background: #2563EB; color: #FFFFFF; }"
            "QPushButton#CaptureTool[accent=\"true\"] { background: #2563EB; color: #FFFFFF; }"
            "QSpinBox { background: rgba(255,255,255,18); border: 1px solid rgba(255,255,255,40);"
            "  border-radius: 5px; color: #E7EAF0; padding: 2px 4px; }"
        )
        self.hint.setStyleSheet(
            "QLabel#CaptureHint {"
            "  background: rgba(28, 32, 40, 235); color: #E7EAF0;"
            "  border-radius: 6px; padding: 6px 10px; font-size: 10pt;"
            "}"
        )

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawImage(self.rect(), self.image)

        if self.selection.isValid() and not self.selection.isEmpty():
            painter.save()
            painter.setClipRegion(
                QRegion(self.rect()).subtracted(QRegion(self.selection))
            )
            painter.fillRect(self.rect(), QColor(0, 0, 0, 120))
            painter.restore()

            # 标注只能落在选区内：鼠标拖出边界时不该画到外面去
            painter.save()
            painter.setClipRect(self.selection)
            if self.edit_image is not None:
                painter.drawImage(self.selection.topLeft(), self.edit_image)
            self._paint_current_shape(painter)
            painter.restore()

            pen = QPen(QColor(app_theme.COLOR_ACCENT), 1)
            painter.setPen(pen)
            painter.drawRect(self.selection)

            self._paint_size_badge(painter)
        else:
            painter.fillRect(self.rect(), QColor(0, 0, 0, 60))
            if self.dragging and self.selection.isValid():
                painter.setPen(QPen(QColor(app_theme.COLOR_ACCENT), 1))
                painter.drawRect(self.selection)
                self._paint_size_badge(painter)

        if not self.selection.isValid() and self.hover_pos:
            self._paint_color_panel(painter)

    def _paint_current_shape(self, painter):
        if not self.current_shape:
            return
        tool, start, end, points = self.current_shape
        origin = self.selection.topLeft()
        pen = QPen(self.pen_color, self.pen_width, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(pen)
        if tool == "rect":
            painter.drawRect(QRect(start, end).normalized().translated(origin))
        elif tool == "ellipse":
            painter.drawEllipse(QRect(start, end).normalized().translated(origin))
        elif tool == "arrow":
            draw_arrow(painter, start + origin, end + origin, self.pen_width)
        elif tool == "pen" and len(points) > 1:
            for a, b in zip(points, points[1:]):
                painter.drawLine(a + origin, b + origin)

    def _paint_size_badge(self, painter):
        rect = self.selection
        text = "%d × %d" % (rect.width(), rect.height())
        painter.setFont(_BADGE_FONT)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 14
        height = metrics.height() + 8
        x = rect.left()
        y = rect.top() - height - 4
        if y < 0:
            y = rect.top() + 6
        painter.fillRect(QRect(x, y, width, height), QColor(28, 32, 40, 235))
        painter.setPen(QColor("#E7EAF0"))
        painter.drawText(QRect(x, y, width, height), Qt.AlignCenter, text)

    def _paint_color_panel(self, painter):
        color = self.hover_color
        info = core.describe_color(color)
        lines = [info["hex"], info["rgb"], info["hsl"]]
        metrics = painter.fontMetrics()
        text_width = max(metrics.horizontalAdvance(line) for line in lines)
        width = text_width + 74
        height = metrics.height() * 3 + 16

        x = self.hover_pos.x() + 18
        y = self.hover_pos.y() + 18
        if x + width > self.width():
            x = self.hover_pos.x() - width - 18
        if y + height > self.height():
            y = self.hover_pos.y() - height - 18

        panel = QRect(x, y, width, height)
        painter.fillRect(panel, QColor(28, 32, 40, 245))
        painter.setPen(QPen(QColor(255, 255, 255, 50), 1))
        painter.drawRect(panel)

        swatch = QRect(x + 8, y + 8, 44, height - 16)
        painter.fillRect(swatch, color)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
        painter.drawRect(swatch)

        painter.setPen(QColor("#E7EAF0"))
        for index, line in enumerate(lines):
            painter.drawText(
                QPoint(x + 60, y + 10 + metrics.ascent() + index * metrics.height()),
                line,
            )

    # ---------------- 鼠标 ----------------
    def _selection_at(self, position):
        return self.selection.isValid() and self.selection.contains(position)

    def mouseMoveEvent(self, event):
        position = event.pos()
        self.hover_pos = position
        if (not self.selection.isValid()
                and 0 <= position.x() < self.image.width()
                and 0 <= position.y() < self.image.height()):
            self.hover_color = self.image.pixelColor(position)

        if self.dragging:
            self.selection = QRect(self.drag_origin, position).normalized()
            self._place_toolbar()
            self.update()
            return

        if self._selection_at(position) and self.current_shape is not None:
            self._update_shape(position)
            self._repaint_selection()
            return

        if not self.selection.isValid():
            # 取色面板跟着鼠标走；已框选时鼠标移动不改变任何画面，不用重绘
            self.update()

    def _reset_selection(self):
        """丢掉当前选区，回到取色状态。"""
        if not self.selection.isValid():
            return
        self.selection = QRect()
        self.current_shape = None
        self.edit_image = None
        self.undo_stack = []
        if self.toolbar is not None:
            self.toolbar.setVisible(False)
        self.hint.setText("拖动框选 · 单击复制 HEX · 右键复制 HEX+RGB 并退出 · Esc 退出")
        self.hint.adjustSize()
        self.hint.setVisible(True)
        self.hint.move(20, self.height() - self.hint.height() - 20)
        self.setCursor(Qt.CrossCursor)
        self.update()

    def _repaint_selection(self):
        """只刷选区附近。

        鼠标拖动时每帧重绘整块虚拟桌面（双屏 4K 就是 800 万像素）会明显掉帧，
        用户看到的就是"不跟手"。形状都落在选区内，加上尺寸标签的余量就够。
        """
        if self.selection.isValid():
            self.update(self.selection.adjusted(-48, -48, 48, 48))
        else:
            self.update()

    def _update_shape(self, position):
        """把当前形状的终点挪到鼠标位置。

        一律存**选区内的局部坐标**：绘制时会再加上选区原点。这里若混进窗口
        坐标，终点就会多偏一个选区原点，画出来就"不跟手"，箭头能飞出选区。
        """
        if self.current_shape is None:
            return
        tool, start, end, points = self.current_shape
        local = position - self.selection.topLeft()
        if tool == "pen":
            self._extend_pen(points, local)
        self.current_shape = (tool, start, local, points)

    def mousePressEvent(self, event):
        position = event.pos()
        # 遮罩刚出现、或右键重选后鼠标没有移动过时，hover_color 还是空的/旧的；
        # 取色前先按当前点击位置重新采样一次。
        if (0 <= position.x() < self.image.width()
                and 0 <= position.y() < self.image.height()):
            self.hover_color = self.image.pixelColor(position)
            self.hover_pos = position
        if event.button() == Qt.RightButton:
            # 没框选时右键 = 「取完色就走」：复制 HEX + RGB 并关掉遮罩。
            # 已经框选了就还是重选，不然标注到一半右键退出太容易误触。
            if self.selection.isValid():
                self._reset_selection()
            else:
                self._copy_color_and_exit()
            return
        if event.button() != Qt.LeftButton:
            return

        if self.selection.isValid() and self.selection.contains(position):
            if self.tool is None:
                return
            if self.tool == "text":
                self._place_text(position)
                return
            self._push_undo()
            local = position - self.selection.topLeft()
            self.current_shape = (self.tool, local, local, [local])
            self.update()
            return

        self.dragging = True
        self.drag_origin = position
        self.selection = QRect(position, position)
        self.mouse_press_pos = position
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        position = event.pos()

        if self.current_shape is not None:
            # 松开的位置才是真正的终点：拖得快时最后一次 move 可能落在半路，
            # 不用松开位置补一刀，画出来的线会短一截
            if self._selection_at(position):
                self._update_shape(position)
            self._commit_shape()
            return

        if self.dragging:
            self.dragging = False
            rect = self.selection.normalized()
            moved = (position - self.mouse_press_pos).manhattanLength()
            if moved < 5 or rect.width() < 3 or rect.height() < 3:
                # 当成单击：复制鼠标底下那个颜色
                self.selection = QRect()
                self._copy_hover_color()
                self.update()
                return
            self.selection = rect.intersected(self.rect())
            self._start_editing()
            self.update()

    # ---------------- 标注 ----------------
    def set_tool(self, name):
        self.tool = None if self.tool == name else name
        for key, button in self.tool_buttons.items():
            button.setChecked(key == self.tool)
        self.setCursor(Qt.CrossCursor if self.tool else Qt.ArrowCursor)

    def pick_color(self):
        color = QColorDialog.getColor(
            self.pen_color if self.tool in ("pen", "arrow", "rect", "ellipse", "text")
            else QColor("#FF3B30"),
            self, "标注颜色",
        )
        if not color.isValid():
            return
        if self.tool == "text":
            self.text_color = color
            self.settings.set("text_color", color.name())
        else:
            self.pen_color = color
            self.settings.set("pen_color", color.name())
        self.color_button.setStyleSheet("color:%s;" % color.name())

    def _on_size_changed(self, value):
        self.text_size = value
        self.pen_width = max(1, value // 4)
        self.settings.set("text_size", value)
        self.settings.set("pen_width", self.pen_width)

    def _push_undo(self):
        if self.edit_image is None:
            return
        self.undo_stack.append(self.edit_image.copy())
        del self.undo_stack[:-20]

    def _commit_shape(self):
        tool, start, end, points = self.current_shape
        self.current_shape = None
        if self.edit_image is None:
            return
        painter = QPainter(self.edit_image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(self.pen_color, self.pen_width, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(pen)
        if tool == "rect":
            painter.drawRect(QRect(start, end).normalized())
        elif tool == "ellipse":
            painter.drawEllipse(QRect(start, end).normalized())
        elif tool == "arrow":
            draw_arrow(painter, start, end, self.pen_width)
        elif tool == "pen":
            for a, b in zip(points, points[1:]):
                painter.drawLine(a, b)
        painter.end()
        self._repaint_selection()

    def undo(self):
        if not self.undo_stack:
            return
        self.edit_image = self.undo_stack.pop()
        self.update()

    @staticmethod
    def _extend_pen(points, local):
        """画笔补点：鼠标扫得快时事件是稀疏的，直接连点会画成断续的折线。"""
        if not points:
            points.append(local)
            return
        last = points[-1]
        span = max(abs(local.x() - last.x()), abs(local.y() - last.y()))
        steps = max(1, span // 4)
        for index in range(1, steps):
            points.append(QPoint(
                last.x() + (local.x() - last.x()) * index // steps,
                last.y() + (local.y() - last.y()) * index // steps,
            ))
        points.append(local)

    def _ask_text(self, position=None):
        """自建输入框，不用 QInputDialog。

        QInputDialog 会套用全局样式表，在遮罩这种深色半透明窗口上面经常变成
        黑底黑字（截图里什么都看不见）。这里把颜色写死成当前主题的配色。
        """
        dialog = QDialog(self)
        dialog.setWindowTitle("添加文字")
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowStaysOnTopHint)
        dialog.setStyleSheet(
            "QDialog { background: %s; }"
            "QLineEdit {"
            "  background: %s; color: %s; border: 1px solid %s;"
            "  border-radius: 4px; padding: 6px 8px; font-size: 11pt;"
            "}"
            "QPushButton {"
            "  background: %s; color: %s; border: 1px solid %s;"
            "  border-radius: 4px; padding: 5px 16px;"
            "}"
            "QPushButton:hover { background: %s; }"
            % (app_theme.COLOR_PANEL,
               app_theme.COLOR_WINDOW, app_theme.COLOR_TEXT, app_theme.COLOR_BORDER,
               app_theme.COLOR_WINDOW, app_theme.COLOR_TEXT, app_theme.COLOR_BORDER,
               app_theme.COLOR_PANEL_HOVER)
        )

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)

        edit = QLineEdit()
        edit.setPlaceholderText("输入要添加的文字")
        edit.setMinimumWidth(320)
        edit.returnPressed.connect(dialog.accept)
        layout.addWidget(edit)

        row = QHBoxLayout()
        row.addStretch(1)
        ok_button = QPushButton("确定")
        ok_button.setDefault(True)
        ok_button.clicked.connect(dialog.accept)
        row.addWidget(ok_button)
        cancel_button = QPushButton("取消")
        cancel_button.clicked.connect(dialog.reject)
        row.addWidget(cancel_button)
        layout.addLayout(row)

        # 弹在鼠标旁边。不指定的话 Qt 会把对话框居中到 parent —— 而遮罩是整个
        # 虚拟桌面（双屏就有 3840 宽），"居中"等于跑到两块屏的交界处去了，
        # 用户看起来就是"点右边、框跑到左边"。
        dialog.adjustSize()
        anchor = self.mapToGlobal(position if position is not None
                                  else self.selection.center())
        screen = (QGuiApplication.screenAt(anchor)
                  or QGuiApplication.primaryScreen())
        area = screen.availableGeometry()
        x = anchor.x() - 40
        y = anchor.y() + 24
        x = max(area.left() + 4, min(x, area.right() - dialog.width() - 4))
        y = max(area.top() + 4, min(y, area.bottom() - dialog.height() - 4))
        dialog.move(x, y)

        QTimer.singleShot(0, edit.setFocus)
        accepted = dialog.exec_() == QDialog.Accepted
        # 模态框关掉后焦点常常回不到遮罩，Esc / Ctrl+S 就全失效了
        self.activateWindow()
        self.setFocus()
        return edit.text().strip() if accepted else ""

    def _place_text(self, position):
        """文字工具：点哪写哪。字号和颜色取工具栏当前的设置。"""
        text = self._ask_text(position)
        if not text or self.edit_image is None:
            return
        self._push_undo()
        local = position - self.selection.topLeft()
        painter = QPainter(self.edit_image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        font = QFont()
        font.setPointSize(self.text_size)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        bounds = metrics.boundingRect(text)
        # 深色衬底：截图底色是浅色时白字也能看清
        back = QRect(local.x() - 4, local.y() - 4,
                     bounds.width() + 8, bounds.height() + 8)
        painter.fillRect(back, QColor(0, 0, 0, 110))
        painter.setPen(self.text_color)
        painter.drawText(QPoint(local.x(), local.y() + metrics.ascent()), text)
        painter.end()
        self.update()

    # ---------------- 选区 ----------------
    def _start_editing(self):
        self.edit_image = QImage(self.selection.size(), QImage.Format_ARGB32)
        self.edit_image.fill(Qt.transparent)
        self.undo_stack = []
        self._build_toolbar()
        self.toolbar.setVisible(True)
        self.hint.setVisible(False)
        self._place_toolbar()
        self.setCursor(Qt.ArrowCursor)

    def _place_toolbar(self):
        if self.toolbar is None:
            return
        bar = self.toolbar
        bar.adjustSize()
        size = bar.sizeHint()
        rect = self.selection
        x = rect.left()
        y = rect.bottom() + 10
        if y + size.height() > self.height():
            y = rect.top() - size.height() - 10
        if y < 0:
            y = rect.bottom() - size.height() - 10
        x = max(0, min(x, self.width() - size.width()))
        bar.move(x, max(0, y))

    def _copy_color_and_exit(self):
        """右键取色：把 `#RRGGBB (r,g,b)` 放进剪贴板，然后直接关掉截图。"""
        color = self.hover_color
        if not color.isValid():
            self.finish_discard()
            return
        hex_color = core.rgb_to_hex((color.red(), color.green(), color.blue()))
        payload = "%s (%d,%d,%d)" % (
            hex_color, color.red(), color.green(), color.blue())
        QApplication.clipboard().setText(payload)
        self.palette_store.add(hex_color)
        self._close_overlay()
        self._notify("已复制 %s" % payload)

    def _copy_hover_color(self):
        color = self.hover_color
        if not color.isValid():
            return
        info = core.describe_color(color)
        QApplication.clipboard().setText(info["hex"])
        self.palette_store.add(info["hex"])
        self._flash_hint("已复制 %s（同时记入取色板）" % info["hex"])

    def _flash_hint(self, text):
        self.hint.setText(text)
        self.hint.adjustSize()
        self.hint.setVisible(True)
        self.hint.move(20, self.height() - self.hint.height() - 20)
        QTimer.singleShot(1400, self.hint.hide)

    # ---------------- 结果 ----------------
    def result_image(self):
        """选区 + 标注合成后的图。"""
        if not self.selection.isValid():
            return None
        crop = self.image.copy(self.selection)
        if self.edit_image is not None:
            painter = QPainter(crop)
            painter.drawImage(0, 0, self.edit_image)
            painter.end()
        return crop

    def save_to_file(self):
        image = self.result_image()
        if image is None:
            return
        directory = core.default_save_dir()
        os_path = None
        path, _ = QFileDialog.getSaveFileName(
            self, "保存截图", os.path.join(directory, core.suggest_filename()),
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg)",
        )
        if not path:
            return
        try:
            core.save_image(image, path)
        except OSError as error:
            QMessageBox.warning(self, "保存失败", str(error))
            return
        self._close_overlay()
        self._notify("截图已保存：%s" % path)

    def copy_to_clipboard(self):
        image = self.result_image()
        if image is None:
            return
        QApplication.clipboard().setPixmap(QPixmap.fromImage(image))
        self._close_overlay()
        self._notify("截图已复制到剪贴板")

    def finish_discard(self):
        self._close_overlay()
        self._notify("已取消截图")

    def _handle_default_action(self):
        action = self.settings.get("default_action")
        if action == "copy":
            self.copy_to_clipboard()
            return
        if action == "save":
            image = self.result_image()
            if image is None:
                return
            path = os.path.join(core.default_save_dir(), core.suggest_filename())
            try:
                core.save_image(image, path)
            except OSError as error:
                QMessageBox.warning(self, "保存失败", str(error))
                return
            self._close_overlay()
            self._notify("截图已保存：%s" % path)
            return
        if action == "discard":
            self.finish_discard()
            return
        self._ask_action()

    def _ask_action(self):
        box = QMessageBox(self)
        box.setWindowTitle("截图完成")
        box.setText("要怎么处理这张截图？")
        save_button = box.addButton("保存到本地", QMessageBox.AcceptRole)
        copy_button = box.addButton("复制到剪贴板", QMessageBox.ActionRole)
        discard_button = box.addButton("丢弃", QMessageBox.RejectRole)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is save_button:
            self.save_to_file()
        elif clicked is copy_button:
            self.copy_to_clipboard()
        else:
            self.finish_discard()

    def _close_overlay(self):
        self.close()

    def _notify(self, message):
        if callable(self.on_close):
            try:
                self.on_close(message)
            except Exception:
                pass

    # ---------------- OCR ----------------
    def _cropped_image(self):
        if self.edit_image is None or not self.selection.isValid():
            return None
        return self.image.copy(self.selection)

    def run_ocr(self):
        image = self._cropped_image()
        if image is None:
            return
        self._start_ocr(image, translate=False)

    def run_ocr_and_translate(self):
        image = self._cropped_image()
        if image is None:
            return
        self._start_ocr(image, translate=True)

    def _start_ocr(self, image, translate):
        if self.ocr_worker is not None and self.ocr_worker.isRunning():
            self._flash_hint("上一次识别还没完成，请稍候…")
            return
        self.hint.setText("识别中…")
        self.hint.setVisible(True)
        self.hint.move(20, self.height() - self.hint.height() - 20)
        self.ocr_worker = _OcrWorker(image, self)
        self.ocr_worker.done.connect(
            lambda lines: self._on_ocr_done(lines, translate)
        )
        self.ocr_worker.failed.connect(self._on_ocr_failed)
        self.ocr_worker.finished.connect(self._on_ocr_worker_finished)
        self.ocr_worker.start()

    def _on_ocr_worker_finished(self):
        self.ocr_worker = None

    def _on_ocr_done(self, lines, translate):
        self.hint.hide()
        text = "\n".join(lines)
        if not text.strip():
            self._flash_hint("没有识别到文字")
            return
        dialog = TextDialog(text, self)
        if translate:
            dialog.translate_text()
        dialog.exec_()

    def _on_ocr_failed(self, message):
        self.hint.hide()
        QMessageBox.warning(self, "识别失败", message)

    # ---------------- 事件 ----------------
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            # Esc 一律退出。以前是「有选区先清选区、再按一次才退出」，
            # 结果点完文字框之后用户按 Esc 只看到选区没了，以为整个界面卡死。
            # 想重新框选用右键，别拿 Esc 兼任两件事。
            self.finish_discard()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.selection.isValid():
            self._handle_default_action()
            return
        if event.matches(QKeySequence.Copy) and self.selection.isValid():
            self.copy_to_clipboard()
            return
        if event.matches(QKeySequence.Save) and self.selection.isValid():
            self.save_to_file()
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self.activateWindow()
        self.setFocus()
        if self.selection.isValid():
            self._place_toolbar()
        else:
            self.hint.adjustSize()
            self.hint.move(20, self.height() - self.hint.height() - 20)

    def closeEvent(self, event):
        if self.ocr_worker is not None and self.ocr_worker.isRunning():
            self.ocr_worker.wait(10000)
        global _active_overlay
        if _active_overlay is self:
            _active_overlay = None
        self.finished.emit()
        super().closeEvent(event)


def draw_arrow(painter, start, end, width):
    """线 + 两侧箭头。"""
    painter.drawLine(start, end)
    angle = math.atan2(end.y() - start.y(), end.x() - start.x())
    head = max(10, width * 4)
    for delta in (math.pi / 7, -math.pi / 7):
        tip = QPoint(
            int(end.x() - head * math.cos(angle + delta)),
            int(end.y() - head * math.sin(angle + delta)),
        )
        painter.drawLine(end, tip)


def start_capture(settings=None, palette=None, on_close=None, hide_widget=None):
    """打开截图遮罩。重复调用只把已有遮罩提到前面。

    hide_widget 是主窗口：先藏起来再截屏，否则截出来会带着自己。
    """
    global _active_overlay
    if _active_overlay is not None:
        _active_overlay.raise_()
        _active_overlay.activateWindow()
        return _active_overlay

    settings = settings or core.CaptureSettings()
    palette = palette or core.PaletteStore()

    def show_overlay():
        global _active_overlay
        overlay = CaptureOverlay(settings, palette, on_close=on_close)
        _active_overlay = overlay
        overlay.show()

    if hide_widget is not None and hide_widget.isVisible():
        hide_widget.hide()
        # 等窗口动画/重绘真正完成再截，不然会拍到半透明的窗口残影
        QTimer.singleShot(220, show_overlay)
        return None

    show_overlay()
    return _active_overlay
