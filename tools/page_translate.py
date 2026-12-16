# -*- coding: utf-8 -*-
"""快速翻译：左边输入、右边译文，下面挂有道词典结果。

输入停 0.7 秒自动翻，Ctrl+Enter 立刻翻。翻译放在后台线程 ——
有道偶尔要一两秒，放主线程会把整个窗口冻住。

词典只在输入是单个词（没有空格、不超过 40 字）时才查：长句查词典没有结果，
白多一次请求。
"""

from PyQt5.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QColor, QKeySequence, QPalette
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QShortcut,
    QVBoxLayout,
    QWidget,
)

import app_theme
from tools import translate_core as core
from widgets import Card, PageHeader

try:                                    # 没有 QtMultimedia 时朗读按钮直接置灰
    from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
    HAS_AUDIO = True
except Exception:                       # pragma: no cover - 取决于安装环境
    QMediaContent = QMediaPlayer = None
    HAS_AUDIO = False


class _TranslateWorker(QThread):
    """一次翻译 + 一次词典查询。

    两条请求都走网络，合在一个线程里做完再一次性回主线程，
    免得界面先闪出译文、过一会儿又跳出词典卡。
    """

    done = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(self, seq, text, src, dst, parent=None):
        super().__init__(parent)
        self.seq = seq
        self.text = text
        self.src = src
        self.dst = dst

    def run(self):
        try:
            result = core.translate(self.text, self.src, self.dst)
        except core.TranslateError as error:
            self.failed.emit(self.seq, str(error))
            return
        except Exception as error:          # 兜底：线程里抛异常没人接
            self.failed.emit(self.seq, "请求失败：%s" % error)
            return

        entry = None
        stripped = self.text.strip()
        if len(stripped) <= 40 and not any(ch.isspace() for ch in stripped):
            entry = core.lookup(stripped)
        self.done.emit(self.seq, {"result": result, "entry": entry})


class TranslatePage(QWidget):
    """快速翻译页。"""

    MAX_CHARS = 5000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.seq = 0
        self.workers = []          # 正在跑的线程，引用不能丢，否则被 GC 掉会崩
        self.last_entry = None
        self.entry_expanded = False
        self.player = None
        self.pane_buttons = []

        self.auto_timer = QTimer(self)
        self.auto_timer.setSingleShot(True)
        self.auto_timer.setInterval(700)
        self.auto_timer.timeout.connect(self.translate_now)

        self._build_ui()
        self._refresh_targets()
        self._apply_styles()
        self._init_audio()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(10)

        header = PageHeader(
            "快速翻译",
            "中英日韩法俄西互译，输入即翻；译文与词典结果都来自有道",
            self,
        )
        header.add_button("翻译", self.translate_now, "primary",
                          "立即翻译（Ctrl+Enter）")
        header.add_button("交换语言", self.swap_languages)
        layout.addWidget(header)

        layout.addLayout(self._build_language_bar())
        layout.addWidget(self._build_panes(), 1)
        layout.addWidget(self._build_dict_card())

        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        shortcut.activated.connect(self.translate_now)
        shortcut2 = QShortcut(QKeySequence("Ctrl+Enter"), self)
        shortcut2.activated.connect(self.translate_now)

    def _build_language_bar(self):
        bar = QHBoxLayout()
        bar.setSpacing(6)

        self.src_combo = QComboBox()
        self.src_combo.setObjectName("LangCombo")
        for code, name in core.LANGUAGES:
            self.src_combo.addItem(name, code)
        self.src_combo.currentIndexChanged.connect(self._on_source_changed)

        # 不用 ⇄ / ↔ 这类箭头字形：Windows 中文字体常常缺字，渲染成小方块
        self.swap_button = self._pane_button(
            "交换", "交换源语言与目标语言，并把译文放回原文框"
        )
        self.swap_button.clicked.connect(self.swap_languages)

        self.dst_combo = QComboBox()
        self.dst_combo.setObjectName("LangCombo")
        self.dst_combo.currentIndexChanged.connect(self._on_target_changed)

        bar.addWidget(self.src_combo)
        bar.addWidget(self.swap_button)
        bar.addWidget(self.dst_combo)
        bar.addStretch(1)
        return bar

    def _build_panes(self):
        card = Card(self, padding=0, spacing=0)

        panes = QHBoxLayout()
        panes.setSpacing(0)
        panes.addWidget(self._build_source_pane(), 1)

        self.divider = QFrame()
        self.divider.setFrameShape(QFrame.VLine)
        panes.addWidget(self.divider)

        panes.addWidget(self._build_result_pane(), 1)
        card.body.addLayout(panes)
        return card

    def _build_source_pane(self):
        pane = QWidget()
        box = QVBoxLayout(pane)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self.source_edit = QPlainTextEdit()
        self.source_edit.setObjectName("TranslateInput")
        self.source_edit.setPlaceholderText("输入或粘贴原文…")
        self.source_edit.textChanged.connect(self._on_text_changed)
        box.addWidget(self.source_edit, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(10, 4, 10, 8)
        bottom.setSpacing(2)

        self.speak_source_button = self._pane_button("🔊", "朗读原文")
        self.speak_source_button.clicked.connect(
            lambda: self._speak(self.source_edit.toPlainText())
        )
        bottom.addWidget(self.speak_source_button)

        copy_source_button = self._pane_button("📋", "复制原文")
        copy_source_button.clicked.connect(
            lambda: self._copy(self.source_edit.toPlainText(), "原文已复制")
        )
        bottom.addWidget(copy_source_button)

        clear_button = self._pane_button("清空", "清空原文与译文")
        clear_button.clicked.connect(self.clear_all)
        bottom.addWidget(clear_button)

        bottom.addStretch(1)
        self.count_label = QLabel("0/%d" % self.MAX_CHARS)
        self.count_label.setObjectName("Hint")
        bottom.addWidget(self.count_label)
        box.addLayout(bottom)
        return pane

    def _build_result_pane(self):
        pane = QWidget()
        box = QVBoxLayout(pane)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self.result_edit = QPlainTextEdit()
        self.result_edit.setObjectName("TranslateResult")
        self.result_edit.setPlaceholderText("译文会显示在这里")
        box.addWidget(self.result_edit, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(10, 4, 10, 8)
        bottom.setSpacing(2)

        self.speak_result_button = self._pane_button("🔊", "朗读译文")
        self.speak_result_button.clicked.connect(
            lambda: self._speak(self.result_edit.toPlainText())
        )
        bottom.addWidget(self.speak_result_button)

        copy_result_button = self._pane_button("复制译文", "复制译文到剪贴板")
        copy_result_button.clicked.connect(
            lambda: self._copy(self.result_edit.toPlainText(), "译文已复制")
        )
        bottom.addWidget(copy_result_button)

        bottom.addStretch(1)
        self.lang_label = QLabel("")
        self.lang_label.setObjectName("Hint")
        bottom.addWidget(self.lang_label)
        box.addLayout(bottom)
        return pane

    def _build_dict_card(self):
        card = Card(self, padding=14, spacing=6)
        card.setVisible(False)
        self.dict_card = card

        top = QHBoxLayout()
        top.setSpacing(8)
        self.dict_phone_label = QLabel("")
        self.dict_phone_label.setObjectName("DictPhone")
        top.addWidget(self.dict_phone_label)
        top.addStretch(1)

        self.dict_all_button = QPushButton("查看全部 ›")
        self.dict_all_button.setObjectName("PaneButton")
        self.dict_all_button.clicked.connect(self._toggle_entries)
        self.dict_all_button.setVisible(False)
        top.addWidget(self.dict_all_button)
        card.body.addLayout(top)

        word_row = QHBoxLayout()
        word_row.setSpacing(6)
        self.dict_word_label = QLabel("")
        self.dict_word_label.setObjectName("DictWord")
        word_row.addWidget(self.dict_word_label)

        self.dict_speak_button = self._pane_button("🔊", "朗读词条")
        self.dict_speak_button.clicked.connect(
            lambda: self._speak(self.dict_word_label.text())
        )
        word_row.addWidget(self.dict_speak_button)

        self.dict_forms_label = QLabel("")
        self.dict_forms_label.setObjectName("Hint")
        word_row.addWidget(self.dict_forms_label)
        word_row.addStretch(1)
        card.body.addLayout(word_row)

        self.dict_entries_label = QLabel("")
        self.dict_entries_label.setObjectName("DictEntry")
        self.dict_entries_label.setWordWrap(True)
        self.dict_entries_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.body.addWidget(self.dict_entries_label)

        self.dict_source_label = QLabel("")
        self.dict_source_label.setObjectName("DictSource")
        card.body.addWidget(self.dict_source_label, 0, Qt.AlignRight)
        return card

    def _pane_button(self, text, tooltip=""):
        button = QPushButton(text)
        button.setObjectName("PaneButton")
        button.setCursor(Qt.PointingHandCursor)
        if tooltip:
            button.setToolTip(tooltip)
        self.pane_buttons.append(button)
        return button

    # ---------------- 主题 ----------------
    def _apply_styles(self):
        """逐控件设样式，而不是设在页面本身。

        在父控件上 setStyleSheet 会截断 QApplication 那份全局样式表的级联 ——
        页头标题、描述这些标着全局 objectName 的标签会退回默认调色板，
        白天看不出，切到黑夜就成了深灰字压深灰底。
        """
        text = app_theme.COLOR_TEXT
        dim = app_theme.COLOR_TEXT_DIM
        hover = app_theme.COLOR_PANEL_HOVER

        combo_qss = (
            "QComboBox {"
            "  background: transparent; border: none; padding: 4px 6px;"
            "  font-size: 13pt; color: %s;"
            "}"
            "QComboBox:hover { background: %s; border-radius: 6px; }"
            "QComboBox::drop-down { border: none; width: 18px; }"
            "QComboBox::down-arrow {"
            "  image: none; border-left: 4px solid transparent;"
            "  border-right: 4px solid transparent; border-top: 5px solid %s;"
            "  margin-right: 4px;"
            "}" % (text, hover, dim)
        )
        for combo in (self.src_combo, self.dst_combo):
            combo.setStyleSheet(combo_qss)

        edit_qss = (
            "QPlainTextEdit {"
            "  background: transparent; border: none; border-radius: 0;"
            "  padding: 14px 16px; font-size: 12pt; color: %s;"
            "}" % text
        )
        for edit in (self.source_edit, self.result_edit):
            edit.setStyleSheet(edit_qss)

        button_qss = (
            "QPushButton {"
            "  background: transparent; border: none; color: %s;"
            "  padding: 4px 9px; border-radius: 6px;"
            "}"
            "QPushButton:hover { background: %s; color: %s; }"
            "QPushButton:disabled { color: %s; }"
            % (dim, hover, text, app_theme.COLOR_TEXT_FAINT)
        )
        for button in self.pane_buttons:
            button.setStyleSheet(button_qss)

        self.divider.setStyleSheet("color: %s;" % app_theme.COLOR_BORDER)
        self.dict_word_label.setStyleSheet(
            "font-size:16pt; font-weight:600; color:%s;" % app_theme.COLOR_ACCENT
        )
        self.dict_phone_label.setStyleSheet(
            "font-size:11pt; color:%s;" % dim
        )
        self.dict_entries_label.setStyleSheet(
            "font-size:11pt; color:%s;" % app_theme.COLOR_TEXT_LABEL
        )
        self.dict_source_label.setStyleSheet(
            "font-size:9pt; color:%s;" % app_theme.COLOR_TEXT_FAINT
        )

    def refresh_theme(self):
        self._apply_styles()

    # ---------------- 音频 ----------------
    def _init_audio(self):
        if not HAS_AUDIO:
            for button in (self.speak_source_button,
                           self.speak_result_button,
                           self.dict_speak_button):
                button.setEnabled(False)
                button.setToolTip("当前环境没有 QtMultimedia，无法朗读")
            return
        self.player = QMediaPlayer(self)

    def _speak(self, text):
        text = (text or "").strip()
        if not self.player or not text:
            return
        if len(text) > 60:                       # 长句朗读没意义，只念前一小段
            text = text[:60]
        self.player.stop()
        self.player.setMedia(QMediaContent(QUrl(core.voice_url(text))))
        self.player.play()

    # ---------------- 翻译流程 ----------------
    def current_source(self):
        return self.src_combo.currentData() or "auto"

    def current_target(self):
        return self.dst_combo.currentData() or "en"

    def _on_text_changed(self):
        text = self.source_edit.toPlainText()
        # 输入一变，之前在途的翻译结果就过期了；不推进序号的话，
        # 旧请求返回时会把新输入刚翻好的结果盖掉。
        self.seq += 1
        count = len(text)
        self.count_label.setText("%d/%d" % (count, self.MAX_CHARS))
        self._set_label_color(
            self.count_label,
            app_theme.COLOR_DANGER if count > self.MAX_CHARS
            else app_theme.COLOR_TEXT_FAINT,
        )
        if not text.strip():
            self.auto_timer.stop()
            self.result_edit.clear()
            self._render_dict(None)
            self.lang_label.setText("")
            self.set_status("输入文本开始翻译（停笔 0.7 秒自动翻）")
            return
        self.auto_timer.start()

    def _on_source_changed(self, *_):
        """源语言一变，目标语言的候选也要跟着变 —— 有道只认中文↔其它语种。"""
        self._refresh_targets()
        if self.source_edit.toPlainText().strip():
            self.auto_timer.stop()
            self.translate_now()

    def _on_target_changed(self, *_):
        if self.source_edit.toPlainText().strip():
            self.auto_timer.stop()
            self.translate_now()

    def _refresh_targets(self):
        """按源语言重建目标语言下拉，把不支持的方向从选项里去掉。"""
        src = self.current_source()
        keep = self.current_target()
        if src == "auto":
            options = list(core.TARGET_LANGUAGES)
        elif src == "zh-CHS":
            options = [item for item in core.TARGET_LANGUAGES
                       if item[0] != "zh-CHS"]
        else:
            options = [item for item in core.TARGET_LANGUAGES
                       if item[0] == "zh-CHS"]

        self.dst_combo.blockSignals(True)
        self.dst_combo.clear()
        for code, name in options:
            self.dst_combo.addItem(name, code)
        index = self.dst_combo.findData(keep)
        if index < 0:
            index = self.dst_combo.findData("en")
        if index < 0 and options:
            index = 0
        self.dst_combo.setCurrentIndex(index)
        self.dst_combo.blockSignals(False)

    def translate_now(self):
        self.auto_timer.stop()
        text = self.source_edit.toPlainText().strip()
        if not text:
            return
        if len(text) > self.MAX_CHARS:
            self.set_status("✗ 超过 %d 字，请分段翻译" % self.MAX_CHARS)
            return

        self.seq += 1
        self.set_status("翻译中…")
        worker = _TranslateWorker(
            self.seq, text, self.current_source(), self.current_target(), self
        )
        worker.done.connect(self._on_done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(lambda w=worker: self._drop_worker(w))
        self.workers.append(worker)
        worker.start()

    def _drop_worker(self, worker):
        if worker in self.workers:
            self.workers.remove(worker)
        worker.deleteLater()

    def _on_done(self, seq, payload):
        if seq != self.seq:                      # 已经翻过更新的内容了
            return
        result = payload["result"]
        self.result_edit.setPlainText(result["text"])
        self.last_entry = payload.get("entry")
        self.entry_expanded = False
        self._render_dict(self.last_entry)
        self.lang_label.setText(
            "%s → %s" % (core.LANGUAGE_NAMES.get(result["src"], result["src"]),
                         core.LANGUAGE_NAMES.get(result["dst"], result["dst"]))
        )
        self.set_status("✓ 翻译完成 · %d 字" % len(result["text"]))

    def _on_failed(self, seq, message):
        if seq != self.seq:
            return
        self.set_status("✗ " + message)

    def swap_languages(self):
        """把译文放回原文框，语言对调，再翻回去 —— 和网页版的交换一个意思。"""
        source = self.source_edit.toPlainText()
        result = self.result_edit.toPlainText()
        src = self.current_source()
        dst = self.current_target()
        if src == "auto":
            src = core.detect_language(source) if source.strip() else "en"

        new_src, new_dst = dst, src
        if new_src == new_dst:
            new_dst = "zh-CHS" if new_src != "zh-CHS" else "en"

        self._select_language(self.src_combo, new_src)
        self._refresh_targets()
        self._select_language(self.dst_combo, new_dst)

        if result.strip():
            self.source_edit.setPlainText(result)
            self.result_edit.clear()
            self.translate_now()
        elif source.strip():
            self.translate_now()

    @staticmethod
    def _select_language(combo, code):
        index = combo.findData(code)
        if index >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

    # ---------------- 词典 ----------------
    def _render_dict(self, entry):
        self.last_entry = entry
        if not entry:
            self.dict_card.setVisible(False)
            return
        self.dict_card.setVisible(True)
        self.dict_phone_label.setText(
            " ".join("/%s/" % phone for phone in entry["phones"])
        )
        self.dict_word_label.setText(entry["word"])
        entries = entry["entries"]
        shown = entries if self.entry_expanded else entries[:2]
        self.dict_entries_label.setText("\n".join(shown))
        if entry["forms"]:
            self.dict_forms_label.setText(" · ".join(entry["forms"]))
            self.dict_forms_label.setVisible(True)
        else:
            self.dict_forms_label.setVisible(False)
        self.dict_all_button.setVisible(len(entries) > 2)
        self.dict_all_button.setText(
            "收起 ‹" if self.entry_expanded else "查看全部 ›"
        )
        self.dict_source_label.setText("来自%s" % entry["source"])

    def _toggle_entries(self):
        self.entry_expanded = not self.entry_expanded
        self._render_dict(self.last_entry)

    # ---------------- 动作 ----------------
    def _copy(self, text, message):
        if not text.strip():
            self.set_status("✗ 没有可复制的内容")
            return
        QApplication.clipboard().setText(text)
        self.set_status("✓ " + message)

    def clear_all(self):
        self.auto_timer.stop()
        self.seq += 1
        self.source_edit.clear()
        self.result_edit.clear()
        self._render_dict(None)
        self.lang_label.setText("")
        self.set_status("已清空")

    @staticmethod
    def _set_label_color(label, color):
        """只改文字颜色，不碰字号 —— 用 setStyleSheet 会把全局样式表整段顶掉。"""
        palette = label.palette()
        palette.setColor(QPalette.WindowText, QColor(color))
        label.setPalette(palette)

    def set_status(self, text, error=False):
        """只往窗口状态栏送，页面里不再画第二行。

        主窗口建页时会把这个方法包一层（main.BaseWindow._create_page），
        文字统一进底部状态栏 —— 页面里再加一行就是同一句话说两遍。
        """

    # ---------------- 主窗口回调 ----------------
    def on_show(self):
        self.source_edit.setFocus()

    def on_hide(self):
        self.auto_timer.stop()

    def stop(self):
        self.auto_timer.stop()
        for worker in list(self.workers):
            # 网络请求超时是 12 秒，等太短会让 QThread 在窗口销毁时还在跑，
            # Qt 会直接终止进程。
            worker.wait(13000)
