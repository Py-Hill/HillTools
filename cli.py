# -*- coding: utf-8 -*-
"""命令行入口解析：用命令行的方式直接启动某一个工具。

平时敲的是 bin\\ht.bat 那个 shim（装进 PATH 后就是 `ht`），等价写法：

    ht                     打开完整界面
    ht json                只启动「JSON格式化」的独立窗口
    ht --tool crypto       同上，用 --tool 的写法
    ht 加解密               中文名也认
    ht --list              只列工具名，便于脚本取用
    ht --help              列出全部工具的启动命令

手写解析而不上 argparse：项目约定不引额外抽象，这里只有几个开关；而且
--help 要按中文习惯自己排版（argparse 生成的是英文格式，且中文列宽对不齐）。
"""

import os
import sys
import unicodedata

import app_config

# 各动作名。调用方按它分支，避免到处比较裸字符串。
ACTION_GUI = "gui"        # 打开完整界面
ACTION_TOOL = "tool"      # 只启动某个工具
ACTION_HELP = "help"
ACTION_LIST = "list"
ACTION_BAD = "bad"        # 参数有误，需要报错退出

HELP_FLAGS = ("-h", "--help", "-?", "/?")
LIST_FLAGS = ("-l", "--list")
TOOL_FLAGS = ("-t", "--tool")

# 退出码：参数有误给 2，工具不存在给 1，和常见 CLI 的习惯一致
EXIT_BAD_ARGS = 2
EXIT_NO_TOOL = 1


def ensure_console():
    """让打包后的 exe 也能在 cmd 里看到输出。

    PyInstaller 用 --windowed 打包出来的 exe 没有控制台，sys.stdout 是 None，
    直接 print 会抛异常、--help 也就没地方可去。这里附回调用它的那个 cmd
    的控制台（AttachConsole 的父进程模式），文字就能正常显示在原来的窗口里。
    """
    if sys.platform != "win32" or sys.stdout is not None:
        return
    import ctypes

    if not ctypes.windll.kernel32.AttachConsole(-1):   # -1 = ATTACH_PARENT_PROCESS
        return
    # 用控制台自己的代码页开文件：cmd 默认是 936，写成 utf-8 会变乱码
    codec = "cp%d" % ctypes.windll.kernel32.GetConsoleOutputCP()
    try:
        sys.stdout = open("CONOUT$", "w", encoding=codec, errors="replace")
        sys.stderr = open("CONOUT$", "w", encoding=codec, errors="replace")
    except OSError:
        pass


def program_name():
    """帮助里展示的命令前缀。

    装了 bin\\ht.bat 之后就是 ht（shim 会设这个环境变量告诉本进程）；
    打包成 exe 时用 exe 自己的名字；直接 python main.py 跑时用 "python main.py"
    —— 不用 sys.executable，那会打印出一长串解释器路径，没法看也不好复制。
    """
    if os.environ.get("HILLTOOLS_CLI"):
        return os.environ["HILLTOOLS_CLI"]
    if getattr(sys, "frozen", False):
        return os.path.basename(sys.executable)
    return "python main.py"


def say(title, text):
    """把一段话给用户看：有控制台就打印，没有就弹系统对话框。

    ht 命令的 --help / --list 由 bat 分流到真控制台，正常打印。但「工具名
    敲错」「和已开窗口冲突」这类分支是 pythonw 拉起来的，没有控制台 ——
    只 print 的话用户回车之后什么都看不到，必须弹窗。

    判据是「attach 之后 sys.stdout 仍是 None」，不加 frozen 判断：
    源码运行 + pythonw 时同样需要弹窗。
    """
    ensure_console()
    if sys.stdout is not None:
        print(text)
        return
    import ctypes
    # MB_ICONERROR | MB_TOPMOST：置顶，免得被别的窗口盖住看不见
    ctypes.windll.user32.MessageBoxW(None, text, title, 0x00040010)


def window_title(tool=None):
    """窗口标题。必须和 main.py 里 setWindowTitle 用的完全一致 ——
    单实例判重之后要靠它把已经开着的窗口找出来激活（见 bring_to_front）。
    """
    if tool is None:
        return "%s  v%s" % (app_config.APP_TITLE, app_config.APP_VERSION)
    return "%s · %s  v%s" % (tool["name"], app_config.APP_NAME,
                             app_config.APP_VERSION)


def bring_to_front(title):
    """把标题匹配的窗口激活到前台。返回是否找到。

    只找**顶层可见窗口**、且标题完全相等：标题里带了版本号，不会误撞别的程序。
    窗口可能最小化了，先还原再抢前台。
    """
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    handle = user32.FindWindowW(None, title)
    if not handle:
        return False
    SW_RESTORE = 9
    user32.ShowWindow(handle, SW_RESTORE)
    user32.SetForegroundWindow(handle)
    return True


def display_width(text):
    """按终端列宽算字符串宽度：全角字符占 2 列，其余占 1 列。

    帮助里要拿中文工具名对齐，光用 len() 会因为汉字占两列而整体歪掉。
    """
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def pad(text, width):
    """按显示宽度右侧补空格。"""
    return text + " " * max(0, width - display_width(text))


def short_key(key):
    """工具的短名：去掉 c_ 前缀。

    TOOL_LIST 里的 key 为了分组带了 c_ 前缀（c_format_json），命令行上敲起来
    太长，所以对外展示和匹配都用去掉前缀的短名；完整 key 一样能用。
    """
    return key[2:] if key.startswith("c_") else key


def parse_args(argv):
    """解析命令行，返回 {"action", "key", "error"}。

    key 只在 action 为 ACTION_TOOL 时有值，error 只在 ACTION_BAD 时有值。
    """
    if not argv:
        return {"action": ACTION_GUI, "key": None, "error": ""}

    first = argv[0]
    rest = argv[1:]

    if first in HELP_FLAGS:
        return {"action": ACTION_HELP, "key": None, "error": ""}
    if first in LIST_FLAGS:
        return {"action": ACTION_LIST, "key": None, "error": ""}

    if first in TOOL_FLAGS:
        if not rest:
            return {"action": ACTION_BAD, "key": None,
                    "error": "%s 后面要跟一个工具名" % first}
        if len(rest) > 1:
            return {"action": ACTION_BAD, "key": None,
                    "error": "%s 只接受一个工具名，多出来的是「%s」"
                             % (first, rest[1])}
        if rest[0].startswith("-"):
            return {"action": ACTION_BAD, "key": None,
                    "error": "%s 后面要跟工具名，不是「%s」" % (first, rest[0])}
        return {"action": ACTION_TOOL, "key": rest[0], "error": ""}

    if first.startswith("-"):
        return {"action": ACTION_BAD, "key": None,
                "error": "没有这个参数：%s" % first}
    if rest:
        return {"action": ACTION_BAD, "key": None,
                "error": "只接受一个工具名，多出来的是「%s」" % rest[0]}

    return {"action": ACTION_TOOL, "key": first, "error": ""}


def alias_of(key):
    """工具的别名，没有别名返回空串。"""
    return app_config.TOOL_ALIASES.get(key, "")


def required_resources(tool=None):
    """这个窗口要占住哪些共享资源（= 要拿哪几把锁）。

    一把锁对应一份共享存档：

        剪贴板历史 -> clipboard.json + clipboard_images/ + 常驻监听
        快捷便签   -> notes.json
        Frida 脚本 -> frida_scripts.json
        启动项管理 -> startup_disabled.json + 用户的启动项文件

    单工具窗口只要它自己那份；**主窗口四份全要** —— 它把四个工具的页面都
    内嵌了，用户在主窗口里编辑便签就会写 notes.json，跟 `ht note` 撞上。
    只给主窗口上 "main" 一把锁是堵不住的：名字不同，`ht clipboard` 照样
    能起来跟它抢剪贴板。

    不碰共享存档的工具返回空列表，可以随便多开。
    """
    if tool is None:
        return list(app_config.EXCLUSIVE_TOOLS)
    if tool["key"] in app_config.EXCLUSIVE_TOOLS:
        return [tool["key"]]
    return []


def exclusivity_reason(tool=None):
    """这个窗口该不该独占。返回拒绝理由，不独占则返回空串。"""
    if tool is None:
        return ("完整界面内嵌了剪贴板历史、便签、收藏夹、Frida 脚本、启动项、"
                "右键菜单、Skills 收藏与管理这些共享存档页面，"
                "会读写它们的共享存档，同时开两个会互相覆盖记录")
    if tool["key"] in app_config.EXCLUSIVE_TOOLS:
        return "「%s」会读写共享存档，同时开两个会互相覆盖" % tool["name"]
    return ""


def resolve_tool(name):
    """按名字找工具，找不到返回 None。

    四种写法都认：别名（json）、短名（format_json）、完整 key（c_format_json）、
    中文名（JSON格式化）。别名是精确匹配而不是前缀匹配 —— ht json 不会被
    jsondiff 干扰。
    """
    if not name:
        return None
    wanted = name.strip().lower()
    if not wanted:
        return None
    for tool in app_config.TOOL_LIST:
        candidates = (tool["key"].lower(), short_key(tool["key"]).lower(),
                      alias_of(tool["key"]), tool["name"].lower())
        if wanted in candidates:
            return tool
    return None


def runnable_tools():
    """能启动的工具。module 为 None 的是占位页，命令行启动没有意义。"""
    return [tool for tool in app_config.TOOL_LIST if tool["module"]]


def pending_tools():
    return [tool for tool in app_config.TOOL_LIST if not tool["module"]]


def tool_command(tool):
    """某个工具的启动命令，帮助里逐行列出。

    有别名就用别名 —— 帮助的作用就是告诉用户怎么敲最短。短名、完整 key 和
    中文名同样可用，README 里列全了。
    """
    return "%s --tool %s" % (program_name(),
                             alias_of(tool["key"]) or short_key(tool["key"]))


def help_text():
    """完整帮助。按一级分组列出每个工具各自的启动命令。"""
    program = program_name()
    ready = runnable_tools()

    lines = [
        "%s  v%s" % (app_config.APP_NAME, app_config.APP_VERSION),
        app_config.APP_SLOGAN,
        "",
        "用法：",
        "  %s                     打开完整界面" % program,
        "  %s --tool <工具名>     只启动该工具的独立窗口" % program,
        "  %s <工具名>            同上（简写）" % program,
        "  %s --list              只列出工具名，便于脚本取用" % program,
        "  %s --help              显示本帮助" % program,
        "",
        "工具名四种写法都认：别名 / 短名 / 完整 key / 中文名，大小写不敏感。",
        "例：json / format_json / c_format_json / JSON格式化 都是同一个工具。",
        "下面列出别名，括号里是同样可用的短名。",
        "",
        "会写共享存档的工具（剪贴板 / 便签 / 收藏夹 / Frida / 启动项 / 右键菜单 / Skills）",
        "只允许开一个窗口，重复启动会把已开的那个调到前台。其余工具可以随便多开。",
        "",
        "已实现的工具（共 %d 个）：" % len(ready),
    ]

    commands = [tool_command(tool) for tool in ready]
    command_width = max(display_width(text) for text in commands)
    name_width = max(display_width(tool["name"]) for tool in ready)

    def alias_column(tool):
        """别名那一列。有别名时把短名括在后面，让用户知道两种都能敲。"""
        alias = alias_of(tool["key"])
        short = short_key(tool["key"])
        if alias and alias != short:
            return "%s (%s)" % (alias, short)
        return short

    alias_width = max(display_width(alias_column(tool)) for tool in ready)

    for section in app_config.NAV_SECTIONS:
        section_tools = [t for t in ready if t["section"] == section["title"]]
        if not section_tools:
            continue
        lines.append("")
        lines.append("[%s]" % section["title"])
        for tool in section_tools:
            lines.append("  %s  %s  %s  %s" % (
                pad(tool_command(tool), command_width),
                pad(alias_column(tool), alias_width),
                pad(tool["name"], name_width),
                tool["desc"],
            ))

    pending = pending_tools()
    if pending:
        lines.append("")
        lines.append("尚未开发（占位页，不能命令行启动）：%s"
                     % "、".join(tool["name"] for tool in pending))

    return "\n".join(lines)


def list_text():
    """只输出可启动的工具名，每行一个、不带任何装饰，方便脚本里直接循环。"""
    return "\n".join(short_key(tool["key"]) for tool in runnable_tools())
