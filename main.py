# -*- coding: utf-8 -*-
"""HillTools 桌面工具箱入口。

运行：python main.py
打包：见 build.bat
"""

import importlib
import os
import subprocess
import sys
import traceback

# 打包成 exe 后要保证 tools 包能被 importlib 找到
if getattr(sys, "frozen", False):
    sys.path.insert(0, sys._MEIPASS)

from PyQt5.QtCore import QEasingCurve, QElapsedTimer, QEvent, QPropertyAnimation, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
import cli
import ui_motion
from app_utils import SingleInstance, now_text
from hotkey import HotkeyManager
from splash import SplashWindow
from widgets import (
    PlaceholderPage,
    TabBar,
    ThemeToggleButton,
)

# 项目根目录。右键「新建当前窗口」要拿它拼 main.py 的绝对路径 ——
# 当前工作目录可能是任意地方（ht 命令不 cd），不能靠相对路径。
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))


def refresh_descendants(widget):
    """让一个页面里的高亮器与自绘控件按新主题重新上色。

    大多数控件只要重新套用样式表就自动跟着变（它们的颜色是 QSS 给的），
    但有两类不会：
      · QSyntaxHighlighter —— 颜色在规则里固化了，得重建规则
      · 自己 setStyleSheet 写死过色值的控件 —— 字符串已经拼好，不会重算
    这两类都提供 refresh_theme / on_theme_changed 钩子，这里统一找出来调用。
    """
    from PyQt5.QtGui import QSyntaxHighlighter

    for highlighter in widget.findChildren(QSyntaxHighlighter):
        if hasattr(highlighter, "refresh_theme"):
            highlighter.refresh_theme()
    for child in widget.findChildren(QWidget):
        if hasattr(child, "refresh_theme"):
            child.refresh_theme()


class BaseWindow(QWidget):
    """两种窗口的共同部分：页面堆叠 + 状态栏 + 页面装载与清理。

    主窗口和单工具窗口只差「左侧有没有侧栏、要不要预建全部页面」，
    其余（装载、状态包装、切换时的轮询启停、关窗清理）完全一样，
    放在这里免得写两份。
    """

    def __init__(self):
        super().__init__()
        self.setObjectName("Root")
        self.setWindowIcon(app_theme.make_app_icon())
        self.nav_buttons = []        # [(button, tool), ...]，顺序与页面堆叠一致
        self.nav_groups = {}         # 折叠分组已移除，保留空字典兼容旧调用方
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.stack = QStackedWidget()
        self.status = QStatusBar()
        # 标签栏只有主窗口建（build_body 的 with_tabs），单工具窗口这几个
        # 属性保持原样即可 —— _refresh_tab_bar 会先看有没有
        self.tab_bar = None
        self.tabs_enabled = False
        # 已打开的标签。每项 {"id","tool","page","builtin","builtin_index"}。
        # 存**控件引用**而不是堆栈下标：复本页关掉之后后面所有页的下标都会
        # 减一，存下标就得每次重编号，迟早漏一处。
        self.tabs = []
        self._tab_seq = 0
        # 欢迎页在 build_welcome() 里挂上，见那里的说明
        self.welcome = None
        # 记录哪些页已经真正创建过（其余是待加载的占位）
        self.loaded = [False] * len(app_config.TOOL_LIST)
        self.preload_index = 0

        # 全局热键要等窗口有原生句柄才能注册，所以放在构造末尾
        self.hotkeys = {}
        self.hotkey_manager = None

    def build_body(self, with_sidebar, with_tabs=False):
        """拼出主布局。单工具窗口不建侧栏、也没有选项卡栏。"""
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = None
        self.sidebar_collapsed = False
        self._sidebar_overlay = None
        self._sidebar_frozen_page = None
        if with_sidebar:
            self.sidebar = self._build_sidebar()
            root.addWidget(self.sidebar)
            root.addWidget(self._build_sidebar_toggle())

        # 主题切换按钮放状态栏右端。放这里而不是侧栏，是因为单工具窗口
        # 没有侧栏 —— 挂在状态栏上两种窗口都能有，不必分情况处理。
        self.theme_button = ThemeToggleButton(self)
        self.theme_button.clicked.connect(self.toggle_theme)
        self.status.addPermanentWidget(self.theme_button)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        if with_tabs:
            self.tab_bar = TabBar(self)
            self.tab_bar.tab_clicked.connect(self._on_tab_clicked)
            self.tab_bar.tab_closed.connect(self._on_tab_closed)
            self.tab_bar.setVisible(False)
            # 必须在 stack 之前加：它是压在页面堆叠上方的标签条
            right.addWidget(self.tab_bar)
        right.addWidget(self.stack, 1)
        right.addWidget(self.status)
        root.addLayout(right, 1)
        self._apply_window_theme()

    def paintEvent(self, event):
        # 根窗口背景不再交给全局 QSS：给整窗 setStyleSheet 会连带重刷
        # 堆栈里所有已加载页面，切主题时卡顿的主要来源。
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(app_theme.COLOR_WINDOW))
        painter.end()

    def _apply_window_theme(self):
        """只给常驻区域换肤：侧栏、状态栏、标签栏都很小，切换代价可忽略。"""
        css = app_theme.build_style_sheet()
        for widget in (
            getattr(self, "sidebar", None),
            getattr(self, "sidebar_toggle", None),
            getattr(self, "status", None),
            getattr(self, "tab_bar", None),
        ):
            if widget is not None:
                widget.setStyleSheet(css)
        app = QApplication.instance()
        if app is not None:
            app.setPalette(app_theme.build_palette())
        self.update()

    def _style_page(self, page):
        """给单个页面套用当前主题，并触发页面自己的重绘钩子。"""
        page.setStyleSheet(app_theme.build_style_sheet())
        if hasattr(page, "refresh_theme"):
            page.refresh_theme()
        if hasattr(page, "on_theme_changed"):
            page.on_theme_changed()
        refresh_descendants(page)
        page._hilltools_theme = app_theme.current_theme()

    def _ensure_page_theme(self, page):
        """页面可见时才补上当前主题；藏在后面的页面等切过去再刷新。"""
        if page is None:
            return
        if getattr(page, "_hilltools_theme", None) == app_theme.current_theme():
            return
        self._style_page(page)

    def toggle_theme(self):
        """切换深色 / 浅色主题。

        只重刷常驻区域和当前可见页面，其余已加载页面标记为待刷新，
        切到它们时由 _ensure_page_theme 补上，避免每次切主题重刷几千个控件。
        """
        app_theme.toggle_theme()
        self.apply_theme_to_app()
        self.theme_button.refresh()
        ui_motion.pulse(self.theme_button)
        mode = "白天" if app_theme.current_theme() == app_theme.THEME_LIGHT else "黑夜"
        self.status.showMessage(f"已切换到{mode}模式   ·   {now_text()}")

    def apply_theme_to_app(self):
        self._apply_window_theme()
        self._ensure_page_theme(self.stack.currentWidget())

    # ---------------- 常驻后台工具 ----------------
    def start_background_tools(self):
        """启动需要常驻记录的工具。

        剪贴板历史必须一直监听：它的用处就是「刚才复制过的还能找回来」，
        只在页面上停留时才记录等于把它废掉。页面对象在启动时已经全部
        建好，所以这里直接拿到实例开监听即可。
        """
        for index, (_, tool) in enumerate(self.nav_buttons):
            if tool["key"] != "clipboard":
                continue
            page = self.load_page(index)
            if hasattr(page, "start_watching"):
                page.start_watching()

    # ---------------- 全局热键 ----------------
    def registered_hotkeys(self):
        """本窗口该注册的热键，只收自己拥有的工具。

        主窗口拥有全部工具，六个热键都注册；ht json 这种单工具窗口只拥有一个
        工具，就只注册它那一个。不这么筛的话，多开时后面的窗口会去抢同一个
        组合键，抢不到就退化成「按了热键弹到前台，却什么都不开」。

        nav_buttons 在两种窗口里语义一致（ToolWindow 建全量、SingleToolWindow
        建单条），所以这一个方法同时覆盖两种窗口，不用各自 override。
        """
        owned = {tool["key"] for _, tool in self.nav_buttons}
        return [(key, combo) for key, combo in app_config.GLOBAL_HOTKEYS.items()
                if key in owned]

    def setup_hotkeys(self):
        """注册全局热键。被占用就跳过，不影响工具在界面里正常使用。"""
        if self.hotkey_manager is not None:
            return []
        manager = HotkeyManager(self)
        manager.pressed.connect(self._on_hotkey)
        failed = []
        for key, combo in self.registered_hotkeys():
            hotkey_id = manager.register(combo)
            if hotkey_id:
                self.hotkeys[hotkey_id] = key
            else:
                failed.append(combo)
        self.hotkey_manager = manager
        return failed

    def _on_hotkey(self, hotkey_id):
        """热键触发：切到对应工具。窗口最小化时先还原。

        先确认这个 key 在本窗口真的能打开，再去抢前台 —— 顺序反过来的话，
        一个不该由本窗口处理的热键会把窗口弹到用户面前却什么都不开。
        """
        key = self.hotkeys.get(hotkey_id)
        if not key:
            return
        if key == "screenshot":
            # 截图不切页面，直接把全屏遮罩叫起来
            self.trigger_screenshot()
            return
        if not self.open_tool(key):
            return
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def trigger_screenshot(self):
        """截图热键的入口：藏起本窗口 → 截屏 → 完成/取消后恢复。"""
        try:
            from tools.screenshot_overlay import start_capture
        except Exception as error:          # winsdk 缺失等，不该把窗口搞崩
            self.status.showMessage("截图模块加载失败：%s" % error)
            return False

        visible = self.isVisible() and not self.isMinimized()

        def done(message):
            if visible:
                self.show()                 # show 会恢复隐藏前的最大化状态
                self.raise_()
                self.activateWindow()
            self.status.showMessage("%s   ·   %s" % (message, now_text()))
            page = self.page_for_key("screenshot")
            if page is not None and hasattr(page, "refresh_palette"):
                page.refresh_palette()

        start_capture(on_close=done, hide_widget=self if visible else None)
        return True

    def page_for_key(self, key):
        """已建好的页面实例；还没建（懒加载）就返回 None。"""
        for index, (_button, tool) in enumerate(self.nav_buttons):
            if tool["key"] == key and index < self.stack.count():
                return self.stack.widget(index)
        return None

    def open_tool(self, key):
        """按工具 key 切页，找不到就什么都不做。"""
        for index, (button, tool) in enumerate(self.nav_buttons):
            if tool["key"] == key:
                button.setChecked(True)
                self._on_nav_clicked(button)
                return True
        return False

    # ---------------- 首页 ----------------
    def build_welcome(self):
        """把欢迎页挂到堆栈的最后一页。

        放在**末尾**而不是开头：这样工具页在堆栈里的下标与侧栏按钮
        仍然一一对应（都从 0 开始），_on_nav_clicked / load_page 里
        那套索引映射一行都不用改。放开头的话每个映射都要 +1，
        漏一处就会串页 —— 之前 currentIndex 漂移就是这么来的。
        """
        from tools.page_welcome import WelcomePage

        self.welcome = WelcomePage(self)
        self.welcome.open_tool.connect(self.open_tool)
        self.welcome.status_changed.connect(self.status.showMessage)
        self.stack.addWidget(self.welcome)
        self._ensure_page_theme(self.welcome)
        return self.welcome_index()

    def welcome_index(self):
        """欢迎页在堆栈里的下标。

        不能再写成 count() - 1：复本页是**追加到末尾**的，欢迎页后面还有东西。
        而且判断「是不是欢迎页」也不能靠下标越不越界了 —— 复本页的下标一样
        越界，只能比控件本身。
        """
        return self.stack.indexOf(self.welcome) if self.welcome is not None else -1

    def show_welcome(self):
        """切到欢迎页。侧栏按钮全部取消勾选 —— 当前不在任何工具上。"""
        if self.welcome is None:
            return
        self._pause_page(self.stack.currentWidget())
        self._ensure_page_theme(self.welcome)
        checked = self.nav_group.checkedButton()
        if checked is not None:
            self.nav_group.setExclusive(False)
            checked.setChecked(False)
            self.nav_group.setExclusive(True)
        self.stack.setCurrentIndex(self.welcome_index())
        self.welcome.on_show()
        self._refresh_tab_bar()
        self.status.showMessage("首页   ·   %s" % now_text())

    def note_tool_used(self, tool):
        """记下工具被用过，首页的「最近使用」据此更新。"""
        if self.welcome is not None:
            self.welcome.note_used(tool["key"])

    # ---------------- 标签栏（浏览器式多标签） ----------------
    def _tab_of_page(self, page):
        for tab in self.tabs:
            if tab["page"] is page:
                return tab
        return None

    def _tab_by_id(self, tab_id):
        for tab in self.tabs:
            if tab["id"] == tab_id:
                return tab
        return None

    def _current_tab(self):
        return self._tab_of_page(self.stack.currentWidget())

    def _refresh_tab_bar(self):
        """按当前页决定标签栏显不显示、高亮哪个。

        判断收敛在这一处：「切页」「关标签」「回首页」「右键开关」都会调它，
        其中回首页走的是 show_welcome()，**不经过** _on_nav_clicked，
        在各自那里各写一遍判断迟早漏一处。
        """
        if self.tab_bar is None:
            return
        tab = self._current_tab()
        self.tab_bar.setVisible(self.tabs_enabled and tab is not None)
        if tab is not None:
            self.tab_bar.sync(self.tabs, tab["id"])

    def toggle_tab_bar(self):
        self.tabs_enabled = not self.tabs_enabled
        self._refresh_tab_bar()

    def _on_tab_clicked(self, tab_id):
        tab = self._tab_by_id(tab_id)
        # 点当前这个标签什么都不做，别白跑一轮 _pause_page + on_show
        if tab is None or self.stack.currentWidget() is tab["page"]:
            return
        self._activate_page(tab["page"], tab["tool"])

    def _on_tab_closed(self, tab_id):
        self._close_tab(tab_id)

    def _activate_page(self, page, tool):
        """切到指定页面控件。所有切页都走这里。

        用 setCurrentWidget 而不是 setCurrentIndex：下标在复本页增删之后
        不好算，控件引用则一直是准的。

        「已经在这一页上就跳过」的守卫放在调用方 —— 放这里会漏掉一种情况：
        load_page 刚把正在显示的占位换成真实页，此时 currentWidget() 已经是
        page 了，但 on_show() 一次都还没调过。
        """
        self._pause_page(self.stack.currentWidget())
        self._ensure_page_theme(page)
        self.stack.setCurrentWidget(page)
        # 页面只有可见时才轮询，避免后台页面空转抢线程
        if hasattr(page, "on_show"):
            page.on_show()
        for button, one in self.nav_buttons:
            if one["key"] == tool["key"]:
                button.setChecked(True)
                break
        self.note_tool_used(tool)
        self._refresh_tab_bar()
        self.status.showMessage(
            f"当前工具：{tool['section']} / {tool['name']}   ·   {now_text()}"
        )

    def _new_tab(self, source_page, tool):
        """在当前工具上开一个新标签，内容从 source_page 复制过来。"""
        page = self._create_page(tool)
        self._copy_page_content(source_page, page)
        # 追加到末尾，不插到中间：insertWidget 会让后面所有页的下标平移，
        # 而且会顶到 currentIndex（load_page 里那段注释就是记这个坑）
        self.stack.addWidget(page)
        tab = {"id": self._tab_seq, "tool": tool, "page": page,
               "builtin": False, "builtin_index": None}
        self._tab_seq += 1
        self.tabs.append(tab)
        # 栏要是藏着的，新标签等于没建 —— 用户会觉得右键点了个寂寞
        self.tabs_enabled = True
        self._activate_page(page, tool)
        self.status.showMessage(
            f"已新建「{tool['name']}」标签   ·   {now_text()}"
        )
        return tab

    def _close_tab(self, tab_id):
        tab = self._tab_by_id(tab_id)
        if tab is None:
            return
        position = self.tabs.index(tab)
        was_current = self.stack.currentWidget() is tab["page"]
        if was_current:
            self._pause_page(tab["page"])
        self.tabs.remove(tab)
        if not tab["builtin"]:
            # 复本页要从堆栈里真正摘掉。内建页**不能摘** —— 内建页的下标
            # 与侧栏按钮一一对应，摘了这个映射就废了，所以只删标签条目。
            current = self.stack.currentWidget()
            self.stack.removeWidget(tab["page"])
            tab["page"].deleteLater()
            if current is not tab["page"] and self.stack.indexOf(current) >= 0:
                self.stack.setCurrentWidget(current)

        if not was_current:
            self._refresh_tab_bar()
            return
        # 关的是当前标签：接到右邻，没有右邻就接左邻，都没有就回首页
        if not self.tabs:
            self.show_welcome()
            return
        neighbor = self.tabs[min(position, len(self.tabs) - 1)]
        self._activate_page(neighbor["page"], neighbor["tool"])

    # 页面之间没有统一的状态契约，只能按属性名认。13 个标准页用
    # input/output，crawler_compare 那 3 个对比页是左右两栏。
    EDITOR_FIELDS = ("input_edit", "output_edit", "left_edit", "right_edit")
    # 能安全复制的选项控件。只认这几类：它们都是「一个值」的控件，
    # 搬过去语义明确。白名单之外的一律不动 —— web_view（QWebEngineView，
    # 每实例必须自己建）、输出树、结果表格都不是选项，误搬会出事。
    COPIABLE_OPTIONS = (QCheckBox, QComboBox, QSpinBox, QLineEdit)

    def _copy_page_content(self, source, target):
        """把源页面的内容搬到新页面。

        顺序要紧：**先搬文本、后搬选项**。有些选项（比如「按 key 排序」）
        一改动就会立刻触发一次格式化，那时输入还没搬完，结果就是空的。
        """
        for name in self.EDITOR_FIELDS:
            one = getattr(source, name, None)
            other = getattr(target, name, None)
            if one is None or other is None:
                continue
            if hasattr(one, "toPlainText") and hasattr(other, "setPlainText"):
                other.setPlainText(one.toPlainText())
        self._copy_options(source, target)

    def _copy_options(self, source, target):
        """按类型白名单搬同名选项控件。

        没有 get_state/set_state 这类契约，只能对着 `vars()` 逐个性查找同名属性。
        所以**先按类型筛**：`vars()` 里连方法都在，同名方法取出来是个函数，
        拿它去 blockSignals 会直接 AttributeError。
        """
        for name, value in vars(source).items():
            if name in self.EDITOR_FIELDS:
                continue
            if not isinstance(value, self.COPIABLE_OPTIONS):
                continue
            other = getattr(target, name, None)
            if other is value or not isinstance(other, type(value)):
                continue
            # 赋值期间必须屏蔽信号，否则 setChecked 会立刻触发页面的 run()
            other.blockSignals(True)
            try:
                if isinstance(value, QCheckBox):
                    other.setChecked(value.isChecked())
                elif isinstance(value, QComboBox):
                    other.setCurrentIndex(value.currentIndex())
                elif isinstance(value, QSpinBox):
                    other.setValue(value.value())
                else:
                    other.setText(value.text())
            finally:
                other.blockSignals(False)

    # ---------------- 页面装载 ----------------
    def _build_pages(self):
        """先全部放占位控件，页面由 preload_next() 一个个真正建出来。

        占位保证 stack 的索引与导航按钮一一对应，分批建页保证启动画面
        的圆环有机会转动（一次性建完会让界面卡住 2.7 秒）。
        """
        for _, tool in self.nav_buttons:
            self.stack.addWidget(self._make_placeholder(tool))

    def _make_placeholder(self, tool):
        """未加载页面时先占位。"""
        page = QWidget()
        page.setObjectName("PageSlot")
        page.tool = tool
        return page

    def load_page(self, index):
        """创建第 index 个页面并替换占位；已建过则直接返回。"""
        if self.loaded[index]:
            return self.stack.widget(index)
        tool = self.nav_buttons[index][1]
        placeholder = self.stack.widget(index)
        real = self._create_page(tool)
        # 先记住当前显示的是哪一页：QStackedWidget 的 removeWidget 与
        # insertWidget 对 currentIndex 的处理并不对称 —— 前者只在移除末页时
        # 递减，后者只要 index <= currentIndex 就自增。顺序预建页面时这会
        # 让 currentIndex 一路漂移（首屏会串到「加解密」），所以插入后必须
        # 把当前页显式恢复回去。
        current = self.stack.currentWidget()
        self.stack.removeWidget(placeholder)
        placeholder.deleteLater()
        self.stack.insertWidget(index, real)
        if current is placeholder:
            self.stack.setCurrentIndex(index)
        elif current is not None:
            self.stack.setCurrentWidget(current)
        self.loaded[index] = True
        return real

    def preload_next(self):
        """建下一页，返回 (已建数量, 总数)。已全部建完则原样返回。"""
        if self.preload_index < len(self.nav_buttons):
            self.load_page(self.preload_index)
            self.preload_index += 1
        return self.preload_index, len(self.nav_buttons)

    def _create_page(self, tool):
        if not tool["module"]:
            return PlaceholderPage(tool["name"], tool["desc"])
        try:
            module = importlib.import_module(tool["module"])
            page_cls = getattr(module, tool["cls"])
            page = page_cls()
            # 页面若提供 set_status，就把状态栏文字交给它
            if hasattr(page, "set_status"):
                page.set_status = self._wrap_status(page.set_status)
            return page
        except Exception:
            detail = traceback.format_exc()
            return self._error_page(tool, detail)

    def _wrap_status(self, original):
        def inner(text):
            original(text)
            self.status.showMessage(f"{text}   ·   {now_text()}")
        return inner

    def _error_page(self, tool, detail):
        page = QWidget()
        # 打个标记：这页是「构造时抛异常」退回来的。
        # 没有它的话，调用方只看得到一个普通 QWidget —— 回归脚本因此
        # 把构造失败的页当成正常页（collect 不到 do_* 就记 ok），
        # 实测漏过一次真实故障（app_theme 少一个颜色常量）。
        page.is_error_page = True
        page.error_detail = detail
        layout = QVBoxLayout(page)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        title = QLabel(f"{tool['name']} 加载失败")
        title.setObjectName("PageTitle")
        detail_label = QLabel(detail)
        detail_label.setWordWrap(True)
        detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # 这块是内联样式（不是 QSS），颜色得自己拼；切主题时由
        # refresh_descendants 找不到它，所以每次重建错误页都会用新颜色
        detail_label.setStyleSheet(
            f"color:{app_theme.COLOR_DANGER}; font-family:{app_theme.FONT_MONO};"
            f" background:{app_theme.COLOR_PANEL};"
            f" border:1px solid {app_theme.COLOR_BORDER};"
            " border-radius:10px; padding:14px;"
        )
        layout.addWidget(title)
        layout.addWidget(detail_label, 1)
        return page

    def _on_nav_clicked(self, button):
        index = self.nav_group.id(button)
        _, tool = self.nav_buttons[index]

        if self.tab_bar is None or tool["section"] != app_config.TAB_SECTION:
            # 不参与标签的那几节：走原来的直连路径，不建标签
            page = self.load_page(index)   # 启动时已预建，这里兜底补建
            self._activate_page(page, tool)
            return

        # 「其他工具」：侧栏点击 = 打开或聚焦。想再要一个同工具的标签
        # 得走右键「新建标签」，免得点两下侧栏就多出两个重复标签。
        current = self._current_tab()
        if current is not None and current["tool"]["key"] == tool["key"]:
            return
        opened = [tab for tab in self.tabs if tab["tool"]["key"] == tool["key"]]
        if opened:
            # 聚焦最近用的那个；就算内建标签被关了，也能落回已有的复本上
            tab = opened[-1]
        else:
            page = self.load_page(index)
            tab = {"id": self._tab_seq, "tool": tool, "page": page,
                   "builtin": True, "builtin_index": index}
            self._tab_seq += 1
            self.tabs.append(tab)
        self._activate_page(tab["page"], tool)

    def _pause_page(self, page):
        """停掉页面的轮询。占位控件没有这些属性，自然会被跳过。"""
        if page is None:
            return
        if hasattr(page, "on_hide"):
            page.on_hide()
            return
        for name in ("refresh_timer", "detail_timer"):
            timer = getattr(page, name, None)
            if timer is not None and timer.isActive():
                timer.stop()

    def closeEvent(self, event):
        """关窗前先让页面停掉轮询、标记后台线程不要再发信号，再等它们收尾，
        否则线程会在窗口析构后往已释放的控件上发信号。"""
        # 热键注册在窗口上，窗口没了就得注销，否则组合键会被一直占着
        if self.hotkey_manager is not None:
            self.hotkey_manager.unregister_all()
            self.hotkey_manager = None
            self.hotkeys = {}

        threads = []
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if hasattr(page, "stop"):
                page.stop()
            else:
                self._pause_page(page)
            # HTML渲染的复本各带一个 QWebEngineView，而它背后是独立的渲染
            # 进程。不先把它释放掉，那些进程会拖到主进程退出才收。
            view = getattr(page, "web_view", None)
            if view is not None:
                view.deleteLater()
            single = getattr(page, "worker_thread", None)
            if single is not None:
                threads.append(single)
            threads.extend(getattr(page, "worker_threads", []))
            threads.extend(getattr(page, "workers", []))
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=3.0)
        super().closeEvent(event)


class ToolWindow(BaseWindow):
    """主窗口：左侧导航 + 右侧堆叠页面 + 底部状态栏。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{app_config.APP_TITLE}  v{app_config.APP_VERSION}")
        self.resize(app_config.WINDOW_WIDTH, app_config.WINDOW_HEIGHT)
        self.setMinimumSize(app_config.WINDOW_MIN_WIDTH,
                            app_config.WINDOW_MIN_HEIGHT)

        self.build_body(with_sidebar=True, with_tabs=True)
        self._build_pages()
        # 欢迎页挂到最后，进场直接显示它（不勾选任何侧栏按钮）
        self.build_welcome()
        self.show_welcome()

    # ---------------- 「其他工具」选项卡栏入口 ----------------
    def _create_page(self, tool):
        """建页时顺手给「其他工具」的页头挂上右键菜单。

        挂在这里而不是 _on_nav_clicked：页面是分批预建、每页只建一次，
        而且都在窗口显示之前，所以正好挂一次。放到切页的地方就会每访问
        一次重连一个 lambda，菜单项越堆越多。
        """
        page = super()._create_page(tool)
        if tool["section"] != app_config.TAB_SECTION:
            return page
        # 解析失败的页（_error_page）是裸 QWidget，没有 header
        if not hasattr(page, "header"):
            return page
        page.header.setContextMenuPolicy(Qt.CustomContextMenu)
        page.header.customContextMenuRequested.connect(
            # 捕获 page 本身而不只是它的 header：新建标签的复制源是
            # **右键的那一页**，不能拿"当前页"去猜
            lambda position, one=page: self._show_page_menu(one, position))
        return page

    def _show_page_menu(self, page, position):
        """页头右键：标签相关操作 + 标签栏开关。"""
        tool = self._page_tool(page)
        if tool is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(app_theme.build_style_sheet())
        menu.setToolTipsVisible(True)
        menu.addAction("新建标签（复制当前内容）",
                       lambda: self._new_tab(page, tool))

        opened = self._tab_of_page(page)
        close = menu.addAction("关闭此标签", lambda: self._close_tab(opened["id"]))
        # 内建页是侧栏的映射目标，关掉标签只是把它从标签栏摘下来，
        # 工具本身还能从侧栏进去 —— 所以这里不禁用，只是说清楚
        close.setEnabled(opened is not None)

        menu.addSeparator()
        menu.addAction("隐藏选项卡栏" if self.tabs_enabled else "显示选项卡栏",
                       self.toggle_tab_bar)
        menu.exec_(page.header.mapToGlobal(position))

    def _page_tool(self, page):
        """页面控件对应的工具；认不出来返回 None。"""
        tab = self._tab_of_page(page)
        if tab is not None:
            return tab["tool"]
        tool = getattr(page, "tool", None)     # 占位页上挂了一份
        if tool is not None:
            return tool
        index = self.stack.indexOf(page)
        if 0 <= index < len(self.nav_buttons):
            return self.nav_buttons[index][1]
        return None

    # ---------------- 侧边导航（只有主窗口用） ----------------
    def _build_sidebar_toggle(self):
        """侧栏右缘那条竖着的折叠条。

        做成一条独立的小按钮而不是把箭头塞进侧栏里：折叠之后侧栏整个隐掉，
        箭头必须留在外面才点得到，否则折起来就展不开了。
        """
        self.sidebar_toggle = QPushButton("◀")
        self.sidebar_toggle.setObjectName("SidebarToggle")
        self.sidebar_toggle.setFixedWidth(app_config.SIDEBAR_TOGGLE_WIDTH)
        # QPushButton 默认纵向是 Fixed，不给 Expanding 的话这条只有按钮那么高
        self.sidebar_toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.sidebar_toggle.setCursor(Qt.PointingHandCursor)
        self.sidebar_toggle.setToolTip("折叠侧栏")
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        self._sidebar_anim = None
        return self.sidebar_toggle

    def eventFilter(self, obj, event):
        # 侧栏动画期间用截图覆盖内容区；内容区尺寸每帧都在变，同步缩放覆盖层
        if obj is self.stack and event.type() == QEvent.Resize:
            overlay = self._sidebar_overlay
            if overlay is not None:
                overlay.setGeometry(self.stack.rect())
        return super().eventFilter(obj, event)

    def _begin_sidebar_overlay(self):
        """动画期间给内容区盖一层当前页面截图。

        每帧重排/重绘内容区（尤其是带几千个节点的 JSON 树）是展开侧栏
        卡顿的来源；截一张图盖住，动画只做缩放，结束后再一次性重绘。
        """
        self._end_sidebar_overlay()
        if not self.stack.isVisible() or self.stack.width() <= 0:
            return
        pixmap = self.stack.grab()
        if pixmap.isNull():
            return
        page = self.stack.currentWidget()
        if page is not None:
            page.setUpdatesEnabled(False)
            page.hide()
            self._sidebar_frozen_page = page
        overlay = QLabel(self.stack)
        overlay.setPixmap(pixmap)
        overlay.setScaledContents(True)
        overlay.setGeometry(self.stack.rect())
        overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        overlay.setFocusPolicy(Qt.NoFocus)
        overlay.show()
        overlay.raise_()
        self._sidebar_overlay = overlay
        self.stack.installEventFilter(self)

    def _end_sidebar_overlay(self):
        overlay = self._sidebar_overlay
        self._sidebar_overlay = None
        if overlay is not None:
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        page = self._sidebar_frozen_page
        self._sidebar_frozen_page = None
        if page is not None:
            try:
                page.show()
                page.setUpdatesEnabled(True)
                page.update()
            except RuntimeError:
                pass
        if hasattr(self, "stack") and self.stack is not None:
            self.stack.removeEventFilter(self)

    def toggle_sidebar(self):
        """折叠 / 展开侧栏，宽度用一个短缓动过渡。省下的宽度全给内容区。"""
        self.sidebar_collapsed = not self.sidebar_collapsed
        self.sidebar_toggle.setText("▶" if self.sidebar_collapsed else "◀")
        self.sidebar_toggle.setToolTip(
            "展开侧栏" if self.sidebar_collapsed else "折叠侧栏")
        target = 0 if self.sidebar_collapsed else app_config.SIDEBAR_WIDTH

        if self._sidebar_anim is not None:
            try:
                self._sidebar_anim.stop()
            except RuntimeError:
                pass
            self._sidebar_anim = None
            self._end_sidebar_overlay()

        if not ui_motion.motion_enabled():
            self._end_sidebar_overlay()
            self.sidebar.setFixedWidth(app_config.SIDEBAR_WIDTH)
            self.sidebar.setVisible(not self.sidebar_collapsed)
            return

        if self.sidebar_collapsed:
            current = self.sidebar.width() if self.sidebar.isVisible() else 0
            self.sidebar.setMinimumWidth(0)
        else:
            current = self.sidebar.width() if self.sidebar.isVisible() else 0
            self.sidebar.setMinimumWidth(0)
            self.sidebar.setMaximumWidth(current)
            self.sidebar.setVisible(True)

        self._begin_sidebar_overlay()
        animate = QPropertyAnimation(self.sidebar, b"maximumWidth", self)
        animate.setDuration(190)
        animate.setStartValue(current)
        animate.setEndValue(target)
        animate.setEasingCurve(QEasingCurve.OutCubic)
        if self.sidebar_collapsed:
            # 动画跑到 0 之后再隐藏：提前隐藏会直接跳一下，前面的缓动就白做了
            animate.finished.connect(self._finish_sidebar_collapse)
        else:
            animate.finished.connect(self._finish_sidebar_expand)
        self._sidebar_anim = animate
        animate.start()

    def _finish_sidebar_collapse(self):
        if not self.sidebar_collapsed:
            return
        self.sidebar.setVisible(False)
        self.sidebar.setFixedWidth(app_config.SIDEBAR_WIDTH)
        self._sidebar_anim = None
        self._end_sidebar_overlay()

    def _finish_sidebar_expand(self):
        if self.sidebar_collapsed:
            return
        self.sidebar.setVisible(True)
        self.sidebar.setFixedWidth(app_config.SIDEBAR_WIDTH)
        self._sidebar_anim = None
        self._end_sidebar_overlay()

    def _build_sidebar(self):
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(app_config.SIDEBAR_WIDTH)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 18, 12, 10)
        layout.setSpacing(2)

        layout.addWidget(self._build_logo())
        slogan = QLabel(app_config.APP_SLOGAN)
        slogan.setObjectName("LogoSlogan")
        layout.addWidget(slogan)
        layout.addSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.NoFrame)
        holder = QWidget()
        holder.setObjectName("Sidebar")
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 4, 0)
        holder_layout.setSpacing(2)

        self.nav_buttons = []       # [(button, tool), ...]，顺序与页面堆叠一致
        for section in app_config.NAV_SECTIONS:
            tools = [t for t in app_config.TOOL_LIST if t["section"] == section["title"]]
            if not tools:
                continue
            section_label = QLabel(section["title"])
            section_label.setObjectName("NavGroup")
            holder_layout.addWidget(section_label)

            for tool in tools:
                holder_layout.addWidget(self._make_nav_button(tool))

        holder_layout.addStretch(1)
        scroll.setWidget(holder)
        layout.addWidget(scroll, 1)

        footer = QLabel(f"v{app_config.APP_VERSION} · 共 {len(app_config.TOOL_LIST)} 个工具")
        footer.setObjectName("SidebarFooter")
        layout.addWidget(footer)

        self.nav_group.buttonClicked.connect(self._on_nav_clicked)
        return sidebar

    def _build_logo(self):
        """左上角的 logo，做成可点击的回首页入口。

        用 QPushButton 而不是给 QLabel 装鼠标事件：按钮天生有 hover / 按下
        反馈与键盘可达性，样式也能继续走 QSS 的 LogoText，成本更低。
        """
        logo = QPushButton(app_config.APP_NAME)
        logo.setObjectName("LogoText")
        logo.setCursor(Qt.PointingHandCursor)
        logo.setFlat(True)
        logo.setFocusPolicy(Qt.NoFocus)
        logo.setToolTip("回到首页")
        logo.clicked.connect(self.show_welcome)
        self.logo_button = logo     # 测试里要用它验证「点 logo 回首页」
        return logo

    def _make_nav_button(self, tool):
        """侧栏工具按钮：所有一级分组都是平铺的二级按钮。"""
        label = f"  {tool['icon']}   {tool['name']}"
        button = QPushButton(label)
        button.setObjectName("NavBtn")
        button.setCheckable(True)
        button.setCursor(Qt.PointingHandCursor)
        tooltip = tool["desc"] if tool["module"] else f"{tool['desc']}（开发中）"
        button.setToolTip(tooltip)
        button.setContextMenuPolicy(Qt.CustomContextMenu)
        button.customContextMenuRequested.connect(
            lambda position, one=button: self._show_nav_menu(one, position))
        self.nav_group.addButton(button, len(self.nav_buttons))
        self.nav_buttons.append((button, tool))
        return button

    # ---------------- 侧栏右键：新建当前窗口 ----------------
    def _show_nav_menu(self, button, position):
        """右键侧栏里的工具，在独立窗口里再开一个。

        只有 ToolWindow 走 _build_sidebar → _make_nav_button 这条路，
        SingleToolWindow 自己直接建按钮（它只有一个工具，没有"从别的工具
        新建"的语境），所以不用额外判断是不是主窗口。
        """
        tool = self.tool_of_button(button)
        if tool is None:
            return

        menu = QMenu(self)
        menu.setStyleSheet(app_theme.build_style_sheet())
        menu.setToolTipsVisible(True)
        action = menu.addAction("新建当前窗口")
        action.setToolTip("在独立的小窗口里打开「%s」" % tool["name"])
        action.triggered.connect(
            lambda checked=False, one=tool: self.open_tool_in_new_window(one))

        if not tool["module"]:
            action.setEnabled(False)
            action.setText("新建当前窗口（该工具还没开发）")
        else:
            reason = cli.exclusivity_reason(tool)
            if reason:
                # 置灰而不是不显示：菜单项凭空少一项，用户会以为功能坏了
                action.setEnabled(False)
                action.setText("该工具不可多开")
                action.setToolTip(reason)
                menu.addSeparator()
                hint = menu.addAction("（%s）" % reason)
                hint.setEnabled(False)

        menu.exec_(button.mapToGlobal(position))

    def tool_of_button(self, button):
        """按按钮反查工具。找不到返回 None。"""
        for one, tool in self.nav_buttons:
            if one is button:
                return tool
        return None

    def open_tool_in_new_window(self, tool):
        """在新进程里打开一个单工具窗口。

        用独立进程而不是同进程再建一个窗口：单工具窗口有自己的单实例锁和
        生命周期，同进程里塞两个会让「关掉其中一个」的清理变复杂（热键注销、
        剪贴板监听停止都是按窗口做的）。独立进程还顺带保证一个窗口卡住
        不影响另一个。
        """
        if getattr(sys, "frozen", False):
            # 打包后 exe 自己就是入口，不能再把 main.py 当参数传进去
            command = [sys.executable, "--tool", tool["key"]]
        else:
            command = [sys.executable, os.path.join(PROJECT_DIR, "main.py"),
                       "--tool", tool["key"]]
        # 源码运行时换成 pythonw，否则会多一个黑色控制台窗口。
        # 打包成 exe 后 sys.executable 本身就是 GUI 程序，不用换。
        pythonw = os.path.join(PROJECT_DIR, "venv", "Scripts", "pythonw.exe")
        if not getattr(sys, "frozen", False) and os.path.isfile(pythonw):
            command[0] = pythonw
        try:
            subprocess.Popen(command, cwd=PROJECT_DIR)
        except OSError as error:
            QMessageBox.warning(self, "启动失败", "无法启动新窗口：%s" % error)
            return
        self.status.showMessage("已新建「%s」窗口" % tool["name"])


class SingleToolWindow(BaseWindow):
    """单工具窗口：只有目标工具一个页面，没有侧栏。

    从命令行 `--tool <名字>` 启动时用它。相比主窗口省掉两件事：不建侧栏、
    不预建其余页面 —— 那 33 个页面的构造和启动画面的分批等待都没了，
    打开就是目标工具，看起来更像一个专用小工具。

    内部仍然沿用「堆叠 + 一个导航按钮」的结构，只是按钮不显示。
    这样 load_page / open_tool / 关窗清理那一整套逻辑都能原样复用，
    不用为单工具再写一份装载与销毁。
    """

    def __init__(self, tool):
        super().__init__()
        self.tool = tool
        self.setWindowTitle(
            f"{tool['name']} · {app_config.APP_NAME}  v{app_config.APP_VERSION}")
        self.resize(app_config.WINDOW_WIDTH, app_config.WINDOW_HEIGHT)
        self.setMinimumSize(app_config.WINDOW_MIN_WIDTH,
                            app_config.WINDOW_MIN_HEIGHT)

        button = QPushButton()
        self.nav_group.addButton(button, 0)
        self.nav_buttons = [(button, tool)]
        self.loaded = [False]
        self.preload_index = 0

        self.build_body(with_sidebar=False)
        self.stack.addWidget(self._make_placeholder(tool))
        button.setChecked(True)
        self.stack.setCurrentIndex(0)

    def open_tool(self, key):
        """单工具窗口只有一个工具，key 对不上就什么都不做。"""
        return key == self.tool["key"]

    def show_welcome(self):
        """单工具窗口没有首页，直接激活自己的页面。

        主窗口走 build_welcome() 建欢迎页；这里必须覆写，否则 Launcher.finish()
        调用的 show_welcome() 会因为 welcome 为 None 直接返回，页面永远不会
        on_show()，像任务管理器这种靠 on_show 开轮询的页就是一潭死水。
        """
        page = self.load_page(0)
        self._activate_page(page, self.tool)


class Launcher:
    """启动流程：先显示圆环启动画面，分批把页面建好，再打开主窗口。

    分批的意义：41 个页面一次建完要 2.7 秒，期间事件循环被占住，
    圆环不会转、窗口也不响应，看起来像卡死。每建几个就让出一次控制权，
    圆环就能持续转动，用户能看出程序在工作。
    """

    SLICE_MS = 45          # 每个时间片最多占用的毫秒数，用完让出事件循环
    MIN_SPLASH_MS = 1500   # 启动画面最短显示时长，避免一闪而过

    def __init__(self, app, tool=None):
        self.app = app
        self.elapsed = QElapsedTimer()
        # 单工具模式不需要启动画面，连构造都不做 —— SplashWindow 是顶层窗口，
        # 建出来哪怕不 show，也会在任务栏/切屏时闪一下
        self.splash = SplashWindow() if tool is None else None
        self.window = None
        self.failed = False
        # 非 None 时只开这一个工具的独立窗口（命令行 --tool 指定）
        self.tool = tool

    def start(self):
        self.elapsed.start()
        # 单工具模式没必要转圆环：只有一个页面要建，快得看不见，
        # 硬等 MIN_SPLASH_MS 反而像是启动慢
        if self.tool is None:
            self.splash.show()
            self.splash.start_ring()
            self.splash.set_progress(0, "正在初始化…", "准备环境")
        # 让启动画面先画出来，再开始干活
        QTimer.singleShot(60, self.create_window)

    # 单工具模式下 splash 是 None，这两层包装让调用点不用到处判空
    def _set_progress(self, percent, text, sub):
        if self.splash is not None:
            self.splash.set_progress(percent, text, sub)

    def _close_splash(self):
        if self.splash is not None:
            self.splash.stop_ring()
            self.splash.close()

    def create_window(self):
        try:
            self.window = (ToolWindow() if self.tool is None
                           else SingleToolWindow(self.tool))
        except Exception:
            self.failed = True
            self._close_splash()
            QMessageBox.critical(None, "启动失败", traceback.format_exc())
            self.app.quit()
            return
        QTimer.singleShot(10, self.load_batch)

    def load_batch(self):
        """按时间片建页面：连续建到本片用满，再让出控制权给事件循环。

        不用「每批 N 个 + singleShot(1)」那种写法：Windows 的定时器
        粒度约 15ms，21 批会白白多花 0.3 秒以上。这里按耗时切片，
        既让圆环转起来，又不浪费在等待上。
        """
        try:
            slice_start = self.elapsed.elapsed()
            while True:
                done, total = self.window.preload_next()
                if done >= total:
                    break
                if self.elapsed.elapsed() - slice_start >= self.SLICE_MS:
                    break
        except Exception:
            self.failed = True
            self._close_splash()
            QMessageBox.critical(None, "启动失败", traceback.format_exc())
            self.app.quit()
            return

        done = self.window.preload_index
        total = len(self.window.nav_buttons)
        percent = int(done * 100 / total) if total else 100
        self._set_progress(percent, f"正在初始化工具（{done}/{total}）",
                           f"{percent}%")

        if done >= total:
            # 建得太快会让启动画面一闪而过，补足最短显示时长
            # 单工具模式没有启动画面，不必补最短显示时长
            if self.splash is not None:
                remain = self.MIN_SPLASH_MS - self.elapsed.elapsed()
            else:
                remain = 0
            self._set_progress(100, "初始化完成", "100%")
            QTimer.singleShot(max(0, remain), self.finish)
        else:
            QTimer.singleShot(0, self.load_batch)

    def finish(self):
        self._close_splash()

        self.window.show()
        # 进场停在欢迎页，这里不需要触发任何工具页的采集 —— 那些页面
        # 等用户真正切过去时再由 _on_nav_clicked 调 on_show，省掉启动时
        # 白跑一遍（原来是这样：进场就采配置信息，而用户可能根本不去那个页）
        self.window.show_welcome()

        # 剪贴板历史要常驻记录，不能等用户切到那个页面才开始
        self.window.start_background_tools()

        # 窗口有原生句柄之后才能注册全局热键
        failed = self.window.setup_hotkeys()
        if failed:
            self.window.status.showMessage(
                f"热键 {'、'.join(failed)} 已被其他程序占用，可在界面里手动打开对应工具"
            )
        else:
            # 用 registered_hotkeys 而不是直接遍历 GLOBAL_HOTKEYS：
            # 单工具窗口只注册自己那一个，直接遍历会把没注册的也列出来
            combos = "  ".join(
                f"{combo} {app_config.TOOL_BY_KEY.get(key, {}).get('name', key)}"
                for key, combo in self.window.registered_hotkeys())
            if combos:
                self.window.status.showMessage(f"就绪　·　全局热键：{combos}")
            else:
                self.window.status.showMessage("就绪")
        if app_config.LAST_MIGRATION_MOVED:
            self.window.status.showMessage(
                "已将旧数据 %d 个文件迁移到 %s"
                % (app_config.LAST_MIGRATION_MOVED, app_config.DATA_DIR)
            )
        if app_config.LAST_MIGRATION_ERRORS:
            errors = app_config.LAST_MIGRATION_ERRORS
            QMessageBox.warning(
                self.window, "旧数据迁移未完成",
                "有 %d 个文件未能迁移，下次启动会自动重试：\n\n%s\n\n旧目录：%s"
                % (len(errors), "\n".join(errors[:8]), app_config.LEGACY_DATA_DIR)
            )
        # 窗口显示后，空闲时预热任务管理器的进程列表：用户第一次点它时
        # 不用等空表加载，后台扫描自动排在低优先级。
        QTimer.singleShot(500, self._warm_task_manager)

    def _warm_task_manager(self):
        if self.window is None:
            return
        page = self.window.page_for_key("taskmgr")
        if page is not None and hasattr(page, "warm_up"):
            page.warm_up()


def main():
    # 提权助手指令：打包成 exe 后没有 python 解释器可用，启动项管理要提权时
    # 会用 `HillTools.exe --elevate-job <文件>` 把 exe 自己再拉起来一份。
    # 这个分支必须最先处理 —— 它不该过单实例判重（主窗口正开着才是常态），
    # 也不该建 QApplication。
    if len(sys.argv) >= 3 and sys.argv[1] == "--elevate-job":
        from tools import startup_elevate
        return startup_elevate.run_job(sys.argv[2])

    # 命令行分支要在建 QApplication 之前处理：--help / --list 只是打印文本，
    # 走一遍 Qt 初始化纯属浪费（而且打包后没控制台，还得另外附回去）
    options = cli.parse_args(sys.argv[1:])
    action = options["action"]

    if action in (cli.ACTION_HELP, cli.ACTION_LIST, cli.ACTION_BAD):
        cli.ensure_console()
        if action == cli.ACTION_HELP:
            print(cli.help_text())
            return 0
        if action == cli.ACTION_LIST:
            print(cli.list_text())
            return 0
        cli.say("参数有误", "参数有误：%s\n\n%s" % (options["error"], cli.help_text()))
        return cli.EXIT_BAD_ARGS

    # 新版数据放在项目根目录 data/ 下；启动时把旧版 %APPDATA%\HillTools
    # 里的数据迁过来，迁完旧目录会被清空。
    app_config.migrate_legacy_data()

    tool = None
    if action == cli.ACTION_TOOL:
        tool = cli.resolve_tool(options["key"])
        if tool is None:
            cli.say("找不到工具", "找不到工具「%s」。可用 %s --list 查看全部工具名。"
                    % (options["key"], cli.program_name()))
            return cli.EXIT_NO_TOOL
        if not tool["module"]:
            cli.say("工具未开发", "「%s」还没开发，暂时不能在命令行启动。"
                    % tool["name"])
            return cli.EXIT_NO_TOOL

    # 单实例判重放在建 QApplication 之前：拒绝的时候不该先花一两秒初始化 Qt、
    # 更不该弹出个启动画面再告诉用户「已经开着了」。
    #
    # 每个窗口可能要占多份资源（主窗口四份全占，见 cli.required_resources），
    # 所以逐把拿锁，任何一把拿不到就整体放弃。
    guards = []
    blocked_by = None
    for resource in cli.required_resources(tool):
        guard = SingleInstance(resource)
        if not guard.acquired:
            blocked_by = resource
            break
        guards.append(guard)

    if blocked_by is not None:
        # 谁占着这份资源？先按这个工具自己的窗户找，再退回主窗口 ——
        # 主窗口占着全部四份资源，是更常见的那个占用者
        holder = app_config.TOOL_BY_KEY.get(blocked_by)
        found = cli.bring_to_front(cli.window_title(holder))
        if not found:
            found = cli.bring_to_front(cli.window_title(None))
        reason = ("「%s」正在另一个窗口里使用中，它读写共享存档，"
                  "同时开两个会互相覆盖记录"
                  % (holder["name"] if holder else blocked_by))
        if found:
            cli.say("已经在运行", "%s。\n\n已把开着的那个窗口调到前台。" % reason)
        else:
            cli.say("已经在运行",
                    "%s。\n\n但没找到它的窗口（可能被最小化到别的地方了），"
                    "请手动切换过去。" % reason)
        # 没拿到的锁要放掉，不然会一直占着（本进程马上要退出，这里只是保险）
        for guard in guards:
            guard.release()
        return cli.EXIT_NO_TOOL

    # 下面三个属性都必须在 QApplication 之前设置
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    # QtWebEngine 要求共享 OpenGL 上下文在 QCoreApplication 之前声明。
    # HTML渲染页是**惰性** import 的（首次进入才探测引擎，免得启动时拉起
    # GPU 进程），那时 QApplication 早建好了 —— 只设 AA_ShareOpenGLContexts
    # 还不够，import 同样会抛：
    #   ImportError: QtWebEngineWidgets must be imported or Qt.AA_ShareOpenGLContexts
    #   must be set before a QCoreApplication instance is created
    # 这里把属性设上，页面里的惰性 import 才能真正成功。
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

    app = QApplication(sys.argv)
    app.setStyleSheet(app_theme.build_base_style_sheet())
    app.setPalette(app_theme.build_palette())
    app.setApplicationName(app_config.APP_NAME)

    launcher = Launcher(app, tool=tool)
    launcher.guards = guards        # 挂住不放：锁要活到进程退出
    launcher.start()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
