# -*- coding: utf-8 -*-
"""批量重命名：选目录 → 配规则 → 预览 → 执行，支持撤销。

界面刻意做成「左边文件列表、上方规则条、下方预览表」的形态：
规则一改预览立刻重算，冲突行标红，用户点执行前就能看清结果。
"""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from app_utils import human_bytes
from tools import rename_core as core
from tools.panel_base import make_badge, refresh_badge
from widgets import Card, PageHeader, make_item

STATUS_TEXT = {
    "ok": "待重命名",
    "unchanged": "无变化",
    "empty": "主名为空",
    "conflict": "重名冲突",
}
STATUS_COLOR = {
    "ok": app_theme.COLOR_SUCCESS,
    "unchanged": app_theme.COLOR_TEXT_FAINT,
    "empty": app_theme.COLOR_DANGER,
    "conflict": app_theme.COLOR_DANGER,
}

OPTION_FIELDS = {
    "查找替换": [("old", "查找"), ("new", "替换"),
              ("regex", "正则"), ("first_only", "只替换首个")],
    "添加前缀": [("prefix", "前缀")],
    "添加后缀": [("suffix", "后缀")],
    "序号": [("start", "起始"), ("step", "步长"), ("padding", "补零"),
           ("seq_prefix", "序号前缀"), ("seq_suffix", "序号后缀"),
           ("position", "位置")],
    "大小写": [("case", "方式")],
    "删除字符": [("delete_mode", "方式"), ("delete_count", "个数"),
             ("delete_text", "内容")],
    "扩展名": [("ext_mode", "方式"), ("ext_value", "新扩展名")],
}

POSITIONS = ["替换原名", "放在原名前", "放在原名后"]
DELETE_MODES = ["删除前 N 个", "删除后 N 个", "删除指定内容"]
EXT_MODES = ["改为", "删除"]


class RenamePage(QWidget):
    """批量重命名页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.folder = ""
        self.files = []
        self.plan = []
        self.undo_records = []
        self.option_widgets = {}

        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "批量重命名",
            "选目录后配规则，预览确认无误再执行；每次执行都可以撤销",
            self,
        )
        self.undo_button = header.add_button("撤销上次", self.undo_last, tooltip="把上次重命名的文件改回原名")
        self.undo_button.setEnabled(False)
        header.add_button("执行重命名", self.run_rename, "primary")
        layout.addWidget(header)

        # 预览区要先建：规则区初始化时会调 rebuild_plan()，
        # 那时预览表的控件必须已经存在。
        picker = self._build_picker()
        preview = self._build_preview()
        layout.addWidget(picker)
        layout.addWidget(self._build_rules())
        layout.addWidget(preview, 1)

        self.status_label = QLabel("就绪 · 先选择一个文件夹")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_picker(self):
        card = Card(self, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)

        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("尚未选择文件夹")
        self.folder_edit.setReadOnly(True)
        row.addWidget(self.folder_edit, 1)

        # 用真按钮而不是 QLabel 冒充：QLabel 拿不到 Chip 的 hover 与内边距
        browse = QPushButton("选择文件夹")
        browse.setObjectName("Chip")
        browse.setCursor(Qt.PointingHandCursor)
        browse.clicked.connect(self.pick_folder)
        row.addWidget(browse)
        card.body.addLayout(row)

        second = QHBoxLayout()
        second.setSpacing(8)
        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText("筛选，例如 *.jpg（留空表示全部）")
        self.pattern_edit.setClearButtonEnabled(True)
        self.pattern_edit.setFixedWidth(260)
        self.pattern_edit.textChanged.connect(self.refresh_files)
        self.recursive_check = QCheckBox("包含子文件夹")
        self.recursive_check.stateChanged.connect(self.refresh_files)
        self.dirs_check = QCheckBox("同时处理文件夹名")
        self.dirs_check.stateChanged.connect(self.refresh_files)

        second.addWidget(self._field_label("筛选"))
        second.addWidget(self.pattern_edit)
        second.addWidget(self.recursive_check)
        second.addWidget(self.dirs_check)
        second.addStretch(1)
        card.body.addLayout(second)
        return card

    def _build_rules(self):
        card = Card(self, padding=12, spacing=10)
        top = QHBoxLayout()
        top.setSpacing(8)

        self.rule_combo = QComboBox()
        self.rule_combo.addItems(core.RULE_TYPES)
        self.rule_combo.setFixedWidth(130)
        self.rule_combo.currentIndexChanged.connect(self._on_rule_changed)
        top.addWidget(self._field_label("规则"))
        top.addWidget(self.rule_combo)

        self.rule_hint = QLabel("")
        self.rule_hint.setObjectName("Hint")
        top.addWidget(self.rule_hint, 1)
        card.body.addLayout(top)

        self.options_holder = QWidget()
        self.options_grid = QGridLayout(self.options_holder)
        self.options_grid.setContentsMargins(0, 0, 0, 0)
        self.options_grid.setHorizontalSpacing(10)
        self.options_grid.setVerticalSpacing(8)
        card.body.addWidget(self.options_holder)

        self._build_option_widgets()
        self._on_rule_changed()
        return card

    def _build_option_widgets(self):
        """所有规则的输入控件一次性建好，切换规则时只显示需要的那些。"""
        def line(key, width=150, placeholder=""):
            widget = QLineEdit()
            widget.setFixedWidth(width)
            widget.setPlaceholderText(placeholder)
            widget.textChanged.connect(self.rebuild_plan)
            return widget

        def spin(key, low, high, value, width=88, step=1):
            widget = QSpinBox()
            widget.setRange(low, high)
            widget.setValue(value)
            widget.setFixedWidth(width)
            widget.setSingleStep(step)
            widget.valueChanged.connect(self.rebuild_plan)
            return widget

        def combo(key, items, width=140):
            widget = QComboBox()
            widget.addItems(items)
            widget.setFixedWidth(width)
            widget.currentIndexChanged.connect(self.rebuild_plan)
            return widget

        self.option_widgets = {
            "old": line("old", 180, "要查找的内容"),
            "new": line("new", 180, "替换成"),
            "regex": QCheckBox("正则"),
            "first_only": QCheckBox("只替换首个"),
            "prefix": line("prefix", 180, "加在最前面"),
            "suffix": line("suffix", 180, "加在最后面"),
            "start": spin("start", 0, 999999, 1),
            "step": spin("step", 0, 1000, 1),
            "padding": spin("padding", 0, 10, 3),
            "seq_prefix": line("seq_prefix", 90, "如 -"),
            "seq_suffix": line("seq_suffix", 90, "如 集"),
            "position": combo("position", POSITIONS, 130),
            "case": combo("case", core.CASE_MODES, 130),
            "delete_mode": combo("delete_mode", DELETE_MODES, 150),
            "delete_count": spin("delete_count", 0, 9999, 3),
            "delete_text": line("delete_text", 150, "要删除的内容"),
            "ext_mode": combo("ext_mode", EXT_MODES, 110),
            "ext_value": line("ext_value", 130, "如 jpg"),
        }
        for key, widget in self.option_widgets.items():
            if key in ("regex", "first_only"):
                widget.stateChanged.connect(self.rebuild_plan)

    def _rule_hint(self, kind):
        return {
            "查找替换": "把主名里的内容换成别的，不影响扩展名",
            "添加前缀": "在所有文件名前面加一段文字",
            "添加后缀": "在所有文件名后面、扩展名之前加一段文字",
            "序号": "按列表顺序编号，可只留序号或加在原名前后",
            "大小写": "统一调整主名的大小写",
            "删除字符": "按位置或内容删掉主名里的一段",
            "扩展名": "统一改扩展名或去掉扩展名",
        }.get(kind, "")

    def _on_rule_changed(self):
        """切换规则：重建选项行，隐藏用不到的控件。"""
        while self.options_grid.count():
            item = self.options_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)

        kind = self.rule_combo.currentText()
        self.rule_hint.setText(self._rule_hint(kind))

        visible = {key for key, _ in OPTION_FIELDS[kind]}
        column = 0
        for key, label_text in OPTION_FIELDS[kind]:
            widget = self.option_widgets[key]
            widget.setParent(self.options_holder)
            widget.setVisible(True)
            # 复选框自带文字，再加标签就成了「正则 ☐ 正则」
            if not isinstance(widget, QCheckBox):
                self.options_grid.addWidget(self._field_label(label_text), 0, column)
                column += 1
            self.options_grid.addWidget(widget, 0, column)
            column += 1

        for key, widget in self.option_widgets.items():
            if key not in visible:
                widget.hide()

        self.options_grid.setColumnStretch(column, 1)
        self.rebuild_plan()

    def _field_label(self, text):
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _build_preview(self):
        card = Card(self, padding=12, spacing=8)

        top = QHBoxLayout()
        top.setSpacing(8)
        title = QLabel("预览")
        title.setObjectName("SectionTitle")
        top.addWidget(title)
        self.count_label = QLabel("—")
        self.count_label.setObjectName("Hint")
        top.addWidget(self.count_label)
        top.addStretch(1)

        self.summary_badge = make_badge("尚未选择文件夹")
        top.addWidget(self.summary_badge)

        self.only_changed_check = QCheckBox("只看有变化的")
        self.only_changed_check.stateChanged.connect(self.render_preview)
        top.addWidget(self.only_changed_check)
        card.body.addLayout(top)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["原名", "新名", "大小", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 90)
        self.table.setColumnWidth(3, 100)
        card.body.addWidget(self.table, 1)
        return card

    # ---------------- 数据 ----------------
    def pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择要重命名的文件夹", self.folder)
        if not folder:
            return
        self.folder = folder
        self.folder_edit.setText(folder)
        self.refresh_files()

    def refresh_files(self):
        if not self.folder:
            return
        pattern = self.pattern_edit.text().strip()
        self.files = core.list_files(
            self.folder,
            recursive=self.recursive_check.isChecked(),
            pattern=pattern,
            include_dirs=self.dirs_check.isChecked(),
        )
        if len(self.files) > app_config.RENAME_MAX_FILES:
            self.files = self.files[:app_config.RENAME_MAX_FILES]
            self.set_status(f"文件过多，只取前 {app_config.RENAME_MAX_FILES} 个")
        self.rebuild_plan()

    def current_rule(self):
        """把界面上的控件值收成一个规则 dict。"""
        kind = self.rule_combo.currentText()
        rule = {"type": kind}
        for key, _ in OPTION_FIELDS[kind]:
            widget = self.option_widgets[key]
            if isinstance(widget, QCheckBox):
                rule[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                rule[key] = widget.currentText()
            elif isinstance(widget, QSpinBox):
                rule[key] = widget.value()
            else:
                rule[key] = widget.text()
        return rule

    def rebuild_plan(self):
        if not self.files:
            self.plan = []
            self.render_preview()
            return
        self.plan = core.rename_plan(self.files, self.current_rule())
        self.render_preview()

    # ---------------- 渲染 ----------------
    def render_preview(self):
        only_changed = self.only_changed_check.isChecked()
        rows = [item for item in self.plan
                if not only_changed or item["status"] != "unchanged"]
        rows = rows[:app_config.RENAME_PREVIEW_ROWS]

        self.table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            self._fill_row(row, item)

        summary = core.plan_summary(self.plan)
        self.count_label.setText(
            f"共 {summary['total']} 个 · 显示 {len(rows)} 行 · 每个文件上限 "
            f"{app_config.RENAME_MAX_FILES}"
        )

        if not self.plan:
            refresh_badge(self.summary_badge, "尚未选择文件夹")
            self._update_undo_button()
            return

        parts = [f"待改名 {summary['ok']}"]
        if summary["unchanged"]:
            parts.append(f"无变化 {summary['unchanged']}")
        if summary["empty"]:
            parts.append(f"名为空 {summary['empty']}")
        if summary["conflict"]:
            parts.append(f"冲突 {summary['conflict']}")

        if summary["conflict"] or summary["empty"]:
            kind = "danger"
        elif summary["ok"]:
            kind = "ok"
        else:
            kind = "warn"
        refresh_badge(self.summary_badge, " · ".join(parts), kind)
        self._update_undo_button()

    def _fill_row(self, row, item):
        color = STATUS_COLOR.get(item["status"], app_theme.COLOR_TEXT)
        status = STATUS_TEXT.get(item["status"], item["status"])
        if item.get("conflict_with"):
            status = f"{status}：{item['conflict_with']}"

        # 用 make_item 而不是 setCellWidget：单元格里放 QLabel 会和
        # 交替行底色叠加出重影，而且行数变少时会残留旧控件。
        values = [item["old"], item["new"], self._size_text(item["source"]), status]
        colors = [app_theme.COLOR_TEXT_DIM, color, app_theme.COLOR_TEXT_DIM, color]
        for column, text in enumerate(values):
            self.table.setItem(row, column, make_item(
                text,
                sort_value=text,
                color=colors[column],
                tooltip=text,
                align=Qt.AlignLeft | Qt.AlignVCenter,
            ))

    def _size_text(self, path):
        try:
            if os.path.isdir(path):
                return "文件夹"
            return human_bytes(os.path.getsize(path))
        except OSError:
            return "-"

    def _update_undo_button(self):
        self.undo_button.setEnabled(bool(self.undo_records))

    # ---------------- 动作 ----------------
    def run_rename(self):
        if not self.plan:
            self.set_status("还没有可重命名的文件")
            return

        ready = [item for item in self.plan if item["status"] == "ok"]
        blocked = [item for item in self.plan
                   if item["status"] in ("conflict", "empty")]
        if not ready:
            self.set_status("没有可执行的重命名（全是无变化或冲突）")
            return

        message = f"即将重命名 {len(ready)} 个文件。"
        if blocked:
            message += f"\n其中 {len(blocked)} 个因重名冲突或主名为空会被跳过。"
        message += "\n\n执行后可以点「撤销上次」改回来。确定继续？"

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("确认重命名")
        box.setText(message)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        box.button(QMessageBox.Yes).setText("开始重命名")
        box.button(QMessageBox.Cancel).setText("取消")
        if box.exec_() != QMessageBox.Yes:
            return

        ok, errors, records = core.execute_plan(self.plan)
        self.undo_records = records
        if errors:
            detail = "\n".join(f"{name}：{reason}" for name, reason in errors[:10])
            self.set_status(f"完成 {ok} 个，失败 {len(errors)} 个")
            QMessageBox.warning(self, "部分文件未能重命名", detail)
        else:
            self.set_status(f"✓ 已重命名 {ok} 个文件")
        self.refresh_files()
        self._update_undo_button()

    def undo_last(self):
        if not self.undo_records:
            self.set_status("没有可撤销的操作")
            return
        ok, errors, failed = core.undo_renames(self.undo_records)
        # 失败的记录留着，用户处理好冲突后还能再点一次「撤销上次」重试。
        self.undo_records = failed
        if errors:
            self.set_status(f"撤销 {ok} 个，失败 {len(errors)} 个，"
                            f"仍保留 {len(failed)} 条可重试记录")
        else:
            self.set_status(f"✓ 已撤销，{ok} 个文件改回原名")
        self.refresh_files()
        self._update_undo_button()

    # ---------------- 主窗口回调 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        pass
