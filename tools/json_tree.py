# -*- coding: utf-8 -*-
"""JSON 代码树视图。

像代码一样展示 JSON：每一层一行，靠缩进体现层级，容器左边有折叠三角，
括号后面跟着「N 项」计数，键名/字符串/数字/布尔/null 分别着色。
右键节点可复制路径、节点值、整个分支。
"""

import json

from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetrics, QKeySequence
from PyQt5.QtGui import QPolygon, QStandardItem, QStandardItemModel
from PyQt5.QtWidgets import QShortcut
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCompleter,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import app_config
import app_theme
from tools import crawler_core as core
from tools import jsonata_lite

INDENT_WIDTH = app_theme.JSON_INDENT_WIDTH
LINE_HEIGHT = app_theme.JSON_LINE_HEIGHT
TRIANGLE_WIDTH = app_theme.JSON_TRIANGLE_WIDTH
PAD_LEFT = 8
PAD_RIGHT = 30

# 输入后多久算补全候选。收集键名要遍历作用域，攒一下再算，打字才不发滞。
SUGGEST_DELAY_MS = 150


def compact_button(text, tooltip):
    """工具栏按钮：小圆角、无内边距，避免按钮多时把搜索框挤没。"""
    button = QPushButton(text)
    button.setObjectName("Chip")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip(tooltip)
    button.setMinimumWidth(48)
    return button


class JsonLine:
    """一行 JSON 的展示模型。

    与 QTreeWidgetItem 一对一，但只描述「这一行长什么样」：
    层级、键名、值、是否是容器、是否收尾括号。
    """

    def __init__(self, key, value, path, depth, is_container=False, size=0,
                 is_last=True, is_closing=False, bracket=""):
        self.key = key
        self.value = value
        self.path = path
        self.depth = depth
        self.is_container = is_container
        self.size = size
        self.is_last = is_last
        self.is_closing = is_closing
        self.bracket = bracket
        self.matched = False          # 关键词搜索命中
        self.query_hit = False        # 查询表达式命中（与搜索相互独立，可同时为真）
        self.tokens = []
        self.count_text = ""
        self.width = 0
        self.build_tokens()

    # ---------------- 展示 ----------------
    def build_tokens(self):
        """预先把这一行拆成带颜色的片段，绘制时直接用。"""
        punct = app_theme.COLOR_JSON_BRACE
        self.tokens = []
        self.count_text = ""

        if self.is_closing:
            self.tokens.append((self.bracket, punct, False))
            if not self.is_last:
                self.tokens.append((",", punct, False))
            return

        # 数组元素不带键名，直接展示元素值（与参考界面一致）
        if self.key is not None and not isinstance(self.key, int):
            self.tokens.append(
                (json.dumps(str(self.key), ensure_ascii=False),
                 app_theme.COLOR_JSON_KEY, True)
            )
            self.tokens.append((" : ", punct, False))

        if self.is_container:
            opener = "{" if isinstance(self.value, dict) else "["
            closer = "}" if isinstance(self.value, dict) else "]"
            self.tokens.append((opener, punct, False))
            if self.size == 0:
                self.tokens.append((" " + closer, punct, False))
                if not self.is_last:
                    self.tokens.append((",", punct, False))
            else:
                # 非空容器的条目数单独用更小的字号画在括号后面
                self.count_text = "%d 项" % self.size
            return

        self.tokens.append((scalar_text(self.value), value_color(self.value), False))
        if not self.is_last:
            self.tokens.append((",", punct, False))

    def line_text(self):
        """这一行的纯文本（去掉颜色），用于复制整行。"""
        head = " " * (self.depth * 2)
        return head + "".join(token[0] for token in self.tokens) + \
            ("  " + self.count_text if self.count_text else "")

    def select_text(self):
        """可被鼠标选中的正文（不含缩进，也不含「N 项」计数）。

        缩进是层级的视觉提示、计数是元信息，都不该被选中复制。
        这里的范围必须和屏幕上高亮到的字符严格一一对应 ——
        选了一半却复制出别的东西，比选不中更让人困惑。
        """
        return "".join(token[0] for token in self.tokens)

    def type_label(self):
        if self.is_container:
            return ("对象" if isinstance(self.value, dict) else "数组") + \
                "(%d 项)" % self.size
        if self.value is None:
            return "空值"
        if isinstance(self.value, bool):
            return "布尔"
        if isinstance(self.value, int):
            return "整数"
        if isinstance(self.value, float):
            return "浮点"
        return "字符串"

    def bracket_path(self):
        """["flight"]["airline"] 这种带引号的下标路径，和参考界面一致。"""
        return bracket_path(self.path)

    def path_literal(self):
        """可直接粘进代码的取值表达式：data['flight']['airline']。"""
        if not self.path:
            return "data"
        result = "data"
        for piece in split_path(self.path):
            if isinstance(piece, int):
                result += f"[{piece}]"
            else:
                result += f"[{piece!r}]"
        return result


class JsonCodeDelegate(QStyledItemDelegate):
    """把每一行画成代码：缩进 + 折叠三角 + 着色片段 + 条目数。

    鼠标悬停时在行尾追加「复制路径 | 复制节点  路径: [...]」提示，
    鼠标移到提示文字上直接点击就能复制。
    """

    HINT_PATH = "复制路径"
    HINT_VALUE = "复制节点"

    def __init__(self, view):
        super().__init__(view.tree)
        self.view = view
        self.font = QFont(app_theme.FONT_MONO)
        self.font.setPointSize(10)
        self.bold_font = QFont(self.font)
        self.bold_font.setBold(True)
        self.small_font = QFont(self.font)
        self.small_font.setPointSize(8)
        self.hint_font = QFont(app_theme.FONT_FAMILY)
        self.hint_font.setPointSize(8)
        self.metrics = QFontMetrics(self.font)
        self.bold_metrics = QFontMetrics(self.bold_font)
        self.small_metrics = QFontMetrics(self.small_font)
        self.hint_metrics = QFontMetrics(self.hint_font)

    def hint_segments(self, line):
        """悬停提示的文案片段：[(文本, 颜色, 是否是可点操作)]"""
        path = line.bracket_path()
        return [
            (self.HINT_PATH, app_theme.COLOR_ACCENT, True),
            ("  |  ", app_theme.COLOR_JSON_BRACE, False),
            (self.HINT_VALUE, app_theme.COLOR_ACCENT, True),
            ("   路径: " + path, app_theme.COLOR_JSON_COUNT, False),
        ]

    def content_width(self, line):
        width = self.indent_of(line)
        if line.is_container and line.size:
            width += TRIANGLE_WIDTH
        for text, _, bold in line.tokens:
            width += self.metrics_for(bold).horizontalAdvance(text)
        if line.count_text:
            width += self.small_metrics.horizontalAdvance(line.count_text) + 6
        return width

    def metrics_for(self, bold):
        return self.bold_metrics if bold else self.metrics

    def indent_of(self, line):
        return PAD_LEFT + line.depth * INDENT_WIDTH

    def sizeHint(self, option, index):
        """只固定行高，宽度给一个很小的值。

        JSON 行往往很长，若把真实内容宽度作为建议宽度返回，
        整个输出区会要求很宽的空间，把左侧输入区挤成一条缝。
        这里让宽度由 splitter 决定，超出部分靠横向滚动条查看。
        """
        return QSize(80, LINE_HEIGHT)

    def measure(self, line):
        return self.content_width(line) + PAD_RIGHT

    def paint(self, painter, option, index):
        line = index.data(Qt.UserRole)
        if line is None:
            super().paint(painter, option, index)
            return

        painter.save()
        rect = option.rect
        hovered = bool(option.state & QStyle.State_MouseOver)
        if option.state & QStyle.State_Selected:
            painter.fillRect(rect, QColor(app_theme.COLOR_ACCENT_DIM))
        elif hovered:
            painter.fillRect(rect, QColor(app_theme.COLOR_PANEL_HOVER))
        # 命中底色的透明度跟着主题走：深色底上 46 就够显眼，浅色底上
        # 同样的透明度会被白底吃掉，看着像没高亮
        if line.matched:
            match_color = QColor(app_theme.COLOR_JSON_MATCH)
            match_color.setAlpha(app_theme.COLOR_JSON_MATCH_ALPHA)
            painter.fillRect(rect, match_color)
        if line.query_hit:
            query_color = QColor(app_theme.COLOR_JSON_QUERY)
            query_color.setAlpha(app_theme.COLOR_JSON_QUERY_ALPHA)
            painter.fillRect(rect, query_color)

        x = rect.left() + self.indent_of(line)
        center_y = rect.top() + rect.height() // 2

        if line.is_container and line.size:
            expanded = bool(self.view.tree.isExpanded(index))
            self.draw_triangle(painter, x + 1, center_y, expanded)
            x += TRIANGLE_WIDTH

        baseline = rect.top() + (rect.height() + self.metrics.ascent()
                                 - self.metrics.descent()) // 2
        # 文字选区底纹画在字符底下、正文之上。和命中测试共用 char_rects，
        # 保证「高亮到哪儿」和「复制出什么」永远一致。
        selection = self.view.selection_in(line)
        if selection is not None:
            self.draw_selection(painter, line, x, baseline, selection)

        for text, color, bold in line.tokens:
            painter.setFont(self.bold_font if bold else self.font)
            painter.setPen(QColor(color))
            painter.drawText(x, baseline, text)
            x += self.metrics_for(bold).horizontalAdvance(text)

        if line.count_text:
            x += 6
            painter.setFont(self.small_font)
            painter.setPen(QColor(app_theme.COLOR_JSON_COUNT))
            painter.drawText(x, baseline, line.count_text)
            x += self.small_metrics.horizontalAdvance(line.count_text)

        # 悬停提示：画在行尾，记录了各片段位置供点击命中
        if hovered:
            self.draw_hint(painter, line, x + 18, baseline, option)

        painter.restore()

    def draw_hint(self, painter, line, x, baseline, option):
        """绘制「复制路径 | 复制节点  路径: [...]」，并记录可点区域。"""
        hits = []
        painter.setFont(self.hint_font)
        for text, color, clickable in self.hint_segments(line):
            painter.setPen(QColor(color))
            painter.drawText(x, baseline, text)
            width = self.hint_metrics.horizontalAdvance(text)
            if clickable:
                hits.append((x, x + width, text))
            x += width
        self.view.set_hover_hits(hits, option.rect.top(), option.rect.bottom())

    def draw_selection(self, painter, line, body_left, baseline, selection):
        """画字符级选区底纹。selection 是 (起点, 终点)，下标对应 select_text()。"""
        start, end = selection
        if start >= end:
            return
        left = self.x_of_char(line, body_left, start)
        right = self.x_of_char(line, body_left, end)
        # 字符的上下边界从 baseline 推：正文高度就是 ascent + descent
        top = baseline - self.metrics.ascent() - 1
        height = self.metrics.ascent() + self.metrics.descent() + 2
        color = QColor(app_theme.COLOR_SELECTION)
        color.setAlpha(app_theme.COLOR_SELECTION_ALPHA)
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawRect(QRect(left, top, right - left, height))
        painter.restore()

    def char_widths(self, line):
        """每个字符占多宽。

        逐段算而不是整行一次性量：键名是加粗的，加粗后单个字符的宽度
        和普通字体不一样，整行量出来的坐标会随累加误差越漂越远。
        """
        widths = []
        for text, _, bold in line.tokens:
            metrics = self.metrics_for(bold)
            for char in text:
                widths.append(metrics.horizontalAdvance(char))
        return widths

    def body_left(self, line, rect):
        """正文起始 x（缩进 + 折叠三角占位之后）。必须与 paint 里的一致。"""
        x = rect.left() + self.indent_of(line)
        if line.is_container and line.size:
            x += TRIANGLE_WIDTH
        return x

    def char_at(self, line, rect, x):
        """屏幕 x 落在正文第几个字符上，返回 0..len(正文)。

        取字符中线判定：光标在字符左半边算这个字符，右半边算下一个。
        按下与拖动都走这一个函数，选区端点才不会因为两次计算方式不同而抖动。

        边界用 <= 而不是 <：x 正好落在字符中线时归左边那个字符。
        这样 char_at 与 x_of_char 能严格互为逆运算（前者喂后者算出的
        中点必须回到同一个下标），靠运气而不是靠规则的话，
        测试里那个"下标 0 的字符中心回到了 1"就是这么冒出来的。
        """
        widths = self.char_widths(line)
        if not widths:
            return 0
        offset = x - self.body_left(line, rect)
        if offset <= 0:
            return 0
        walked = 0.0
        for index, width in enumerate(widths):
            if offset <= walked + width / 2.0:
                return index
            walked += width
        return len(widths)

    def x_of_char(self, line, body_left, index):
        """第 index 个字符的左边缘 x；index 等于长度时是正文末尾。"""
        widths = self.char_widths(line)
        index = max(0, min(index, len(widths)))
        return body_left + sum(widths[:index])

        """绘制「复制路径 | 复制节点  路径: [...]」，并记录可点区域。"""
        hits = []
        painter.setFont(self.hint_font)
        for text, color, clickable in self.hint_segments(line):
            painter.setPen(QColor(color))
            painter.drawText(x, baseline, text)
            width = self.hint_metrics.horizontalAdvance(text)
            if clickable:
                hits.append((x, x + width, text))
            x += width
        self.view.set_hover_hits(hits, option.rect.top(), option.rect.bottom())

    def draw_triangle(self, painter, x, center_y, expanded):
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(app_theme.COLOR_JSON_INDEX)))
        if expanded:
            points = [QPoint(x, center_y - 2), QPoint(x + 8, center_y - 2),
                      QPoint(x + 4, center_y + 3)]
        else:
            points = [QPoint(x + 1, center_y - 4), QPoint(x + 1, center_y + 4),
                      QPoint(x + 6, center_y)]
        painter.drawPolygon(QPolygon(points))


class QueryCompleter(QCompleter):
    """查询框的自动补全器。

    候选在弹窗里显示成「名字 + 说明」，但补进输入框的只该是名字本身，
    所以这里从 UserRole 取原文（QCompleter 默认取 DisplayRole）。
    """

    def splitPath(self, path):
        """QLineEdit 交给补全器的是整行文本，只取末尾正在输入的那个词。

        不重写的话，输入 allPrices[price 会拿整行去匹配候选，一个都匹配不上。
        """
        return [jsonata_lite.current_word(path)]

    def pathFromIndex(self, index):
        name = self.model().data(index, Qt.UserRole)
        return name if name else super().pathFromIndex(index)


class JsonTreeView(QWidget):
    """JSON 代码树：顶部工具条 + 代码风格树 + 底部路径条。"""

    status_changed = pyqtSignal(str)
    node_selected = pyqtSignal(object)
    request_fullscreen = pyqtSignal()
    request_sort = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.root_value = None
        self.node_count = 0
        self.max_depth = 0
        self.matches = []
        self.match_index = -1
        # 查询命中的 item 引用，树重建时必须一起丢掉（见 reset_query_state）
        self.query_items = []
        self.path_items = None        # path -> item 索引，树重建后置 None
        self.result_panel_shown = False
        # 悬停行提示中可点击区域的 x 区间与所在行的 y 范围
        self.hover_hits = []
        self.hover_top = 0
        self.hover_bottom = -1
        # 字符级选区。跨行拖动时可能覆盖多行，所以按行分别记录：
        #   sel_anchor / sel_caret 是 (item, 字符下标) 两个端点
        #   selection_in() 按行算出各自的 [start, end)
        self.sel_anchor = None        # (QTreeWidgetItem, index)
        self.sel_caret = None         # (QTreeWidgetItem, index)
        self.sel_dragging = False
        # 按下时的视口坐标。双击处理要用它判断"点在三角上还是正文上" ——
        # itemDoubleClicked 是队列信号，处理时鼠标可能已经移开，不能现查。
        self.last_click_pos = None
        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.toolbar = self.build_toolbar()
        layout.addLayout(self.toolbar)

        self.tree = QTreeWidget()
        self.tree.setObjectName("JsonTree")
        self.tree.setColumnCount(1)
        self.tree.header().setVisible(False)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        # JSON 内容往往很宽，若让 sizeHint 生效会把左侧输入区挤没，
        # 这里让水平方向忽略建议尺寸，宽度完全交给 splitter 分配。
        self.tree.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.tree.setMinimumWidth(120)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.show_menu)
        self.tree.itemSelectionChanged.connect(self.on_selection_changed)
        self.tree.itemDoubleClicked.connect(self.on_double_clicked)
        self.tree.viewport().setAttribute(Qt.WA_Hover, True)
        self.tree.setMouseTracking(True)
        self.tree.viewport().installEventFilter(self)
        # 键盘事件发给 QApplication.focusWidget()，它不一定是树 ——
        # 程序刚起来时焦点在侧栏的 QScrollArea 上，用户点一下树也可能只是
        # 让 viewport 拿到焦点。所以快捷键用 QShortcut 绑在树自己身上：
        # 只要树在焦点链里就生效，不依赖焦点恰好落在谁那儿。
        self.tree.setFocusPolicy(Qt.StrongFocus)
        self.copy_shortcut = QShortcut(QKeySequence.Copy, self.tree)
        self.copy_shortcut.activated.connect(self.copy_from_selection)
        self.escape_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self.tree)
        self.escape_shortcut.activated.connect(self.clear_selection_with_status)
        self.select_all_shortcut = QShortcut(QKeySequence.SelectAll, self.tree)
        self.select_all_shortcut.activated.connect(self.select_current_line)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tree.header().setStretchLastSection(False)
        self.delegate = JsonCodeDelegate(self)
        self.tree.setItemDelegate(self.delegate)

        # 树和结果面板之间用 splitter：路径往往很长，用户需要能把面板拖大些。
        self.tree_splitter = QSplitter(Qt.Vertical)
        self.tree_splitter.setChildrenCollapsible(False)
        self.tree_splitter.setHandleWidth(8)
        self.tree_splitter.addWidget(self.tree)
        self.tree_splitter.addWidget(self.build_result_panel())
        self.tree_splitter.setStretchFactor(0, 1)
        self.tree_splitter.setStretchFactor(1, 0)
        layout.addWidget(self.tree_splitter, 1)

        self.path_label = QLabel("—")
        self.path_label.setObjectName("Hint")
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.path_label)

        # 过滤器必须最后装。eventFilter 里要碰 self.tree，而工具栏和树是在
        # 它之前建的 —— 提早装的话，构造期间送来的事件会走进 eventFilter
        # 撞上不存在的属性。从 C++ 回调里抛出的 AttributeError 不会被 PyQt
        # 变成普通异常，而是直接 abort 掉进程（现象是 rc=127 且无任何输出）。
        #
        # Tab 补全的过滤器主要挂在补全弹窗上：弹窗是 Qt.Popup 窗口，一弹出
        # 就 grab 键盘，真实按键只到弹窗，装在查询框上的过滤器收不到。
        # 查询框那份是兜底，防某些平台不 grab。
        self.query_completer.popup().installEventFilter(self)
        self.query_edit.installEventFilter(self)

    def build_result_panel(self):
        """查询结果面板：两个选项卡（结果表 / JSON），默认隐藏。

        结果表按「路径 | 值 | 类型」逐行列出、点一行跳到树上；
        JSON 页把命中的值拼成 JSON 数组，方便整段复制走。
        """
        self.result_panel = QWidget()
        box = QVBoxLayout(self.result_panel)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.query_label = QLabel("")
        self.query_label.setObjectName("Hint")
        head.addWidget(self.query_label, 1)
        self.query_copy_button = compact_button("复制 JSON", "复制 JSON 选项卡里的内容")
        self.query_copy_button.clicked.connect(self.copy_result_json)
        head.addWidget(self.query_copy_button)
        self.query_close_button = compact_button("关闭", "清空查询并收起结果面板")
        self.query_close_button.clicked.connect(self.clear_query)
        head.addWidget(self.query_close_button)
        box.addLayout(head)

        # 错误提示要带位置指针，必须等宽字体才对得齐
        self.query_error_label = QLabel("")
        self.query_error_label.setObjectName("Hint")
        self.query_error_label.setWordWrap(True)
        # 结果表隐藏时这块会占满整个面板，文字不能悬在中间
        self.query_error_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.query_error_label.setStyleSheet(
            "color: %s;" % app_theme.COLOR_DANGER)
        error_font = QFont(app_theme.FONT_MONO)
        error_font.setPointSize(9)
        self.query_error_label.setFont(error_font)
        self.query_error_label.setVisible(False)
        box.addWidget(self.query_error_label)

        self.result_table = QTableWidget(0, 3)
        self.result_table.setHorizontalHeaderLabels(["路径", "值", "类型"])
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.result_table.setAlternatingRowColors(True)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.result_table.setColumnWidth(2, 90)
        self.result_table.cellClicked.connect(self.on_result_clicked)

        # JSON 页用只读等宽文本框：查询结果是派生数据，改了也回流不到树上，
        # 放开编辑只会让人误以为能改文档。
        self.result_json = QPlainTextEdit()
        self.result_json.setReadOnly(True)
        json_font = QFont(app_theme.FONT_MONO)
        json_font.setPointSize(10)
        self.result_json.setFont(json_font)
        self.result_json.setPlaceholderText("查询结果会以 JSON 数组显示在这里")
        self.result_json.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.result_json.setProperty("readOnly", "true")

        self.result_tabs = QTabWidget()
        self.result_tabs.setObjectName("ResultTabs")
        self.result_tabs.addTab(self.result_table, "结果")
        self.result_tabs.addTab(self.result_json, "JSON")
        # 错误态的显隐在 show_query_error 里统一处理，切页签不需要额外动作
        box.addWidget(self.result_tabs, 1)

        self.result_panel.setVisible(False)
        return self.result_panel

    def copy_result_json(self):
        """复制 JSON 选项卡的内容。"""
        text = self.result_json.toPlainText()
        if not text:
            self.status_changed.emit("还没有查询结果可复制")
            return
        QApplication.clipboard().setText(text)
        self.status_changed.emit("已复制查询结果的 JSON")

    def build_toolbar(self):
        """工具栏分两行：第一行搜索与折叠控制，第二行操作按钮。

        单行放不下时按钮会被裁掉，分行后面板变窄也不会挤压。
        """
        wrapper = QVBoxLayout()
        wrapper.setSpacing(4)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        wrapper.addLayout(bar)

        # 第一行：左边关键词搜索，右边类 JSONata 查询，各占一半
        self.count_label = QLabel("共 0 项")
        self.count_label.setObjectName("Hint")
        bar.addWidget(self.count_label)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索 key 或值…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(100)
        self.search_edit.textChanged.connect(self.apply_search)
        self.search_edit.returnPressed.connect(self.jump_to_next_match)
        bar.addWidget(self.search_edit, 1)

        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText("查询：allPrices[price>1000].price")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.setMinimumWidth(120)
        self.query_edit.setToolTip(
            "类 JSONata 表达式，回车执行，输入时有补全提示。\n\n"
            + jsonata_lite.describe_syntax())
        # 只在回车时求值：输入过程中的表达式必然是残缺的，实时跑会一直闪报错
        self.query_edit.returnPressed.connect(self.apply_query)
        self.query_edit.textChanged.connect(self.on_query_text_changed)
        bar.addWidget(self.query_edit, 1)
        self.setup_query_completer()

        # 第二行：折叠控制与操作按钮
        row = QHBoxLayout()
        row.setSpacing(6)
        wrapper.addLayout(row)

        self.fullscreen_button = compact_button("全屏", "隐藏输入区，让 JSON 占满窗口")
        self.fullscreen_button.clicked.connect(self.request_fullscreen.emit)
        row.addWidget(self.fullscreen_button)

        self.collapse_button = compact_button("折叠", "全部收起，只留最外层")
        self.collapse_button.clicked.connect(self.collapse_all)
        row.addWidget(self.collapse_button)

        self.expand_button = compact_button("展开", "按右侧层级展开")
        self.expand_button.clicked.connect(
            lambda: self.expand_to_level(self.level_spin.value())
        )
        row.addWidget(self.expand_button)

        self.level_spin = QSpinBox()
        self.level_spin.setRange(1, 99)
        self.level_spin.setValue(1)
        self.level_spin.setPrefix("层级: ")
        # 宽度要放得下「层级: 18」再加右侧的上下箭头，太窄会把数字压住
        self.level_spin.setFixedWidth(116)
        self.level_spin.setToolTip("要展开到第几层，默认跟随该 JSON 的最大层级")
        self.level_spin.valueChanged.connect(self.expand_to_level)
        row.addWidget(self.level_spin)

        self.sort_button = compact_button("排序", "按键名排序")
        self.sort_button.clicked.connect(self.request_sort.emit)
        row.addWidget(self.sort_button)

        row.addStretch(1)

        # 搜索命中提示放这里：第一行两个输入框已经各占一半，
        # 再挤一个标签进去，窄面板下中文会被裁掉。
        self.search_label = QLabel("")
        self.search_label.setObjectName("Hint")
        row.addWidget(self.search_label)

        self.copy_button = compact_button("复制", "复制选中节点；未选中则复制整棵 JSON")
        self.copy_button.clicked.connect(self.copy_selected)
        row.addWidget(self.copy_button)
        return wrapper

    # ---------------- 建树 ----------------
    def set_value(self, value):
        self.root_value = value
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self.search_label.setText("")
        self.rebuild()

    def reset_query_state(self):
        """清掉查询状态。只能在 tree.clear() 之后调 —— 此时 item 都已销毁。

        这里只把引用丢掉，不去遍历旧 item 抹标记：那些 C++ 对象已经没了。
        结果面板上残留的表格与 JSON 内容也一并清掉。
        """
        self.query_items = []
        self.path_items = None
        self.result_panel_shown = False
        self.result_table.setRowCount(0)
        self.result_json.clear()
        self.result_panel.setVisible(False)
        self.query_label.setText("")
        self.set_query_error("")
        self.query_edit.blockSignals(True)
        self.query_edit.clear()
        self.query_edit.blockSignals(False)

    def clear(self):
        self.root_value = None
        self.rebuild()
        self.count_label.setText("共 0 项")
        self.path_label.setText("—")

    def reset_search_state(self):
        """清掉搜索与查询的命中列表。

        必须在 tree.clear() 之后、任何跳转之前调用：matches 与 query_items
        里存的是 QTreeWidgetItem 引用，树一清空那些 C++ 对象就没了，
        留着旧列表再跳转会在已销毁的对象上操作，直接 RuntimeError。
        """
        self.matches = []
        self.match_index = 0
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self.search_label.setText("")
        self.hover_hits = []
        self.hover_top = -1
        self.hover_bottom = -1
        # 选区两端也持有 item 引用，理由同上：不在这里丢掉就是野指针
        self.sel_anchor = None
        self.sel_caret = None
        self.sel_dragging = False
        self.reset_query_state()

    def rebuild(self):
        # 顺序要紧：先清树（销毁旧 item），再清引用它们的搜索/查询状态
        self.tree.clear()
        self.reset_search_state()
        self.node_count = 0
        self.max_depth = 0
        if self.root_value is None:
            self.count_label.setText("共 0 项")
            return

        self.tree.setUpdatesEnabled(False)
        root = self.tree.invisibleRootItem()
        entries = root_entries(self.root_value)
        if entries is None:
            # 根是标量，直接一行（depth 为 0，故 max_depth 也记 0）
            line = JsonLine(None, self.root_value, "", 0, is_last=True)
            item = QTreeWidgetItem(root)
            item.setData(0, Qt.UserRole, line)
            self.node_count = 1
            self.max_depth = 0
        else:
            self.build_root(root, entries)
        self.tree.setUpdatesEnabled(True)

        # 默认展开到该 JSON 的最大层级（即全部展开）。
        # 层级口径与统计标签一致：1 表示只有根，N 表示嵌套 N 层。
        # 实测 3 万节点建树约 1 秒、展开 0.02 秒，无需为性能做降级。
        self.level_spin.setMaximum(max(1, self.max_depth + 1))
        self.level_spin.blockSignals(True)
        self.level_spin.setValue(self.level_spin.maximum())
        self.level_spin.blockSignals(False)
        self.expand_to_level(self.level_spin.value(), announce=False)
        self.apply_column_width()
        # 换内容后从最左开始看，避免沿用上一份 JSON 的横向位置
        self.tree.horizontalScrollBar().setValue(0)
        self.update_summary()

    def build_root(self, root, entries):
        """把根容器本身也画出来：一行「{  18 项」，末尾补一行「}」。

        根不做成透明层，否则第一行的 { 与最后一行的 } 会缺失，
        看起来就不像一份完整的 JSON 了。
        """
        is_dict = isinstance(self.root_value, dict)
        root_line = JsonLine(None, self.root_value, "", 0, is_container=True,
                             size=len(self.root_value), is_last=True)
        root_item = QTreeWidgetItem(root)
        root_item.setData(0, Qt.UserRole, root_line)
        self.node_count = 1
        self.max_depth = 0

        # 顶层键作为根的子节点，层级从 1 开始
        for index, (key, child) in enumerate(entries):
            if self.node_count >= app_config.JSON_TREE_MAX_NODES:
                break
            self.add_node(root_item, key, child, core.join_path("", key),
                          1, index == len(entries) - 1)

        # 空根（{} / []）在上一行已经内联收尾了，不要再补一行括号
        if not entries:
            return

        # 收尾括号挂在根下面，这样折叠根时它会一起收起，
        # 和代码编辑器的折叠行为一致（缩进仍按 depth=0 渲染）
        closing = JsonLine(None, None, "", 0, is_last=True, is_closing=True,
                           bracket="}" if is_dict else "]")
        closing_item = QTreeWidgetItem(root_item)
        closing_item.setData(0, Qt.UserRole, closing)
        self.node_count += 1

    def apply_column_width(self):
        """按最长一行设置列宽，超宽时由横向滚动条查看。

        不用 ResizeToContents，因为那会让控件按内容要求很宽的空间，
        把左侧输入区挤没；这里显式给一个宽度，布局分配不受影响。
        """
        widest = 80
        for item in self.walk_items():
            line = item.data(0, Qt.UserRole)
            if line is not None:
                widest = max(widest, self.delegate.measure(line))
        self.tree.setColumnWidth(0, min(widest, 4000))

    def add_node(self, parent_item, key, value, path, depth, is_last):
        is_container = isinstance(value, (dict, list))
        size = len(value) if is_container else 0
        line = JsonLine(key, value, path, depth, is_container, size, is_last)
        item = QTreeWidgetItem(parent_item)
        item.setData(0, Qt.UserRole, line)
        self.node_count += 1
        self.max_depth = max(self.max_depth, depth)

        if is_container and size:
            entries = list(value.items()) if isinstance(value, dict) else \
                list(enumerate(value))
            for index, (child_key, child_value) in enumerate(entries):
                if self.node_count >= app_config.JSON_TREE_MAX_NODES:
                    break
                self.add_node(item, child_key, child_value,
                              core.join_path(path, child_key), depth + 1,
                              index == len(entries) - 1)
            closing = JsonLine(None, None, path, depth, is_last=is_last,
                               is_closing=True,
                               bracket="}" if isinstance(value, dict) else "]")
            closing_item = QTreeWidgetItem(item)
            closing_item.setData(0, Qt.UserRole, closing)
            self.node_count += 1
        return item

    def update_summary(self):
        stats = core.json_stats(self.root_value)
        self.count_label.setText(
            "共 %d 项 · 对象 %d · 数组 %d · 层级 %d"
            % (stats["items"], stats["objects"], stats["arrays"], stats["depth"])
        )

    # ---------------- 折叠 ----------------
    def walk_items(self):
        """深度优先遍历所有行，返回 (item, line) 列表。"""
        result = []
        stack = [self.tree.topLevelItem(i)
                 for i in range(self.tree.topLevelItemCount() - 1, -1, -1)]
        while stack:
            item = stack.pop()
            result.append(item)
            for index in range(item.childCount() - 1, -1, -1):
                stack.append(item.child(index))
        return result

    def collapse_all(self):
        for item in self.walk_items():
            item.setExpanded(False)
        self.status_changed.emit("已折叠，只保留最外层")

    def expand_to_level(self, level, announce=True):
        """展开到第 level 层，并让层级框显示该值。

        层级 N 表示「看得见 depth < N 的所有行」，根（depth 0）因此在
        level >= 1 时总是展开——它代表整份文档，收起后只剩一行 `{`，没有信息量。
        """
        for item in self.walk_items():
            line = item.data(0, Qt.UserRole)
            if line is not None:
                item.setExpanded(line.depth < level)
        # 从按钮或代码调用时，输入框要跟着变，否则显示的层数与实际不符
        if self.level_spin.value() != level:
            self.level_spin.blockSignals(True)
            self.level_spin.setValue(level)
            self.level_spin.blockSignals(False)
        if announce:
            self.status_changed.emit(f"已展开到第 {level} 层")

    # ---------------- 搜索 ----------------
    def apply_search(self):
        keyword = self.search_edit.text().strip().lower()
        self.matches = []
        for item in self.walk_items():
            line = item.data(0, Qt.UserRole)
            if line is None:
                continue
            line.matched = bool(keyword) and line_matches(line, keyword)
            if line.matched:
                self.matches.append(item)
        self.match_index = -1
        if not keyword:
            self.search_label.setText("")
        else:
            self.search_label.setText(f"命中 {len(self.matches)} 行")
            if self.matches:
                self.jump_to_next_match()
        self.tree.viewport().update()

    def jump_to_next_match(self):
        if not self.matches:
            if self.search_edit.text().strip():
                self.status_changed.emit("没有命中的行")
            return
        self.match_index = (self.match_index + 1) % len(self.matches)
        item = self.matches[self.match_index]
        expand_ancestors(item)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        # 命中行的内容可能很长，scrollToItem 会把横向滚动条推到右侧，
        # 键名就被滚出视野了。这里复位到最左，保证从行首开始看。
        self.tree.horizontalScrollBar().setValue(0)
        self.search_label.setText(
            f"命中 {len(self.matches)} 行 · 第 {self.match_index + 1} 个"
        )

    # ---------------- 查询 ----------------
    def setup_query_completer(self):
        """给查询框装上自动补全。

        候选由 json_tree 在每次输入后重新算 —— QCompleter 自己拿不到文档，
        它只负责展示。弹窗宽度按最长候选撑开，不然说明列会被截断。
        """
        self.query_model = QStandardItemModel(self)
        self.query_completer = QueryCompleter(self.query_model, self)
        self.query_completer.setWidget(self.query_edit)
        self.query_completer.setCompletionMode(QCompleter.PopupCompletion)
        self.query_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.query_completer.setMaxVisibleItems(12)
        # 弹窗是独立顶层窗口，取不到主窗口的样式表，得给它挂个 objectName
        # 让 app_theme 里那条 QListView#QuerySuggest 生效
        self.query_completer.popup().setObjectName("QuerySuggest")
        self.query_completer.popup().setFont(QFont(app_theme.FONT_MONO, 9))
        self.query_completer.activated.connect(self.insert_completion)
        # Tab 补全的过滤器在 _build_ui 末尾装，原因见那里的说明
        # 输入时刷新候选：3 万节点下收集键名要几十毫秒，打字会发滞，
        # 所以用定时器攒一下再算。
        self.suggest_timer = QTimer(self)
        self.suggest_timer.setSingleShot(True)
        self.suggest_timer.setInterval(SUGGEST_DELAY_MS)
        self.suggest_timer.timeout.connect(self.refresh_suggestions)

    def refresh_suggestions(self):
        """按光标位置重算候选。没有候选就收起弹窗。"""
        if not self.query_edit.hasFocus():
            return
        text = self.query_edit.text()
        try:
            prefix, candidates = jsonata_lite.suggest(text, self.root_value)
        except Exception:
            # 补全只是辅助功能，算不出来时安静收起，不能让打字把程序带崩
            self.query_completer.popup().hide()
            return
        if not candidates:
            self.query_completer.popup().hide()
            return

        self.query_model.clear()
        widest = 0
        for name, note in candidates[:app_config.JSON_QUERY_SUGGEST_MAX]:
            label = name if not note else "%s    %s" % (name, note)
            row = QStandardItem(label)
            row.setData(name, Qt.UserRole)      # 补进输入框的是这个名字
            self.query_model.appendRow(row)
            widest = max(widest, len(label))

        # QCompleter 只按「正在输入的那个词」过滤，这里提前算好，
        # 保证弹窗里留着的都是跟当前作用域相关的候选
        self.query_completer.setCompletionPrefix(prefix)
        popup = self.query_completer.popup()
        popup.setMinimumWidth(max(180, widest * 9))
        self.query_completer.complete()

    def insert_completion(self, text):
        """把选中的候选替换掉光标前正在输入的那个词。"""
        word = jsonata_lite.current_word(self.query_edit.text())
        current = self.query_edit.text()
        self.query_edit.setText(current[:len(current) - len(word)] + text)
        # setText 会触发 textChanged 又把补全排上，但这次是用户主动选的，
        # 紧接着再弹一次同一批候选很干扰，所以把定时器停掉。
        # 继续敲下一个字符时 textChanged 会重新排，不影响后续提示。
        self.suggest_timer.stop()

    def accept_suggestion(self):
        """把补全弹窗里高亮的那一项补进输入框。

        返回 True 表示确实补全了 —— 调用方据此决定要不要吃掉 Tab 键。
        弹窗没开或没有候选时返回 False，让 Tab 保留「切换焦点」的本职。

        popup 的 currentIndex 经常是无效的（QCompleter 用 complete() 弹出时
        不一定会自动高亮第一行），所以拿不到高亮项就退回第一项 ——
        这也是各家 IDE 的老规矩：Tab 要么补高亮项，要么补第一项。
        """
        popup = self.query_completer.popup()
        if not popup.isVisible():
            return False

        index = popup.currentIndex()
        if not index.isValid():
            model = self.query_completer.completionModel()
            if model.rowCount() == 0:
                return False
            index = model.index(0, 0)

        name = index.data(Qt.UserRole)
        if not name:
            return False
        self.insert_completion(name)
        popup.hide()
        return True

    def on_query_text_changed(self):
        """改表达式时先把上一次的错误提示收掉，不然红框会一直挂着。"""
        if self.query_error_label.isVisible():
            self.set_query_error("")
        self.suggest_timer.start()

    def apply_query(self):
        """执行查询框里的表达式：高亮命中行 + 填充结果面板。"""
        expression = self.query_edit.text().strip()
        # 先清掉上一次的高亮与结果。必须趁树还活着做，它要遍历 item。
        self.clear_query_hits()
        self.set_query_error("")

        if not expression:
            self.result_panel.setVisible(False)
            self.status_changed.emit("请输入查询表达式，例如 allPrices[price>1000]")
            return
        if self.root_value is None:
            self.set_query_error("树里还没有内容，先点「格式化」把 JSON 显示出来")
            self.result_panel.setVisible(True)
            return

        try:
            results, truncated = jsonata_lite.run_query(
                expression, self.root_value, app_config.JSON_QUERY_MAX_RESULTS)
        except jsonata_lite.QueryError as error:
            self.set_query_error("查询表达式有误：%s" % error)
            self.result_panel.setVisible(True)
            self.status_changed.emit("✗ 查询表达式有误：%s" % error)
            return
        except Exception as error:
            self.set_query_error("查询表达式有误：%s" % error)
            self.result_panel.setVisible(True)
            self.status_changed.emit("✗ 查询表达式有误：%s" % error)
            return

        if not results:
            self.result_panel.setVisible(False)
            self.status_changed.emit("查询没有命中任何节点")
            return

        missing = self.mark_query_hits(results)
        self.fill_result_table(results)
        self.show_result_panel()
        self.jump_to_path(results[0]["path"] or "")

        summary = jsonata_lite.results_summary(
            results, truncated, missing, app_config.JSON_QUERY_MAX_RESULTS)
        self.query_label.setText(summary)
        self.status_changed.emit(summary)

    def mark_query_hits(self, results):
        """给树上命中的行打标记，顺手建好 path -> item 索引。

        返回值是「命中了但树上没有对应行」的条数（超过建树上限的节点）。
        """
        hit_paths = {item["path"] for item in results if item["path"]}
        self.path_items = {}
        self.query_items = []
        for item in self.walk_items():
            line = item.data(0, Qt.UserRole)
            if line is None or line.is_closing:
                # 收尾括号行的 path 与它所属的容器相同，必须跳过，
                # 否则高亮会刷到「}」那一行、跳转也会跳到「}」
                continue
            if line.path and line.path not in self.path_items:
                self.path_items[line.path] = item
            # 根行的 path 是空串，不刷底色 —— 把整棵树刷蓝太吵，
            # 结果面板里仍然留着这一行，点它能定位到根。
            line.query_hit = bool(line.path) and line.path in hit_paths
            if line.query_hit:
                self.query_items.append(item)
        self.tree.viewport().update()
        return sum(1 for path in hit_paths if path not in self.path_items)

    def fill_result_table(self, results):
        """填充结果面板的两个选项卡。

        表格按 JSON_QUERY_TABLE_ROWS 限行（上万行 QTableWidgetItem 会卡），
        JSON 文本框也跟着限 —— 两页显示的范围必须一致，否则用户在两个页签
        里看到的内容对不上，会以为丢数据了。
        """
        rows = results[:app_config.JSON_QUERY_TABLE_ROWS]
        self.result_json.setPlainText(
            jsonata_lite.results_json(rows))
        self.result_table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            path = item["path"]
            rendered = bool(path) and path in self.path_items

            path_cell = table_cell(path if path else "—")
            if not rendered:
                path_cell.setForeground(QColor(app_theme.COLOR_TEXT_DIM))
            path_cell.setData(Qt.UserRole, path or "")
            if not path:
                path_cell.setToolTip("这是计算出来的值，不是文档里的节点")
            elif not rendered:
                path_cell.setToolTip("该节点超出建树上限，树上没有对应行")
            self.result_table.setItem(index, 0, path_cell)

            value_cell = table_cell(item["text"])
            value_cell.setToolTip(item["text"])
            self.result_table.setItem(index, 1, value_cell)
            self.result_table.setItem(index, 2, table_cell(item["type"]))

    def show_result_panel(self):
        """首次显示时给一个默认高度，之后沿用用户拖过的比例。"""
        if not self.result_panel_shown:
            self.result_panel_shown = True
            # 控件还没 show 时 height() 是 0，给个下限兜住
            total = max(self.tree_splitter.height(), 240)
            height = min(app_config.JSON_QUERY_PANEL_HEIGHT, total // 2)
            self.tree_splitter.setSizes([total - height, height])
        self.result_panel.setVisible(True)

    def on_result_clicked(self, row, column):
        cell = self.result_table.item(row, 0)
        if cell is None:
            return
        path = cell.data(Qt.UserRole) or ""
        if not path:
            self.status_changed.emit("这一项是计算出来的值，文档里没有对应节点")
            return
        self.jump_to_path(path)

    def jump_to_path(self, path):
        """按路径定位树上的行，展开并滚动过去。"""
        if self.path_items is None:
            self.build_path_index()
        item = self.path_items.get(path)
        if item is None:
            self.status_changed.emit(
                "该节点未在树中渲染（超过 %d 个节点的建树上限）"
                % app_config.JSON_TREE_MAX_NODES)
            return
        expand_ancestors(item)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        self.tree.horizontalScrollBar().setValue(0)

    def build_path_index(self):
        """建 path -> item 索引，供结果面板跳转用。"""
        self.path_items = {}
        for item in self.walk_items():
            line = item.data(0, Qt.UserRole)
            if line is None or line.is_closing or not line.path:
                continue
            if line.path not in self.path_items:
                self.path_items[line.path] = item
        return self.path_items

    def clear_query_hits(self):
        """清掉上一次查询的行标记与结果面板。

        只能在树还活着的时候调 —— 它会遍历 item 把标记抹掉。
        树已经 clear() 过的场景走 reset_search_state()。
        """
        for item in self.query_items:
            line = item.data(0, Qt.UserRole)
            if line is not None:
                line.query_hit = False
        self.query_items = []
        self.path_items = None
        self.result_table.setRowCount(0)
        self.result_json.clear()
        # 标题也要清：否则出错时上面写着「命中 2 个节点」、下面却空着
        self.query_label.setText("")
        self.tree.viewport().update()

    def clear_query(self):
        """关闭按钮：清空表达式并收起面板。"""
        self.clear_query_hits()
        self.set_query_error("")
        self.query_edit.blockSignals(True)
        self.query_edit.clear()
        self.query_edit.blockSignals(False)
        self.query_label.setText("")
        self.result_panel.setVisible(False)
        self.status_changed.emit("已清除查询")

    def set_query_error(self, text):
        """显示或隐藏查询错误；空字符串表示没有错误。"""
        self.query_error_label.setText(text)
        self.query_error_label.setVisible(bool(text))
        # 出错时收起整个选项卡区（两个页签都不该露出上一次的结果），
        # 而不是只藏表格 —— 否则 JSON 页还挂着旧内容，和错误提示自相矛盾
        self.result_tabs.setVisible(not text)
        self.query_edit.setProperty("error", "true" if text else "false")
        # 动态属性变了要手动重新应用样式，否则红边不会生效
        self.query_edit.style().unpolish(self.query_edit)
        self.query_edit.style().polish(self.query_edit)

    # ---------------- 交互 ----------------
    def current_line(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item is not None else None

    # 兼容旧调用名
    current_node = current_line

    def on_selection_changed(self):
        line = self.current_line()
        if line is None:
            self.path_label.setText("—")
        else:
            self.path_label.setText(
                f"路径  {line.bracket_path()}      取值表达式  "
                f"{line.path_literal()}      类型  {line.type_label()}"
            )
        self.node_selected.emit(line)

    def set_hover_hits(self, hits, top, bottom):
        """记录当前悬停行提示的可点区域，供点击命中判断。"""
        self.hover_hits = hits
        self.hover_top = top
        self.hover_bottom = bottom

    # ---------------- 字符级选区 ----------------
    def clear_text_selection(self):
        """清掉选区。树重建、切换视图、Esc 都要调 —— 留着旧 item 引用会崩。"""
        if self.sel_anchor is None and self.sel_caret is None:
            return
        self.sel_anchor = None
        self.sel_caret = None
        self.sel_dragging = False
        self.tree.viewport().update()

    def has_text_selection(self):
        return self.selected_text() != ""

    def visible_rows(self):
        """当前展开状态下可见的行，按屏幕顺序。跨行选择要靠它判断谁在前。"""
        rows = []

        def walk(item):
            rows.append(item)
            if item.isExpanded():
                for index in range(item.childCount()):
                    walk(item.child(index))

        for index in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(index))
        return rows

    def _ordered_ends(self):
        """把两个端点按屏幕顺序摆正，返回 ((前item,前下标), (后item,后下标))。

        用户可以从下往上拖，锚点和光标谁在前是不一定的。每次都按可见顺序
        重排，绘制和取文本就都不用关心拖动方向了。
        """
        if self.sel_anchor is None or self.sel_caret is None:
            return None
        anchor_item, anchor_index = self.sel_anchor
        caret_item, caret_index = self.sel_caret
        if anchor_item is caret_item:
            if anchor_index <= caret_index:
                return (anchor_item, anchor_index), (caret_item, caret_index)
            return (caret_item, caret_index), (anchor_item, anchor_index)

        rows = self.visible_rows()
        try:
            first = rows.index(anchor_item)
            second = rows.index(caret_item)
        except ValueError:
            # 行已经不在树里了（被折叠或重建过），当作没有选区
            return None
        if first <= second:
            return (anchor_item, anchor_index), (caret_item, caret_index)
        return (caret_item, caret_index), (anchor_item, anchor_index)

    def selection_in(self, line):
        """这一行的选区 [start, end)，没有则返回 None。

        单选一行时两端点在同一 item 上，直接比下标；
        跨行时首行从锚点到行尾、末行从行首到光标、中间行整行选中。
        """
        ends = self._ordered_ends()
        if ends is None:
            return None
        (first_item, first_index), (last_item, last_index) = ends
        item = self.item_of_line(line)
        if item is None:
            return None
        if item is first_item and item is last_item:
            return (first_index, last_index) if first_index < last_index else None
        if item is first_item:
            return (first_index, len(line.select_text()))
        if item is last_item:
            return (0, last_index) if last_index > 0 else None
        # 中间行：整行选中。可见顺序里位于两端之间才算
        rows = self.visible_rows()
        try:
            position = rows.index(item)
            if rows.index(first_item) < position < rows.index(last_item):
                return (0, len(line.select_text()))
        except ValueError:
            return None
        return None

    def item_of_line(self, line):
        """按 JsonLine 找回它的 QTreeWidgetItem。

        不走缓存：树重建后缓存的 item 就是野指针了（老代码在这里踩过
        类似的坑，见 reset_search_state 的说明）。改成从两个端点身上直接
        取 item 比较 —— 选区的两端本来就持有 item，只有「中间行整行选中」
        需要反查，那里再走 visible_rows() 找一次。
        """
        if self.sel_anchor is not None:
            item, _ = self.sel_anchor
            if item.data(0, Qt.UserRole) is line:
                return item
        if self.sel_caret is not None:
            item, _ = self.sel_caret
            if item.data(0, Qt.UserRole) is line:
                return item
        for item in self.visible_rows():
            if item.data(0, Qt.UserRole) is line:
                return item
        return None

    def selected_text(self):
        """当前选区里的纯文本。

        跨行时用换行连接，和用户在文本框里拖选一段再复制的直觉一致。
        """
        ends = self._ordered_ends()
        if ends is None:
            return ""
        (first_item, first_index), (last_item, last_index) = ends
        if first_item is last_item and first_index == last_index:
            return ""

        rows = self.visible_rows()
        try:
            start = rows.index(first_item)
            stop = rows.index(last_item)
        except ValueError:
            return ""
        pieces = []
        for position in range(start, stop + 1):
            item = rows[position]
            line = item.data(0, Qt.UserRole)
            if line is None:
                continue
            text = line.select_text()
            if position == start == stop:
                pieces.append(text[first_index:last_index])
            elif position == start:
                pieces.append(text[first_index:])
            elif position == stop:
                pieces.append(text[:last_index])
            else:
                pieces.append(text)
        return "\n".join(pieces)

    def dot_at(self, position):
        """屏幕坐标 -> (item, 字符下标)。落在空白处就取最近的一行。"""
        item = self.tree.itemAt(position)
        if item is None:
            # itemAt 在行之间的小空隙上会返回 None，退回按 y 找最近行
            item = self.nearest_item(position.y())
        if item is None:
            return None
        line = item.data(0, Qt.UserRole)
        if line is None:
            return None
        rect = self.tree.visualItemRect(item)
        index = self.delegate.char_at(line, rect, position.x())
        return item, index

    def nearest_item(self, y):
        """y 坐标最近的一行，用于拖到行间空隙或上下边缘外时仍能继续选。"""
        rows = self.visible_rows()
        if not rows:
            return None
        return min(rows, key=lambda one: abs(
            self.tree.visualItemRect(one).center().y() - y))

    def eventFilter(self, watched, event):
        """三件事：补全弹窗的 Tab 补全、折叠三角、行尾的复制提示。

        点击类事件要先经过树的 viewport，所以在那里装过滤器，而不是在 QWidget 上。
        """
        # Tab 补全。补全弹窗与查询框都挂了这个过滤器：弹窗有键盘 grab 时
        # 按键只到弹窗，没 grab 时到查询框，两边都处理才不会被平台差异坑到。
        # Tab 默认行为是切焦点，补全成功就得吃掉它。
        if event.type() == QEvent.KeyPress \
                and watched in (self.query_completer.popup(), self.query_edit) \
                and event.key() == Qt.Key_Tab \
                and not (event.modifiers() & Qt.ShiftModifier):
            if self.accept_suggestion():
                return True

        # 框选相关的按键不在这里处理 —— 走 QShortcut（见 _build_ui）。
        # 键盘事件发给 QApplication.focusWidget()，不一定是树，装在
        # viewport 上的过滤器收不到。

        if watched is self.tree.viewport() and event.type() == QEvent.MouseButtonPress:
            item = self.tree.itemAt(event.pos())
            if item is not None:
                line = item.data(0, Qt.UserRole)
                if line is not None:
                    # 1) 点击折叠三角
                    if line.is_container and line.size:
                        start = PAD_LEFT + line.depth * INDENT_WIDTH - 4
                        end = start + TRIANGLE_WIDTH + 4
                        if start <= event.pos().x() <= end:
                            item.setExpanded(not item.isExpanded())
                            self.tree.viewport().update()
                            return True
                    # 2) 点击行尾的复制提示
                    action = self.hit_hint_action(event.pos())
                    if action:
                        self.tree.setCurrentItem(item)
                        if action == JsonCodeDelegate.HINT_PATH:
                            self.to_clipboard(line.bracket_path(),
                                              f"已复制路径 {line.bracket_path()}")
                        else:
                            self.to_clipboard(text_of_line(line),
                                              f"已复制 {line.bracket_path()}")
                        return True
                    # 3) 在正文上按下 -> 开始字符级框选
                    self.last_click_pos = event.pos()
                    dot = self.dot_at(event.pos())
                    if dot is not None and event.button() == Qt.LeftButton:
                        self.begin_text_selection(dot)
                        return True
        if watched is self.tree.viewport() \
                and event.type() == QEvent.MouseMove and self.sel_dragging:
            dot = self.dot_at(event.pos())
            if dot is not None:
                self.sel_caret = dot
                self.tree.viewport().update()
            # 拖到上下边缘时自动滚动，长行才拉得到
            self.auto_scroll(event.pos().y())
            return True
        if watched is self.tree.viewport() \
                and event.type() == QEvent.MouseButtonRelease and self.sel_dragging:
            self.sel_dragging = False
            text = self.selected_text()
            if text:
                self.status_changed.emit("已选中 %d 个字符，Ctrl+C 复制"
                                         % len(text))
            self.tree.viewport().update()
            return True
        return super().eventFilter(watched, event)

    # ---------------- 框选相关的键盘（由 QShortcut 触发） ----------------
    # 这些不用 eventFilter：键盘事件发给 QApplication.focusWidget()，
    # 而它不一定是树 —— 程序刚起来时焦点在侧栏的 QScrollArea 上，
    # 装在 viewport 上的过滤器收不到按键，Ctrl+C 就"点了没反应"。
    def copy_from_selection(self):
        """Ctrl+C。有框选就复制选区，没有就退回原来的整行/整棵逻辑。"""
        self.copy_selected()

    def select_current_line(self):
        """Ctrl+A：选中当前行整行。"""
        item = self.tree.currentItem()
        if item is None:
            return
        self.select_whole_line(item)
        self.status_changed.emit("已选中整行")

    def clear_selection_with_status(self):
        """Esc：取消选区。没选区时什么都不做，别抢 Esc 的默认含义。"""
        if self.sel_anchor is None:
            return
        self.clear_text_selection()
        self.status_changed.emit("已取消选择")

    # ---------------- 框选的开始/拖动/滚动 ----------------
    def begin_text_selection(self, dot):
        """按下鼠标：新起一段选区。

        单击（按下再松开、没拖动）时两端点相同、选区为空，等价于只移动光标，
        不会把上一段选区留在屏幕上不消失。
        """
        self.sel_anchor = dot
        self.sel_caret = dot
        self.sel_dragging = True
        item, _ = dot
        self.tree.setCurrentItem(item)
        self.tree.viewport().update()

    def auto_scroll(self, y):
        """拖到视口上下边缘外时自动滚动，方便选择超出屏幕的长内容。"""
        bar = self.tree.verticalScrollBar()
        viewport_rect = self.tree.viewport().rect()
        if y < viewport_rect.top():
            bar.setValue(bar.value() - LINE_HEIGHT)
        elif y > viewport_rect.bottom():
            bar.setValue(bar.value() + LINE_HEIGHT)

    def extend_selection_to(self, dot):
        """把光标端挪到 dot（键盘 Shift+方向键用）。"""
        if self.sel_anchor is None:
            self.sel_anchor = dot
        self.sel_caret = dot
        self.tree.viewport().update()

    def select_whole_line(self, item):
        """整行选中（三击、或 Ctrl+A 在单行内）。"""
        line = item.data(0, Qt.UserRole)
        if line is None:
            return
        self.sel_anchor = (item, 0)
        self.sel_caret = (item, len(line.select_text()))
        self.tree.viewport().update()

    def hit_hint_action(self, position):
        """判断点击位置是否落在悬停提示的可点文字上。"""
        if not getattr(self, "hover_hits", None):
            return None
        if not (self.hover_top <= position.y() <= self.hover_bottom):
            return None
        for start, end, text in self.hover_hits:
            if start <= position.x() <= end:
                return text
        return None

    def on_double_clicked(self, item, column):
        """双击：三角上折叠/展开，正文上选中一个词。

        折叠和选词都想要双击，所以按位置分：双击落在折叠三角那几十像素里
        仍然折叠（这个习惯已经养成了），落在正文上就选词。
        """
        line = item.data(0, Qt.UserRole)
        if line is None:
            return
        # 双击那一刻鼠标在哪，由双击之前记下的位置决定。
        # 不能现查 QCursor.pos()：itemDoubleClicked 是队列投递的信号，
        # 处理时鼠标可能已经移开了（自动化测试里更是压根没移过去）。
        position = self.last_click_pos
        on_triangle = False
        if position is not None and line.is_container and line.size:
            start = PAD_LEFT + line.depth * INDENT_WIDTH - 4
            end = start + TRIANGLE_WIDTH + 4
            on_triangle = start <= position.x() <= end
        if on_triangle:
            item.setExpanded(not item.isExpanded())
            self.tree.viewport().update()
            return

        # 正文上双击：选中光标下的一个词。没记录到位置时（比如测试直接
        # 调这个函数）退化成整行选中，总比什么都不做要好。
        if position is None:
            self.select_whole_line(item)
            return
        word = self.word_range_at((item, self.delegate.char_at(
            line, self.tree.visualItemRect(item), position.x())))
        self.sel_anchor = (item, word[0])
        self.sel_caret = (item, word[1])
        self.tree.viewport().update()

    def word_range_at(self, dot):
        """dot 处那个"词"的 [起, 止) 下标。

        按 JSON 的习惯断词：字符串连引号一起选中（"abc" 而不是 abc），
        所以引号算作词的一部分；键名的引号同理。数字、true/false/null
        一律按非空白连续段处理。
        """
        item, index = dot
        line = item.data(0, Qt.UserRole)
        text = line.select_text()
        if not text:
            return 0, 0

        def is_word_char(char):
            # 空格、冒号、逗号、括号是分隔符，其余都算词内字符。
            # 引号**算词内**，这样双击 "code" 会连引号一起选中。
            return char not in " \t:,{}[]"

        start = min(index, len(text) - 1)
        if not is_word_char(text[start]):
            return start, start + 1
        left = start
        while left > 0 and is_word_char(text[left - 1]):
            left -= 1
        right = start
        while right < len(text) and is_word_char(text[right]):
            right += 1
        return left, right

    def show_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        line = item.data(0, Qt.UserRole)
        if line is None:
            return

        menu = QMenu(self)
        act_value = menu.addAction("复制节点")
        act_path = menu.addAction("复制路径")
        act_code = menu.addAction("复制取值表达式")
        act_key = menu.addAction("复制键名")
        menu.addSeparator()
        act_line = menu.addAction("复制整行")
        act_branch = menu.addAction("复制该分支")
        if line.is_container and line.size:
            menu.addSeparator()
            act_expand = menu.addAction("展开该分支")
            act_collapse = menu.addAction("折叠该分支")

        chosen = menu.exec_(self.tree.viewport().mapToGlobal(position))
        if chosen is None:
            return
        if chosen == act_value:
            self.to_clipboard(text_of_line(line), "已复制节点")
        elif chosen == act_path:
            self.to_clipboard(line.bracket_path(), "已复制路径")
        elif chosen == act_code:
            self.to_clipboard(line.path_literal(), "已复制取值表达式")
        elif chosen == act_key:
            key = "$" if line.key is None else str(line.key)
            self.to_clipboard(key, "已复制键名")
        elif chosen == act_line:
            self.to_clipboard(line.line_text(), "已复制整行")
        elif chosen == act_branch:
            self.to_clipboard(text_of_line(line), "已复制该分支")
        elif line.is_container and chosen == act_expand:
            item.setExpanded(True)
        elif line.is_container and chosen == act_collapse:
            item.setExpanded(False)

    def copy_selected(self):
        """复制。**框选的文字优先于整行/整棵** —— 用户刚拖选了一段，
        这时候复制他要的显然是那一段，而不是整行。"""
        selected = self.selected_text()
        if selected:
            self.to_clipboard(selected, "已复制 %d 个字符" % len(selected))
            return
        line = self.current_line()
        if line is None:
            if self.root_value is None:
                self.status_changed.emit("没有可复制的内容")
                return
            self.to_clipboard(core.pretty_json(self.root_value), "已复制整棵 JSON")
            return
        self.to_clipboard(text_of_line(line), f"已复制 {line.bracket_path()}")

    def to_clipboard(self, text, message):
        QApplication.clipboard().setText(text)
        self.status_changed.emit(message)


# ============================================================
# 纯函数助手
# ============================================================


def root_entries(value):
    """根是容器时返回 (key, value) 列表，否则返回 None。"""
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, list):
        return list(enumerate(value))
    return None


def line_matches(line, keyword):
    """关键词是否命中这一行：只看**键名**与**标量值**。

    这里曾经还匹配「路径里包含关键词」，那是个 bug：
    路径是整条祖先链拼出来的，只要某个祖先的键名含关键词，它**下面所有
    后代**都会被算成命中。实测一份航班 JSON 的顶层数组叫 allPrices，
    搜 "price" 于是命中 723 行，其中 595 行（82%）键名压根不含 price ——
    整棵 allPrices 子树全被连带命中。

    搜索框的提示写的是「搜索 key 或值」，按路径定位是右边那个查询框
    （类 JSONata）的职责，两者分工在 README 里也写明了。
    """
    if line.key is not None and keyword in str(line.key).lower():
        return True
    if not line.is_container and not line.is_closing:
        if keyword in scalar_text(line.value).lower():
            return True
    return False


def table_cell(text):
    """结果面板里的只读单元格，用等宽字体显示。"""
    item = QTableWidgetItem("" if text is None else str(text))
    font = QFont(app_theme.FONT_MONO)
    font.setPointSize(9)
    item.setFont(font)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    return item


def expand_ancestors(item):
    parent = item.parent()
    while parent is not None:
        parent.setExpanded(True)
        parent = parent.parent()


def split_path(path):
    """把 a.b[0].c 或 a-b["c d"] 拆成 ['a','b',0,'c']。"""
    pieces = []
    buffer = ""
    index = 0
    while index < len(path):
        char = path[index]
        if char == ".":
            if buffer:
                pieces.append(buffer)
                buffer = ""
            index += 1
        elif char == "[":
            if buffer:
                pieces.append(buffer)
                buffer = ""
            end = path.find("]", index)
            if end == -1:
                buffer += path[index:]
                break
            inner = path[index + 1:end]
            if inner.isdigit():
                pieces.append(int(inner))
            else:
                pieces.append(inner.strip("'\""))
            index = end + 1
        else:
            buffer += char
            index += 1
    if buffer:
        pieces.append(buffer)
    return pieces


def bracket_path(path):
    """["flight"]["airline"] 形式，数组下标写成 [0]。"""
    if not path:
        return "$"
    result = ""
    for piece in split_path(path):
        result += f"[{piece}]" if isinstance(piece, int) else f'["{piece}"]'
    return result


def scalar_text(value):
    """标量显示文本，字符串带引号以便区分 123 和 "123"。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def value_color(value):
    if value is None:
        return app_theme.COLOR_JSON_NULL
    if isinstance(value, bool):
        return app_theme.COLOR_JSON_BOOL
    if isinstance(value, (int, float)):
        return app_theme.COLOR_JSON_NUMBER
    if isinstance(value, str):
        return app_theme.COLOR_JSON_STRING
    return app_theme.COLOR_TEXT


def text_of_line(line):
    """节点值的可复制文本：字符串不带引号，容器转成 JSON。"""
    if line.is_closing:
        return line.bracket
    if line.is_container:
        return json.dumps(line.value, ensure_ascii=False, indent=4)
    if isinstance(line.value, str):
        return line.value
    return scalar_text(line.value)


def line_text(line):
    return line.line_text()
