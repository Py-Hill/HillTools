# -*- coding: utf-8 -*-
"""Skills 收藏与管理：左侧列表、右侧编辑，改动自动落盘。

和网址收藏夹一个套路：停笔 0.8 秒后写盘，列表支持勾选批量导出/删除。
区别在内容 —— skill 的正文就是一份 SKILL.md，正文为空的不算收藏，不落盘。
"""

import math
import os
import threading
import time

from PyQt5.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt,
                          QTimer, pyqtSignal)
from PyQt5.QtGui import (QBrush, QColor, QFont, QIcon, QPainter, QPen,
                         QRadialGradient)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_ago, now_text
from tools import skill_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader

ALL_CATEGORY = "全部"
SKILL_DESC_ROLE = Qt.UserRole + 10


class SkillListDelegate(QStyledItemDelegate):
    """Skill 列表项：第一行名称，第二行小字描述。"""

    def paint(self, painter, option, index):
        view_option = QStyleOptionViewItem(option)
        self.initStyleOption(view_option, index)
        view_option.text = ""
        view_option.icon = QIcon()
        style = view_option.widget.style() if view_option.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, view_option, painter,
                          view_option.widget)

        left = option.rect.left() + 10
        if index.data(Qt.CheckStateRole) is not None:
            left += 24
        width = max(0, option.rect.right() - 10 - left)
        if width <= 0:
            return

        painter.save()
        title = str(index.data(Qt.DisplayRole) or "")
        title_font = QFont(option.font)
        painter.setFont(title_font)
        title_metrics = painter.fontMetrics()
        title_height = title_metrics.height()
        painter.setPen(QColor(app_theme.COLOR_TEXT))
        painter.drawText(
            QRect(left, option.rect.top() + 6, width, title_height),
            Qt.AlignLeft | Qt.AlignVCenter,
            title_metrics.elidedText(title, Qt.ElideRight, width),
        )

        description = str(index.data(SKILL_DESC_ROLE) or "")
        desc_font = QFont(option.font)
        point_size = option.font.pointSizeF()
        if point_size <= 0:
            point_size = 9.0
        desc_font.setPointSizeF(max(7.0, point_size - 1.5))
        painter.setFont(desc_font)
        desc_metrics = painter.fontMetrics()
        selected = bool(option.state & QStyle.State_Selected)
        painter.setPen(QColor(app_theme.COLOR_TEXT if selected
                              else app_theme.COLOR_TEXT_DIM))
        painter.drawText(
            QRect(left, option.rect.top() + 6 + title_height + 1,
                  width, desc_metrics.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            desc_metrics.elidedText(description, Qt.ElideRight, width),
        )
        painter.restore()

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        return QSize(max(80, hint.width()), 50)


class BlackHoleOverlay(QWidget):
    """拖入文件时的黑洞吸入动画，覆盖整个 Skills 页面。"""

    absorb_done = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.phase = "idle"
        self.ticks = 0
        self.progress = 0.0
        self.count = 0
        self.cursor = None
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        self.hide()

    def start_drag(self, count=1):
        self.phase = "drag"
        self.ticks = 0
        self.progress = 0.0
        self.count = count
        self.cursor = None
        self.show()
        self.raise_()
        self.timer.start()

    def move_cursor(self, position):
        if self.phase != "drag":
            return
        margin_x = min(130, max(40, self.width() // 2 - 1))
        margin_y = min(170, max(40, self.height() // 2 - 1))
        x = min(max(position.x(), margin_x), max(margin_x, self.width() - margin_x))
        y = min(max(position.y(), margin_y), max(margin_y, self.height() - margin_y))
        self.cursor = QPoint(x, y)
        self.update()

    def start_absorb(self, count=1):
        self.phase = "absorb"
        self.progress = 0.0
        self.count = count
        self.ticks = 0
        self.show()
        self.raise_()
        self.timer.start()

    def cancel_drag(self):
        if self.phase == "drag":
            self.phase = "idle"
            self.timer.stop()
            self.hide()

    def _tick(self):
        self.ticks += 1
        if self.phase == "absorb":
            self.progress = min(1.0, self.progress + 0.025)
            if self.progress >= 1.0:
                self.timer.stop()
                self.phase = "idle"
                self.hide()
                self.absorb_done.emit()
                return
        self.update()

    def paintEvent(self, event):
        if self.phase == "idle":
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 95 if self.phase == "drag" else 145))

        center = (QPointF(self.cursor) if self.phase == "drag" and self.cursor
                  else QPointF(self.rect().center()))
        pulse = 0.5 + 0.5 * math.sin(self.ticks * 0.12)
        if self.phase == "absorb":
            grow = 1.0 + 0.35 * self.progress
            spin = 0.22 + 0.55 * self.progress
        else:
            grow = 1.0 + 0.04 * pulse
            spin = 0.05
        radius = 58.0 * grow

        glow = QRadialGradient(center, radius * 2.6)
        glow.setColorAt(0.0, QColor(255, 170, 60, 85))
        glow.setColorAt(0.42, QColor(80, 120, 255, 55))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(glow))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, radius * 2.6, radius * 2.6)

        painter.save()
        painter.translate(center)
        angle = self.ticks * 4.0 * spin
        for index, scale in enumerate((1.0, 1.35, 1.7)):
            painter.save()
            painter.rotate(angle + index * 28)
            color = QColor(255, 185, 95) if index == 0 else QColor(120, 160, 255)
            color.setAlpha(170 - index * 35)
            painter.setPen(QPen(color, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QRectF(-radius * scale, -radius * 0.34 * scale,
                                       radius * 2 * scale, radius * 0.68 * scale))
            painter.restore()
        painter.restore()

        painter.setPen(Qt.NoPen)
        for index in range(26):
            swirl = (index * 0.137 + self.ticks * (0.012 if self.phase == "drag" else 0.05)) % 1.0
            theta = index * 2.399 + self.ticks * (0.025 if self.phase == "drag" else 0.08)
            distance = radius * (2.45 - 1.9 * swirl)
            px = center.x() + math.cos(theta) * distance
            py = center.y() + math.sin(theta) * distance * 0.58
            alpha = int(220 * (1.0 - swirl * 0.75))
            painter.setBrush(QColor(255, 205, 130, max(30, alpha)))
            painter.drawEllipse(QPointF(px, py), 2.2, 2.2)

        core = QRadialGradient(center, radius)
        core.setColorAt(0.0, QColor(0, 0, 0, 255))
        core.setColorAt(0.72, QColor(3, 5, 10, 255))
        core.setColorAt(1.0, QColor(20, 26, 40, 255))
        painter.setBrush(QBrush(core))
        painter.setPen(QPen(QColor(255, 175, 85, 190), 2))
        painter.drawEllipse(center, radius, radius)

        title_font = QFont()
        title_font.setPointSize(12)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#ffffff"))
        text_rect = QRect(self.rect().left(), int(center.y() + radius + 34),
                          self.width(), 28)
        if self.phase == "absorb":
            title = "正在吸入…"
            subtitle = "已吸入 %d 个文件/文件夹" % self.count
        else:
            title = "松手投入黑洞导入"
            subtitle = "松开鼠标即可自动识别并导入"
        painter.drawText(text_rect, Qt.AlignCenter, title)
        sub_font = QFont()
        sub_font.setPointSize(9)
        painter.setFont(sub_font)
        painter.setPen(QColor("#d6dbe8"))
        painter.drawText(text_rect.adjusted(0, 26, 0, 26), Qt.AlignCenter, subtitle)
        painter.end()


class SuccessToast(QDialog):
    """导入成功提示：无按钮，1 秒后自动消失。"""

    def __init__(self, parent, text="导入成功"):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool
                            | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("ToastCard")
        card.setStyleSheet(
            "QFrame#ToastCard { background:%s; border:1px solid %s;"
            " border-radius:14px; }"
            % (app_theme.COLOR_PANEL, app_theme.COLOR_SUCCESS)
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 10, 22, 10)
        row.setSpacing(10)
        mark = QLabel("✓")
        mark.setStyleSheet(
            "color:%s; font-size:18px; font-weight:700; background:transparent;"
            % app_theme.COLOR_SUCCESS)
        message = QLabel(text)
        message.setStyleSheet(
            "color:%s; font-size:12pt; font-weight:600; background:transparent;"
            % app_theme.COLOR_TEXT)
        row.addWidget(mark)
        row.addWidget(message)
        layout.addWidget(card)
        self.adjustSize()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.close)

    def showEvent(self, event):
        super().showEvent(event)
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None:
            point = parent.mapToGlobal(parent.rect().center())
            self.move(point.x() - self.width() // 2,
                      point.y() - self.height() // 2)
        self.timer.start()

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)


class SkillPage(QWidget):
    """Skills 收藏与管理页。"""

    scan_done = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.store = core.SkillStore()
        self.current_id = ""
        self.loading = False
        self.batch_mode = False
        self.checked_ids = set()
        self.updating_list = False
        self.alive = True
        self.scanning = False
        self.worker_thread = None
        self._pending_drop_paths = []
        self._toast = None

        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(app_config.NOTE_AUTOSAVE_MS)
        self.save_timer.timeout.connect(self.save_now)

        self.setAcceptDrops(True)
        self.scan_done.connect(self._on_scan_done)
        self._build_ui()
        for widget in (self.list_widget, self.body_edit, self.name_edit,
                       self.desc_edit, self.category_edit):
            widget.setAcceptDrops(False)
            widget.installEventFilter(self)
        for viewport in (self.list_widget.viewport(), self.body_edit.viewport()):
            viewport.setAcceptDrops(False)
            viewport.installEventFilter(self)

        self.black_hole = BlackHoleOverlay(self)
        self.black_hole.setGeometry(self.rect())
        self.black_hole.setAcceptDrops(True)
        self.black_hole.installEventFilter(self)
        self.black_hole.absorb_done.connect(self._on_absorb_done)

        self.store.load()
        self.refresh_list()
        if self.store.skills:
            self.select_skill(self.store.ordered()[0])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "black_hole"):
            self.black_hole.setGeometry(self.rect())

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "Skills 收藏与管理",
            "收藏和管理 SKILL.md：可分类、搜索、扫描本机、拖入导入导出，数据只存本机",
            self,
        )
        header.add_button("新建 Skill", self.new_skill, "primary")
        self.scan_button = header.add_button(
            "扫描本机 Skill", self.scan_local_skills,
            tooltip="扫描常见本机 Skill 目录，自动导入还没收藏的条目")
        self.import_button = header.add_button("导入", self.import_skills)
        header.add_button("导出当前", self.export_current)
        layout.addWidget(header)

        panes = QHBoxLayout()
        panes.setSpacing(14)
        panes.addWidget(self._build_list(), 1)
        panes.addWidget(self._build_editor(), 2)
        layout.addLayout(panes, 1)

    def _build_list(self):
        card = Card(self, padding=12, spacing=8)

        top = QHBoxLayout()
        title = QLabel("全部 Skill")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.count_badge = make_badge("—")
        top.addWidget(self.count_badge)

        self.batch_button = QPushButton("批量操作")
        self.batch_button.setCheckable(True)
        self.batch_button.setToolTip("进入批量模式，逐条勾选后统一导出或删除")
        self.batch_button.clicked.connect(self.toggle_batch_mode)
        top.addWidget(self.batch_button)
        card.body.addLayout(top)

        self.batch_bar = QWidget()
        batch_row = QHBoxLayout(self.batch_bar)
        batch_row.setContentsMargins(0, 0, 0, 0)
        batch_row.setSpacing(6)

        self.select_all_button = QPushButton("全选")
        self.select_all_button.clicked.connect(self.select_all_items)
        batch_row.addWidget(self.select_all_button)

        self.batch_export_button = QPushButton("导出")
        self.batch_export_button.setToolTip("把勾选的 skill 导出成目录")
        self.batch_export_button.clicked.connect(self.export_selected)
        batch_row.addWidget(self.batch_export_button, 1)

        self.batch_delete_button = QPushButton("删除")
        self.batch_delete_button.setProperty("variant", "danger")
        self.batch_delete_button.clicked.connect(self.delete_selected)
        batch_row.addWidget(self.batch_delete_button)

        self.batch_bar.setVisible(False)
        card.body.addWidget(self.batch_bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索名称 / 描述 / 内容…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh_list)
        card.body.addWidget(self.search_edit)

        self.category_combo = QComboBox()
        self.category_combo.currentIndexChanged.connect(self.refresh_list)
        card.body.addWidget(self.category_combo)

        self.drop_zone = QLabel("把 Skill 文件 / 文件夹 / .zip 拖到这里导入")
        self.drop_zone.setObjectName("Hint")
        self.drop_zone.setAlignment(Qt.AlignCenter)
        self.drop_zone.setMinimumHeight(46)
        self.drop_zone.setAcceptDrops(True)
        self.drop_zone.installEventFilter(self)
        card.body.addWidget(self.drop_zone)
        self._apply_drop_zone_style()

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        self.list_widget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list_widget.setUniformItemSizes(True)
        self.list_widget.setItemDelegate(SkillListDelegate(self.list_widget))
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_menu)
        self.list_widget.currentItemChanged.connect(self.on_pick)
        self.list_widget.itemChanged.connect(self._on_item_check_changed)
        self.list_widget.itemPressed.connect(self._on_item_pressed)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        card.body.addWidget(self.list_widget, 1)

        self._refresh_action_state()
        return card

    def _build_editor(self):
        card = Card(self, padding=14, spacing=8)

        row = QHBoxLayout()
        row.setSpacing(8)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Skill 名称")
        self.name_edit.textChanged.connect(self.on_edit)
        row.addWidget(self.name_edit, 2)

        self.category_edit = QComboBox()
        self.category_edit.setEditable(True)
        self.category_edit.setInsertPolicy(QComboBox.NoInsert)
        self.category_edit.lineEdit().setPlaceholderText("分类（可选）")
        self.category_edit.currentTextChanged.connect(self.on_edit)
        row.addWidget(self.category_edit, 1)
        card.body.addLayout(row)

        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("一句话描述（SKILL.md 的 description 字段）")
        self.desc_edit.textChanged.connect(self.on_edit)
        card.body.addWidget(self.desc_edit)

        self.body_edit = QPlainTextEdit()
        self.body_edit.setPlaceholderText(
            "SKILL.md 正文（至少要有内容才能收藏）…"
        )
        self.body_edit.setStyleSheet(
            "font-family:'Cascadia Mono','Consolas',monospace; font-size:10.5pt;"
        )
        self.body_edit.textChanged.connect(self.on_edit)
        card.body.addWidget(self.body_edit, 1)

        self.files_label = QLabel("")
        self.files_label.setObjectName("Hint")
        self.files_label.setWordWrap(True)
        card.body.addWidget(self.files_label)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("Hint")
        bottom.addWidget(self.meta_label, 1)

        self.save_badge = make_badge("已保存", "ok")
        bottom.addWidget(self.save_badge)

        self.export_button = QPushButton("导出这条")
        self.export_button.clicked.connect(self.export_current)
        bottom.addWidget(self.export_button)

        self.delete_button = QPushButton("删除")
        self.delete_button.setProperty("variant", "danger")
        self.delete_button.clicked.connect(self.delete_current)
        bottom.addWidget(self.delete_button)
        card.body.addLayout(bottom)
        return card

    # ---------------- 列表 ----------------
    def refresh_list(self):
        keyword = self.search_edit.text()
        category = self.category_combo.currentData()
        skills = self.store.search(keyword, category)
        keep = self.current_id

        self._refresh_categories()
        self._refresh_category_combo(category)

        self.updating_list = True
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for skill in skills:
            item = QListWidgetItem()
            prefix = "📁 %s · " % skill.category if skill.category else ""
            label = skill.name if skill.is_ready() else skill.name + "（空）"
            item.setText(prefix + label)
            item.setData(Qt.UserRole, skill.skill_id)
            item.setData(SKILL_DESC_ROLE, self._skill_description(skill))
            item.setSizeHint(QSize(0, 50))
            tooltip = skill.preview(160)
            if skill.category:
                tooltip = "【%s】\n%s" % (skill.category, tooltip)
            item.setToolTip(tooltip)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self.updating_list = False
        self._apply_check_flags()

        counts = self.store.counts()
        text = "%d 条" % counts["total"]
        if counts["ready"] != counts["total"]:
            text += " · 有效 %d" % counts["ready"]
        if keyword or category:
            text += " · 匹配 %d" % len(skills)
        refresh_badge(self.count_badge, text,
                      "warn" if counts["ready"] != counts["total"] else "normal")

        target = self._row_of(keep)
        if target < 0 and self.list_widget.count() > 0:
            target = 0
        if target >= 0:
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(target)
            self.list_widget.blockSignals(False)
            # 原来选中的那条被删了 / 被过滤掉了，或者当前根本没有选中项：
            # 都要把右边编辑器换成列表里这一条，不能继续显示旧内容
            #（那会让编辑框里看着是旧 skill，敲字却因为 current_id 为空而丢失）。
            if not keep or self._row_of(keep) < 0:
                self.select_skill(skills[target])
        else:
            self.clear_editor()

    def _refresh_categories(self):
        """把已有分类塞进右侧那个可编辑下拉，方便直接选。"""
        current = self.category_edit.currentText()
        self.category_edit.blockSignals(True)
        self.category_edit.clear()
        self.category_edit.addItem("")
        for name in self.store.categories():
            if name != "未分类":
                self.category_edit.addItem(name)
        self.category_edit.setCurrentText(current)
        self.category_edit.blockSignals(False)

    def _refresh_category_combo(self, keep):
        names = [ALL_CATEGORY] + self.store.categories()
        current = keep or ALL_CATEGORY
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        for name in names:
            self.category_combo.addItem(name, name if name != ALL_CATEGORY else "")
        index = self.category_combo.findData("" if current == ALL_CATEGORY else current)
        self.category_combo.setCurrentIndex(max(0, index))
        self.category_combo.blockSignals(False)

    def _row_of(self, skill_id):
        for row in range(self.list_widget.count()):
            if self.list_widget.item(row).data(Qt.UserRole) == skill_id:
                return row
        return -1

    def _skill_description(self, skill):
        text = (skill.description or "").strip()
        if not text:
            text = skill.preview(120).strip()
        return text or "（无描述）"

    def on_pick(self, current, previous):
        if current is None:
            return
        skill = self.store.find(current.data(Qt.UserRole))
        if skill is not None:
            self.select_skill(skill)

    def select_skill(self, skill):
        self.current_id = skill.skill_id
        self.loading = True
        self.name_edit.setText(skill.name)
        self.category_edit.setCurrentText(skill.category)
        self.desc_edit.setText(skill.description)
        self.body_edit.setPlainText(skill.body)
        self.loading = False
        self._refresh_meta(skill)

        row = self._row_of(skill.skill_id)
        if row >= 0 and self.list_widget.currentRow() != row:
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(row)
            self.list_widget.blockSignals(False)

    def _refresh_meta(self, skill):
        parts = ["%d 字" % skill.char_count()]
        if skill.file_count():
            parts.append("附件 %d 个" % skill.file_count())
        parts.append("更新于 %s" % human_ago(skill.updated))
        self.meta_label.setText(" · ".join(parts))
        self._refresh_files_label(skill)
        if skill.is_ready():
            refresh_badge(self.save_badge, "已保存", "ok")
        else:
            refresh_badge(self.save_badge, "内容为空", "warn")

    def _refresh_files_label(self, skill):
        """把附件路径列出来，让人一眼看出 assets/scripts 有没有带进来。"""
        names = sorted(skill.files) if skill is not None else []
        if not names:
            text = "附件：无（只包含 SKILL.md）"
        else:
            shown = "、".join(names[:8])
            if len(names) > 8:
                shown += " 等共 %d 个" % len(names)
            text = "附件 %d 个：%s" % (len(names), shown)
        self.files_label.setText(text)
        self.files_label.setToolTip("\n".join(names))

    def clear_editor(self):
        self.current_id = ""
        self.loading = True
        self.name_edit.clear()
        self.category_edit.setCurrentText("")
        self.desc_edit.clear()
        self.body_edit.setPlainText("")
        self.loading = False
        self.meta_label.setText("")
        self._refresh_files_label(None)
        refresh_badge(self.save_badge, "无内容", "normal")

    # ---------------- 编辑 ----------------
    def on_edit(self):
        if self.loading or not self.current_id:
            return
        skill = self.store.find(self.current_id)
        if skill is None:
            return
        skill.name = self.name_edit.text().strip() or "未命名 Skill"
        skill.category = self.category_edit.currentText().strip()
        skill.description = self.desc_edit.text().strip()
        skill.body = self.body_edit.toPlainText()
        skill.updated = time.time()
        refresh_badge(self.save_badge,
                      "未保存" if skill.is_ready() else "内容为空", "warn")
        editing = ["%d 字" % skill.char_count()]
        if skill.file_count():
            editing.append("附件 %d 个" % skill.file_count())
        self.meta_label.setText(" · ".join(editing) + " · 正在编辑")
        self._sync_list_text()
        self.save_timer.start()

    def save_now(self):
        if not self.current_id:
            return
        skill = self.store.find(self.current_id)
        if skill is None:
            return

        if not skill.is_ready():
            # 没有正文就不算一条 skill，不落盘 —— 列表里留着的那条空壳
            # 在刷新/切走时会被清掉
            refresh_badge(self.save_badge, "内容为空，未保存", "warn")
            self.set_status("✗ 正文为空，这一条不会保存")
            self._sync_list_text()
            return

        try:
            self.store.save()
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
            return
        refresh_badge(self.save_badge, "已保存", "ok")
        self._refresh_meta(skill)
        self._sync_list_text()
        counts = self.store.counts()
        text = "%d 条" % counts["total"]
        if counts["ready"] != counts["total"]:
            text += " · 有效 %d" % counts["ready"]
        refresh_badge(self.count_badge, text,
                      "warn" if counts["ready"] != counts["total"] else "normal")
        self.set_status("✓ 已保存 · %s" % now_text())

    def _sync_list_text(self):
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            skill = self.store.find(item.data(Qt.UserRole))
            if skill is None:
                continue
            prefix = "📁 %s · " % skill.category if skill.category else ""
            label = skill.name if skill.is_ready() else skill.name + "（空）"
            item.setText(prefix + label)
            item.setData(SKILL_DESC_ROLE, self._skill_description(skill))
            tooltip = skill.preview(160)
            if skill.category:
                tooltip = "【%s】\n%s" % (skill.category, tooltip)
            item.setToolTip(tooltip)

    # ---------------- 增删 ----------------
    def new_skill(self):
        self.flush_pending()
        self._drop_empty_skills()
        # 空条目故意不落盘：没有正文就不算收藏，写进去只会在文件里留个壳
        skill = self.store.add(core.Skill({"name": "未命名 Skill"}))
        self.search_edit.clear()
        self.refresh_list()
        self.select_skill(skill)
        self.body_edit.setFocus()
        self.set_status("新建了一条，写上 SKILL.md 正文才会保存")

    def _drop_empty_skills(self):
        """没有正文的条目不算收藏，刷新前清掉。"""
        empties = [s for s in self.store.skills if not s.is_ready()]
        for skill in empties:
            if skill.skill_id == self.current_id:
                self.current_id = ""
            self.store.remove(skill)

    def delete_current(self):
        skill = self.store.find(self.current_id)
        if skill is None:
            return
        if QMessageBox.question(
            self, "删除 Skill",
            "确定删除「%s」吗？删除后不能恢复。" % skill.name,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.store.remove(skill)
        self.current_id = ""
        try:
            self.store.save()
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
        self.refresh_list()
        self.set_status("已删除「%s」" % skill.name)

    # ---------------- 导入 / 导出 ----------------
    def import_skills(self):
        menu = QMenu(self)
        menu.addAction("导入 .md / SKILL.md 文件…", self._import_files)
        menu.addAction("导入 ZIP 压缩包…", self._import_zip)
        menu.addAction("导入 Skill 文件夹（含 assets/scripts）…", self._import_folder)
        anchor = self.import_button.mapToGlobal(
            QPoint(0, self.import_button.height() + 4))
        menu.exec_(anchor)

    def _import_zip(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Skill ZIP 压缩包", "",
            "ZIP 压缩包 (*.zip);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            imported = self.store.import_path(path)
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
            return
        self._finish_import(imported, [])

    def _import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择 SKILL.md 或任意 .md", "",
            "Markdown (*.md);;所有文件 (*.*)",
        )
        if not paths:
            return
        imported, failed = [], []
        for path in paths:
            try:
                imported.extend(self.store.import_path(path))
            except core.SkillError as error:
                failed.append(str(error))
        self._finish_import(imported, failed)

    def _import_folder(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择包含 SKILL.md 的目录（或其父目录）"
        )
        if not directory:
            return
        try:
            imported = self.store.import_path(directory)
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
            return
        self._finish_import(imported, [])

    def _finish_import(self, imported, failed):
        if not imported:
            if failed:
                self.set_status("✗ 没有导入任何 skill：%s" % failed[0])
                return
            self.set_status("✗ 没有导入任何 skill")
            return
        for skill in imported:
            self.store.add(skill)
        try:
            self.store.save()
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
            return
        self.refresh_list()
        if imported:
            self.select_skill(imported[0])
        message = "✓ 已导入 %d 条" % len(imported)
        files = sum(skill.file_count() for skill in imported)
        if files:
            message += "，共 %d 个附件" % files
        if failed:
            message += "，%d 条失败" % len(failed)
        self.set_status(message)
        self._show_success_popup("导入成功")

    def _show_success_popup(self, text="导入成功"):
        if self._toast is not None:
            try:
                self._toast.close()
                self._toast.deleteLater()
            except RuntimeError:
                pass
        self._toast = SuccessToast(self, text)
        self._toast.show()

    def import_dropped_paths(self, paths):
        """处理拖进窗口的文件 / 文件夹 / ZIP。"""
        imported = []
        failed = []
        for path in paths:
            if not os.path.exists(path):
                failed.append("路径不存在：%s" % path)
                continue
            try:
                imported.extend(self.store.import_path(path))
            except core.SkillError as error:
                failed.append(str(error))
        if imported or failed:
            self._finish_import(imported, failed)
        return imported, failed

    # ---------------- 拖入导入 ----------------
    def _drag_local_paths(self, event):
        mime = event.mimeData()
        if not mime or not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]

    def dragEnterEvent(self, event):
        paths = self._drag_local_paths(event)
        if paths:
            self.black_hole.start_drag(len(paths))
            self.black_hole.move_cursor(event.pos())
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._drag_local_paths(event):
            self.black_hole.move_cursor(event.pos())
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.black_hole.cancel_drag()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        paths = self._drag_local_paths(event)
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self._start_drop_import(paths)

    def _start_drop_import(self, paths):
        if self.black_hole.phase == "absorb":
            return
        self._pending_drop_paths = list(paths)
        self.black_hole.start_absorb(len(paths))

    def _on_absorb_done(self):
        paths = self._pending_drop_paths
        self._pending_drop_paths = []
        if paths:
            self.set_status("正在导入拖入的 Skill…")
            self.import_dropped_paths(paths)

    def _update_drag_cursor(self, event, watched):
        position = event.pos()
        if isinstance(watched, QWidget) and watched is not self:
            position = watched.mapTo(self, position)
        self.black_hole.move_cursor(position)

    def eventFilter(self, watched, event):
        """让列表、编辑框和拖放区都能接收文件拖入。"""
        if event.type() == QEvent.DragLeave:
            position = event.pos()
            if isinstance(watched, QWidget) and watched is not self:
                position = watched.mapTo(self, position)
            if not self.rect().contains(position):
                self.black_hole.cancel_drag()
            return False
        if event.type() in (QEvent.DragEnter, QEvent.DragMove,
                            QEvent.Drop):
            paths = self._drag_local_paths(event)
            if not paths:
                return False
            if event.type() == QEvent.Drop:
                event.acceptProposedAction()
                self._start_drop_import(paths)
            else:
                if event.type() == QEvent.DragEnter:
                    self.black_hole.start_drag(len(paths))
                self._update_drag_cursor(event, watched)
                event.acceptProposedAction()
            return True
        return super().eventFilter(watched, event)

    def _apply_drop_zone_style(self):
        self.drop_zone.setStyleSheet(
            "QLabel {"
            " border: 1px dashed %s;"
            " border-radius: 8px;"
            " color: %s;"
            " padding: 8px;"
            " background: transparent;"
            "}"
            % (app_theme.COLOR_BORDER, app_theme.COLOR_TEXT_DIM)
        )

    def refresh_theme(self):
        self._apply_drop_zone_style()

    # ---------------- 扫描本机 Skill ----------------
    def scan_local_skills(self):
        if self.scanning:
            return
        self.scanning = True
        self.scan_button.setEnabled(False)
        self.scan_button.setText("扫描中…")
        self.set_status("正在扫描本机 Skill 目录…")
        sources, names = core.existing_skill_keys(self.store.skills)

        def run():
            try:
                result = core.scan_local_skills(sources, names)
            except Exception as error:
                result = ([], 0, ["扫描出错：%s" % error], [])
            if self.alive:
                self.scan_done.emit(result)

        thread = threading.Thread(target=run, daemon=True)
        self.worker_thread = thread
        thread.start()

    def _on_scan_done(self, result):
        imported, skipped, failed, roots = result
        self.scanning = False
        self.scan_button.setEnabled(True)
        self.scan_button.setText("扫描本机 Skill")
        if not roots:
            self.set_status("没有找到本机 Skill 目录")
            return
        if imported:
            for skill in imported:
                self.store.add(skill)
            try:
                self.store.save()
            except core.SkillError as error:
                self.set_status("✗ %s" % error)
                return
            self.refresh_list()
            self.select_skill(imported[0])
            message = "✓ 已扫描并导入 %d 个新 Skill" % len(imported)
            if skipped:
                message += "，跳过 %d 个已存在" % skipped
            if failed:
                message += "，%d 个失败" % len(failed)
            self.set_status(message)
            return
        if failed and not skipped:
            self.set_status("扫描失败：%s" % failed[0])
        else:
            message = "没有发现新的 Skill"
            if skipped:
                message += "（%d 个已存在）" % skipped
            if failed:
                message += "，%d 个失败" % len(failed)
            self.set_status(message)

    def export_current(self):
        skill = self.store.find(self.current_id)
        if skill is None:
            self.set_status("✗ 先选中一条再导出")
            return
        self._export([skill])

    def export_selected(self):
        skills = [s for s in self.store.skills if s.skill_id in self.checked_ids]
        if not skills:
            self.set_status("✗ 先勾选要导出的条目")
            return
        self._export(skills)

    def _export(self, skills):
        directory = QFileDialog.getExistingDirectory(
            self, "导出到哪个目录（会各自建一个以名称命名的文件夹）"
        )
        if not directory:
            return
        saved, failed = self.store.export_many(skills, directory)
        if saved and not failed:
            self.set_status("✓ 已导出 %d 条到 %s" % (len(saved), directory))
            return
        if saved:
            self.set_status("✓ 导出 %d 条，%d 条失败：%s"
                            % (len(saved), len(failed), failed[0]))
            return
        self.set_status("✗ %s" % (failed[0] if failed else "导出失败"))

    # ---------------- 批量模式 ----------------
    def toggle_batch_mode(self):
        self.batch_mode = not self.batch_mode
        self.batch_button.setText("退出批量" if self.batch_mode else "批量操作")
        if not self.batch_mode:
            self.checked_ids.clear()
        self.batch_bar.setVisible(self.batch_mode)
        self._apply_check_flags()
        self._refresh_action_state()

    def _apply_check_flags(self):
        self.updating_list = True
        try:
            for row in range(self.list_widget.count()):
                item = self.list_widget.item(row)
                if self.batch_mode:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    checked = item.data(Qt.UserRole) in self.checked_ids
                    item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                    item.setData(Qt.CheckStateRole, None)
        finally:
            self.updating_list = False

    def _on_item_check_changed(self, item):
        if self.updating_list or not self.batch_mode:
            return
        skill_id = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.checked_ids.add(skill_id)
        else:
            self.checked_ids.discard(skill_id)
        self._refresh_action_state()

    def _on_item_pressed(self, item):
        self._press_state = (item, item.checkState())

    def _on_item_clicked(self, item):
        if not self.batch_mode or self.updating_list:
            return
        pressed_item, pressed_state = getattr(self, "_press_state", (None, None))
        if pressed_item is item and item.checkState() != pressed_state:
            return
        checked = item.checkState() == Qt.Checked
        item.setCheckState(Qt.Unchecked if checked else Qt.Checked)

    def select_all_items(self):
        if not self.batch_mode:
            return
        rows = [self.list_widget.item(row) for row in range(self.list_widget.count())]
        all_checked = all(
            item.data(Qt.UserRole) in self.checked_ids for item in rows
        ) if rows else False
        for item in rows:
            skill_id = item.data(Qt.UserRole)
            if all_checked:
                self.checked_ids.discard(skill_id)
            else:
                self.checked_ids.add(skill_id)
        self._apply_check_flags()
        self._refresh_action_state()

    def _refresh_action_state(self):
        count = len(self.checked_ids)
        self.batch_export_button.setEnabled(count > 0)
        self.batch_delete_button.setEnabled(count > 0)
        if count:
            self.batch_export_button.setText("导出 %d" % count)
            self.batch_delete_button.setText("删除 %d" % count)
        else:
            self.batch_export_button.setText("导出")
            self.batch_delete_button.setText("删除")

    def delete_selected(self):
        skills = [s for s in self.store.skills if s.skill_id in self.checked_ids]
        if not skills:
            return
        if QMessageBox.question(
            self, "删除 Skill",
            "确定删除勾选的 %d 条吗？删除后不能恢复。" % len(skills),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        for skill in skills:
            if skill.skill_id == self.current_id:
                self.current_id = ""
            self.store.remove(skill)
        self.checked_ids.clear()
        try:
            self.store.save()
        except core.SkillError:
            pass
        self.refresh_list()
        self._refresh_action_state()
        self.set_status("已删除 %d 条" % len(skills))

    def show_menu(self, position):
        item = self.list_widget.itemAt(position)
        if item is None:
            return
        skill = self.store.find(item.data(Qt.UserRole))
        if skill is None:
            return
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        menu.addAction("打开这条", lambda: self.select_skill(skill))
        menu.addAction("导出这条…", lambda: (self.select_skill(skill), self.export_current()))
        copy_path = menu.addAction("复制 Skill 路径",
                                   lambda: self.copy_skill_path(skill))
        copy_path.setToolTip("按当前内容同步成独立目录，并复制目录路径（含 assets/scripts）")
        menu.addAction("复制内容", lambda: self._copy_skill(skill))
        menu.addSeparator()
        menu.addAction("删除这条", lambda: (self.select_skill(skill), self.delete_current()))
        menu.exec_(self.list_widget.viewport().mapToGlobal(position))

    def _copy_skill(self, skill):
        QApplication.clipboard().setText(skill.to_md())
        self.set_status("✓ 已复制「%s」的 SKILL.md" % skill.name)

    def copy_skill_path(self, skill):
        """把这条 skill 同步成独立目录，并复制目录路径。"""
        try:
            path = self.store.materialize_skill(skill)
        except core.SkillError as error:
            self.set_status("✗ %s" % error)
            return
        QApplication.clipboard().setText(path)
        self.set_status("✓ 已同步并复制 Skill 路径：%s" % path)

    def flush_pending(self):
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.save_now()

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        """状态文字交给窗口底部状态栏，页面里不再重复画一行。"""

    def on_show(self):
        # on_hide 可能刚丢掉一条空 skill，回到页面时把列表和选中状态修好
        self.refresh_list()

    def on_hide(self):
        self.flush_pending()
        self._drop_empty_skills()

    def stop(self):
        self.alive = False
        self.flush_pending()
        self._drop_empty_skills()
        try:
            self.store.save()
        except core.SkillError:
            pass
