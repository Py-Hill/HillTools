# -*- coding: utf-8 -*-
"""全局配色与样式表，支持深色 / 浅色两套主题。

深色低饱和底 + 单一强调色，保证长时间盯屏不累；
所有控件通过 objectName / 动态属性 class 命中样式，页面里不用写内联样式。

主题切换靠改写本模块的 COLOR_X 全局常量实现，**不重建界面**。
能做到这一点的前提是：全项目引用颜色都写 `app_theme.COLOR_X`（运行时读取），
没有任何一处 `from app_theme import COLOR_X` —— 后者会在导入那一刻把色值
拷进对方命名空间，之后怎么改本模块都影响不到它。加新页面时请守着这条。
"""

from PyQt5.QtCore import Qt, QRectF
from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap

# ---------------- 主题 ----------------
THEME_DARK = "dark"
THEME_LIGHT = "light"

# 两套调色板，键名完全一致。
# 页面里引用颜色一律走 app_theme.COLOR_X 的运行时读取（没有一处
# from app_theme import COLOR_X），所以 apply_theme 改写这些模块常量之后，
# 所有控件下次绘制拿到的就是新颜色，不需要重建任何界面。
#
# 视觉方向：墨色与炽橙（Ink & Ember）。
# 深色是暖调墨紫底 + 奶油白字 + 珊瑚橙强调；浅色改成暖纸色而不是冷白。
# 旧版的冷蓝灰已全部替换，语义色（成功/警告/危险）和 JSON 语法色仍各自可辨。
DARK_COLORS = {
    "COLOR_WINDOW": "#131216",      # 主窗口背景：带一点紫的暖墨色
    "COLOR_SIDEBAR": "#18161c",     # 侧边导航背景
    "COLOR_PANEL": "#1d1a22",       # 卡片 / 面板
    "COLOR_PANEL_HOVER": "#27222d",
    "COLOR_BORDER": "#342e3d",
    "COLOR_BORDER_STRONG": "#4a4255",
    "COLOR_TEXT": "#f5eee6",        # 主文字：奶油白
    "COLOR_TEXT_LABEL": "#d8cfc7",  # 表单标签、按钮文字
    "COLOR_TEXT_DIM": "#aaa0a4",    # 次要文字
    "COLOR_TEXT_FAINT": "#958b96",  # 更弱的文字
    "COLOR_ACCENT": "#ff8060",      # 强调色：珊瑚橙
    "COLOR_ACCENT_HOVER": "#ff9b7f",
    "COLOR_ACCENT_PRESSED": "#e7684b",
    "COLOR_ACCENT_FG": "#1d0f0a",   # 橙底上的深墨字，对比度 7.56:1
    "COLOR_ACCENT_DIM": "#4a2a28",  # 选中行底色：烘暖的深棕红
    "COLOR_ACCENT_SOFT": "rgba(255, 128, 96, 0.12)",
    "COLOR_SUCCESS": "#5bd6a0",     # 正常 / 低负载
    "COLOR_SUCCESS_SOFT": "rgba(91, 214, 160, 0.11)",
    "COLOR_SUCCESS_BORDER": "rgba(91, 214, 160, 0.32)",
    "COLOR_WARN": "#f6c35b",        # 偏高
    "COLOR_WARN_SOFT": "rgba(246, 195, 91, 0.11)",
    "COLOR_WARN_BORDER": "rgba(246, 195, 91, 0.32)",
    "COLOR_DANGER": "#ff7f8f",      # 危险 / 高负载
    "COLOR_DANGER_SOFT": "rgba(255, 127, 143, 0.12)",
    "COLOR_DANGER_BORDER": "rgba(255, 127, 143, 0.34)",
    "COLOR_JSON_KEY": "#ff91a4",    # 键名（莓红）
    "COLOR_JSON_STRING": "#a9d98b",  # 字符串（草绿）
    "COLOR_JSON_NUMBER": "#84bfff",  # 数字（湖蓝）
    "COLOR_JSON_BOOL": "#d7a7ff",   # 布尔（紫）
    "COLOR_JSON_NULL": "#a59da8",   # null
    "COLOR_JSON_INDEX": "#a59da8",  # 数组下标
    "COLOR_JSON_BRACE": "#a59da8",  # 括号与逗号
    "COLOR_JSON_COUNT": "#a59da8",  # 容器后面的「N 项」计数
    "COLOR_JSON_MATCH": "#f6c35b",  # 搜索命中的行底色（琥珀）
    "COLOR_JSON_QUERY": "#ff8060",  # 查询命中的行底色（珊瑚橙）
    # 命中底色的透明度。深色底上 50 就够显眼；浅色底上同样的透明度
    # 会被纸底吃掉，得加重，否则「命中高亮」等于没画。
    "COLOR_JSON_MATCH_ALPHA": 50,
    "COLOR_JSON_QUERY_ALPHA": 50,
    # 鼠标框选的字符底纹。比命中底色实得多 —— 命中是"提示这里有关键词"，
    # 选区是"这些字符已经选中了"，两者混在一起会分不清选了哪几个字。
    "COLOR_SELECTION": "#8f4b36",
    "COLOR_SELECTION_ALPHA": 150,
    # 代码语法高亮里那几个主题没有对应的词素
    "COLOR_CODE_COMMENT": "#a59da8",
    "COLOR_CODE_FUNCTION": "#7adbd5",
    "COLOR_CODE_TYPE": "#ffc58f",
    "COLOR_SCROLL_HANDLE": "#3b3442",
    "COLOR_SCROLL_HANDLE_HOVER": "#5b5164",
    # 首页 Hero 的渐变用色。只用于自绘，不直接进正文样式。
    "COLOR_HERO_FROM": "#231b2d",
    "COLOR_HERO_TO": "#3a1f22",
    "COLOR_HERO_BORDER": "#4a3340",
    "COLOR_HERO_GLOW": "#ff8060",
    # 首页的命令行终端块；深色主题下也保持一块独立的墨色玻璃感
    "COLOR_TERMINAL_BG": "#100e13",
    "COLOR_TERMINAL_BORDER": "#3b3038",
    "COLOR_TERMINAL_BUTTON": "#2b2329",
    "COLOR_TERMINAL_TEXT": "#f5eee6",
    "COLOR_TERMINAL_DIM": "#b5a9a3",
    "COLOR_TERMINAL_ACCENT": "#ff9b7f",
}

# 浅色（白天）配色：暖纸色 + 焦糖橙。
# 每个文字色都按 WCAG AA 的标准挑过 —— 浅底比深底更容易出现「灰得看不清」，
# 所以这里逐个核过对比度，tests/test_theme_contrast.py 会再验一遍。
LIGHT_COLORS = {
    "COLOR_WINDOW": "#efebe3",      # 暖燕麦色，不用纯白
    "COLOR_SIDEBAR": "#e7e1d7",     # 比主背景稍深，侧栏有独立层次
    "COLOR_PANEL": "#f7f3eb",       # 比窗口底略亮，卡片靠明度差浮起来
    "COLOR_PANEL_HOVER": "#eee7dc",
    "COLOR_BORDER": "#b5aa99",      # 对面板 2.07:1，够看清边界又不会满屏框线
    "COLOR_BORDER_STRONG": "#948775",
    "COLOR_TEXT": "#211d1b",        # 15.10:1
    "COLOR_TEXT_LABEL": "#403a36",  # 10.11:1
    "COLOR_TEXT_DIM": "#655c55",    # 5.90:1
    "COLOR_TEXT_FAINT": "#71675f",  # 4.98:1
    "COLOR_ACCENT": "#ae401d",      # 焦糖橙，对面板 5.34:1
    "COLOR_ACCENT_HOVER": "#973416",
    "COLOR_ACCENT_PRESSED": "#7e2b12",
    "COLOR_ACCENT_FG": "#fffaf3",   # 橙底上的暖白，对比度 5.69:1
    "COLOR_ACCENT_DIM": "#f0d2c2",  # 选中行底色：浅杏色
    "COLOR_ACCENT_SOFT": "rgba(174, 64, 29, 0.10)",
    "COLOR_SUCCESS": "#1c7652",     # 5.04:1
    "COLOR_SUCCESS_SOFT": "rgba(28, 118, 82, 0.10)",
    "COLOR_SUCCESS_BORDER": "rgba(28, 118, 82, 0.28)",
    "COLOR_WARN": "#8d5200",        # 5.68:1
    "COLOR_WARN_SOFT": "rgba(141, 82, 0, 0.10)",
    "COLOR_WARN_BORDER": "rgba(141, 82, 0, 0.28)",
    "COLOR_DANGER": "#b0253e",      # 5.97:1
    "COLOR_DANGER_SOFT": "rgba(176, 37, 62, 0.09)",
    "COLOR_DANGER_BORDER": "rgba(176, 37, 62, 0.30)",
    "COLOR_JSON_KEY": "#a1264d",    # 6.54:1
    "COLOR_JSON_STRING": "#226a3c",  # 5.94:1
    "COLOR_JSON_NUMBER": "#1d4ed8",  # 6.06:1
    "COLOR_JSON_BOOL": "#6f3aa8",   # 6.67:1
    "COLOR_JSON_NULL": "#655c55",
    "COLOR_JSON_INDEX": "#655c55",
    "COLOR_JSON_BRACE": "#655c55",
    "COLOR_JSON_COUNT": "#655c55",
    "COLOR_JSON_MATCH": "#8d5200",
    "COLOR_JSON_QUERY": "#ae401d",
    "COLOR_JSON_MATCH_ALPHA": 80,
    "COLOR_JSON_QUERY_ALPHA": 80,
    "COLOR_SELECTION": "#f0c3a9",
    "COLOR_SELECTION_ALPHA": 200,
    "COLOR_CODE_COMMENT": "#655c55",
    "COLOR_CODE_FUNCTION": "#0f5b78",
    "COLOR_CODE_TYPE": "#8a4b00",
    "COLOR_SCROLL_HANDLE": "#c1b6a7",
    "COLOR_SCROLL_HANDLE_HOVER": "#a99d8d",
    "COLOR_HERO_FROM": "#f7e8d8",
    "COLOR_HERO_TO": "#f2d6c1",
    "COLOR_HERO_BORDER": "#d8bfae",
    "COLOR_HERO_GLOW": "#d9693e",
    # 浅色主题里的命令行块仍用深墨底，和暖纸色形成编辑杂志式的反差
    "COLOR_TERMINAL_BG": "#211d1b",
    "COLOR_TERMINAL_BORDER": "#40352f",
    "COLOR_TERMINAL_BUTTON": "#332b27",
    "COLOR_TERMINAL_TEXT": "#f5eee6",
    "COLOR_TERMINAL_DIM": "#c2b6ae",
    "COLOR_TERMINAL_ACCENT": "#ffad8f",
}

# 当前主题。
_current_theme = THEME_DARK


def _export_colors():
    """把当前调色板逐个写成模块级常量，供各页面引用。

    必须自动展开、不要手抄一份：这些颜色原本在「调色板」和「模块常量」
    两处各写一遍，结果加 COLOR_CODE_* 时只加进了调色板，模块常量漏了，
    代码高亮页一构造就 AttributeError（app_theme has no attribute
    COLOR_CODE_COMMENT）。自动展开之后，加新颜色只用动调色板一处。
    """
    palette = LIGHT_COLORS if _current_theme == THEME_LIGHT else DARK_COLORS
    for name, value in palette.items():
        globals()[name] = value


_export_colors()


def current_theme():
    return _current_theme


def apply_theme(mode):
    """切到指定主题：改写模块里的 COLOR_X 常量，并返回新的样式表。

    只改常量和样式表，不碰任何控件 —— 各页面都是在绘制时才去读
    app_theme.COLOR_X 的，所以下一次重绘自然就是新颜色。
    """
    global _current_theme
    _current_theme = THEME_LIGHT if mode == THEME_LIGHT else THEME_DARK
    _export_colors()
    return build_style_sheet()


def toggle_theme():
    """在深色 / 浅色之间切一次，返回切换后的主题名。"""
    apply_theme(THEME_LIGHT if _current_theme == THEME_DARK else THEME_DARK)
    return _current_theme

# JSON 代码树的排版
JSON_INDENT_WIDTH = 18
JSON_LINE_HEIGHT = 22
JSON_TRIANGLE_WIDTH = 13

# 所有工具页内容区的统一边距。
# 必须共用一个常量：这值原本散落在十几个页面里，tool_panel 系是
# 24/20/24/16、独立页面是 28/22/28/18，切页时内容会横向跳 4px，
# 看着就像没对齐。集中在这里就不会再漂移。
# 页面四周留白。上下刻意收窄：工具页的核心是那两块输入输出区，
# 上下每省 8px 都是实打实多出来的正文高度。
# （原来是 22/18，四周边距加起来吃掉 40px 垂直空间。）
PAGE_MARGIN = (24, 14, 24, 10)

# 阈值：负载百分比 -> 颜色
LOAD_THRESHOLD_WARN = 60
LOAD_THRESHOLD_DANGER = 85

# 中文字体优先级（Windows 自带）
FONT_FAMILY = "Microsoft YaHei UI, Microsoft YaHei, Segoe UI, sans-serif"
FONT_MONO = "Cascadia Mono, Consolas, JetBrains Mono, monospace"


def load_color(percent):
    """按负载百分比返回颜色：低=绿，中=黄，高=红。"""
    if percent >= LOAD_THRESHOLD_DANGER:
        return COLOR_DANGER
    if percent >= LOAD_THRESHOLD_WARN:
        return COLOR_WARN
    return COLOR_SUCCESS


def build_style_sheet():
    """按当前主题拼样式表。切主题时重新调用，赋值给 QApplication。"""
    return """
* {{
    font-family: {font};
    font-size: 13px;
    outline: none;
}}

QWidget#Root {{
    background: {window};
}}

/* ---------------- 侧边导航 ---------------- */
QWidget#Sidebar {{
    background: {sidebar};
    border-right: 1px solid {border};
}}

/* 侧栏右缘的折叠条。要一直看得见，但不该抢眼：
   平时只有个淡箭头，鼠标移上去才浮出来。
   不画边框 —— 侧栏自己已经有 border-right 了，再加一条就是两条平行线。 */
QPushButton#SidebarToggle {{
    background: {window};
    border: none;
    color: {text};
    font-size: 17px;
    padding: 0;
}}

QPushButton#SidebarToggle:hover {{
    background: {panel_hover};
    color: {accent};
}}

QPushButton#SidebarToggle:pressed {{
    background: {accent_dim};
}}

/* 左上角 logo。它同时是「回首页」的按钮，所以按按钮来写样式 ——
   QLabel#LogoText 那条留着不管用，控件已经不是 QLabel 了。 */
QPushButton#LogoText {{
    color: {text};
    background: transparent;
    border: none;
    text-align: left;
    padding: 4px 8px;
    font-size: 21px;
    font-weight: 700;
    letter-spacing: 0.5px;
    border-radius: 8px;
}}

QPushButton#LogoText:hover {{
    background: {panel_hover};
    color: {accent};
}}

QPushButton#LogoText:pressed {{
    background: {accent_dim};
}}

QLabel#LogoSlogan {{
    color: {dim};
    font-size: 11px;
    letter-spacing: 2px;
}}

/* 侧栏一级标签（系统运维 / 开发调试 / …）。
   做成细小的栏目 eyebrow + 一条细分隔线，让导航像一本分栏的编辑手册。 */
QLabel#NavGroup {{
    color: {dim};
    font-size: 12px;
    font-weight: 700;
    padding: 17px 0 7px 8px;
    margin-top: 2px;
    border-bottom: 1px solid {border};
    letter-spacing: 1.2px;
}}

QPushButton#NavBtn {{
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 8px;
    color: {dim};
    text-align: left;
    padding: 9px 12px 9px 9px;
    font-size: 13px;
}}

QPushButton#NavBtn:hover {{
    background: {panel_hover};
    color: {text};
}}

QPushButton#NavBtn:checked {{
    background: {accent_dim};
    color: {text};
    border-left: 3px solid {accent};
    font-weight: 600;
}}

QPushButton#NavBtn:disabled {{
    color: {faint};
}}

QPushButton#NavBtn:focus {{
    background: {panel_hover};
    color: {text};
}}

QPushButton#NavBtn:checked:focus {{
    background: {accent_dim};
    color: {text};
}}

QLabel#SidebarFooter {{
    color: {dim};
    font-size: 11px;
    padding: 10px 12px;
}}

/* 二级折叠分组标题 */
QPushButton#SubNavHeader {{
    background: transparent;
    border: none;
    border-radius: 8px;
    color: {dim};
    text-align: left;
    padding: 8px 12px;
    font-size: 13px;
    font-weight: 600;
}}

QPushButton#SubNavHeader:hover {{
    background: {panel_hover};
    color: {text};
}}

QPushButton#SubNavHeader[active="true"] {{
    color: {accent};
}}

/* 三级工具按钮：比一级按钮更内缩，弱化层级 */
QPushButton#SubNavBtn {{
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 7px;
    color: {dim};
    text-align: left;
    padding: 6px 10px 6px 26px;
    font-size: 12px;
}}

QPushButton#SubNavBtn:hover {{
    background: {panel_hover};
    color: {text};
}}

QPushButton#SubNavBtn:checked {{
    background: {accent_dim};
    color: {text};
    border-left: 3px solid {accent};
    font-weight: 600;
}}

QPushButton#SubNavBtn:focus {{
    background: {panel_hover};
    color: {text};
}}

QPushButton#SubNavBtn:checked:focus {{
    background: {accent_dim};
    color: {text};
}}

QWidget#SubNavPanel {{
    background: transparent;
}}

/* 工具页通用：等宽输入/输出区 */
QPlainTextEdit {{
    background: {window};
    border: 1px solid {border};
    border-radius: 10px;
    color: {text};
    padding: 8px 10px;
    selection-background-color: {accent_dim};
    selection-color: {text};
}}

QPlainTextEdit:hover {{
    border-color: {border_strong};
}}

QPlainTextEdit:focus {{
    border-color: {accent};
}}

QPlainTextEdit[readOnly="true"] {{
    background: {panel};
    color: {text};
}}

/* 工具页里的下拉框与数字框 */
QComboBox, QSpinBox {{
    background: {window};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text};
    padding: 6px 10px;
    min-height: 18px;
}}

/* 数字框右侧留出上下箭头的位置，否则数字会被箭头压住 */
QSpinBox {{
    padding-right: 20px;
}}

QComboBox:hover, QSpinBox:hover {{
    border-color: {accent_dim};
}}

QComboBox:focus, QSpinBox:focus {{
    border-color: {accent};
}}

QComboBox::drop-down {{
    border: none;
    width: 22px;
}}

QComboBox::down-arrow {{
    image: none;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {dim};
    margin-right: 8px;
}}

QComboBox QAbstractItemView {{
    background: {panel};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text};
    selection-background-color: {accent_dim};
    outline: none;
}}

/* 查询框的自动补全弹窗。它是独立的顶层窗口，不继承主窗口的样式，
   不单独写一条就会退回 Qt 默认的浅色皮肤，压在深色界面里非常刺眼。 */
QListView#QuerySuggest {{
    background: {panel};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text};
    padding: 4px;
    outline: none;
}}

QListView#QuerySuggest::item {{
    padding: 4px 8px;
    border-radius: 5px;
}}

QListView#QuerySuggest::item:selected {{
    background: {accent_dim};
    color: {text};
}}

QTabWidget::pane {{
    border: 1px solid {border};
    border-radius: 10px;
    background: {panel};
    top: -1px;
}}

QTabBar::tab {{
    background: transparent;
    color: {dim};
    border: none;
    padding: 7px 16px;
    margin-right: 2px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}}

QTabBar::tab:hover {{
    color: {text};
    background: {panel_hover};
}}

QTabBar::tab:selected {{
    color: {text};
    background: {panel};
    border: 1px solid {border};
    border-bottom-color: {panel};
    font-weight: 600;
}}

/* 查询结果面板里的页签（结果 / JSON）。这块地方不大，
   用默认的 7x16 内边距太占高度，压到 4x12。 */
QTabWidget#ResultTabs::pane {{
    background: {window};
    border-radius: 8px;
}}

QTabWidget#ResultTabs QTabBar::tab {{
    padding: 4px 12px;
    margin-right: 2px;
}}

QTabWidget#ResultTabs QTabBar::tab:selected {{
    background: {window};
    border-color: {border};
    border-bottom-color: {window};
}}

QRadioButton {{
    color: {dim};
    spacing: 6px;
}}

QRadioButton::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {border};
    border-radius: 8px;
    background: {window};
}}

QRadioButton::indicator:checked {{
    background: {accent};
    border: 3px solid {window};
    width: 12px;
    height: 12px;
}}

/* QLabel 的兜底规则。
   主题里其余标签都是 QLabel#XXX 的针对性样式，漏设 objectName 的标签会
   回退到 Qt 默认色 —— 那是一套按浅色主题调的灰，压在深色底上就是一片发灰。
   这里给个默认亮色，新增标签即使忘了设 objectName 也不会看不清。 */
QLabel {{
    color: {text};
    background: transparent;
}}

QLabel#Hint {{
    color: {dim};
    font-size: 11px;
}}

QLabel#FieldLabel {{
    color: {label};
    font-size: 12px;
}}

QLabel#MonoOut {{
    color: {text};
    font-family: {mono};
    font-size: 12px;
    background: {window};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 10px;
}}

QLabel#Badge {{
    color: {dim};
    background: {window};
    border: 1px solid {border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
}}

QLabel#BadgeOk {{
    color: {success};
    background: {success_soft};
    border: 1px solid {success_border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
}}

QLabel#BadgeWarn {{
    color: {warn};
    background: {warn_soft};
    border: 1px solid {warn_border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
}}

QLabel#BadgeDanger {{
    color: {danger};
    background: {danger_soft};
    border: 1px solid {danger_border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
}}

/* ---------------- 页面 ---------------- */
QLabel#PageTitle {{
    color: {text};
    font-size: 20px;
    font-weight: 700;
}}

QLabel#PageDesc {{
    color: {dim};
    font-size: 12px;
}}

QFrame#Card {{
    background: {panel};
    border: 1px solid {border};
    border-radius: 14px;
}}

QFrame#Card QLabel {{
    border: none;
}}

QLabel#CardTitle {{
    color: {dim};
    font-size: 12px;
    font-weight: 600;
}}

QLabel#CardValue {{
    color: {text};
    font-size: 20px;
    font-weight: 600;
}}

QLabel#CardSub {{
    color: {dim};
    font-size: 11px;
}}

QLabel#SectionTitle {{
    color: {text};
    font-size: 14px;
    font-weight: 700;
    padding: 4px 0;
}}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {panel};
    border: 1px solid {border};
    border-radius: 9px;
    color: {text};
    padding: 7px 14px;
}}

QPushButton:hover {{
    background: {panel_hover};
    border-color: {accent_dim};
}}

QPushButton:pressed {{
    background: {accent_dim};
    border-color: {accent_dim};
}}

QPushButton:focus {{
    border-color: {accent};
}}

QPushButton:disabled {{
    color: {faint};
    border-color: {border};
    background: {sidebar};
}}

/* 主操作按钮默认与普通按钮同一外观，只在悬停/按下时用强调色点亮。
   以前常驻实心橙底，页面一打开右上角第一个按钮就像已经被点过一样，
   用户分不清是「当前状态」还是「可点击的下一步」。 */
QPushButton[variant="primary"] {{
    background: {panel};
    border-color: {border};
    color: {text};
}}

QPushButton[variant="primary"]:hover {{
    background: {accent};
    border-color: {accent};
    color: {accent_fg};
}}

QPushButton[variant="primary"]:pressed {{
    background: {accent_pressed};
    border-color: {accent_pressed};
    color: {accent_fg};
}}

QPushButton[variant="primary"]:disabled {{
    background: {sidebar};
    border-color: {border};
    color: {faint};
}}

/* 页头操作按钮的「最近一次点击」状态：点了哪个就亮哪个，
   不再让第一个按钮常驻高亮，也让纯按钮操作（解密、复制等）有明确反馈。 */
QPushButton[active="true"] {{
    background: {accent};
    border-color: {accent};
    color: {accent_fg};
    font-weight: 700;
}}

QPushButton[active="true"]:hover {{
    background: {accent_hover};
    border-color: {accent_hover};
}}

QPushButton[active="true"]:pressed {{
    background: {accent_pressed};
    border-color: {accent_pressed};
}}

QPushButton[active="true"]:disabled {{
    background: {sidebar};
    border-color: {border};
    color: {faint};
}}

QPushButton[variant="danger"] {{
    background: transparent;
    border-color: {danger};
    color: {danger};
}}

QPushButton[variant="danger"]:hover {{
    background: {danger_soft};
}}

QPushButton#Chip {{
    background: {sidebar};
    border: 1px solid {border};
    border-radius: 13px;
    color: {label};
    padding: 4px 13px;
    font-size: 12px;
}}

/* Chip 是预设/关键词这类普通快捷按钮，默认中性。
   只有明确标了 danger 的（例如任务管理器里会结束进程的关键词）才用红色，
   否则红色在这套配色里代表危险，普通按钮用它会让人以为点了会出事 */
QPushButton#Chip:hover {{
    border-color: {accent};
    color: {text};
    background: {accent_soft};
}}

QPushButton#Chip[variant="danger"]:hover {{
    border-color: {danger};
    color: {danger};
    background: {danger_soft};
}}

QPushButton#RecentChip {{
    background: {window};
    border: 1px solid {border};
    border-radius: 15px;
    color: {label};
    padding: 7px 14px;
    font-size: 12px;
}}

QPushButton#RecentChip:hover {{
    background: {accent_soft};
    border-color: {accent};
    color: {text};
}}

QPushButton#RecentChip:pressed {{
    background: {accent_dim};
    color: {text};
}}

/* 首页快捷卡片自己画悬停动效，这里只需要清掉全局按钮内边距。 */
QPushButton#QuickToolCard {{
    background: transparent;
    border: none;
    padding: 0;
}}

/* 分段选择控件：一组互斥的选项（如目标语言）。
   比 Chip 更方正、更宽，选中态用实心强调色，一眼能看出当前选的是哪个 */
QPushButton#SegBtn {{
    background: {sidebar};
    border: 1px solid {border};
    border-radius: 7px;
    color: {label};
    padding: 5px 14px;
    font-size: 12px;
}}

QPushButton#SegBtn:hover {{
    border-color: {accent_dim};
    color: {text};
}}

QPushButton#SegBtn:checked {{
    background: {accent};
    border-color: {accent};
    color: {accent_fg};
    font-weight: 700;
}}

QPushButton#Chip:checked {{
    border-color: {accent};
    color: {text};
    background: {accent_dim};
    font-weight: 600;
}}

/* 标签栏每个标签上的 × 。平时几乎看不见，指上去才变红提示可关 */
QPushButton#TabClose {{
    border: none;
    border-radius: 9px;
    background: transparent;
    color: {dim};
    font-size: 14px;
    padding: 0;
}}

QPushButton#TabClose:hover {{
    background: {danger_soft};
    color: {danger};
}}

/* ---------------- 输入框 ---------------- */
QLineEdit {{
    background: {window};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text};
    padding: 7px 12px;
    selection-background-color: {accent_dim};
}}

QLineEdit:hover {{
    border-color: {border_strong};
}}

QLineEdit:focus {{
    border-color: {accent};
}}

QLineEdit::placeholder {{
    color: {dim};
}}

/* 查询表达式写错时给输入框描红边，光标不用离开就能看出是这里的问题 */
QLineEdit[error="true"] {{
    border-color: {danger};
}}

/* ---------------- 表格 ---------------- */
QTableWidget, QTableView, QTreeWidget {{
    background: {panel};
    alternate-background-color: {sidebar};
    border: 1px solid {border};
    border-radius: 10px;
    color: {text};
    gridline-color: transparent;
    selection-background-color: {accent_dim};
    selection-color: {text};
}}

QTableWidget::item, QTableView::item, QTreeWidget::item {{
    padding: 5px 6px;
    border: none;
}}

QTableWidget::item:selected, QTableView::item:selected, QTreeWidget::item:selected {{
    background: {accent_dim};
}}

/* 便签这类列表控件：选中态要和表格一致，否则看不出当前选的是哪条 */
QListWidget {{
    background: {panel};
    alternate-background-color: {sidebar};
    border: 1px solid {border};
    border-radius: 10px;
    color: {text};
    outline: none;
}}

QListWidget::item {{
    padding: 7px 8px;
    border-radius: 6px;
    color: {text};
}}

QListWidget::item:hover {{
    background: {panel_hover};
}}

QListWidget::item:selected {{
    background: {accent_dim};
    color: {text};
}}

/* JSON 树：行高稍大更好读，分支箭头保持可见 */
QTreeWidget#JsonTree::item {{
    height: 22px;
    padding: 1px 4px;
}}

QTreeWidget#JsonTree::branch {{
    background: transparent;
}}

QHeaderView::section {{
    background: {sidebar};
    color: {dim};
    border: none;
    border-bottom: 1px solid {border};
    padding: 8px 6px;
    font-size: 12px;
    font-weight: 600;
}}

QHeaderView::section:hover {{
    color: {text};
}}

QTableCornerButton::section {{
    background: {sidebar};
    border: none;
}}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background: {scroll_handle};
    border-radius: 5px;
    min-height: 30px;
}}

QScrollBar::handle:vertical:hover {{
    background: {scroll_handle_hover};
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}

QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    border-radius: 5px;
    min-width: 30px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {scroll_handle_hover};
}}

QScrollBar::add-line, QScrollBar::sub-line {{
    height: 0;
    width: 0;
}}

QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}

QScrollArea {{
    background: transparent;
    border: none;
}}

/* ---------------- 进度条 ---------------- */
QProgressBar {{
    background: {window};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
}}

QProgressBar::chunk {{
    border-radius: 4px;
}}

/* ---------------- 其它 ---------------- */
QMenu {{
    background: {panel};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text};
    padding: 6px;
}}

QMenu::item {{
    padding: 7px 22px 7px 14px;
    border-radius: 6px;
}}

QMenu::item:selected {{
    background: {accent_dim};
}}

QMenu::separator {{
    height: 1px;
    background: {border};
    margin: 5px 8px;
}}

QToolTip {{
    background: {panel};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 6px;
    padding: 6px 9px;
}}

QMessageBox {{
    background: {panel};
}}

QMessageBox QLabel {{
    color: {text};
}}

QCheckBox {{
    color: {dim};
    spacing: 7px;
}}

QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border: 1px solid {border};
    border-radius: 4px;
    background: {window};
}}

QCheckBox::indicator:checked {{
    background: {accent};
    border-color: {accent};
}}

QStatusBar {{
    background: {sidebar};
    color: {dim};
    border-top: 1px solid {border};
}}

QStatusBar::item {{
    border: none;
}}

/* 主题切换按钮（状态栏右侧）。图标是自己画的，这里只管底色与圆角。 */
QPushButton#ThemeToggle {{
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 0;
}}

QPushButton#ThemeToggle:hover {{
    background: {accent_soft};
}}

QPushButton#ThemeToggle:pressed {{
    background: {accent_dim};
}}

QSplitter::handle {{
    background: transparent;
}}

/* 对比工具的三块区域：拖拽手柄画成一条可见的细线，悬停变橙。 */
QSplitter#CompareSplitter::handle {{
    background: {border};
    border-radius: 3px;
    margin: 4px;
}}

QSplitter#CompareSplitter::handle:hover {{
    background: {accent};
}}

QSplitter#CompareSplitter::handle:pressed {{
    background: {accent_pressed};
}}

QLabel#DiffPlaceholder {{
    color: {dim};
    background: {window};
    border: 1px dashed {border};
    border-radius: 10px;
    padding: 18px;
    font-size: 12px;
}}

QLabel#DiffPlaceholder[tone="ok"] {{
    color: {success};
    background: {success_soft};
    border: 1px solid {success_border};
}}

QLabel#DiffPlaceholder[tone="danger"] {{
    color: {danger};
    background: {danger_soft};
    border: 1px solid {danger_border};
}}

/* ---------------- 首页 ---------------- */
/* 首页比普通工具页更舒展：大标题、分栏、Hero 自绘渐变。
   颜色仍然全部走主题变量，切换主题时只重绘，不重建。 */
QLabel#HeroEyebrow {{
    color: {accent};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 2px;
}}

QLabel#HeroTitle {{
    color: {text};
    font-size: 28px;
    font-weight: 700;
}}

QLabel#HeroLead {{
    color: {label};
    font-size: 14px;
}}

QLabel#HeroHint {{
    color: {dim};
    font-size: 12px;
}}

QLabel#WelcomeSectionTitle {{
    color: {text};
    font-size: 16px;
    font-weight: 700;
}}

QLabel#SectionCaption {{
    color: {dim};
    font-size: 11px;
}}

QLabel#StatusPill {{
    color: {success};
    background: {success_soft};
    border: 1px solid {success_border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}

QFrame#MetricTile {{
    background: {window};
    border: 1px solid {border};
    border-radius: 12px;
}}

QFrame#MetricTile[tone="accent"] {{
    background: {accent_soft};
    border-color: {accent};
}}

QLabel#MetricValue {{
    color: {text};
    font-size: 25px;
    font-weight: 700;
}}

QLabel#MetricValue[tone="accent"] {{
    color: {accent};
}}

QLabel#MetricLabel {{
    color: {dim};
    font-size: 11px;
}}

QLabel#EmptyHint {{
    color: {dim};
    background: {window};
    border: 1px dashed {border};
    border-radius: 10px;
    padding: 13px 14px;
    font-size: 12px;
}}

QScrollArea#WelcomeScroll {{
    background: transparent;
    border: none;
}}

QWidget#WelcomeContent {{
    background: transparent;
}}

/* ---------------- 首页 · 命令行直达 ---------------- */
QLabel#CliDesc {{
    color: {label};
    font-size: 12px;
}}

QLabel#CliInstall {{
    color: {dim};
    font-size: 11px;
}}

QFrame#CliTerminal {{
    background: {terminal_bg};
    border: 1px solid {terminal_border};
    border-radius: 12px;
}}

QFrame#CliTerminal QLabel {{
    background: transparent;
}}

QLabel#CliPrompt {{
    color: {terminal_accent};
    font-family: {mono};
    font-size: 19px;
    font-weight: 700;
}}

QLabel#CliCommand {{
    color: {terminal_text};
    font-family: {mono};
    font-size: 14px;
    font-weight: 700;
}}

QLabel#CliMeta {{
    color: {terminal_dim};
    font-size: 11px;
}}

QComboBox#CliSelect {{
    background: {terminal_bg};
    border: 1px solid {terminal_border};
    border-radius: 7px;
    color: {terminal_text};
    padding: 5px 24px 5px 9px;
    min-height: 18px;
    font-size: 12px;
}}

QComboBox#CliSelect:hover, QComboBox#CliSelect:focus {{
    border-color: {terminal_accent};
}}

QComboBox#CliSelect::drop-down {{
    border: none;
    width: 22px;
}}

QComboBox#CliSelect::down-arrow {{
    border-top: 5px solid {terminal_accent};
}}

QPushButton#CliCopy {{
    background: {terminal_button};
    border: 1px solid {terminal_border};
    border-radius: 7px;
    color: {terminal_text};
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#CliCopy:hover {{
    background: {terminal_accent};
    border-color: {terminal_accent};
    color: {terminal_bg};
}}

QPushButton#CliCopy:pressed {{
    background: {accent_pressed};
    border-color: {accent_pressed};
    color: {terminal_bg};
}}

QPushButton#CliCopy:focus {{
    border-color: {terminal_accent};
}}
""" .format(
    # 这里必须逐个读全局变量（而不是在函数开头缓存一份）：
    # apply_theme 是改写这些全局常量的，缓存下来就永远拿到旧主题的颜色了。
    font=FONT_FAMILY,
    window=COLOR_WINDOW,
    sidebar=COLOR_SIDEBAR,
    panel=COLOR_PANEL,
    panel_hover=COLOR_PANEL_HOVER,
    border=COLOR_BORDER,
    border_strong=COLOR_BORDER_STRONG,
    text=COLOR_TEXT,
    dim=COLOR_TEXT_DIM,
    label=COLOR_TEXT_LABEL,
    faint=COLOR_TEXT_FAINT,
    accent=COLOR_ACCENT,
    accent_hover=COLOR_ACCENT_HOVER,
    accent_pressed=COLOR_ACCENT_PRESSED,
    accent_fg=COLOR_ACCENT_FG,
    accent_dim=COLOR_ACCENT_DIM,
    accent_soft=COLOR_ACCENT_SOFT,
    danger=COLOR_DANGER,
    danger_soft=COLOR_DANGER_SOFT,
    danger_border=COLOR_DANGER_BORDER,
    success=COLOR_SUCCESS,
    success_soft=COLOR_SUCCESS_SOFT,
    success_border=COLOR_SUCCESS_BORDER,
    warn=COLOR_WARN,
    warn_soft=COLOR_WARN_SOFT,
    warn_border=COLOR_WARN_BORDER,
    scroll_handle=COLOR_SCROLL_HANDLE,
    scroll_handle_hover=COLOR_SCROLL_HANDLE_HOVER,
    terminal_bg=COLOR_TERMINAL_BG,
    terminal_border=COLOR_TERMINAL_BORDER,
    terminal_button=COLOR_TERMINAL_BUTTON,
    terminal_text=COLOR_TERMINAL_TEXT,
    terminal_dim=COLOR_TERMINAL_DIM,
    terminal_accent=COLOR_TERMINAL_ACCENT,
    mono=FONT_MONO,
)


def make_app_icon(size=64):
    """运行时画一个圆角方块图标，省掉外部资源文件，打包也干净。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(2, 2, size - 4, size - 4), size * 0.24, size * 0.24)
    painter.fillPath(path, QColor(COLOR_ACCENT))
    painter.setPen(QColor(COLOR_ACCENT_FG))
    font = QFont()
    font.setPointSize(int(size * 0.42))
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignCenter, "H")
    painter.end()
    return QIcon(pixmap)
