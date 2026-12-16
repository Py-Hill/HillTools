# -*- coding: utf-8 -*-
"""网址收藏夹：左侧列表、右侧明细，改动自动落盘。

跟快捷便签一个套路：停止编辑 0.8 秒后写盘，既不会丢内容，
也不会让磁盘一直转。列表支持多选，可批量复制网址或批量删除。
"""

import os
import time

from PyQt5.QtCore import Qt, QTimer, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago, now_text
from tools import bookmark_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader


class BookmarkPage(QWidget):
    """网址收藏夹页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.store = core.BookmarkStore()
        self.current_id = ""
        self.loading = False       # 载入到编辑器期间不要触发自动保存
        # 批量模式：列表每行前面出现勾选框，复制/删除都作用于勾选的那些
        self.batch_mode = False
        self.checked_ids = set()
        self.updating_list = False  # 重建列表/刷勾选状态时别把 itemChanged 当真

        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(app_config.NOTE_AUTOSAVE_MS)
        self.save_timer.timeout.connect(self.save_now)

        self._build_ui()

        self.store.load()
        self.refresh_list()
        if self.store.bookmarks:
            self.select_bookmark(self.store.ordered()[0])

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "网址收藏夹",
            "收藏 GitHub 项目、工具网站等；双击条目复制网址，数据只存在本机",
            self,
        )
        header.add_button("新建收藏", self.new_bookmark, "primary")
        header.add_button("导入浏览器书签", self.import_bookmarks)
        header.add_button("导出书签", self.export_bookmarks)
        layout.addWidget(header)

        panes = QHBoxLayout()
        panes.setSpacing(14)
        panes.addWidget(self._build_list(), 1)
        panes.addWidget(self._build_editor(), 2)
        layout.addLayout(panes, 1)

        # 页底不画状态行 —— 窗口最底下那条状态栏就是干这个的，
        # 再画一行等于同一句话说两遍，还白占正文高度
        self.status_label = None

    def _build_list(self):
        card = Card(self, padding=12, spacing=8)

        top = QHBoxLayout()
        title = QLabel("全部收藏")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.count_badge = make_badge("—")
        top.addWidget(self.count_badge)

        self.batch_button = QPushButton("批量操作")
        self.batch_button.setCheckable(True)
        self.batch_button.setToolTip("进入批量模式，逐条勾选后统一复制或删除")
        self.batch_button.clicked.connect(self.toggle_batch_mode)
        top.addWidget(self.batch_button)
        card.body.addLayout(top)

        # 批量模式的操作条单独一行。左栏本来就只有两百多像素宽，
        # 跟标题、徽标挤在同一行的话按钮会被压成「批量操」「删」这种半截字
        self.batch_bar = QWidget()
        batch_row = QHBoxLayout(self.batch_bar)
        batch_row.setContentsMargins(0, 0, 0, 0)
        batch_row.setSpacing(6)

        self.select_all_button = QPushButton("全选")
        self.select_all_button.setToolTip("勾选当前列表里的全部条目")
        self.select_all_button.clicked.connect(self.select_all_items)
        batch_row.addWidget(self.select_all_button)

        self.batch_copy_button = QPushButton("复制网址")
        self.batch_copy_button.setToolTip("复制勾选条目的网址，每行一个")
        self.batch_copy_button.clicked.connect(self.copy_selected)
        batch_row.addWidget(self.batch_copy_button, 1)

        self.batch_delete_button = QPushButton("删除")
        self.batch_delete_button.setProperty("variant", "danger")
        self.batch_delete_button.setToolTip("删除勾选的条目")
        self.batch_delete_button.clicked.connect(self.delete_selected)
        batch_row.addWidget(self.batch_delete_button)

        self.batch_bar.setVisible(False)
        card.body.addWidget(self.batch_bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索标题 / 网址 / 备注…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh_list)
        card.body.addWidget(self.search_edit)

        # 分类筛选，跟浏览器左侧的书签目录一个用处
        self.category_combo = QComboBox()
        self.category_combo.currentIndexChanged.connect(self.refresh_list)
        card.body.addWidget(self.category_combo)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        # 单选：点一行就是「编辑这一条」。批量靠勾选框，不用记 Ctrl/Shift
        self.list_widget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_menu)
        self.list_widget.currentItemChanged.connect(self.on_pick)
        self.list_widget.itemChanged.connect(self._on_item_check_changed)
        # 批量模式下点整行就能勾选，不用精确点到那个小方框
        self.list_widget.itemPressed.connect(self._on_item_pressed)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        # 双击复制而不是打开浏览器：复制是高频动作，打开有「打开」按钮和右键菜单
        self.list_widget.itemDoubleClicked.connect(self.copy_from_item)
        card.body.addWidget(self.list_widget, 1)

        # 批量按钮要等勾了东西才亮
        self._refresh_action_state()
        return card

    def _build_editor(self):
        card = Card(self, padding=14, spacing=10)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("标题（不填则显示域名）")
        self.title_edit.textChanged.connect(self.on_edit)
        card.body.addWidget(self.title_edit)

        # 分类：可下拉选已有的，也可以直接敲新的（跟浏览器「新建文件夹」等效）
        self.category_edit = QComboBox()
        self.category_edit.setEditable(True)
        self.category_edit.setInsertPolicy(QComboBox.NoInsert)
        self.category_edit.setCurrentText("")
        self.category_edit.lineEdit().setPlaceholderText(
            "分类（可选），例如 GitHub / 工具站 / 文档"
        )
        self.category_edit.currentTextChanged.connect(self.on_edit)
        card.body.addWidget(self.category_edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("网址，例如 github.com/xxx/yyy")
        self.url_edit.textChanged.connect(self.on_edit)
        row.addWidget(self.url_edit, 1)

        self.open_button = QPushButton("打开")
        self.open_button.setToolTip("用系统默认浏览器打开")
        self.open_button.clicked.connect(self.open_current)
        row.addWidget(self.open_button)

        self.copy_button = QPushButton("复制网址")
        self.copy_button.clicked.connect(self.copy_current)
        row.addWidget(self.copy_button)
        card.body.addLayout(row)

        self.note_edit = QPlainTextEdit()
        self.note_edit.setPlaceholderText("备注（可选）：为什么收藏它、怎么用…")
        self.note_edit.setStyleSheet(
            "font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:11pt;"
        )
        self.note_edit.textChanged.connect(self.on_edit)
        card.body.addWidget(self.note_edit, 1)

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
        """重建列表，保住当前选中那条。"""
        keyword = self.search_edit.text()
        keep = self.current_id

        self._refresh_filter()
        category = self.category_combo.currentData()
        bookmarks = self.store.search(keyword, category)

        self.updating_list = True
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for one in bookmarks:
            item = QListWidgetItem()
            item.setText(one.display_title())
            item.setData(Qt.UserRole, one.bookmark_id)
            tooltip = one.url
            if one.category.strip():
                tooltip = "【%s】\n%s" % (one.category.strip(), tooltip)
            if one.note.strip():
                tooltip += "\n" + one.note.strip()[:200]
            item.setToolTip(tooltip)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self.updating_list = False
        # 列表重建后勾选框全没了，得按 checked_ids 重新标上
        self._apply_check_flags()

        total = self.store.counts()["total"]
        text = f"{total} 条"
        if keyword or category is not None:
            text += f" · 匹配 {len(bookmarks)}"
        self._badge_text = text
        refresh_badge(self.count_badge, text, "normal")

        # 恢复选中；当前这条被搜掉或删掉了就选第一条
        target = self._row_of(keep)
        if target < 0 and self.list_widget.count() > 0:
            target = 0
        if target >= 0:
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(target)
            self.list_widget.blockSignals(False)
            # 两种情况要把选中的那条装进编辑器：
            #   1. 原来开着的那条被过滤掉/删掉了 —— 编辑器里留着它没意义
            #   2. 编辑器本来就是空的（首次打开、刚删掉当前条）—— 否则列表
            #      明明选中了一行、右边却一片空白，点「删除」还会静默失败
            # 搜索框每敲一个字都会走到这里，所以「有内容」时不能重装，
            # 否则会把正在编辑的内容冲掉。
            if (keep and self._row_of(keep) < 0) or not self.current_id:
                self.select_bookmark(bookmarks[target])
        else:
            self.clear_editor()
        self._refresh_action_state()

    def _refresh_filter(self):
        """重建分类下拉，保住当前选择。

        只在条目变化时重建 —— 重建会清空再填充，正在拖动的列表会被打断。
        """
        current = self.category_combo.currentData()
        counts = self.store.categories()

        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.category_combo.addItem("全部分类（%d）" % self.store.counts()["total"], None)
        if counts.get("", 0):
            self.category_combo.addItem("未分类（%d）" % counts[""], "")
        for name in sorted(key for key in counts if key):
            self.category_combo.addItem("%s（%d）" % (name, counts[name]), name)
        index = self.category_combo.findData(current)
        self.category_combo.setCurrentIndex(index if index >= 0 else 0)
        self.category_combo.blockSignals(False)

    def _refresh_editor_categories(self, current=""):
        """把已有分类填进编辑区的下拉，方便直接选。"""
        self.category_edit.blockSignals(True)
        self.category_edit.clear()
        self.category_edit.addItem("")
        for name in sorted(key for key in self.store.categories() if key):
            self.category_edit.addItem(name)
        self.category_edit.setCurrentText(current or "")
        self.category_edit.blockSignals(False)

    def _row_of(self, bookmark_id):
        for row in range(self.list_widget.count()):
            if self.list_widget.item(row).data(Qt.UserRole) == bookmark_id:
                return row
        return -1

    def on_pick(self, current, previous):
        if current is None:
            return
        one = self.store.find(current.data(Qt.UserRole))
        if one is not None:
            self.select_bookmark(one)

    def select_bookmark(self, one):
        """把这条收藏装进编辑器。装的过程中不触发自动保存。"""
        self.current_id = one.bookmark_id
        self.loading = True
        self.title_edit.setEnabled(True)
        self.url_edit.setEnabled(True)
        self.note_edit.setEnabled(True)
        self.title_edit.setText(one.title)
        self._refresh_editor_categories(one.category)
        self.url_edit.setText(one.url)
        self.note_edit.setPlainText(one.note)
        self.loading = False

        self.meta_label.setText(f"添加于 {human_ago(one.created)}")
        refresh_badge(self.save_badge, "已保存", "ok")

        row = self._row_of(one.bookmark_id)
        if row >= 0 and self.list_widget.currentRow() != row:
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(row)
            self.list_widget.blockSignals(False)

    def clear_editor(self):
        self.flush_pending()
        self.current_id = ""
        self.loading = True
        self.title_edit.clear()
        self._refresh_editor_categories("")
        self.url_edit.clear()
        self.note_edit.setPlainText("")
        self.loading = False
        self.title_edit.setEnabled(False)
        self.url_edit.setEnabled(False)
        self.note_edit.setEnabled(False)
        self.meta_label.setText("")
        refresh_badge(self.save_badge, "无收藏", "normal")

    # ---------------- 编辑 ----------------
    def on_edit(self):
        if self.loading or not self.current_id:
            return
        one = self.store.find(self.current_id)
        if one is None:
            return
        one.title = self.title_edit.text()
        one.category = self.category_edit.currentText().strip()
        one.url = self.url_edit.text()
        one.note = self.note_edit.toPlainText()
        one.updated = time.time()
        refresh_badge(self.save_badge, "未保存", "warn")
        self.save_timer.start()

    def save_now(self):
        """落盘并把列表里那条的标题同步过去。"""
        if not self.current_id:
            return
        self.store.save()
        one = self.store.find(self.current_id)
        if one is not None:
            refresh_badge(self.save_badge, "已保存", "ok")
        # 标题可能变了，列表要跟着更新，但不能打乱选中
        self._sync_list_text()
        if one is not None:
            # 分类可能在编辑时改了，下拉里要能马上看到新分类
            self._refresh_filter()
            self._refresh_editor_categories(one.category)
        self.set_status(f"✓ 已保存 · {now_text()}")

    def _sync_list_text(self):
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            one = self.store.find(item.data(Qt.UserRole))
            if one is not None:
                item.setText(one.display_title())

    # ---------------- 动作 ----------------
    def new_bookmark(self):
        self.flush_pending()
        # 新建时沿用当前筛选的分类 —— 在这个分类下点「新建」，多半就是想再往里加
        category = self.category_combo.currentData() or ""
        one = self.store.add(category=category)
        one.updated = time.time()
        self.store.save()
        self.search_edit.clear()
        self.refresh_list()
        self.select_bookmark(one)
        self.title_edit.setFocus()
        self.set_status("已新建一条收藏，填上网址即可")

    def open_current(self):
        one = self.store.find(self.current_id)
        if one is not None:
            self.open_bookmark(one)

    def open_bookmark(self, one):
        url = core.normalize_url(one.url)
        if not url:
            self.set_status("✗ 这条还没有有效的网址")
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            # 系统没有默认浏览器，或 URL 关联坏了
            self.set_status("✗ 打不开这个网址，可以试试「复制网址」")
            return
        self.set_status(f"已在浏览器中打开 {core.host_of(url)}")

    # ---------------- 批量模式 ----------------
    def toggle_batch_mode(self):
        """进入 / 退出批量模式。进入后每一行前面出现勾选框。"""
        self.batch_mode = not self.batch_mode
        self.batch_button.setText("退出批量" if self.batch_mode else "批量操作")
        if not self.batch_mode:
            self.checked_ids.clear()
        self.batch_bar.setVisible(self.batch_mode)
        self._apply_check_flags()
        self._refresh_action_state()

    def _apply_check_flags(self):
        """按批量模式给每一行加 / 去掉勾选框，并恢复勾选状态。

        勾选状态存在 self.checked_ids 里（按 bookmark_id），因为列表会被
        搜索、分类筛选反复重建；只存在控件上的话一刷新就全丢了。
        """
        self.updating_list = True
        try:
            for row in range(self.list_widget.count()):
                item = self.list_widget.item(row)
                if self.batch_mode:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    checked = item.data(Qt.UserRole) in self.checked_ids
                    item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                else:
                    # 去掉 ItemIsUserCheckable 标志**不够**：只要 CheckStateRole
                    # 有值（哪怕是被设成 Unchecked），Qt 照样把勾选框画出来。
                    # 必须把这一项数据清成 None 才会真正消失。
                    item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                    item.setData(Qt.CheckStateRole, None)
        finally:
            self.updating_list = False

    def _on_item_check_changed(self, item):
        """勾选状态变了。重建列表/恢复勾选状态时不该走到这里。"""
        if self.updating_list or not self.batch_mode:
            return
        bookmark_id = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.checked_ids.add(bookmark_id)
        else:
            self.checked_ids.discard(bookmark_id)
        self._refresh_action_state()

    def _on_item_pressed(self, item):
        """记下按下时的勾选状态，用来区分「点了勾选框」和「点了整行」。"""
        self._press_state = (item, item.checkState())

    def _on_item_clicked(self, item):
        """批量模式下点整行也能切换勾选。

        这里要绕开一个坑：点那个小方框本身时，Qt 已经先把状态翻转好了，
        并照样发 itemClicked。无条件再翻一次就变成「点了没反应」。
        所以按下和抬起之间状态变过 = 点的是勾选框，交给 Qt，不再动。
        """
        if not self.batch_mode or self.updating_list:
            return
        pressed_item, pressed_state = getattr(self, "_press_state", (None, None))
        if pressed_item is item and item.checkState() != pressed_state:
            return
        checked = item.checkState() == Qt.Checked
        item.setCheckState(Qt.Unchecked if checked else Qt.Checked)

    def select_all_items(self):
        """全选 / 全不选当前列表里看得见的条目。"""
        visible = {self.list_widget.item(row).data(Qt.UserRole)
                   for row in range(self.list_widget.count())}
        if visible and visible <= self.checked_ids:
            self.checked_ids -= visible
        else:
            self.checked_ids |= visible
        self._apply_check_flags()
        self._refresh_action_state()

    def action_targets(self):
        """批量操作作用在哪些条目上：一律按**列表顺序**返回。

        顺序按列表来是因为复制出来的网址得跟眼睛看到的一致；
        只按"勾选顺序"的话，先勾下面再勾上面，复制出来就是反的。
        """
        result = []
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.data(Qt.UserRole) in self.checked_ids:
                one = self.store.find(item.data(Qt.UserRole))
                if one is not None:
                    result.append(one)
        return result

    def _refresh_action_state(self):
        """批量按钮的可用状态与文字，以及徽标里的「已勾选 N」。"""
        count = len(self.action_targets()) if self.batch_mode else 0
        self.batch_copy_button.setEnabled(count > 0)
        self.batch_delete_button.setEnabled(count > 0)
        self.batch_copy_button.setText(
            "复制网址（%d）" % count if count else "复制网址")
        self.batch_delete_button.setText("删除（%d）" % count if count else "删除")

        # 全都勾上了就把「全选」改成「全不选」
        visible = {self.list_widget.item(row).data(Qt.UserRole)
                   for row in range(self.list_widget.count())}
        all_checked = bool(visible) and visible <= self.checked_ids
        self.select_all_button.setText("全不选" if all_checked else "全选")

        base = getattr(self, "_badge_text", "—")
        if self.batch_mode and count:
            refresh_badge(self.count_badge, "%s · 已勾选 %d" % (base, count), "warn")
        else:
            refresh_badge(self.count_badge, base, "normal")

    def copy_from_item(self, item):
        one = self.store.find(item.data(Qt.UserRole))
        if one is not None:
            self._copy_one(one)

    def copy_selected(self):
        """批量复制：勾选的条目一行一个网址。"""
        ones = self.action_targets()
        if not ones:
            return
        urls = [url for url in (core.normalize_url(one.url) for one in ones) if url]
        if not urls:
            self.set_status("✗ 选中的条目都还没有有效网址")
            return
        QApplication.clipboard().setText("\n".join(urls))
        if len(urls) == 1:
            self.set_status("✓ 网址已复制")
        else:
            self.set_status("✓ 已复制 %d 个网址" % len(urls))

    def delete_selected(self):
        """批量删除。数量一到多都走这里，确认框里说清楚删几条。"""
        ones = self.action_targets()
        if not ones:
            return
        if len(ones) == 1:
            question = "确定删除「%s」吗？" % ones[0].display_title()
        else:
            question = "确定删除勾选的 %d 条收藏吗？删除后不能恢复。" % len(ones)
        if QMessageBox.question(
            self, "删除收藏", question,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return

        removed_ids = {one.bookmark_id for one in ones}
        for one in ones:
            self.store.remove(one)
        self.store.save()
        # 删掉的条目要从勾选集合里摘掉，否则编号会一直挂着已不存在的 id
        self.checked_ids -= removed_ids
        # 编辑器里正开着的那条如果也在删除之列，就不能再留着它的内容了
        if self.current_id in removed_ids:
            self.current_id = ""
            self.flush_pending_stop()
        self.refresh_list()
        if self.current_id and self._row_of(self.current_id) < 0:
            self.clear_editor()
        self.set_status("已删除 %d 条收藏" % len(ones) if len(ones) > 1
                        else "已删除该收藏")

    def flush_pending_stop(self):
        """停止待写定时器。删除之后不能再让它把旧内容写回去。"""
        if self.save_timer.isActive():
            self.save_timer.stop()

    def _copy_one(self, one):
        url = core.normalize_url(one.url)
        if not url:
            self.set_status("✗ 这条还没有有效的网址")
            return
        QApplication.clipboard().setText(url)
        self.set_status("✓ 网址已复制")

    def copy_current(self):
        one = self.store.find(self.current_id)
        if one is not None:
            self._copy_one(one)

    def delete_current(self):
        one = self.store.find(self.current_id)
        if one is None:
            return
        if QMessageBox.question(
            self, "删除收藏",
            f"确定删除「{one.display_title()}」吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.store.remove(one)
        self.store.save()
        self.current_id = ""
        self.flush_pending_stop()
        self.refresh_list()
        self.set_status("已删除该收藏")

    def show_menu(self, position):
        item = self.list_widget.itemAt(position)
        if item is None:
            return
        one = self.store.find(item.data(Qt.UserRole))
        if one is None:
            return
        checked = len(self.action_targets()) if self.batch_mode else 0
        menu = QMenu(self)
        menu.addAction("在浏览器中打开", lambda: self.open_bookmark(one))
        if checked > 1:
            # 批量模式下勾了好几条，右键也给一份批量入口
            menu.addAction("复制勾选的 %d 条网址" % checked, self.copy_selected)
            menu.addSeparator()
            menu.addAction("删除勾选的 %d 条" % checked, self.delete_selected)
            menu.exec_(self.list_widget.viewport().mapToGlobal(position))
            return
        menu.addAction("复制网址", lambda: self._copy_from_menu(one))
        menu.addSeparator()
        menu.addAction("删除这条", lambda: self._delete_from_menu(one))
        menu.exec_(self.list_widget.viewport().mapToGlobal(position))

    def _copy_from_menu(self, one):
        self._copy_one(one)

    def _delete_from_menu(self, one):
        self.select_bookmark(one)
        self.delete_current()

    # ---------------- 导入 / 导出 ----------------
    def import_bookmarks(self):
        """从 Chrome/Edge/Firefox 导出的 bookmarks.html 导入。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择浏览器导出的书签文件", "",
            "书签文件 (*.html *.htm);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as error:
            QMessageBox.warning(self, "读取失败", f"打不开这个文件：\n{error}")
            return

        links = core.parse_bookmarks_html(text)
        if not links:
            QMessageBox.information(
                self, "没有找到书签",
                "这个文件里没有解析到书签。\n\n"
                "请确认是从浏览器「书签管理器 → 导出书签」得到的 HTML 文件。",
            )
            return

        added = 0
        skipped = 0
        categories = set()
        for link in links:
            normalized = core.normalize_url(link["url"])
            if not normalized or self.store.has_url(normalized):
                skipped += 1
                continue
            # 浏览器里的文件夹直接当分类带过来
            category = (link.get("category") or "").strip()
            self.store.add(title=link["title"], url=normalized,
                           note=link.get("note", ""), category=category)
            if category:
                categories.add(category)
            added += 1

        if added:
            self.store.save()
            self.search_edit.clear()
            self.refresh_list()
        summary = f"导入 {added} 条"
        if categories:
            summary += f"，来自 {len(categories)} 个分类"
        if skipped:
            summary += f"，跳过 {skipped} 条（重复或非 http 链接）"
        self.set_status("✓ " + summary)
        QMessageBox.information(self, "导入完成", summary)

    def export_bookmarks(self):
        if not self.store.bookmarks:
            self.set_status("还没有收藏可以导出")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出书签", "hilltools_bookmarks.html",
            "书签文件 (*.html);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(core.to_bookmarks_html(self.store.ordered()))
        except OSError as error:
            QMessageBox.warning(self, "导出失败", f"写不了这个文件：\n{error}")
            return
        self.set_status(f"✓ 已导出 {len(self.store.bookmarks)} 条到 {os.path.basename(path)}")

    def flush_pending(self):
        """有没落盘的改动就立刻写。"""
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.save_now()

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        # 没有页底状态行，信息交给窗口状态栏（main._wrap_status 会接住）
        if self.status_label is not None:
            self.status_label.setText(text)

    def on_show(self):
        pass

    def on_hide(self):
        self.flush_pending()

    def stop(self):
        self.flush_pending()
        self.store.save()
