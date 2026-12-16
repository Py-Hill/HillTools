# -*- coding: utf-8 -*-
"""URL 工具组页面（属于「其他工具」一级标签）。

url参数提取 / url编码 / url解码
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
)

from tools import crawler_core as core
from tools.panel_base import ToolPanel


class UrlParamsPage(ToolPanel):
    """URL 参数提取：拆解 URL 并列出查询参数。"""

    def __init__(self):
        super().__init__(
            "url参数提取",
            "拆出协议、域名、路径与查询参数；参数可逐条编辑后重新拼回去。",
        )
        self.fields = []

    def build_actions(self, header):
        header.add_button("解析", self.do_parse, "primary")
        header.add_button("重新拼接", self.do_build)
        header.add_button("参数转 dict", self.params_to_dict)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.info_label = QLabel("—")
        self.info_label.setObjectName("Hint")
        card.body.addWidget(self.info_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["参数名", "参数值"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMaximumHeight(200)
        card.body.addWidget(self.table)

    def do_parse(self):
        try:
            self.fields, params = core.parse_url_detail(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail(f"解析失败：{error}")
            return

        lines = [f"{name}：{value}" for name, value in self.fields]
        if params:
            lines.append("")
            lines.append("查询参数：")
            for name, value in params:
                lines.append(f"  {name} = {value}")
        self.done("\n".join(lines), f"解析完成，{len(params)} 个参数")

        self.table.setRowCount(len(params))
        for index, (name, value) in enumerate(params):
            self.table.setItem(index, 0, _cell(name))
            self.table.setItem(index, 1, _cell(value))
        self.info_label.setText(
            f"{len(params)} 个参数（可直接在上表修改，再点「重新拼接」）"
        )

    def collect_params(self):
        params = []
        for index in range(self.table.rowCount()):
            name_item = self.table.item(index, 0)
            value_item = self.table.item(index, 1)
            if name_item is None:
                continue
            name = name_item.text().strip()
            if not name:
                continue
            params.append((name, value_item.text() if value_item else ""))
        return params

    def do_build(self):
        params = self.collect_params()
        if not params:
            self.set_status("没有可拼接的参数，请先解析")
            return
        source = self.input_edit.text().strip()
        if not source:
            self.set_status("请先输入 URL")
            return
        if "://" not in source:
            source = "http://" + source
        result = core.replace_query(source, params)
        self.done(result, f"已拼接 {len(params)} 个参数")

    def params_to_dict(self):
        params = self.collect_params()
        if not params:
            self.set_status("没有参数，请先解析")
            return
        import json

        result = json.dumps(dict(params), ensure_ascii=False, indent=4)
        self.done(result, "参数已转为 dict")

    def clear_all(self):
        super().clear_all()
        self.fields = []
        self.table.setRowCount(0)
        self.info_label.setText("—")


class QuoteUrlPage(ToolPanel):
    """url 编码。"""

    def __init__(self):
        super().__init__(
            "url编码",
            "按 UTF-8 做百分号编码；勾选「全部编码」连字母数字也会被编码。",
        )

    def build_actions(self, header):
        header.add_button("编码", self.do_encode, "primary")
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        from PyQt5.QtWidgets import QLineEdit

        self.safe_edit = QLineEdit("/")
        self.safe_edit.setFixedWidth(140)
        self.safe_edit.setPlaceholderText("不编码的字符")
        self.all_check = self.make_check("全部编码（含字母数字）", False)
        self.add_row(card, "保留字符", self.safe_edit, self.all_check)
        self.info_label = QLabel("—")
        self.info_label.setObjectName("Hint")
        card.body.addWidget(self.info_label)

    def do_encode(self):
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入要编码的内容")
            return
        result = core.url_encode(
            text,
            self.safe_edit.text() or "",
            self.all_check.isChecked(),
        )
        self.done(result, f"编码完成，{len(result)} 字符")


class UnquoteUrlPage(ToolPanel):
    """url 解码。"""

    def __init__(self):
        super().__init__(
            "url解码",
            "还原百分号编码；默认会自动解开多层嵌套编码。",
        )

    def build_actions(self, header):
        header.add_button("解码", self.do_decode, "primary")
        header.add_button("只解一层", self.do_once)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.plus_check = self.make_check("把 + 号当作空格", False)
        self.add_row(card, self.plus_check)
        self.info_label = QLabel("—")
        self.info_label.setObjectName("Hint")
        card.body.addWidget(self.info_label)

    def do_decode(self):
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入要解码的内容")
            return
        result = core.url_decode(text, self.plus_check.isChecked())
        layers = count_layers(text)
        self.done(result, f"解码完成（{layers} 层编码）")

    def do_once(self):
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入要解码的内容")
            return
        result = core.url_decode_once(text, self.plus_check.isChecked())
        self.done(result, "已解开一层")


def count_layers(text):
    """数一下当前内容还有多少层百分号编码可解。"""
    layers = 0
    current = text
    for _ in range(5):
        from urllib.parse import unquote

        again = unquote(current)
        if again == current:
            break
        current = again
        layers += 1
    return layers


def _cell(text, editable=True):
    """参数表格的单元格。

    key 和 value 必须可编辑：界面承诺「改完再点重新拼接」，
    collect_params() 也是读表格当前值，不可编辑这条链路就断了。
    """
    item = QTableWidgetItem(str(text))
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item
