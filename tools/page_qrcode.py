# -*- coding: utf-8 -*-
"""二维码工具：左边生成、右边识别。

生成的内容直接画在界面上，可以存盘或复制到剪贴板；
识别支持选文件、粘贴、以及从剪贴板取图（截图后直接过来就能读）。
"""

import os

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import now_text
from tools import qrcode_core as qc
from tools.panel_base import CodeEdit, make_badge, refresh_badge
from widgets import Card, PageHeader

# 二维码预览区是白底（浅色底才好扫），占位文字要用深色
QR_PREVIEW_HINT = "#6b7280"

# 生成区下方常驻的快捷内容
PRESETS = [
    ("纯文本", "你好，这是一段测试文本"),
    ("网址", "https://spidertools.cn/#/"),
    ("WiFi", "WIFI:S:MyNetwork;T:WPA;P:password123;;"),
    ("名片", "BEGIN:VCARD\nVERSION:3.0\nN:张三\nTEL:13800138000\nEND:VCARD"),
]


class QrcodePage(QWidget):
    """二维码生成与识别页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pixmap = None
        self.last_text = ""
        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(220)   # 输入时别每敲一个字就重绘
        self.render_timer.timeout.connect(self.generate)

        self._build_ui()
        self.set_text(PRESETS[1][1])

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "二维码工具",
            "左侧输入内容即时生成，右侧可识别图片里的二维码；短内容会自动用更小巧的 Micro QR",
            self,
        )
        header.add_button("从剪贴板识别", self.decode_clipboard, "primary")
        layout.addWidget(header)

        panes = QHBoxLayout()
        panes.setSpacing(14)
        panes.addWidget(self._build_generate(), 1)
        panes.addWidget(self._build_decode(), 1)
        layout.addLayout(panes, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_generate(self):
        card = Card(self, padding=14, spacing=10)

        title = QLabel("生成二维码")
        title.setObjectName("SectionTitle")
        card.body.addWidget(title)

        self.input_edit = CodeEdit("在此输入文本、网址或 WiFi 配置…")
        self.input_edit.setFixedHeight(120)
        self.input_edit.textChanged.connect(self.on_text_changed)
        card.body.addWidget(self.input_edit)

        presets = QHBoxLayout()
        presets.setSpacing(6)
        for name, content in PRESETS:
            button = QPushButton(name)
            button.setObjectName("Chip")
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _=False, c=content: self.set_text(c))
            presets.addWidget(button)
        presets.addStretch(1)
        card.body.addLayout(presets)

        options = QHBoxLayout()
        options.setSpacing(8)
        options.addWidget(self._field("容错"))
        self.ec_combo = QComboBox()
        self.ec_combo.addItems(qc.EC_LEVELS)
        self.ec_combo.setCurrentIndex(1)
        self.ec_combo.setFixedWidth(120)
        self.ec_combo.currentIndexChanged.connect(self.generate)
        options.addWidget(self.ec_combo)

        options.addWidget(self._field("尺寸"))
        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(2, 20)
        self.scale_spin.setValue(app_config.QRCODE_SCALE)
        self.scale_spin.setFixedWidth(70)
        self.scale_spin.valueChanged.connect(self.generate)
        options.addWidget(self.scale_spin)

        options.addWidget(self._field("边框"))
        self.border_spin = QSpinBox()
        self.border_spin.setRange(0, 8)
        self.border_spin.setValue(app_config.QRCODE_BORDER)
        self.border_spin.setFixedWidth(60)
        self.border_spin.valueChanged.connect(self.generate)
        options.addWidget(self.border_spin)
        options.addStretch(1)
        card.body.addLayout(options)

        # 预览区。底色是白的（二维码必须放在浅色底上才好扫），
        # 所以占位文字要用深色，不能用主题里给深底准备的亮色。
        # 这条样式里的颜色是拼死的字符串，切主题不会自己更新，
        # 所以由 refresh_theme 重新拼一遍。
        self.preview = QLabel("输入内容后这里显示二维码")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(240)
        self.refresh_theme()
        card.body.addWidget(self.preview, 1)

        self.info_badge = make_badge("—")
        info_row = QHBoxLayout()
        info_row.addWidget(self.info_badge)
        info_row.addStretch(1)

        self.save_button = QPushButton("保存图片")
        self.save_button.clicked.connect(self.save_image)
        self.save_button.setEnabled(False)
        info_row.addWidget(self.save_button)

        self.copy_button = QPushButton("复制图片")
        self.copy_button.clicked.connect(self.copy_image)
        self.copy_button.setEnabled(False)
        info_row.addWidget(self.copy_button)
        card.body.addLayout(info_row)
        return card

    def _build_decode(self):
        card = Card(self, padding=14, spacing=10)

        top = QHBoxLayout()
        title = QLabel("识别二维码")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.decode_badge = make_badge("等待图片")
        top.addWidget(self.decode_badge)
        card.body.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(8)

        pick = QPushButton("选择图片")
        pick.clicked.connect(self.pick_image)
        row.addWidget(pick)

        paste = QPushButton("粘贴图片")
        paste.setToolTip("从剪贴板读取图片并识别（截图后可直接用）")
        paste.clicked.connect(self.decode_clipboard)
        row.addWidget(paste)

        clear = QPushButton("清空")
        clear.clicked.connect(self.clear_result)
        row.addWidget(clear)
        row.addStretch(1)
        card.body.addLayout(row)

        self.image_preview = QLabel("尚未载入图片")
        self.image_preview.setAlignment(Qt.AlignCenter)
        self.image_preview.setMinimumHeight(180)
        self.image_preview.setStyleSheet(
            f"background:{app_theme.COLOR_SIDEBAR};"
            f" border:1px solid {app_theme.COLOR_BORDER};"
            f" border-radius:10px; color:{app_theme.COLOR_TEXT_DIM};"
        )
        card.body.addWidget(self.image_preview, 1)

        result_row = QHBoxLayout()
        result_label = QLabel("识别结果")
        result_label.setObjectName("SectionTitle")
        result_row.addWidget(result_label)
        result_row.addStretch(1)
        self.type_label = QLabel("")
        self.type_label.setObjectName("Hint")
        result_row.addWidget(self.type_label)
        card.body.addLayout(result_row)

        self.result_edit = QPlainTextEdit()
        self.result_edit.setReadOnly(True)
        self.result_edit.setPlaceholderText("识别到的内容会显示在这里")
        self.result_edit.setFixedHeight(110)
        self.result_edit.setStyleSheet(
            "font-family:'Cascadia Mono',Consolas,monospace; font-size:10pt;"
        )
        card.body.addWidget(self.result_edit)

        actions = QHBoxLayout()
        self.copy_result_button = QPushButton("复制结果")
        self.copy_result_button.clicked.connect(self.copy_result)
        self.copy_result_button.setEnabled(False)
        actions.addWidget(self.copy_result_button)

        self.open_button = QPushButton("打开链接")
        self.open_button.clicked.connect(self.open_link)
        self.open_button.setEnabled(False)
        actions.addWidget(self.open_button)

        self.use_button = QPushButton("拿去生成")
        self.use_button.setToolTip("把识别结果填回左侧，用来做二次生成")
        self.use_button.clicked.connect(self.send_to_generate)
        self.use_button.setEnabled(False)
        actions.addWidget(self.use_button)
        actions.addStretch(1)
        card.body.addLayout(actions)
        return card

    def _field(self, text):
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    # ---------------- 生成 ----------------
    def set_text(self, text):
        self.input_edit.set_text(text)
        self.generate()

    def on_text_changed(self):
        """输入变化时延迟一点再重绘，避免连续敲键盘时反复生成。"""
        self.render_timer.start()

    def generate(self):
        text = self.input_edit.text()
        if not text.strip():
            self.pixmap = None
            self.preview.setPixmap(QPixmap())
            self.preview.setText("输入内容后这里显示二维码")
            refresh_badge(self.info_badge, "等待输入")
            self.save_button.setEnabled(False)
            self.copy_button.setEnabled(False)
            self.last_text = ""
            return

        try:
            image = qc.make_qrcode(
                text,
                ec_index=self.ec_combo.currentIndex(),
                scale=self.scale_spin.value(),
                border=self.border_spin.value(),
            )
            version, is_micro, modules = qc.qrcode_info(
                text, self.ec_combo.currentIndex())
        except Exception as error:
            self.pixmap = None
            self.preview.setPixmap(QPixmap())
            self.preview.setText("内容过长，无法生成二维码")
            refresh_badge(self.info_badge, "生成失败", "danger")
            self.save_button.setEnabled(False)
            self.copy_button.setEnabled(False)
            self.set_status(f"生成失败：{error}")
            return

        data = qc.image_to_bytes(image)
        pixmap = QPixmap()
        pixmap.loadFromData(data, "PNG")
        self.pixmap = pixmap
        self.last_text = text
        self.preview.setPixmap(pixmap.scaled(
            300, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation))

        kind = "Micro QR" if is_micro else "标准 QR"
        refresh_badge(
            self.info_badge,
            f"{kind} v{version} · {modules}×{modules} 模块 · {pixmap.width()}px",
            "ok",
        )
        self.save_button.setEnabled(True)
        self.copy_button.setEnabled(True)
        self.set_status(f"已生成 {kind}（{pixmap.width()}×{pixmap.height()}）· {now_text()}")

    def save_image(self):
        if self.pixmap is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存二维码", os.path.join(os.path.expanduser("~"), "qrcode.png"),
            "PNG 图片 (*.png)")
        if not path:
            return
        if self.pixmap.save(path, "PNG"):
            self.set_status(f"✓ 已保存到 {path}")
        else:
            self.set_status("保存失败，请换个位置试试")

    def copy_image(self):
        if self.pixmap is None:
            return
        QApplication.clipboard().setPixmap(self.pixmap)
        self.set_status("✓ 二维码已复制到剪贴板")

    # ---------------- 识别 ----------------
    def pick_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要识别的图片", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*)")
        if not path:
            return
        self.show_source_image(path)
        found, error = qc.decode_file(path)
        self.show_results(found, error)

    def decode_clipboard(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if mime is None or not mime.hasImage():
            self.show_results([], "剪贴板里没有图片，先截图或复制一张带二维码的图")
            return
        image = clipboard.image()
        if image.isNull():
            self.show_results([], "剪贴板图片读取失败")
            return
        # QImage -> PIL：走 PNG 字节，避免直接操作像素格式
        from PyQt5.QtCore import QBuffer

        buffer = QBuffer()
        buffer.open(QBuffer.ReadWrite)
        image.save(buffer, "PNG")
        data = bytes(buffer.data())
        buffer.close()

        self.show_image_bytes(data)
        found, error = qc.decode_bytes(data)
        self.show_results(found, error)

    def show_source_image(self, path):
        pixmap = QPixmap(path)
        if not pixmap.isNull():
            self.image_preview.setPixmap(pixmap.scaled(
                280, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.image_preview.setText("图片无法预览")

    def show_image_bytes(self, data):
        pixmap = QPixmap()
        if pixmap.loadFromData(data, "PNG"):
            self.image_preview.setPixmap(pixmap.scaled(
                280, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.image_preview.setText("图片无法预览")

    def show_results(self, found, error):
        if not found:
            refresh_badge(self.decode_badge, "未识别到", "warn")
            self.result_edit.setPlainText("")
            self.type_label.setText("")
            self.copy_result_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.use_button.setEnabled(False)
            self.set_status(error or "没有识别到二维码")
            return

        first = found[0]
        text = first["text"]
        if len(found) > 1:
            # 一图多码：全部列出来，方便逐个复制
            lines = [f"【第 {i+1} 个 · {item['format']}】\n{item['text']}"
                     for i, item in enumerate(found)]
            self.result_edit.setPlainText("\n\n".join(lines))
        else:
            self.result_edit.setPlainText(text)

        kind = qc.guess_content_type(text)
        self.type_label.setText(qc.TYPE_NAMES.get(kind, "文本"))
        refresh_badge(self.decode_badge,
                      f"识别到 {len(found)} 个 · {first['format']}", "ok")
        self.copy_result_button.setEnabled(True)
        self.open_button.setEnabled(kind == "url")
        self.use_button.setEnabled(True)
        self.set_status(f"✓ 识别成功：{text[:40]}{'…' if len(text) > 40 else ''}")

    def current_result(self):
        return self.result_edit.toPlainText().strip()

    def first_result_text(self):
        """多码结果里取第一个二维码的真实内容（不带「第 N 个」标记）。"""
        text = self.current_result()
        if not text.startswith("【第 1 个"):
            return text
        parts = text.split("\n", 1)
        if len(parts) < 2:
            return ""
        return parts[1].split("\n\n【第", 1)[0].strip()

    def copy_result(self):
        text = self.current_result()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.set_status("✓ 识别结果已复制")

    def open_link(self):
        text = self.first_result_text()
        if not text.startswith(("http://", "https://")):
            self.set_status("这条内容不是网址")
            return
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl(text))
        self.set_status("已用默认浏览器打开")

    def send_to_generate(self):
        text = self.first_result_text()
        if not text:
            return
        self.set_text(text)
        self.set_status("已填到左侧，可以直接再生成")

    def clear_result(self):
        self.result_edit.setPlainText("")
        self.image_preview.setPixmap(QPixmap())
        self.image_preview.setText("尚未载入图片")
        self.type_label.setText("")
        refresh_badge(self.decode_badge, "等待图片")
        self.copy_result_button.setEnabled(False)
        self.open_button.setEnabled(False)
        self.use_button.setEnabled(False)
        self.set_status("已清空识别区")

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def refresh_theme(self):
        """预览区是白底（扫码要浅底），但边框得跟主题 —— 浅色主题下
        如果还用深色主题那种浅灰边框，在白底上基本看不见。"""
        self.preview.setStyleSheet(
            f"background:#ffffff; border:1px solid {app_theme.COLOR_BORDER};"
            f" border-radius:10px; color:{QR_PREVIEW_HINT};"
        )

    def on_show(self):
        self.generate()
