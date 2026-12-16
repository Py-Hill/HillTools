# -*- coding: utf-8 -*-
"""格式化组页面（属于「其他工具」一级标签）。

JSON格式化 / Header格式化 / Cookie格式化 /
JS格式化 / HTML格式化 / HTML渲染
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QStackedWidget,
)

from tools import crawler_core as core
from tools.json_tree import JsonTreeView
from tools.panel_base import ToolPanel, make_badge, refresh_badge
from widgets import HintLabel

# 这里**不要**再设 AA_ShareOpenGLContexts。
#
# 该属性只能在 QCoreApplication 建好之前设，主入口 main.py 已经设过了。
# 本模块是在主窗口构造页面时才 import 的，那时 QApplication 早就建好了，
# 再设一次 Qt 会往 stderr 打一行警告：
#   Attribute Qt::AA_ShareOpenGLContexts must be set before QCoreApplication
#   is created.
# 而 pythonw 启动的进程没有控制台，这行警告会把系统拉出来的一个控制台
# 窗口撑开给用户看 —— 现象就是「莫名多了一个黑窗口，里面只有一行英文」。
# 需要这个属性的入口自己负责在主入口设（tests/test_startup.py 就是自己设的）。


class FormatJsonPage(ToolPanel):
    """JSON 格式化：代码风格的 JSON 树 + 文本视图。

    右侧默认是树视图：每层一行、按缩进体现层级、容器可点三角折叠、
    括号后标注条目数、键名/字符串/数字/布尔/null 分别着色。
    另有文本视图，保留原来的格式化文本便于整段复制。
    """

    VIEW_TREE = 0
    VIEW_TEXT = 1

    def __init__(self):
        super().__init__(
            "JSON格式化",
            "粘贴 JSON 即可格式化；树视图可逐层折叠，右键节点可复制路径与节点值。",
        )

    # ---------------- 界面 ----------------
    def build_actions(self, header):
        header.add_button("格式化", self.do_format, "primary")
        header.add_button("压缩", self.do_compact)
        header.add_button("提取 JSON", self.do_extract)
        # 去转义放在这里而不是树工具栏里：它操作的是**输入文本**，
        # 和上面三个（格式化 / 压缩 / 提取）是同一类动作 ——
        # 树工具栏那一排管的是"怎么看"（折叠、展开、层级、排序），
        # 混在一起既不好找，也容易被当成只影响视图。
        header.add_button("去转义", self.do_unescape)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.indent_spin = QSpinBox()
        self.indent_spin.setRange(0, 8)
        self.indent_spin.setValue(4)
        self.indent_spin.setSuffix(" 空格")
        self.sort_check = self.make_check("按 key 排序", False, self.do_format)

        self.tree_button = QPushButton("树视图")
        self.text_button = QPushButton("文本视图")
        for button in (self.tree_button, self.text_button):
            button.setCheckable(True)
            button.setObjectName("Chip")
            button.setCursor(Qt.PointingHandCursor)
        self.tree_button.setChecked(True)
        self.view_group = QButtonGroup(self)
        self.view_group.setExclusive(True)
        self.view_group.addButton(self.tree_button, self.VIEW_TREE)
        self.view_group.addButton(self.text_button, self.VIEW_TEXT)
        self.view_group.buttonClicked.connect(self.on_view_switched)

        self.add_row(card, "缩进", self.indent_spin, self.sort_check,
                     "视图", self.tree_button, self.text_button)

        # HintLabel 没有内容时自动收起，不白占一行
        self.stats_label = HintLabel()
        card.body.addWidget(self.stats_label)

    def build_output_widget(self):
        """输出区改成「树视图 / 文本视图」堆叠。"""
        self.output_stack = QStackedWidget()

        self.tree_view = JsonTreeView()
        self.tree_view.status_changed.connect(self.set_status)
        self.tree_view.request_fullscreen.connect(self.toggle_fullscreen)
        self.tree_view.request_sort.connect(self.do_sort)

        self.text_edit = self.output_edit
        self.output_stack.addWidget(self.tree_view)
        self.output_stack.addWidget(self.text_edit)
        self.output_stack.setCurrentIndex(self.VIEW_TREE)
        self.fullscreen = False
        # 输出区设最小宽度，避免超宽的 JSON 把左侧输入区挤没
        self.output_stack.setMinimumWidth(420)
        return self.output_stack, self.output_stack

    # ---------------- 视图切换 ----------------
    def on_view_switched(self, button):
        index = self.view_group.id(button)
        self.output_stack.setCurrentIndex(index)
        if index == self.VIEW_TREE:
            if not self.ensure_tree_loaded():
                self.text_button.setChecked(True)
                self.output_stack.setCurrentIndex(self.VIEW_TEXT)
                return
            self.set_status("已切到树视图")
        else:
            self.set_status("已切到文本视图")

    def ensure_tree_loaded(self):
        """树是空的就按当前输入重建；解析不了就退回文本视图。"""
        if self.tree_view.root_value is not None:
            return True
        if not self.input_edit.text().strip():
            return False
        try:
            value = core.load_json_any(self.input_edit.text())
        except ValueError as error:
            self.set_status(f"✗ {error}")
            return False
        self.tree_view.set_value(value)
        return True

    def toggle_fullscreen(self):
        """全屏：收起左侧输入区与选项条，让 JSON 占满页面。"""
        self.fullscreen = not self.fullscreen
        self.input_pane.setVisible(not self.fullscreen)
        self.options_card.setVisible(
            not self.fullscreen and self.options_card.body.count() > 0
        )
        self.tree_view.fullscreen_button.setText(
            "退出全屏" if self.fullscreen else "全屏"
        )
        self.set_status("已全屏显示 JSON" if self.fullscreen else "已退出全屏")

    # ---------------- 动作 ----------------
    def do_format(self):
        try:
            value = core.load_json_any(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            self.tree_view.clear()
            self.stats_label.setText("—")
            return

        result = core.json_format(
            self.input_edit.text(),
            self.indent_spin.value(),
            self.sort_check.isChecked(),
        )
        self.text_edit.set_text(result)
        self.tree_view.set_value(value)
        self.update_stats(value)
        self.show_tree_view()
        self.set_status(f"✓ 格式化完成 · {core.json_stats_text(value)}")

    def do_compact(self):
        try:
            value = core.load_json_any(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            self.tree_view.clear()
            return
        result = core.json_compact(self.input_edit.text())
        self.text_edit.set_text(result)
        self.tree_view.set_value(value)
        self.update_stats(value)
        self.show_text_view()
        self.set_status(f"✓ 压缩完成，{len(result)} 字符")

    def do_unescape(self):
        """还原转义字符，还原后能解析就直接出树。"""
        restored = core.json_unescape(self.input_edit.text())
        self.text_edit.set_text(restored)
        try:
            value = core.load_json_any(restored)
        except ValueError:
            self.tree_view.clear()
            self.update_stats(None)
            self.show_text_view()
            self.set_status("✓ 已去除转义（结果不是完整 JSON，可再点「提取 JSON」）")
            return
        self.input_edit.set_text(restored)
        self.tree_view.set_value(value)
        self.update_stats(value)
        self.show_tree_view()
        self.set_status(f"✓ 已去除转义并解析 · {core.json_stats_text(value)}")

    def do_sort(self):
        """按键名排序后重新出树。"""
        self.sort_check.setChecked(True)
        self.do_format()

    def do_extract(self):
        value = core.extract_json(self.input_edit.text())
        if value is None:
            self.fail("没有在文本里找到完整的 JSON 片段")
            self.tree_view.clear()
            self.stats_label.setText("—")
            return
        self.text_edit.set_text(core.pretty_json(value))
        self.tree_view.set_value(value)
        self.update_stats(value)
        self.show_tree_view()
        self.set_status(f"✓ 已提取并格式化 · {core.json_stats_text(value)}")

    def show_tree_view(self):
        self.tree_button.setChecked(True)
        self.output_stack.setCurrentIndex(self.VIEW_TREE)

    def show_text_view(self):
        self.text_button.setChecked(True)
        self.output_stack.setCurrentIndex(self.VIEW_TEXT)

    def update_stats(self, value):
        if value is None:
            self.stats_label.setText("—")
            return
        stats = core.json_stats(value)
        self.stats_label.setText(
            f"对象 {stats['objects']}  ·  数组 {stats['arrays']}  ·  "
            f"标量 {stats['leaves']}  ·  键 {stats['keys']}  ·  "
            f"总条目 {stats['items']}  ·  最大层级 {stats['depth']}"
        )

    def clear_all(self):
        self.input_edit.clear()
        self.text_edit.clear()
        self.tree_view.clear()
        self.stats_label.setText("—")
        self.show_tree_view()
        self.set_status("已清空")

    def copy_output(self):
        """树视图下复制选中节点，没选中就复制整棵 JSON。"""
        if self.output_stack.currentIndex() == self.VIEW_TREE:
            self.tree_view.copy_selected()
            return
        super().copy_output()


class FormatHeaderPage(ToolPanel):
    """Header 格式化。"""

    def __init__(self):
        super().__init__(
            "Header格式化",
            "支持三种粘贴格式：Name: value 逐行、curl 的 -H 'Name: value'、name=value。",
        )

    def build_actions(self, header):
        header.add_button("转 Python dict", self.to_dict, "primary")
        header.add_button("转 JSON", self.to_json)
        header.add_button("生成 requests 代码", self.to_code)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.count_label = QLabel("—")
        self.count_label.setObjectName("Hint")
        card.body.addWidget(self.count_label)

    def _run(self, style, message):
        try:
            if style == "requests":
                result = core.header_to_requests(self.input_edit.text())
                pairs = core.parse_header_block(self.input_edit.text())
            else:
                result = core.header_to_dict_text(self.input_edit.text(), style)
                pairs = core.parse_header_block(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            return
        self.done(result, f"{message}，共 {len(pairs)} 个头")

    def to_dict(self):
        self._run("dict", "已转为 Python dict")

    def to_json(self):
        self._run("json", "已转为 JSON")

    def to_code(self):
        self._run("requests", "已生成 requests 代码")


class FormatCookiePage(ToolPanel):
    """Cookie 格式化。"""

    def __init__(self):
        super().__init__(
            "Cookie格式化",
            "粘贴浏览器里复制的 Cookie 串，自动去空白、去重复，保留原始顺序。",
        )

    def build_actions(self, header):
        header.add_button("转 Python dict", self.to_dict, "primary")
        header.add_button("转 JSON", self.to_json)
        header.add_button("生成 requests 代码", self.to_code)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def _run(self, style, message):
        try:
            if style == "requests":
                result = core.cookie_to_requests(self.input_edit.text())
            else:
                result = core.cookie_to_text(self.input_edit.text(), style)
        except ValueError as error:
            self.fail(str(error))
            return
        pairs = core.parse_cookie_string(self.input_edit.text())
        self.done(result, f"{message}，共 {len(pairs)} 个 Cookie")

    def to_dict(self):
        self._run("dict", "已转为 Python dict")

    def to_json(self):
        self._run("json", "已转为 JSON")

    def to_code(self):
        self._run("requests", "已生成 requests 代码")


class FormatJsPage(ToolPanel):
    """JS 格式化。"""

    def __init__(self):
        super().__init__(
            "JS格式化",
            "美化压缩混淆过的 JavaScript；也可反向压缩成单行。",
        )

    def build_actions(self, header):
        header.add_button("美化", self.do_format, "primary")
        header.add_button("压缩", self.do_minify)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.indent_spin = QSpinBox()
        self.indent_spin.setRange(1, 8)
        self.indent_spin.setValue(4)
        self.indent_spin.setSuffix(" 空格")
        self.add_row(card, "缩进", self.indent_spin)

    def do_format(self):
        try:
            result = core.js_format(self.input_edit.text(), self.indent_spin.value())
        except ValueError as error:
            self.fail(str(error))
            return
        lines = result.count("\n") + 1
        self.done(result, f"美化完成，{lines} 行")

    def do_minify(self):
        try:
            result = core.js_minify(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            return
        self.done(result, f"已压缩为 {len(result)} 字符")


class FormatHtmlPage(ToolPanel):
    """HTML 格式化。"""

    def __init__(self):
        super().__init__(
            "HTML格式化",
            "按标签层级缩进美化 HTML 源码。",
        )

    def build_actions(self, header):
        header.add_button("美化", self.do_format, "primary")
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.indent_spin = QSpinBox()
        self.indent_spin.setRange(1, 8)
        self.indent_spin.setValue(2)
        self.indent_spin.setSuffix(" 空格")
        self.blank_check = self.make_check("保留空行", False)
        self.add_row(card, "缩进", self.indent_spin, self.blank_check)

    def do_format(self):
        try:
            result = core.html_format(
                self.input_edit.text(),
                self.indent_spin.value(),
                self.blank_check.isChecked(),
            )
        except ValueError as error:
            self.fail(str(error))
            return
        lines = result.count("\n") + 1
        self.done(result, f"美化完成，{lines} 行")


class RenderHtmlPage(ToolPanel):
    """HTML 渲染：用 QWebEngine 实时预览。

    QWebEngine 不可用时退回「源码 + 纯文本提取」，并说明原因。
    """

    def __init__(self):
        self.web_view = None
        self.engine_ready = False
        self.engine_checked = False
        super().__init__(
            "HTML渲染",
            "内置浏览器实时预览 HTML；用「重新渲染」应用当前源码。",
        )

    def ensure_engine(self):
        """首次进入本页时才探测引擎，结果缓存。

        import QtWebEngine 会初始化整个 WebEngine 子系统（拉起 GPU 进程），
        放在启动阶段既拖慢启动，也可能闪出辅助窗口。
        """
        if self.engine_checked:
            return self.engine_ready
        self.engine_checked = True
        try:
            from PyQt5.QtWebEngineWidgets import QWebEngineView  # noqa: F401

            self.engine_ready = True
        except Exception:
            self.engine_ready = False
        self.refresh_badge()
        return self.engine_ready

    def refresh_badge(self):
        if self.engine_ready:
            refresh_badge(self.badge, "已启用内置浏览器预览", "ok")
            self.badge.setToolTip("")
        else:
            refresh_badge(self.badge, "未安装 QtWebEngine，仅支持纯文本提取", "warn")
            self.badge.setToolTip("安装命令：pip install PyQtWebEngine")

    def build_actions(self, header):
        header.add_button("重新渲染", self.do_render, "primary")
        header.add_button("提取纯文本", self.extract_text)
        header.add_button("复制源码", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        # 状态延迟到首次进入本页时才确定，这里是占位
        self.badge = make_badge("正在检测内置浏览器…")
        row = QHBoxLayout()
        row.addWidget(self.badge)
        row.addStretch(1)
        card.body.addLayout(row)

    def on_show(self):
        """进入本页时才探测引擎并创建 web 视图。"""
        if not self.ensure_engine() or self.web_view is not None:
            return
        from PyQt5.QtWebEngineWidgets import QWebEngineView

        holder = self.output_edit.parentWidget()
        # 必须带上 parent：无父窗口的 QWebEngineView 创建瞬间会被当成
        # 顶层窗口显示一下，表现为窗口闪动。
        self.web_view = QWebEngineView(holder)
        holder.layout().replaceWidget(self.output_edit, self.web_view)
        self.output_edit.hide()

    def do_render(self):
        source = self.input_edit.text()
        if not source.strip():
            self.set_status("请输入 HTML 源码")
            return
        if not self.ensure_engine():
            self.fail(
                "当前环境没有 QtWebEngine，无法渲染。\n"
                "安装命令：pip install PyQtWebEngine\n"
                "也可以点「提取纯文本」查看可见文字。"
            )
            return
        # 页面可见时 on_show 已经建好视图；这里兜底处理直接调用的情况
        if self.web_view is None:
            self.on_show()
        if self.web_view is None:
            self.fail("内置浏览器视图创建失败，可改用「提取纯文本」")
            return
        # 把预览切回前台。点过「提取纯文本」之后是纯文本框盖在上面，
        # 只 setHtml 的话渲染确实发生了，但被文本框挡着 —— 用户看到的就是
        # 「点了重新渲染没反应」（状态栏还显示成功，更容易误解）。
        self.show_preview()
        self.web_view.setHtml(source)
        self.set_status("✓ 已渲染到右侧预览")

    def show_preview(self):
        """让右侧显示网页预览，把纯文本框收起来。

        两者是同一个位置的两个控件（on_show 里用 replaceWidget 换上去的），
        同一时刻只能露一个，所以切换要成对做。
        """
        if self.web_view is not None:
            self.web_view.show()
        self.output_edit.hide()

    def extract_text(self):
        try:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(self.input_edit.text(), "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            text = soup.get_text("\n")
            lines = [line.strip() for line in text.split("\n") if line.strip()]
            result = "\n".join(lines)
        except ImportError:
            import re

            result = re.sub(r"<[^>]+>", "", self.input_edit.text())
        self.show_text()
        self.done(result, f"提取到 {len(result)} 字符纯文本")

    def show_text(self):
        """让右侧显示纯文本框，把网页预览收起来。

        跟 show_preview 是一对：两者占同一个位置，同一时刻只能露一个。
        只切换内容而不切换可见性，就会出现「点了没反应」的假象 ——
        内容确实更新了，但被另一个控件挡着。
        """
        if self.web_view is not None:
            self.web_view.hide()
        self.output_edit.show()

    def copy_output(self):
        if self.web_view is not None and self.web_view.isVisible():
            text = self.input_edit.text()
        else:
            text = self.output_edit.text()
        if not text:
            self.set_status("没有可复制的内容")
            return
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
        self.set_status("已复制到剪贴板")

    def clear_all(self):
        self.input_edit.clear()
        if self.web_view is not None:
            self.web_view.setHtml("")
        self.output_edit.clear()
        # 清空后把焦点还给预览：这样下一次点「重新渲染」立刻就能看到结果，
        # 不用先想"刚才是不是点过提取纯文本"
        self.show_preview()
        self.set_status("已清空")
