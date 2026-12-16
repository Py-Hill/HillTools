# -*- coding: utf-8 -*-
"""快捷便签：左侧列表、右侧编辑，改动自动落盘。

自动保存做成「停止编辑 0.8 秒后写盘」而不是每敲一个字就写，
既不会丢内容，也不会让磁盘一直转。
"""

import time

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago, now_text
from tools import note_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, LineNumberedEdit, PageHeader


class NotePage(QWidget):
    """快捷便签页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.store = core.NoteStore()
        self.current_id = ""
        self.loading = False       # 载入到编辑器期间不要触发自动保存

        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(app_config.NOTE_AUTOSAVE_MS)
        self.save_timer.timeout.connect(self.save_now)

        self._build_ui()

        self.store.load()
        self.refresh_list()
        if self.store.notes:
            self.select_note(self.store.ordered()[0])

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "快捷便签",
            "随手记点东西，停笔即自动保存；数据只存在本机，不上传任何地方",
            self,
        )
        header.add_button("新建便签", self.new_note, "primary")
        header.add_button("复制内容", self.copy_content)
        layout.addWidget(header)

        panes = QHBoxLayout()
        panes.setSpacing(14)
        panes.addWidget(self._build_list(), 1)
        panes.addWidget(self._build_editor(), 3)
        layout.addLayout(panes, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_list(self):
        card = Card(self, padding=12, spacing=8)

        top = QHBoxLayout()
        title = QLabel("全部便签")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.count_badge = make_badge("—")
        top.addWidget(self.count_badge)
        card.body.addLayout(top)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索便签…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh_list)
        card.body.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        self.list_widget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_menu)
        self.list_widget.currentItemChanged.connect(self.on_pick)
        card.body.addWidget(self.list_widget, 1)
        return card

    def _build_editor(self):
        card = Card(self, padding=14, spacing=10)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("标题（可不填，默认取正文首行）")
        self.title_edit.textChanged.connect(self.on_edit)
        row.addWidget(self.title_edit, 1)

        self.pin_button = QPushButton("固定")
        self.pin_button.setToolTip("把这条便签置顶")
        self.pin_button.clicked.connect(self.toggle_pin)
        row.addWidget(self.pin_button)
        card.body.addLayout(row)

        # 带行号：便签里经常是几行清单/配置，数行号时不用来回找
        self.content_edit = LineNumberedEdit()
        self.content_edit.setPlaceholderText("在这里写点什么…")
        self.content_edit.setStyleSheet(
            "font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:11pt;"
        )
        self.content_edit.textChanged.connect(self.on_edit)
        card.body.addWidget(self.content_edit, 1)

        bottom = QHBoxLayout()
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("Hint")
        bottom.addWidget(self.meta_label, 1)

        self.save_badge = make_badge("已保存", "ok")
        bottom.addWidget(self.save_badge)

        self.delete_button = QPushButton("删除")
        self.delete_button.setProperty("variant", "danger")
        self.delete_button.clicked.connect(self.delete_current)
        bottom.addWidget(self.delete_button)
        card.body.addLayout(bottom)
        return card

    # ---------------- 列表 ----------------
    def refresh_list(self):
        """重建列表，保持当前选中的那条仍然选中。"""
        keyword = self.search_edit.text()
        notes = self.store.search(keyword)
        keep = self.current_id

        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for note in notes:
            item = QListWidgetItem()
            prefix = "📌 " if note.pinned else ""
            item.setText(f"{prefix}{note.display_title()}")
            item.setData(Qt.UserRole, note.note_id)
            preview = note.preview()
            item.setToolTip(preview or note.display_title())
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)

        counts = self.store.counts()
        text = f"{counts['total']} 条"
        if counts["pinned"]:
            text += f" · 固定 {counts['pinned']}"
        if keyword:
            text += f" · 匹配 {len(notes)}"
        refresh_badge(self.count_badge, text, "warn" if counts["pinned"] else "normal")

        # 恢复选中；当前这条被搜掉或删掉了就选第一条
        target = self._row_of(keep)
        if target < 0 and self.list_widget.count() > 0:
            target = 0
        if target >= 0:
            self.list_widget.setCurrentRow(target)
            if not keep or self._row_of(keep) < 0:
                # 当前便签被过滤掉了，编辑器里留着它没意义
                self.select_note(notes[target])
        else:
            self.clear_editor()

    def _row_of(self, note_id):
        for row in range(self.list_widget.count()):
            if self.list_widget.item(row).data(Qt.UserRole) == note_id:
                return row
        return -1

    def on_pick(self, current, previous):
        if current is None:
            return
        note = self.store.find(current.data(Qt.UserRole))
        if note is not None:
            self.select_note(note)

    def select_note(self, note):
        """把这条便签的内容装进编辑器。装的过程中不触发自动保存。"""
        self.current_id = note.note_id
        self.loading = True
        self.title_edit.setEnabled(True)
        self.content_edit.setEnabled(True)
        self.title_edit.setText(note.title)
        self.content_edit.setPlainText(note.content)
        self.loading = False

        self._refresh_meta(note)
        row = self._row_of(note.note_id)
        if row >= 0 and self.list_widget.currentRow() != row:
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(row)
            self.list_widget.blockSignals(False)

    def _refresh_meta(self, note):
        self.meta_label.setText(
            f"{note.char_count()} 字 · 更新于 {human_ago(note.updated)}"
        )
        self.pin_button.setText("取消固定" if note.pinned else "固定")
        refresh_badge(self.save_badge, "已保存", "ok")

    def clear_editor(self):
        # 先把手头没落盘的改动写掉，否则清掉 current_id 后保存定时器
        # 到点会直接返回，这次编辑就丢了。
        self.flush_pending()
        self.current_id = ""
        self.loading = True
        self.title_edit.clear()
        self.content_edit.setPlainText("")
        self.loading = False
        self.title_edit.setEnabled(False)
        self.content_edit.setEnabled(False)
        self.meta_label.setText("")
        refresh_badge(self.save_badge, "无便签", "normal")

    # ---------------- 编辑 ----------------
    def on_edit(self):
        if self.loading or not self.current_id:
            return
        note = self.store.find(self.current_id)
        if note is None:
            return
        note.title = self.title_edit.text()
        note.content = self.content_edit.toPlainText()
        note.updated = time.time()
        refresh_badge(self.save_badge, "未保存", "warn")
        self.meta_label.setText(f"{note.char_count()} 字 · 正在编辑")
        self.save_timer.start()

    def save_now(self):
        """落盘并把列表里那条的标题同步过去。"""
        if not self.current_id:
            return
        self.store.save()
        note = self.store.find(self.current_id)
        if note is not None:
            refresh_badge(self.save_badge, "已保存", "ok")
            self._refresh_meta(note)
        # 标题可能变了，列表要跟着更新，但不能打乱选中
        self._sync_list_text()
        self.set_status(f"✓ 已保存 · {now_text()}")

    def _sync_list_text(self):
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            note = self.store.find(item.data(Qt.UserRole))
            if note is None:
                continue
            prefix = "📌 " if note.pinned else ""
            item.setText(f"{prefix}{note.display_title()}")

    # ---------------- 动作 ----------------
    def new_note(self):
        # 建新便签前先把当前这条存下来，免得刚写的丢了
        self.flush_pending()
        note = self.store.add()
        note.updated = time.time()
        self.store.save()
        self.search_edit.clear()
        self.refresh_list()
        self.select_note(note)
        self.content_edit.setFocus()
        self.set_status("已新建一条便签")

    def delete_current(self):
        note = self.store.find(self.current_id)
        if note is None:
            return
        if self.store.counts()["total"] <= 1:
            self.set_status("至少要留一条便签")
            return
        if QMessageBox.question(
            self, "删除便签",
            f"确定删除「{note.display_title()}」吗？删除后不能恢复。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.store.remove(note)
        self.store.save()
        self.current_id = ""
        self.refresh_list()
        self.set_status("已删除该便签")

    def toggle_pin(self):
        note = self.store.find(self.current_id)
        if note is None:
            return
        pinned = self.store.toggle_pin(note)
        note.updated = time.time()
        self.store.save()
        self.refresh_list()
        self.select_note(note)
        self.set_status("已固定到顶部" if pinned else "已取消固定")

    def copy_content(self):
        text = self.content_edit.toPlainText()
        if not text:
            self.set_status("当前便签是空的")
            return
        QApplication.clipboard().setText(text)
        self.set_status("✓ 便签内容已复制")

    def show_menu(self, position):
        item = self.list_widget.itemAt(position)
        if item is None:
            return
        note = self.store.find(item.data(Qt.UserRole))
        if note is None:
            return
        menu = QMenu(self)
        menu.addAction("打开这条", lambda: self.select_note(note))
        menu.addAction("取消固定" if note.pinned else "固定到顶部",
                       lambda: self._pin_from_menu(note))
        menu.addAction("复制内容", lambda: self._copy_from_menu(note))
        menu.addSeparator()
        menu.addAction("删除这条", lambda: self._delete_from_menu(note))
        menu.exec_(self.list_widget.viewport().mapToGlobal(position))

    def _pin_from_menu(self, note):
        self.select_note(note)
        self.toggle_pin()

    def _copy_from_menu(self, note):
        QApplication.clipboard().setText(note.content)
        self.set_status("✓ 便签内容已复制")

    def _delete_from_menu(self, note):
        self.select_note(note)
        self.delete_current()

    def flush_pending(self):
        """有没落盘的改动就立刻写。"""
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.save_now()

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        pass

    def on_hide(self):
        self.flush_pending()

    def stop(self):
        self.flush_pending()
        self.store.save()
