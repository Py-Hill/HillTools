# -*- coding: utf-8 -*-
"""HillTools 全局配置区。

所有常量在这里一次性写死为最终值，不在运行时二次拼接、推导或重写。
新增工具只需要在 TOOL_LIST 里加一行，并在 tools/ 下放一个同名页面模块。
"""

import os
import shutil
import sys

# ---------------- 应用信息 ----------------
APP_NAME = "HillTools"
APP_TITLE = "HillTools · 桌面工具箱"
APP_SLOGAN = "剥离表象 · 直抵硅心"
APP_VERSION = "2.0"

# ---------------- 窗口尺寸 ----------------
WINDOW_WIDTH = 1240
WINDOW_HEIGHT = 800
WINDOW_MIN_WIDTH = 1000
WINDOW_MIN_HEIGHT = 660
SIDEBAR_WIDTH = 228
SIDEBAR_TOGGLE_WIDTH = 18  # 侧栏与内容区之间那条折叠条的宽度

# ---------------- 任务管理器 ----------------
SCAN_INTERVAL_MS = 2000  # 进程列表刷新间隔（毫秒）
DEFAULT_KILL_KEYWORDS = [
    "python",
    "chrome",
    "node",
    "java",
    "adb",
    "msedge",
    "wechat",
    "pycharm",
]
KILL_CONFIRM_LIMIT = 12  # 二次确认框中最多列出多少个待结束进程

# 系统关键进程：只读展示，永不参与结束操作（小写比较）
PROTECTED_PROCESS_NAMES = [
    "system",
    "system idle process",
    "registry",
    "memory compression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "winlogon.exe",
    "svchost.exe",
    "dwm.exe",
    "fontdrvhost.exe",
    "audiodg.exe",
]

# 结束前需要额外提醒的高风险进程（可结束，但要用户点头）
RISKY_PROCESS_NAMES = ["explorer.exe", "explorer", "taskmgr.exe"]

# ---------------- JSON 树视图 ----------------
JSON_TREE_MAX_NODES = 30000        # 建树节点上限，防超大 JSON 卡死界面

# ---------------- JSON 查询（类 JSONata 子集） ----------------
JSON_QUERY_MAX_RESULTS = 2000      # 查询最多返回多少条命中，超出截断
JSON_QUERY_TABLE_ROWS = 2000       # 结果面板最多渲染多少行
JSON_QUERY_PANEL_HEIGHT = 260      # 结果面板首次显示的默认高度（像素）
                                   # 加了页签栏后 190 只够露 3 行，太局促
JSON_QUERY_SUGGEST_MAX = 60        # 输入时自动补全最多列多少条候选

# ---------------- 本地数据目录 ----------------
# 便签、剪贴板历史、Skills 附件这些数据统一放在项目根目录的 data/ 下，
# 不再写到 C 盘的 %APPDATA%\HillTools。源码运行与 dist\HillTools.exe
# 都指向同一个项目根目录，保证两边看到的是同一份数据。
def _project_root():
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
        if os.path.basename(base).lower() == "dist":
            return os.path.dirname(base)
        return base
    return os.path.dirname(os.path.abspath(__file__))


PROJECT_ROOT = _project_root()
DATA_DIR = os.environ.get("HILLTOOLS_DATA_DIR") or os.path.join(PROJECT_ROOT, "data")
LEGACY_DATA_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "HillTools"
)
CLIPBOARD_FILE = os.path.join(DATA_DIR, "clipboard.json")
CLIPBOARD_IMAGE_DIR = os.path.join(DATA_DIR, "clipboard_images")
NOTES_FILE = os.path.join(DATA_DIR, "notes.json")
BOOKMARKS_FILE = os.path.join(DATA_DIR, "bookmarks.json")

# 上一次 migrate_legacy_data() 的结果，供启动流程提示用户
LAST_MIGRATION_MOVED = 0
LAST_MIGRATION_ERRORS = []
LEGACY_TEMP_DIRS = {"uac_work"}


def _same_file(path_a, path_b):
    """逐块比较两个文件内容是否一致，用于判断旧文件是否已经搬过。"""
    try:
        if os.path.getsize(path_a) != os.path.getsize(path_b):
            return False
        with open(path_a, "rb") as left, open(path_b, "rb") as right:
            while True:
                block_a = left.read(1024 * 1024)
                block_b = right.read(1024 * 1024)
                if block_a != block_b:
                    return False
                if not block_a:
                    return True
    except OSError:
        return False


def _copy_file_atomic(source, target):
    """先写临时文件再替换，迁移中断也不会留下半个目标文件。"""
    temp = "%s.migrating_%d" % (target, os.getpid())
    try:
        shutil.copy2(source, temp)
        os.replace(temp, target)
    finally:
        try:
            if os.path.exists(temp):
                os.remove(temp)
        except OSError:
            pass


def _legacy_path(target):
    """给冲突文件找一个不覆盖已有备份的 .legacy 名称。"""
    candidate = target + ".legacy"
    index = 2
    while os.path.exists(candidate):
        candidate = "%s.legacy%d" % (target, index)
        index += 1
    return candidate


def migrate_legacy_data():
    r"""把旧版 %APPDATA%\HillTools 下的数据迁移到项目 data/ 目录。

    规则：
      · 新位置没有的文件直接搬过来（跨盘也支持）
      · 新位置已有同名且内容相同 -> 删掉旧文件
      · 新位置已有同名但内容不同 -> 按修改时间取新的，另一个保留为 .legacy
      · 有空目录就删掉，全部搬完旧目录会自然消失
    返回 (迁移文件数, 错误信息列表)。失败的文件留在旧目录，下次启动会重试。
    """
    global LAST_MIGRATION_MOVED, LAST_MIGRATION_ERRORS
    old_dir = LEGACY_DATA_DIR
    new_dir = DATA_DIR
    moved = 0
    errors = []
    if not old_dir or not os.path.isdir(old_dir):
        LAST_MIGRATION_MOVED = 0
        LAST_MIGRATION_ERRORS = []
        return 0, []
    if os.path.normcase(os.path.abspath(old_dir)) == \
            os.path.normcase(os.path.abspath(new_dir)):
        LAST_MIGRATION_MOVED = 0
        LAST_MIGRATION_ERRORS = []
        return 0, []
    try:
        os.makedirs(new_dir, exist_ok=True)
    except OSError as error:
        errors.append("创建数据目录失败：%s" % error)
        LAST_MIGRATION_MOVED = 0
        LAST_MIGRATION_ERRORS = errors
        return 0, errors

    def merge(source_dir, target_dir):
        nonlocal moved
        try:
            names = sorted(os.listdir(source_dir))
        except OSError as error:
            errors.append("%s：%s" % (source_dir, error))
            return
        for name in names:
            source = os.path.join(source_dir, name)
            target = os.path.join(target_dir, name)
            if source_dir == old_dir and name in LEGACY_TEMP_DIRS:
                # 提权任务留下的临时目录没有保留价值，直接清掉，不搬进 data/
                shutil.rmtree(source, ignore_errors=True)
                continue
            if os.path.isdir(source):
                try:
                    os.makedirs(target, exist_ok=True)
                except OSError as error:
                    errors.append("%s：%s" % (target, error))
                    continue
                merge(source, target)
                try:
                    if os.path.isdir(source) and not os.listdir(source):
                        os.rmdir(source)
                except OSError:
                    pass
                continue
            if not os.path.isfile(source):
                continue
            try:
                if os.path.exists(target):
                    if _same_file(source, target):
                        os.remove(source)
                    else:
                        if os.path.getmtime(source) > os.path.getmtime(target):
                            # 旧目录里的版本更新（例如旧版程序还开着改过数据）
                            _copy_file_atomic(target, _legacy_path(target))
                            moved += 1
                            _copy_file_atomic(source, target)
                            moved += 1
                        else:
                            _copy_file_atomic(source, _legacy_path(target))
                            moved += 1
                        os.remove(source)
                else:
                    _copy_file_atomic(source, target)
                    moved += 1
                    os.remove(source)
            except OSError as error:
                errors.append("%s：%s" % (source, error))

    merge(old_dir, new_dir)
    # 只删除空目录；还有未迁走的文件就留着，下次启动继续搬
    for root, _dirs, _files in os.walk(old_dir, topdown=False):
        try:
            if not os.listdir(root):
                os.rmdir(root)
        except OSError:
            pass

    LAST_MIGRATION_MOVED = moved
    LAST_MIGRATION_ERRORS = errors
    return moved, errors

# ---------------- 剪贴板历史 ----------------
CLIPBOARD_POLL_MS = 600            # 轮询间隔；Windows 没有跨进程的剪贴板变更通知
CLIPBOARD_MAX_ITEMS = 100          # 最多保留多少条（默认值，界面上可改）
CLIPBOARD_MAX_CHOICES = [50, 100, 200, 500, 1000]   # 可选上限
CLIPBOARD_MAX_TEXT = 100000        # 单条文本上限，超出截断，防超大内容拖垮界面
CLIPBOARD_PREVIEW_CHARS = 400      # 列表里每条预览多少字符
CLIPBOARD_THUMB_SIZE = 46          # 列表里图片缩略图边长（像素）
# 多开窗口时共用同一份存档，这两个值配合 app_utils.DataLock 保证写不坏：
CLIPBOARD_LOCK_NAME = "clipboard"        # 跨进程锁的名字
CLIPBOARD_IMAGE_MIN_AGE_S = 600          # 清扫图片时跳过这么新以内的文件（秒）
                                         # 别的窗口刚复制完图片还没落盘，删了那边就空了

# ---------------- 批量重命名 ----------------
RENAME_MAX_FILES = 5000            # 一次最多处理多少个文件
RENAME_PREVIEW_ROWS = 2000         # 预览表最多显示多少行

# ---------------- 二维码 ----------------
QRCODE_SCALE = 8                   # 每个模块多少像素
QRCODE_BORDER = 3                  # 静默区宽度（模块数）
QRCODE_EC_LEVELS = ["L（7%）", "M（15%）", "Q（25%）", "H（30%）"]
QRCODE_EC_KEYS = ["l", "m", "q", "h"]
QRCODE_COLOR = "#15171c"           # 前景色（深色主题下二维码仍用深色，保证可扫）
QRCODE_BG = "#ffffff"              # 背景色必须浅，否则扫码器识别率骤降
QRCODE_MAX_CHARS = 2000            # 超过这个长度提示用短链

# ---------------- 端口与连接 ----------------
PORT_REFRESH_MS = 3000             # 连接列表刷新间隔

# ---------------- 服务管理 ----------------
SERVICE_REFRESH_MS = 5000          # 服务列表刷新间隔

# ---------------- 编码嗅探 ----------------
SNIFF_MAX_FILE_BYTES = 8 * 1024 * 1024   # 单个文件最多读多少字节
SNIFF_MAX_CANDIDATES = 8                 # 最多列多少个候选编码
SNIFF_PREVIEW_CHARS = 4000               # 解码预览最多显示多少字符
SNIFF_HEX_BYTES = 512                    # 十六进制视图默认显示多少字节
SNIFF_BATCH_LIMIT = 200                  # 批量模式一次最多处理多少个文件

# ---------------- 快捷便签 ----------------
NOTE_AUTOSAVE_MS = 800             # 编辑后多久自动落盘（网址收藏夹共用）
NOTE_PREVIEW_CHARS = 40            # 便签列表里显示多少字符的摘要

# ---------------- 全局热键 ----------------
# 工具 key -> 热键。写成 Ctrl+Alt+X 的形式，被别的程序占用时会自动跳过，
# 不会影响工具本身在界面里的使用。
#
# 每个窗口只注册**自己拥有的工具**对应的热键（见 main.py:registered_hotkeys）：
# 主窗口六个都注册，ht json 这种单工具窗口只注册它那一个。否则多开时后面的
# 窗口会去抢同一个组合键，抢不到就退化成「按了热键弹到前台，却什么都不开」。
GLOBAL_HOTKEYS = {
    "note": "Ctrl+Alt+N",           # 快捷便签
    "rename": "Ctrl+Alt+R",         # 批量重命名
    "clipboard": "Ctrl+Alt+C",      # 剪贴板历史
    "qrcode": "Ctrl+Alt+Q",         # 二维码工具
    "bookmark": "Ctrl+Alt+B",       # 网址收藏夹
    "screenshot": "Ctrl+Shift+A",   # 快捷键截图（直接唤起遮罩，不切页面）
    "c_format_json": "Ctrl+Alt+J",  # JSON格式化
    "c_json_diff": "Ctrl+Alt+D",    # JSON对比
}

# ---------------- 加解密默认参数 ----------------
CRYPTO_DEFAULT_KEY = "1234567890123456"
CRYPTO_DEFAULT_IV = "1234567890123456"
CRYPTO_DEFAULT_SALT = ""          # 留空表示不使用 salt，按原始 key 处理
CRYPTO_RE_IGNORE_CASE = True      # 正则校验默认忽略大小写

# ---------------- 导航结构 ----------------
# groups 为 None 表示这一节是平铺按钮；否则是可折叠的二级分组（标题 -> 工具）
NAV_SECTIONS = [
    {"title": "系统运维", "groups": None},
    {"title": "开发调试", "groups": None},
    {"title": "效率助手", "groups": None},
    {"title": "逆向安全", "groups": None},
    {
        "title": "其他工具",
        "groups": ["格式化", "转换工具", "URL工具", "文本对比"],
    },
]

# 这一节是三级结构（一级 → 二级分组 → 工具），16 个工具来回切要反复展开分组，
# 所以在页头右键能开一条浏览器式选项卡栏，点标签直接切。只有这一节有。
TAB_SECTION = "其他工具"

# ---------------- 工具清单 ----------------
# section：一级归属；group：二级分组（平铺节填 None）
# module 为 None 表示尚未开发，点击进入「开发中」占位页
TOOL_LIST = [
    # ==================== 系统运维 ====================
    {
        "section": "系统运维", "group": None,
        "key": "sysinfo", "name": "配置信息查看器", "icon": "🖥",
        "module": "tools.page_sysinfo", "cls": "SysInfoPage",
        "desc": "硬件、系统、网络全维度体检",
    },
    {
        "section": "系统运维", "group": None,
        "key": "taskmgr", "name": "任务管理器", "icon": "📊",
        "module": "tools.page_proc", "cls": "TaskManagerPage",
        "desc": "进程查看、搜索、关键词批量结束",
    },
    {
        "section": "系统运维", "group": None,
        "key": "startup", "name": "启动项管理", "icon": "🚀",
        "module": "tools.page_startup", "cls": "StartupPage",
        "desc": "开机自启项查看与禁用",
    },
    {
        "section": "系统运维", "group": None,
        "key": "port", "name": "端口与连接", "icon": "🔌",
        "module": "tools.page_port", "cls": "PortPage",
        "desc": "端口占用与 TCP/UDP 连接归属",
    },
    {
        "section": "系统运维", "group": None,
        "key": "service", "name": "服务管理", "icon": "⚙",
        "module": "tools.page_service", "cls": "ServicePage",
        "desc": "Windows 服务启停与查询",
    },
    {
        "section": "系统运维", "group": None,
        "key": "contextmenu", "name": "右键菜单管理", "icon": "🖱",
        "module": "tools.page_contextmenu", "cls": "ContextMenuPage",
        "desc": "管理文件/桌面/新建右键菜单项，可随时恢复",
    },

    # ==================== 开发调试 ====================
    # 从「其他工具」的文本处理 / 其他工具组移过来，统一平铺在这一节下
    {
        "section": "开发调试", "group": None,
        "key": "c_fix_encode", "name": "文本解码", "icon": "🔤",
        "module": "tools.crawler_text", "cls": "FixEncodePage",
        "desc": "修复乱码文本，自动猜测原始编码并还原可读内容",
    },
    {
        "section": "开发调试", "group": None,
        "key": "c_regex", "name": "正则校验", "icon": ".*",
        "module": "tools.crawler_text", "cls": "RegexValidatorPage",
        "desc": "实时匹配高亮、分组结果表格，附常用正则与生成代码",
    },
    {
        "section": "开发调试", "group": None,
        "key": "c_time", "name": "时间转换", "icon": "⏱",
        "module": "tools.crawler_misc", "cls": "FormatTimePage",
        "desc": "时间戳与日期互转，支持秒/毫秒与批量按行处理",
    },
    {
        "section": "开发调试", "group": None,
        "key": "c_crypto", "name": "加解密", "icon": "🔐",
        "module": "tools.crawler_misc", "cls": "CryptoPage",
        "desc": "AES/DES/3DES/RC2/RC4/RC4Drop/Blowfish/ChaCha20/Rabbit/SM4 与哈希、HMAC",
    },
    {
        "section": "开发调试", "group": None,
        "key": "c_base64img", "name": "Base64转图片", "icon": "🖼",
        "module": "tools.crawler_misc", "cls": "Base64ImgPage",
        "desc": "Base64 文本还原为图片并预览，支持保存到本地",
    },

    # ==================== 效率助手 ====================
    {
        "section": "效率助手", "group": None,
        "key": "rename", "name": "批量重命名", "icon": "🏷",
        "module": "tools.page_rename", "cls": "RenamePage",
        "desc": "规则化重命名与预览",
    },
    {
        "section": "效率助手", "group": None,
        "key": "clipboard", "name": "剪贴板历史", "icon": "📋",
        "module": "tools.page_clipboard", "cls": "ClipboardPage",
        "desc": "多段剪贴板留存与回溯",
    },
    {
        "section": "效率助手", "group": None,
        "key": "qrcode", "name": "二维码工具", "icon": "▦",
        "module": "tools.page_qrcode", "cls": "QrcodePage",
        "desc": "生成与识别",
    },
    {
        "section": "效率助手", "group": None,
        "key": "note", "name": "快捷便签", "icon": "📝",
        "module": "tools.page_note", "cls": "NotePage",
        "desc": "本地随手记",
    },
    {
        "section": "效率助手", "group": None,
        "key": "bookmark", "name": "网址收藏夹", "icon": "🔖",
        "module": "tools.page_bookmark", "cls": "BookmarkPage",
        "desc": "收藏 GitHub 项目与工具网站，支持导入浏览器书签",
    },
    {
        "section": "效率助手", "group": None,
        "key": "translate", "name": "快速翻译", "icon": "🌐",
        "module": "tools.page_translate", "cls": "TranslatePage",
        "desc": "中英日韩法俄西互译，输入即翻，附音标与词典释义",
    },
    {
        "section": "效率助手", "group": None,
        "key": "screenshot", "name": "快捷键截图", "icon": "📷",
        "module": "tools.page_screenshot", "cls": "ScreenshotPage",
        "desc": "Ctrl+Shift+A 唤起：取色、框选标注、识别文字并翻译",
    },
    {
        "section": "效率助手", "group": None,
        "key": "skills", "name": "Skills收藏与管理", "icon": "🧩",
        "module": "tools.page_skill", "cls": "SkillPage",
        "desc": "收藏管理 SKILL.md：分类、搜索、扫描本机、拖入/ZIP 导入导出",
    },

    # ==================== 逆向安全 ====================
    {
        "section": "逆向安全", "group": None,
        "key": "pe", "name": "PE 信息查看", "icon": "🧬",
        "module": "tools.page_pe", "cls": "PeInfoPage",
        "desc": "节表 / 导入导出 / 资源 / 版本 / 安全特性 / 加壳与可疑特征检测",
    },
    {
        "section": "逆向安全", "group": None,
        "key": "cert", "name": "证书与密钥", "icon": "🔐",
        "module": "tools.page_cert", "cls": "CertPage",
        "desc": "X509 / CSR / 私钥 / 公钥解析，格式互转、链校验、自签证书生成",
    },
    {
        "section": "逆向安全", "group": None,
        "key": "frida", "name": "Frida 脚本管理", "icon": "🪝",
        "module": "tools.page_frida", "cls": "FridaPage",
        "desc": "脚本模板库 + 设备/进程枚举 + 真实注入与实时输出",
    },
    {
        "section": "逆向安全", "group": None,
        "key": "sniff", "name": "编码嗅探", "icon": "🕵",
        "module": "tools.page_sniff", "cls": "SniffPage",
        "desc": "文件/字节/文本的编码判定，BOM 与结构证据交叉验证，支持目录批量",
    },

    # ==================== 其他工具 · 格式化 ====================
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_format_json", "name": "JSON格式化", "icon": "{J}",
        "module": "tools.crawler_format", "cls": "FormatJsonPage",
        "desc": "格式化 / 压缩 / 转义反转义 / 从混杂文本中提取 JSON / 节点路径 / 表达式查询",
    },
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_format_header", "name": "Header格式化", "icon": "≡",
        "module": "tools.crawler_format", "cls": "FormatHeaderPage",
        "desc": "请求头文本转 Python dict，一键生成 requests headers",
    },
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_format_cookie", "name": "Cookie格式化", "icon": ";",
        "module": "tools.crawler_format", "cls": "FormatCookiePage",
        "desc": "Cookie 字符串转 dict / JSON，自动去空白与去重",
    },
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_format_js", "name": "JS格式化", "icon": "JS",
        "module": "tools.crawler_format", "cls": "FormatJsPage",
        "desc": "JavaScript 压缩代码美化，支持缩进与引号风格",
    },
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_format_html", "name": "HTML格式化", "icon": "</>",
        "module": "tools.crawler_format", "cls": "FormatHtmlPage",
        "desc": "HTML 缩进美化，可选是否保留空行",
    },
    {
        "section": "其他工具", "group": "格式化",
        "key": "c_render_html", "name": "HTML渲染", "icon": "🌐",
        "module": "tools.crawler_format", "cls": "RenderHtmlPage",
        "desc": "内置浏览器实时预览 HTML 效果，支持源码与视图切换",
    },

    # ==================== 其他工具 · 转换工具 ====================
    {
        "section": "其他工具", "group": "转换工具",
        "key": "c_curl2requests", "name": "curl转请求", "icon": "→",
        "module": "tools.crawler_convert", "cls": "Curl2RequestsPage",
        "desc": "curl 命令转 Python / Java / Go / PHP / C++ 请求代码",
    },
    # ==================== 其他工具 · URL工具 ====================
    {
        "section": "其他工具", "group": "URL工具",
        "key": "c_url_params", "name": "url参数提取", "icon": "?",
        "module": "tools.crawler_url", "cls": "UrlParamsPage",
        "desc": "拆解 URL 的协议/域名/路径/查询参数，参数以表格呈现",
    },
    {
        "section": "其他工具", "group": "URL工具",
        "key": "c_quote_url", "name": "url编码", "icon": "%",
        "module": "tools.crawler_url", "cls": "QuoteUrlPage",
        "desc": "URL 编码，可指定 ASCII 安全字符是否一并编码",
    },
    {
        "section": "其他工具", "group": "URL工具",
        "key": "c_unquote_url", "name": "url解码", "icon": "%",
        "module": "tools.crawler_url", "cls": "UnquoteUrlPage",
        "desc": "URL 解码，自动处理 + 号与多层编码",
    },

    # ==================== 其他工具 · 文本对比 ====================
    {
        "section": "其他工具", "group": "文本对比",
        "key": "c_json_diff", "name": "JSON对比", "icon": "⇄",
        "module": "tools.crawler_compare", "cls": "JsonDiffPage",
        "desc": "逐节点比对两侧 JSON，列出差异路径与两侧取值",
    },
    {
        "section": "其他工具", "group": "文本对比",
        "key": "c_text_diff", "name": "文本对比", "icon": "⇄",
        "module": "tools.crawler_compare", "cls": "TextDiffPage",
        "desc": "逐行差异比对，新增/删除/修改分别高亮",
    },

]

# key -> 工具，方便按 key 反查（热键、跳转用）
TOOL_BY_KEY = {tool["key"]: tool for tool in TOOL_LIST}

# ---------------- 只允许开一个窗口的工具 ----------------
# 这几个工具会写 data/ 下的共享存档，开两个窗口就会互相覆盖
# （剪贴板最严重：两个窗口各记各的，后保存的那份会把另一个刚记的条目抹掉）：
#   clipboard  剪贴板历史 —— 写 clipboard.json，还常驻监听剪贴板
#   note       快捷便签   —— 写 notes.json，输入即落盘
#   bookmark   网址收藏夹 —— 写 bookmarks.json，同样输入即落盘
#   frida      Frida 脚本管理 —— 写 frida_scripts.json，覆盖写用户脚本库
#   startup    启动项管理 —— 写 startup_disabled.json，还会搬用户的启动项文件
#   contextmenu 右键菜单管理 —— 写 contextmenu_disabled.json，改 HKCR 注册表
#   skills     Skills 收藏 —— 写 skills.json，输入即落盘
# 其余工具不写共享存档，可以随便开几个。
#
# 完整主窗口内嵌了剪贴板监听，所以它本身也按单实例处理（见 main.py）。
EXCLUSIVE_TOOLS = ["clipboard", "note", "bookmark", "frida", "startup",
                   "contextmenu", "skills"]

# 单实例锁的名字前缀（app_utils.SingleInstance 会再加上 Local\ 和这一段）。
# 一把锁对应一份共享存档，名字就是工具的 key，见 cli.required_resources。
INSTANCE_PREFIX = "HillTools"

# ---------------- 命令行别名 ----------------
# 工具 key -> 别名，给 ht 命令用的短写法（ht json / ht qr）。
#
# 逐条写死、不做规则推导：别名是「用户会怎么敲」的约定，不是能从 key 算出来的
# 东西。短名（去掉 c_ 前缀的 key）本来就短的那几个不造冗余别名。
#
# 别名是**精确匹配**而不是前缀匹配，所以 ht json 不会被 jsondiff 干扰。
# 与短名、完整 key、中文名一起参与匹配，四者不能指向不同工具
# （tests/test_cli.py 里有全量冲突检查守着）。
TOOL_ALIASES = {
    "taskmgr": "task",
    "startup": "autostart",
    "port": "conn",
    "service": "svc",
    "contextmenu": "ctx",
    "c_regex": "re",
    "c_time": "ts",
    "c_crypto": "crypt",
    "c_base64img": "b64img",
    "clipboard": "clip",
    "bookmark": "bm",
    "translate": "fy",
    "screenshot": "shot",
    "skills": "skill",
    "qrcode": "qr",
    "pe": "peinfo",
    "cert": "x509",
    "c_format_json": "json",
    "c_format_header": "header",
    "c_format_cookie": "cookie",
    "c_format_js": "js",
    "c_format_html": "html",
    "c_render_html": "render",
    "c_curl2requests": "curl",
    "c_url_params": "params",
    "c_quote_url": "urlencode",
    "c_unquote_url": "urldecode",
    "c_json_diff": "jsondiff",
    "c_text_diff": "textdiff",
}
