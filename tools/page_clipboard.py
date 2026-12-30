# -*- coding: utf-8 -*-
"""剪贴板历史：自动留存复制过的文本与图片，可搜索、固定、回填。

Windows 没有跨进程的剪贴板变更通知，只能轮询（间隔见
app_config.CLIPBOARD_POLL_MS）。轮询是常驻的 —— 由主窗口在启动完成时
调 start_watching() 打开，切到别的页面也照样记录，这正是这个工具的意义。
为了不让轮询变贵，用系统的剪贴板序号判断有没有新内容，
而不是每次把内容编码一遍再比对。
"""

import ctypes

from PyQt5.QtCore import QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago
from tools import clipboard_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader, make_chip, make_item

FILTERS = ["全部", "仅文本", "仅图片"]

user32 = ctypes.windll.user32


class ClipboardPage(QWidget):
    """剪贴板历史页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.store = core.ClipStore()
        self.rows = []          # 当前表格行对应的条目
        self.paused = False
        self.watching = False
        self.active = False        # 页面是否在显示：隐藏时不重建整张表
        self.dirty = False         # 隐藏期间有新记录，回到页面再统一渲染
        self.recent_digests = []   # 最近记过的内容指纹，防重复
        self.last_serial = 0
        self.thumb_cache = {}      # 图片路径 -> 缩略图，避免反复读盘

        self._build_ui()

        self.loaded = self.store.load()
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(app_config.CLIPBOARD_POLL_MS)
        self.poll_timer.timeout.connect(self.poll_clipboard)

        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(app_config.NOTE_AUTOSAVE_MS)
        self.save_timer.timeout.connect(self.store.save)

        # 先记下当前序号，避免把页面打开前的旧内容当成新复制
        self.last_serial = self.clipboard_serial()
        self.render()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "剪贴板历史",
            "自动留存复制过的内容，双击即可回填到剪贴板；纯本地保存，不联网",
            self,
        )
        self.pause_button = header.add_button("暂停记录", self.toggle_pause,
                                             tooltip="暂停后不再记录新的复制内容")
        header.add_button("清空未固定", self.clear_unpinned)
        layout.addWidget(header)

        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_toolbar(self):
        card = Card(self, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索历史内容…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.render)
        row.addWidget(self.search_edit, 1)

        self.filter_combo = QComboBox()
        self.filter_combo.addItems(FILTERS)
        self.filter_combo.setFixedWidth(110)
        self.filter_combo.currentIndexChanged.connect(self.render)
        row.addWidget(self.filter_combo)

        self.pinned_check = QCheckBox("只看固定")
        self.pinned_check.stateChanged.connect(self.render)
        row.addWidget(self.pinned_check)

        self.count_badge = make_badge("—")
        row.addWidget(self.count_badge)
        card.body.addLayout(row)

        second = QHBoxLayout()
        second.setSpacing(6)
        label = QLabel("快捷搜索")
        label.setObjectName("FieldLabel")
        second.addWidget(label)
        for keyword in ["http", "python", "{" , "SELECT"]:
            second.addWidget(make_chip(
                keyword,
                lambda checked=False, k=keyword: self.search_edit.setText(k),
                tooltip=f"筛选包含「{keyword}」的记录",
            ))
        second.addStretch(1)

        max_label = QLabel("最多保留")
        max_label.setObjectName("FieldLabel")
        second.addWidget(max_label)
        self.max_combo = QComboBox()
        self.max_combo.setFixedWidth(90)
        for value in app_config.CLIPBOARD_MAX_CHOICES:
            self.max_combo.addItem(f"{value} 条", value)
        self._sync_max_combo()
        self.max_combo.currentIndexChanged.connect(self.on_max_changed)
        second.addWidget(self.max_combo)

        self.storage_label = QLabel("")
        self.storage_label.setObjectName("Hint")
        second.addWidget(self.storage_label)
        card.body.addLayout(second)
        return card

    # ---------------- 记录上限 ----------------
    def _sync_max_combo(self):
        """把下拉框对齐到当前上限。列表里没有的值就临时插进去。"""
        value = self.store.max_items
        index = self.max_combo.findData(value)
        if index < 0:
            self.max_combo.addItem(f"{value} 条", value)
            index = self.max_combo.count() - 1
        self.max_combo.blockSignals(True)
        self.max_combo.setCurrentIndex(index)
        self.max_combo.blockSignals(False)

    def on_max_changed(self):
        value = self.max_combo.currentData()
        if value is None:
            return
        removed = self.store.set_max_items(value)
        self.save_timer.start()
        self.render()
        if removed:
            self.set_status(f"上限已设为 {value} 条，清理了 {removed} 条最旧的记录")
        else:
            self.set_status(f"上限已设为 {value} 条")

    def _build_table(self):
        card = Card(self, padding=12, spacing=8)
        title = QLabel("历史记录")
        title.setObjectName("SectionTitle")
        card.body.addWidget(title)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["", "内容", "类型", "大小", "时间", "复制", "固定"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setIconSize(
            QSize(app_config.CLIPBOARD_THUMB_SIZE, app_config.CLIPBOARD_THUMB_SIZE))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_menu)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.itemDoubleClicked.connect(self._on_cell_double_clicked)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)   # 缩略图
        header.setSectionResizeMode(1, QHeaderView.Stretch)  # 内容
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        thumb = app_config.CLIPBOARD_THUMB_SIZE + 12
        self.table.setColumnWidth(0, thumb)
        self.table.setColumnWidth(2, 70)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 100)
        self.table.setColumnWidth(5, 58)
        self.table.setColumnWidth(6, 48)
        self.table.verticalHeader().setDefaultSectionSize(
            app_config.CLIPBOARD_THUMB_SIZE + 10)
        card.body.addWidget(self.table, 1)
        return card

    # ---------------- 剪贴板监听 ----------------
    def clipboard_serial(self):
        """系统剪贴板序号。内容一变序号就变，用它判断是否有新内容。

        比「把内容编码一遍再哈希」便宜得多 —— 后者在处理大图时
        每 600ms 就要做一次 PNG 编码，很吃 CPU。
        """
        try:
            return int(user32.GetClipboardSequenceNumber())
        except Exception:
            return 0

    def poll_clipboard(self):
        serial = self.clipboard_serial()
        if self.paused:
            # 暂停期间复制的内容不要等恢复时再补记，直接把序号追平
            if serial:
                self.last_serial = serial
            return
        if serial and serial == self.last_serial:
            return
        if serial:
            self.last_serial = serial
        elif not self._has_content():
            return

        mime = QApplication.clipboard().mimeData()
        if mime is None:
            return
        if mime.hasImage():
            self._capture_image()
        elif mime.hasText():
            self._capture_text(mime.text())

    def _has_content(self):
        """序号取不到时的兜底判断（理论上不会走到）。"""
        mime = QApplication.clipboard().mimeData()
        return bool(mime and (mime.hasImage() or mime.hasText()))

    def _capture_image(self):
        image = QApplication.clipboard().image()
        if image.isNull():
            return
        png = core.image_to_png_bytes(image)
        digest = core.digest_image(png)
        # 序号变了但内容其实没变（某些程序会重设同样的内容），跳过
        if digest in self.recent_digests:
            return
        try:
            path = core.save_image_bytes(png, digest)
        except OSError as error:
            self.set_status(f"图片保存失败：{error}")
            return
        item = core.ClipItem("image", image_path=path, width=image.width(),
                             height=image.height(), digest=digest)
        if self.store.add(item):
            self._remember(digest)
            self.after_change("已记录一张图片")

    def _capture_text(self, text):
        if not text.strip():
            return
        if len(text) > app_config.CLIPBOARD_MAX_TEXT:
            text = text[:app_config.CLIPBOARD_MAX_TEXT] + "\n…（内容过长已截断）"
        digest = core.digest_text(text)
        if digest in self.recent_digests:
            return
        item = core.ClipItem("text", text=text, digest=digest)
        if self.store.add(item):
            self._remember(digest)
            self.after_change(f"已记录 {len(text)} 字")

    def _remember(self, digest):
        self.recent_digests.append(digest)
        if len(self.recent_digests) > 8:
            self.recent_digests.pop(0)

    def after_change(self, message):
        self.save_timer.start()
        if self.active:
            self.render()
        else:
            self.dirty = True
        self.set_status(message)

    # ---------------- 渲染 ----------------
    def render(self):
        keyword = self.search_edit.text()
        mode = self.filter_combo.currentIndex()
        items = self.store.search(keyword, self.pinned_check.isChecked())
        if mode == 1:
            items = [item for item in items if item.kind == "text"]
        elif mode == 2:
            items = [item for item in items if item.kind == "image"]

        self.rows = items
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            self._fill_row(row, item)

        counts = self.store.counts()
        text = f"{counts['total']} 条"
        if counts["pinned"]:
            text += f" · 固定 {counts['pinned']}"
        if keyword or mode or self.pinned_check.isChecked():
            text += f" · 显示 {len(items)}"
        refresh_badge(self.count_badge, text,
                      "warn" if counts["pinned"] else "normal")

        self.storage_label.setText(
            f"文本 {counts['text']} · 图片 {counts['image']} · "
            f"已用 {counts['total']}/{self.store.max_items}"
        )
        # 上限可能被外部改过（例如载入存档），下拉框要跟上
        if self.max_combo.currentData() != self.store.max_items:
            self._sync_max_combo()
        self.dirty = False

    def _fill_row(self, row, item):
        # 第 0 列：图片用表格图标显示缩略图，文本用字符占位。
        # 用 QTableWidgetItem 而不是 setCellWidget：500 行 × 每行 4 个
        # 子控件会让切主题时全量重刷样式表卡住将近半秒。
        thumb_item = QTableWidgetItem()
        thumb_item.setTextAlignment(Qt.AlignCenter)
        if item.kind == "image":
            pixmap = self.thumb_cache.get(item.image_path)
            if pixmap is None:
                loaded = QPixmap(item.image_path)
                if loaded.isNull():
                    thumb_item.setText("✕")
                    thumb_item.setToolTip("图片文件已不存在")
                else:
                    size = app_config.CLIPBOARD_THUMB_SIZE
                    pixmap = loaded.scaled(size, size, Qt.KeepAspectRatio,
                                           Qt.SmoothTransformation)
                    self.thumb_cache[item.image_path] = pixmap
            if pixmap is not None:
                thumb_item.setIcon(QIcon(pixmap))
                thumb_item.setToolTip(f"点击查看大图　{item.width}×{item.height}")
        else:
            thumb_item.setText("📄")
            thumb_item.setForeground(QColor(app_theme.COLOR_TEXT_DIM))
        self.table.setItem(row, 0, thumb_item)

        prefix = "📌 " if item.pinned else ""
        self.table.setItem(row, 1, make_item(
            prefix + item.preview(), sort_value=item.created,
            color=app_theme.COLOR_ACCENT if item.pinned else app_theme.COLOR_TEXT,
            tooltip="双击复制到剪贴板" if item.kind == "text" else item.image_path,
            align=Qt.AlignLeft | Qt.AlignVCenter,
        ))
        kind_text = "图片" if item.kind == "image" else "文本"
        self.table.setItem(row, 2, make_item(
            kind_text, sort_value=kind_text,
            color=app_theme.COLOR_JSON_STRING if item.kind == "text"
            else app_theme.COLOR_JSON_BOOL,
            align=Qt.AlignCenter))
        self.table.setItem(row, 3, make_item(
            item.size_text(), sort_value=len(item.text) if item.kind == "text" else 0,
            color=app_theme.COLOR_TEXT_DIM, align=Qt.AlignRight | Qt.AlignVCenter))
        self.table.setItem(row, 4, make_item(
            human_ago(item.created), sort_value=item.created,
            color=app_theme.COLOR_TEXT_DIM, align=Qt.AlignCenter))
        self.table.setItem(row, 5, make_item(
            "复制", sort_value="", color=app_theme.COLOR_ACCENT,
            tooltip="复制到剪贴板" if item.kind == "image" else "复制这段文本",
            align=Qt.AlignCenter))
        self.table.setItem(row, 6, make_item(
            "★" if item.pinned else "☆", sort_value="",
            color=app_theme.COLOR_WARN if item.pinned else app_theme.COLOR_TEXT_DIM,
            tooltip="取消固定" if item.pinned else "固定到顶部",
            align=Qt.AlignCenter))

    def _on_cell_clicked(self, row, column):
        if row < 0 or row >= len(self.rows):
            return
        item = self.rows[row]
        if column == 0 and item.kind == "image":
            self.preview_image(item)
        elif column == 5:
            self.copy_item(item)
        elif column == 6:
            self.toggle_pin_item(item)

    def _on_cell_double_clicked(self, row, column):
        if column in (0, 5, 6):
            return
        self.copy_selected()

    def refresh_theme(self):
        """表格项颜色是写进 QTableWidgetItem 的，QSS 换肤管不到，需要重上色。"""
        for row, item in enumerate(self.rows):
            if row >= self.table.rowCount():
                break
            thumb = self.table.item(row, 0)
            if thumb is not None and item.kind != "image":
                thumb.setForeground(QColor(app_theme.COLOR_TEXT_DIM))
            content = self.table.item(row, 1)
            if content is not None:
                content.setForeground(QColor(
                    app_theme.COLOR_ACCENT if item.pinned else app_theme.COLOR_TEXT))
            kind = self.table.item(row, 2)
            if kind is not None:
                kind.setForeground(QColor(
                    app_theme.COLOR_JSON_STRING if item.kind == "text"
                    else app_theme.COLOR_JSON_BOOL))
            for col in (3, 4):
                cell = self.table.item(row, col)
                if cell is not None:
                    cell.setForeground(QColor(app_theme.COLOR_TEXT_DIM))
            copy_cell = self.table.item(row, 5)
            if copy_cell is not None:
                copy_cell.setForeground(QColor(app_theme.COLOR_ACCENT))
            pin_cell = self.table.item(row, 6)
            if pin_cell is not None:
                pin_cell.setForeground(QColor(
                    app_theme.COLOR_WARN if item.pinned else app_theme.COLOR_TEXT_DIM))

    def preview_image(self, item):
        """点缩略图弹大图预览。"""
        pixmap = QPixmap(item.image_path)
        if pixmap.isNull():
            self.set_status("图片文件已不存在")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"图片预览　{item.width}×{item.height}")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)

        label = QLabel()
        screen = QApplication.primaryScreen().availableGeometry()
        shown = pixmap.scaled(int(screen.width() * 0.7), int(screen.height() * 0.7),
                             Qt.KeepAspectRatio, Qt.SmoothTransformation)
        label.setPixmap(shown)
        layout.addWidget(label)

        buttons = QHBoxLayout()
        copy = QPushButton("复制到剪贴板")
        copy.clicked.connect(lambda: (self.copy_item(item), dialog.accept()))
        buttons.addWidget(copy)
        buttons.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        dialog.exec_()

    # ---------------- 交互 ----------------
    def current_item(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.rows):
            return None
        return self.rows[row]

    def copy_item(self, item):
        """把某条记录放回剪贴板。行内按钮、右键菜单、双击都走这里。"""
        if item is None:
            return
        clipboard = QApplication.clipboard()
        if item.kind == "image":
            try:
                with open(item.image_path, "rb") as handle:
                    png = handle.read()
            except OSError:
                self.set_status("图片文件已不存在")
                return
            image = core.png_bytes_to_image(png)
            if image.isNull():
                self.set_status("图片读取失败")
                return
            clipboard.setImage(image)
        else:
            clipboard.setText(item.text)

        # 回填后同步序号与指纹，免得轮询把刚回填的内容又记成一条新记录
        self.last_serial = self.clipboard_serial()
        self._remember(item.digest)
        self.set_status("✓ 已复制到剪贴板，可直接粘贴")

    def copy_selected(self):
        self.copy_item(self.current_item())

    def toggle_pin_item(self, item):
        if item is None:
            return
        self.store.toggle_pin(item)
        self.save_timer.start()
        self.render()
        self.set_status("已固定到顶部" if item.pinned else "已取消固定")

    def toggle_pin(self):
        self.toggle_pin_item(self.current_item())

    def delete_selected(self):
        item = self.current_item()
        if item is None:
            self.set_status("先选中一条记录")
            return
        self.store.remove(item)
        self.save_timer.start()
        self.render()
        self.set_status("已删除该条记录")

    def clear_unpinned(self):
        counts = self.store.counts()
        if counts["total"] == counts["pinned"]:
            self.set_status("没有可清空的记录（全部已固定）")
            return
        if QMessageBox.question(
            self, "清空历史",
            f"将删除 {counts['total'] - counts['pinned']} 条未固定的记录，固定项保留。\n继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.store.clear(keep_pinned=True)
        self.save_timer.start()
        self.render()
        self.set_status("✓ 已清空未固定的记录")

    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_button.setText("继续记录" if self.paused else "暂停记录")
        self.set_status("已暂停记录新的复制" if self.paused else "已恢复记录")

    def show_menu(self, position):
        item = self.current_item()
        if item is None:
            return
        menu = QMenu(self)
        menu.addAction("回填到剪贴板", self.copy_selected)
        menu.addAction("取消固定" if item.pinned else "固定到顶部", self.toggle_pin)
        if item.kind == "text" and len(item.text) > 500:
            menu.addAction("复制为多行原文", self.copy_raw)
        if item.kind == "image":
            menu.addAction("复制图片路径", self.copy_image_path)
        menu.addSeparator()
        menu.addAction("删除这条", self.delete_selected)
        menu.exec_(self.table.viewport().mapToGlobal(position))

    def copy_raw(self):
        item = self.current_item()
        if item is None or item.kind != "text":
            return
        QApplication.clipboard().setText(item.text)
        self.set_status("✓ 已复制完整原文")

    def copy_image_path(self):
        item = self.current_item()
        if item is None or item.kind != "image":
            return
        QApplication.clipboard().setText(item.image_path)
        self.set_status("✓ 已复制图片路径")

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        """切回来时只刷新视图。记录是一直在跑的，见 start_watching。"""
        self.active = True
        if self.dirty:
            self.render()

    def on_hide(self):
        """切走不停记录 —— 剪贴板历史的价值就在于不管在看哪个页面都在收。"""
        self.active = False
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.store.save()

    def start_watching(self):
        """启动常驻监听。由主窗口在启动完成时调用一次。"""
        if not self.watching:
            self.poll_timer.start()
            self.watching = True

    def stop(self):
        """窗口关闭时调用。"""
        self.on_hide()
        self.store.save()
