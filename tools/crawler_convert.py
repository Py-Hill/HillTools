# -*- coding: utf-8 -*-
"""转换工具组页面（属于「其他工具」一级标签）。

curl转requests
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPushButton

from tools import curl_codegen as codegen
from tools.code_highlight import CodeHighlighter
from tools.panel_base import ToolPanel


class Curl2RequestsPage(ToolPanel):
    """curl 转多种语言的请求代码。"""

    def __init__(self):
        self.language = "python"
        # 必须先建高亮器：父类构造里会调 build_options()，
        # 那里要用到它（输出区的 document 由父类准备好后才存在，
        # 所以这里先占位，等 super() 回来再接上真正的 document）
        self.highlighter = None
        super().__init__(
            "curl转请求",
            "从浏览器「Copy as cURL」粘贴进来，生成 Python / Java / Go / "
            "PHP / C++ 的可运行代码，按语言分别着色。",
        )
        self.highlighter = CodeHighlighter(self.output_edit.document(), "python")

    def build_actions(self, header):
        header.add_button("生成代码", self.do_convert, "primary")
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        # 这里不用 add_row：它内部已经加过 addStretch，
        # 在它返回的 row 上继续加控件会被推到右边去
        row = QHBoxLayout()
        row.setSpacing(6)
        label = QLabel("目标语言")
        label.setObjectName("FieldLabel")
        row.addWidget(label)
        row.addSpacing(6)

        self.language_buttons = {}
        for key, name, _, _ in codegen.LANGUAGES:
            button = QPushButton(name)
            button.setObjectName("SegBtn")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setMinimumWidth(76)
            button.clicked.connect(lambda _=False, k=key: self.pick_language(k))
            row.addWidget(button)
            self.language_buttons[key] = button
        row.addStretch(1)
        card.body.addLayout(row)

        # 摘要靠左、依赖提示靠右，合成一行少占地方
        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        self.info_label = QLabel("—")
        self.info_label.setObjectName("Hint")
        info_row.addWidget(self.info_label)
        info_row.addStretch(1)
        self.depend_label = QLabel("")
        self.depend_label.setObjectName("Hint")
        info_row.addWidget(self.depend_label)
        card.body.addLayout(info_row)

        self.pick_language("python")

    def pick_language(self, key):
        """切语言：按钮状态、依赖提示、代码高亮一起换。"""
        self.language = key
        for name, button in self.language_buttons.items():
            button.setChecked(name == key)
        # 构造期间高亮器还没接上 document，跳过
        if self.highlighter is not None:
            self.highlighter.set_language(key)
        self.depend_label.setText(codegen.DEPENDENCY_HINTS.get(key, ""))
        # 已经生成过就按新语言重出一份，不用再点一次按钮。
        # 构造期间输出区还不存在，跳过。
        output = getattr(self, "output_edit", None)
        if output is not None and output.text().strip():
            self.do_convert()

    def do_convert(self):
        text = self.input_edit.text()
        try:
            code, request = codegen.generate(text, self.language)
        except ValueError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail(f"解析失败：{error}")
            return

        self.info_label.setText(codegen.summary(request))
        self.done(code, "已生成 %s 代码" % codegen.LANGUAGE_NAMES[self.language])
