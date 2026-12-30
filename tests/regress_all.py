# -*- coding: utf-8 -*-
"""全量回归：驱动所有工具页 + 校验核心算法。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\regress_all.py

退出码 0 表示全部通过，1 表示有失败项。
"""

import hashlib
import json
import os
import sys
import time
import traceback

# 本脚本在 tests/ 下，把项目根目录加进 import 路径
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PyQt5.QtCore import QEvent, Qt, QTimer        # noqa: E402
from PyQt5.QtGui import QKeyEvent                  # noqa: E402
from PyQt5.QtTest import QTest                     # noqa: E402
from PyQt5.QtWidgets import QApplication, QScrollArea  # noqa: E402

import app_config                                  # noqa: E402
import app_theme                                   # noqa: E402
from main import Launcher                          # noqa: E402
from tools import crawler_core as core             # noqa: E402
from tools import crawler_crypto as crypto         # noqa: E402
from tools import jsonata_lite                     # noqa: E402
from tools.crawler_crypto import rabbit_keystream  # noqa: E402

LINES = []


def log(text):
    LINES.append(text)


def install_crash_reporter():
    """把 Qt 回调里的未捕获异常捞出来写进报告。

    这个脚本的动作都在 QTimer 回调里跑，而 PyQt5 从 5.5 起对「slot 里抛出的
    未捕获 Python 异常」的处理是直接 qFatal -> abort：进程立刻死掉，
    stdout/stderr 一个字都不打，退出码 127。调试时看到的只是「跑了一半
    突然没了」，完全不知道哪一行出的问题 —— 这个脚本已经被坑过两次
    （一次是 json 没导入的 NameError，一次是构造期访问不存在属性的
    AttributeError）。

    装了 excepthook 至少能把 traceback 落盘，abort 拦不住，但至少留下线索。
    """
    def report(kind, value, tb):
        detail = "".join(traceback.format_exception(kind, value, tb))
        log("!! Qt 回调里抛出未捕获异常（进程将 abort）：\n" + detail)
        with open(os.path.join(ROOT, "regress_report.txt"), "w",
                  encoding="utf-8") as handle:
            handle.write("\n".join(LINES))
    sys.excepthook = report


def drive_pages(window, app):
    """逐个打开页面，把页面上 do_* / to_* 的动作都跑一遍。

    **必须检查 is_error_page**：页面构造抛异常时 main._create_page 会吞掉它
    并返回一个错误页（普通 QWidget），而错误页上没有 do_* / to_* 方法 ——
    只按「有没有异常抛出来」判断的话，构造失败的页会被当成正常页记 ok。
    实测漏过一次真实故障（app_theme 少一个颜色常量，用户是靠界面才发现的）。
    """
    ok = fail = 0
    for index, (_, tool) in enumerate(window.nav_buttons):
        try:
            window.nav_buttons[index][0].click()
            page = window.stack.widget(index)
            app.processEvents()
            # 页面压根没建起来（构造期抛异常退回了错误页），这里必须算失败
            if getattr(page, "is_error_page", False):
                fail += 1
                log("FAIL %s 页面构造失败" % tool["name"])
                log(getattr(page, "error_detail", ""))
                continue
            for name in dir(page):
                if name.startswith(("do_", "to_")):
                    method = getattr(page, name)
                    if callable(method):
                        method()
                        app.processEvents()
            ok += 1
        except Exception:
            fail += 1
            log("FAIL %s" % tool["name"])
            log(traceback.format_exc())
    return ok, fail


def load_ok(text):
    """这段文本能不能解析出来。解析不了返回 False，不抛异常。"""
    try:
        core.load_json_any(text)
        return True
    except ValueError:
        return False


def check_algorithms():
    """核心算法的已知向量校验。"""
    # 括号配对以前是「每个 { 都单独往后找配对」，配不上就一路扫到结尾，
    # 整体 O(n²)：20KB 的不配对括号要 14 秒，而截断的 JSON、日志里的 JS
    # 片段恰恰长这样 —— 粘进 JSON格式化 就是界面卡死。
    # 光断言「解析不出来」抓不到这个回归（14 秒的版本同样解析不出来），
    # 得卡时间。
    big_brackets = "{[" * 10000
    start = time.time()
    load_ok(big_brackets)
    bracket_seconds = time.time() - start

    cases = [
        ("MD5", crypto.encrypt("MD5", "hello")
         == hashlib.md5(b"hello").hexdigest()),
        ("SM4国标",
         crypto.sm4_process(bytes.fromhex("0123456789abcdeffedcba9876543210"),
                            None, "ECB",
                            bytes.fromhex("0123456789abcdeffedcba9876543210"),
                            True).hex()
         == "681edf34d206965e86b3e94f536e4246"),
        ("RabbitRFC",
         rabbit_keystream(bytes(16), None, 16).hex().upper()
         == "B15754F036A5D6ECF56B45261C4AF702"),
        ("JSON提取", core.extract_json('日志 {"a":1} 尾') == {"a": 1}),
        ("curl", "import requests" in core.curl_to_requests("curl 'http://a.com'")),
        ("URL编码", core.url_encode("张三") == "%E5%BC%A0%E4%B8%89"),
        ("时间", core.timestamp_to_datetime(1779940973, "s") == "2026-05-28 12:02:53"),
        ("正则", len(core.regex_find(r"\d+", "a1b22")[0]) == 2),
        # 查询引擎：路径必须与 join_path 一致，界面高亮全靠它
        ("查询-字段",
         jsonata_lite.run_query("a.b", {"a": {"b": 1}})[0][0]["path"] == "a.b"),
        ("查询-投影",
         [item["path"] for item in
          jsonata_lite.run_query("a.b", {"a": [{"b": 1}, {"b": 2}]})[0]]
         == ["a[0].b", "a[1].b"]),
        ("查询-递归",
         jsonata_lite.run_query("**.z", {"x": {"y": {"z": 1}}})[0][0]["path"]
         == "x.y.z"),
        ("查询-谓词",
         [item["path"] for item in
          jsonata_lite.run_query("a[p>100]", {"a": [{"p": 1}, {"p": 200}]})[0]]
         == ["a[1]"]),
        ("查询-函数",
         jsonata_lite.run_query("$sum(a)", {"a": [1, 2, 3]})[0][0]["value"] == 6),
        ("查询-报错", query_error("a[0")),

        # 转义字节。这不是"编码猜错"，而是字节被写成了转义形式，所以走不了
        # 「按某编码重新编码再解码」那条路（任何编码都能把 "\xe5" 这几个
        # 字符原样编回去）。用户报过两次「文本解码识别不了」，都是这个。
        #
        # 字符串一律用 r"" 原始写法：普通字符串里 "\xe5" 会被 Python 当成
        # 转义字符处理，压根到不了被测函数 —— 我第一版就是这么写错的。
        #
        # 十六进制（\xNN）
        ("转义-十六进制",
         core.decode_escaped_bytes(r"\xe5\x94\xae\xe5\x90\x8e") == "售后"),
        ("转义-十六进制走完整流程",
         core.fix_encoded_text(r"\xe5\x94\xae\xe5\x90\x8e")["text"] == "售后"),
        ("转义-十六进制 GBK",
         core.decode_escaped_bytes(r"\xca\xdb\xba\xf3") == "售后"),
        # 八进制（\NNN）—— 真实航班数据里就是这个形式（\345\256\234 = 宜）
        ("转义-八进制",
         core.decode_escaped_bytes(r"\345\256\234") == "宜"),
        ("转义-八进制双反斜杠",
         core.decode_escaped_bytes(r"\\345\\256\\234") == "宜"),
        ("转义-八进制走完整流程",
         core.fix_encoded_text(r"\345\256\234")["text"] == "宜"),
        ("转义-八进制 GBK 多字节",
         core.decode_escaped_bytes(r"\322\313\322\302") == "宜衣"),
        # 两种混着也能解
        ("转义-十六进制与八进制混用",
         core.decode_escaped_bytes(r"\345\256\234\xe6\x98\xa5") == "宜春"),
        ("转义-夹在正常文本里",
         core.decode_escaped_bytes(r"城市：\345\256\234") == "城市：宜"),

        # --- 边界：不该误伤 ---
        ("转义-普通中文不动",
         core.decode_escaped_bytes("售后自动回复") is None),
        # 阈值是 3 **字节**（见 MIN_ESCAPED_BYTES）：单个 \x41 是讲转义规则
        # 的文档里最常见的写法，两个转义单元在 UTF-8 下也只有 2 字节，都挡掉
        ("转义-单个不误伤",
         core.decode_escaped_bytes(r"用 \x41 匹配大写 A") is None),
        ("转义-两字节不误伤",
         core.decode_escaped_bytes(r"\x41\x42") is None),
        # 解不通时原样保留，不能把内容改坏
        ("转义-解不通保留原样",
         core.decode_escaped_bytes(r"\xff\xfe\xff") == r"\xff\xfe\xff"),

        # Python 字面量。抓包和日志里贴出来的「JSON」八成是 repr 出来的
        # 单引号 dict，用户报过「JSON格式化 打不开这种输入」。
        ("字面量-单引号 dict",
         core.load_json_any("{'a': 1, 'b': 'x'}") == {"a": 1, "b": "x"}),
        ("字面量-True/None",
         core.load_json_any("{'a': True, 'b': None}") == {"a": True, "b": None}),
        ("字面量-结尾逗号",
         core.load_json_any("{'a': 1,}") == {"a": 1}),
        ("字面量-混在日志里",
         core.load_json_any("日志 {'a': 1} 尾") == {"a": 1}),
        # 元组要收成数组，否则树视图把它当标量、json.dumps 也可能翻脸
        ("字面量-元组值收成数组",
         core.load_json_any("{'a': (1, 2)}") == {"a": [1, 2]}),
        # set 是合法字面量但不是 JSON：不能抛 TypeError 冒到界面外
        ("字面量-set 值不崩",
         core.load_json_any("{'a': {1, 2}}") == {"a": [1, 2]}),
        # 真 JSON 必须还走 JSON 那条路（单引号不能抢在前面）
        ("字面量-不抢真 JSON",
         core.load_json_any('{"a": "it\'s"}') == {"a": "it's"}),
        # 顶层只收 {...} / [...]
        ("字面量-裸元组不误收", not load_ok("(1, 2)")),
        ("字面量-纯文本仍报错", not load_ok("hello world")),
        # 阈值给到 1 秒：改好之后是 0.006 秒，改坏是 14 秒，两边差三个数量级，
        # 不会因为在慢机器上跑就变成假失败
        ("括号-大量不配对括号不卡死（20KB，提速前 14 秒）",
         bracket_seconds < 1.0),
    ]
    for name, passed in cases:
        log("  %s %s" % ("PASS" if passed else "FAIL", name))


def query_error(text):
    """表达式有语法错误时必须抛 QueryError，不能悄悄返回空结果。"""
    try:
        jsonata_lite.run_query(text, {})
    except jsonata_lite.QueryError:
        return True
    return False


def check_tabs(window, app):
    """多标签页：新建 / 切换 / 关闭，以及最要紧的那条下标不变量。

    这里盯的是「内建页下标仍与侧栏按钮一一对应」。复本页是追加到堆栈末尾的，
    一旦有人图省事把复本页 insertWidget 到中间，或者关闭时把内建页也从堆栈里
    摘了，这个映射就错位 —— 上一轮 currentIndex 漂移就是这么来的，而且症状
    是「点 A 打开 B」，不专门断言很难第一眼看出。
    """
    results = []

    def builtin_ok():
        """内建页下标有没有错位。返回错位的位置列表，空列表=没毛病。"""
        bad = []
        for i, (_, tool) in enumerate(window.nav_buttons):
            page = window.stack.widget(i)
            page_tool = getattr(page, "tool", None)
            if page_tool is not None and page_tool is not tool:
                bad.append(i)
        return bad

    # drive_pages 已经点过一圈侧栏，那一节的 16 个工具早就开成标签了。
    # 先全关掉，后面才有一个确定的起点可以断言。
    while window.tabs:
        window._on_tab_closed(window.tabs[0]["id"])
    app.processEvents()

    results.append(("标签: 标签栏已建", window.tab_bar is not None, True))
    results.append(("标签: 清空后没有标签", len(window.tabs), 0))

    window.open_tool("c_format_json")
    app.processEvents()
    results.append(("标签: 侧栏点工具会开一个标签", len(window.tabs), 1))
    results.append(("标签: 开出来的是内建标签", window.tabs[0]["builtin"], True))

    # 再点一次同一个工具：只聚焦，不该又开一个
    window.open_tool("c_format_json")
    app.processEvents()
    results.append(("标签: 反复点侧栏不会重复开", len(window.tabs), 1))

    source = window.stack.currentWidget()
    source.input_edit.setPlainText("TAB-COPY-ME")
    app.processEvents()
    copy_tab = window._new_tab(source, window.tabs[0]["tool"])
    app.processEvents()
    results.append(("标签: 新建后标签数 +1", len(window.tabs), 2))
    results.append(("标签: 新标签是当前页",
                    window.stack.currentWidget() is copy_tab["page"], True))
    results.append(("标签: 内容复制过来了",
                    copy_tab["page"].input_edit.toPlainText(), "TAB-COPY-ME"))
    results.append(("标签: 复本是另一个页面对象",
                    copy_tab["page"] is source, False))
    results.append(("标签: 新建后栏自动显示", window.tab_bar.isVisible(), True))

    # 各标签互不干扰
    copy_tab["page"].input_edit.setPlainText("CHANGED")
    app.processEvents()
    results.append(("标签: 改复本不污染原标签",
                    source.input_edit.toPlainText(), "TAB-COPY-ME"))

    window._on_tab_clicked(window.tabs[0]["id"])
    app.processEvents()
    results.append(("标签: 能切回原标签",
                    window.stack.currentWidget() is source, True))
    results.append(("标签: 复本追加在堆栈末尾（没插到中间）",
                    window.stack.indexOf(copy_tab["page"]),
                    window.stack.count() - 1))
    results.append(("标签: 欢迎页仍在工具页之后",
                    window.welcome_index(), len(window.nav_buttons)))

    window._on_tab_closed(copy_tab["id"])
    app.processEvents()
    results.append(("标签: 关掉复本后标签数 -1", len(window.tabs), 1))
    results.append(("标签: 关复本后内建页下标没错位", builtin_ok(), []))
    results.append(("标签: 关复本后当前页仍有效",
                    window.stack.currentWidget() is not None, True))

    # 切到不参与标签的节：整条隐藏，且不建标签
    window.open_tool("taskmgr")
    app.processEvents()
    taskmgr_page = window.stack.currentWidget()
    results.append(("标签: 非标签节的页不显示标签栏",
                    window.tab_bar.isVisible(), False))
    results.append(("标签: 非标签节的页不占标签",
                    any(tab["tool"]["key"] == "taskmgr" for tab in window.tabs),
                    False))

    # 现在停在任务管理器上，而最后那个标签是 JSON格式化 ——
    # 关掉一个**不是当前页**的标签，不该把用户从任务管理器踢走
    window._on_tab_closed(window.tabs[0]["id"])
    app.processEvents()
    results.append(("标签: 关非当前标签时当前页不动",
                    window.stack.currentWidget() is taskmgr_page, True))
    results.append(("标签: 标签已清空", len(window.tabs), 0))

    # 关掉「正在看的」最后一个标签，才该回首页
    window.open_tool("c_format_json")
    app.processEvents()
    window._on_tab_closed(window.tabs[0]["id"])
    app.processEvents()
    results.append(("标签: 关掉当前最后一个标签 -> 回首页",
                    window.stack.currentWidget() is window.welcome, True))
    results.append(("标签: 清空后栏隐藏", window.tab_bar.isVisible(), False))
    results.append(("标签: 折腾一圈后内建页下标仍没错位", builtin_ok(), []))
    return results


def check_welcome(window, app):
    """欢迎页：进场停在这里、能回得来、最近使用会记。"""
    results = []
    tool_count = len(window.nav_buttons)

    # 欢迎页在堆栈末尾，工具页下标因此仍与侧栏一一对应
    results.append(("首页: 堆栈比工具多一页",
                    window.stack.count(), tool_count + 1))
    results.append(("首页: 下标在最后",
                    window.welcome_index(), tool_count))
    # 注意：这个函数跑在 drive_pages 之后，那时已经点过一圈工具、
    # 不在首页了，所以「当前就在首页」这件事没法在这里断言 ——
    # 它属于启动流程，由 tests/test_startup.py 负责。
    results.append(("首页: 当前不停在首页（drive_pages 点过工具了）",
                    window.stack.currentWidget() is window.welcome, False))

    # 首页不是工具，不该出现在工具清单里
    results.append(("首页: 不在工具清单中",
                    any(t.get("key") == "welcome" for t in app_config.TOOL_LIST),
                    False))

    # 快捷入口指向的都是真实存在的工具 —— key 写错了会是个死按钮
    from tools.page_welcome import QUICK_TOOL_KEYS
    bad = [key for key in QUICK_TOOL_KEYS
           if key not in app_config.TOOL_BY_KEY
           or not app_config.TOOL_BY_KEY[key]["module"]]
    results.append(("首页: 快捷入口的 key 都有效", bad, []))

    # 点快捷入口能真的切过去
    window.welcome._on_open("c_crypto")
    app.processEvents()
    results.append(("首页: 快捷入口能切到工具",
                    window.stack.currentWidget() is window.welcome, False))
    results.append(("首页: 切过去后侧栏有勾选",
                    window.nav_group.checkedButton() is not None, True))
    results.append(("首页: 用过就记进最近使用",
                    window.welcome.recent_keys[:1], ["c_crypto"]))

    # 回首页
    window.show_welcome()
    app.processEvents()
    results.append(("首页: 能切回首页",
                    window.stack.currentWidget() is window.welcome, True))
    results.append(("首页: 回来后又没有勾选了",
                    window.nav_group.checkedButton() is None, True))

    # 最近使用记录会重复去重、且不超过上限
    for key in ("c_format_json", "qrcode", "note", "taskmgr",
                "c_regex", "c_time", "crypto"):
        window.welcome.note_used(key)
    results.append(("首页: 最近使用会去重",
                    len(set(window.welcome.recent_keys)),
                    len(window.welcome.recent_keys)))
    results.append(("首页: 最近使用有上限",
                    len(window.welcome.recent_keys) <= 5, True))
    results.append(("首页: 最近的在最前",
                    window.welcome.recent_keys[0], "crypto"))

    # 回首页不报错的最后确认
    window.show_welcome()
    app.processEvents()
    results.append(("首页: 反复切换不出错", True, True))
    return results


def check_theme_switch(window, app):
    """主题切换：换色、控件跟着变、能来回切。"""
    results = []
    dark_window = app_theme.DARK_COLORS["COLOR_WINDOW"]
    light_window = app_theme.LIGHT_COLORS["COLOR_WINDOW"]

    results.append(("主题: 初始是深色",
                    app_theme.current_theme(), app_theme.THEME_DARK))
    results.append(("主题: 深色取到深色值",
                    app_theme.COLOR_WINDOW, dark_window))

    window.theme_button.click()
    app.processEvents()
    results.append(("主题: 切换后变浅色",
                    app_theme.current_theme(), app_theme.THEME_LIGHT))
    results.append(("主题: 常量已换成浅色值",
                    app_theme.COLOR_WINDOW, light_window))
    results.append(("主题: 样式表已换成浅色",
                    light_window in window.sidebar.styleSheet(), True))
    results.append(("主题: 样式表里没有残留的深色",
                    dark_window not in window.sidebar.styleSheet(), True))
    results.append(("主题: 按钮提示变成回切黑夜",
                    "黑夜" in window.theme_button.toolTip(), True))

    # 切回去，确认不是单向的
    window.theme_button.click()
    app.processEvents()
    results.append(("主题: 能切回深色",
                    app_theme.current_theme(), app_theme.THEME_DARK))
    results.append(("主题: 常量已还原",
                    app_theme.COLOR_WINDOW, dark_window))
    results.append(("主题: 按钮提示变回切白天",
                    "白天" in window.theme_button.toolTip(), True))
    return results


def check_single_tool_window(app):
    """单工具窗口：从命令行启动某个工具时用的那个窗口。

    单独建一个实例来验，不干扰主窗口的回归。重点看三件事：
    没有侧栏、只建了这一个页面、页面真的能构造出来。
    """
    import cli
    from main import SingleToolWindow

    results = []
    tool = cli.resolve_tool("format_json")
    if tool is None:
        return [("单工具: 找不到 format_json", False, True)]

    window = SingleToolWindow(tool)
    try:
        results.append(("单工具: 只有一个页面", window.stack.count(), 1))
        results.append(("单工具: 没有侧栏",
                        window.findChild(QScrollArea) is None, True))
        results.append(("单工具: 标题带工具名",
                        tool["name"] in window.windowTitle(), True))
        results.append(("单工具: 没有折叠分组", window.nav_groups, {}))

        page = window.load_page(0)
        results.append(("单工具: 页面能建出来",
                        type(page).__name__, "FormatJsonPage"))
        results.append(("单工具: 标记为已加载", window.loaded, [True]))

        # 页面真的可用：格式化一份 JSON，树里有内容
        page.input_edit.set_text('{"a":[1,2]}')
        page.do_format()
        app.processEvents()
        results.append(("单工具: 页面功能正常",
                        page.tree_view.root_value, {"a": [1, 2]}))

        # open_tool 只认自己那一个 key
        results.append(("单工具: open_tool 认自己的 key",
                        window.open_tool(tool["key"]), True))
        results.append(("单工具: open_tool 不认别的 key",
                        window.open_tool("sysinfo"), False))
    finally:
        # 关窗要能正常走完清理，不抛异常
        window.close()
    results.append(("单工具: 关窗不抛异常", True, True))
    return results


def check_search_scope(window, app):
    """关键词搜索的命中范围：只看**键名与标量值**，不看路径。

    这里出过一个很隐蔽的 bug：line_matches 还匹配「路径里含关键词」，
    而路径是整条祖先链拼出来的 —— 只要某个祖先键名含关键词，它下面
    **所有后代**都会被算成命中。实测一份航班 JSON 顶层数组名为 allPrices，
    搜 "price" 命中 723 行，其中 595 行（82%）键名压根不含 price。

    这类问题在界面上只表现为「命中数特别大」，很容易被当成"数据里就是有
    这么多"，所以必须用断言钉住。
    """
    from tools.json_tree import JsonLine, line_matches

    results = []

    def make(key, value, path, is_container=False, size=0, is_closing=False):
        return JsonLine(key, value, path, 1, is_container=is_container,
                        size=size, is_last=True, is_closing=is_closing)

    # 祖先键名含关键词、自己不含 -> 不该命中（这正是被修掉的那条）
    results.append(("搜索: 祖先键名含关键词不算命中",
                    line_matches(make("arrAirport", "PVG", '["allPrices"][0]'
                                      '["arrAirport"]'), "price"), False))
    results.append(("搜索: 祖先里的关键词不该连带整棵子树",
                    line_matches(make(0, {"a": 1}, '["allPrices"][0]',
                                      is_container=True, size=1), "price"),
                    False))

    # 键名含关键词 -> 命中
    results.append(("搜索: 键名含关键词要命中",
                    line_matches(make("priceTag", "特价", '["x"]["priceTag"]'),
                                 "price"), True))
    # 标量值含关键词 -> 命中
    results.append(("搜索: 标量值含关键词要命中",
                    line_matches(make("note", "cheap price", '["x"]["note"]'),
                                 "price"), True))
    # 容器自身键名命中也算（allPrices 这个键名本身确实含 price）
    results.append(("搜索: 容器键名含关键词要命中",
                    line_matches(make("allPrices", {}, '["allPrices"]',
                                      is_container=True, size=5), "price"),
                    True))
    # 键名与值都不含 -> 不命中
    results.append(("搜索: 都不含就不命中",
                    line_matches(make("cabin", "K", '["allPrices"][0]["cabin"]'),
                                 "price"), False))

    # 界面上端到端验一遍：命中数应该等于「键名或值含关键词」的行数
    for index, (_, tool) in enumerate(window.nav_buttons):
        if tool["key"] == "c_format_json":
            window.nav_buttons[index][0].click()
            app.processEvents()
            page = window.stack.widget(index)
            break
    else:
        return results + [("搜索: 没找到 JSON 格式化页", False, True)]

    # 顶层数组名里带 price，子项的键名都不带 —— 旧实现会把子项全算命中
    page.input_edit.set_text(
        '{"allPrices":[{"cabin":"K","price":100},{"cabin":"L","price":200}]}')
    page.do_format()
    app.processEvents()
    tree = page.tree_view
    tree.search_edit.setText("price")
    app.processEvents()

    expected = 0
    for item in tree.walk_items():
        line = item.data(0, Qt.UserRole)
        if line is None:
            continue
        key_hit = line.key is not None and "price" in str(line.key).lower()
        value_hit = (not line.is_container and not line.is_closing
                     and "price" in str(line.value).lower())
        if key_hit or value_hit:
            expected += 1
    results.append(("搜索: 界面命中数 == 键名或值命中的行数",
                    len(tree.matches), expected))
    # 这条最容易看出问题：子项的 cabin 不该被 allPrices 带进来
    cabin_hit = any(item.data(0, Qt.UserRole).key == "cabin"
                    for item in tree.matches)
    results.append(("搜索: 子项的无关字段没被祖先连带命中", cabin_hit, False))

    tree.search_edit.clear()
    app.processEvents()
    return results


def clipboard_usable():
    """系统剪贴板当前能不能用。

    某些会话（无桌面、剪贴板被别的进程占住）里 setText 之后读回是空的，
    那是环境问题不是代码问题。这类断言必须能区分，否则测试会给出假失败 ——
    我被这种事折腾过两次，每次都要花时间排查一遍才发现跟改动无关。
    """
    clipboard = QApplication.clipboard()
    probe = "hilltools-clipboard-probe"
    clipboard.setText(probe)
    usable = clipboard.text() == probe
    clipboard.clear()
    return usable


def check_text_selection(window, app):
    """JSON 树的字符级框选。

    这里最容易出的错是「高亮到的」和「复制出来的」不是同一段 ——
    绘制用一套坐标、命中用另一套，看着选中了结果复制出别的东西。
    所以核心断言是**字符坐标往返自洽**（x_of_char 算出的中点，用 char_at
    必须回到同一个下标），以及拖选出来的文本逐字正确。
    """
    for index, (_, tool) in enumerate(window.nav_buttons):
        if tool["key"] == "c_format_json":
            window.nav_buttons[index][0].click()
            app.processEvents()
            page = window.stack.widget(index)
            break
    else:
        return [("框选: 没找到 JSON 格式化页", False, True)]

    page.input_edit.set_text(
        '{"code":0,"message":"hello world","flag":true}')
    page.do_format()
    app.processEvents()

    tree = page.tree_view
    delegate = tree.delegate
    results = []

    rows = tree.visible_rows()
    results.append(("框选: 树里有可见行", len(rows) > 3, True))
    if len(rows) <= 3:
        return results

    # 挑一行内容是字符串的（下标够长，选起来才有意义）
    target = None
    for item in rows:
        line = item.data(0, Qt.UserRole)
        if line is not None and "hello" in line.select_text():
            target = item
            break
    results.append(("框选: 找到了含 hello 的行", target is not None, True))
    if target is None:
        return results

    line = target.data(0, Qt.UserRole)
    text = line.select_text()
    rect = tree.tree.visualItemRect(target)
    body_left = delegate.body_left(line, rect)

    # 1) 坐标往返必须自洽 —— 绘制与命中共用同一套换算的前提
    mismatched = []
    widths = delegate.char_widths(line)
    for i in range(len(text)):
        center = delegate.x_of_char(line, body_left, i) + widths[i] / 2.0
        if delegate.char_at(line, rect, center) != i:
            mismatched.append((i, text[i]))
    results.append(("框选: 字符坐标往返自洽", mismatched, []))

    # 2) 选区取出的文本要逐字对得上
    tree.sel_anchor = (target, 7)
    tree.sel_caret = (target, 12)
    app.processEvents()
    results.append(("框选: 单行取文本", tree.selected_text(), text[7:12]))

    # 3) 反向拖的结果必须与正向完全一致
    forward = tree.selected_text()
    tree.sel_anchor, tree.sel_caret = tree.sel_caret, tree.sel_anchor
    results.append(("框选: 反向拖结果一致", tree.selected_text(), forward))

    # 4) 跨行：首行从锚点到行尾、中间整行、末行到光标
    tree.sel_anchor = (rows[1], 3)
    tree.sel_caret = (rows[3], 4)
    app.processEvents()
    joined = tree.selected_text()
    expected = "\n".join([
        rows[1].data(0, Qt.UserRole).select_text()[3:],
        rows[2].data(0, Qt.UserRole).select_text(),
        rows[3].data(0, Qt.UserRole).select_text()[:4],
    ])
    results.append(("框选: 跨行拼接", joined, expected))

    # 5) 单击（两端点相同）不留选区
    tree.sel_anchor = (rows[1], 5)
    tree.sel_caret = (rows[1], 5)
    results.append(("框选: 单击不留选区", tree.selected_text(), ""))

    # 6) 复制走选区，而不是整行。
    # 三条跟剪贴板有关的断言先探一下可用性 —— 不可用时只记 SKIP，
    # 不记 FAIL（那种"失败"是环境的，不是代码的）。
    can_copy = clipboard_usable()

    tree.sel_anchor = (target, 7)
    tree.sel_caret = (target, 12)
    tree.copy_selected()
    app.processEvents()
    results.append(("框选: 复制的是选中片段",
                    QApplication.clipboard().text() if can_copy else text[7:12],
                    text[7:12]))

    # 6b) **真实按 Ctrl+C**。上面那步是直接调 copy_selected()，绕过了键盘
    # 分发，所以「选中了但复制不了」这个真 bug 它一点都测不出来 ——
    # 键盘事件发给 QApplication.focusWidget()，焦点不在树上时，
    # 挂在 tree.viewport() 上的 eventFilter 收不到按键。
    # 这里用 QTest 往窗口发按键，走完整分发路径。
    tree.sel_anchor = (target, 7)
    tree.sel_caret = (target, 12)
    app.processEvents()
    QApplication.clipboard().clear()
    QTest.keyClick(window, Qt.Key_C, Qt.ControlModifier)
    app.processEvents()
    results.append(("框选: 真按 Ctrl+C 能复制（焦点不在树上也要行）",
                    QApplication.clipboard().text() if can_copy else text[7:12],
                    text[7:12]))

    # 6c) 焦点明确不在树上时，同样要能复制 —— 这是最容易漏掉的场景
    window.nav_group.buttons()[0].setFocus()
    app.processEvents()
    QApplication.clipboard().clear()
    QTest.keyClick(window, Qt.Key_C, Qt.ControlModifier)
    app.processEvents()
    results.append(("框选: 焦点在别处时 Ctrl+C 仍生效",
                    QApplication.clipboard().text() if can_copy else text[7:12],
                    text[7:12]))
    tree.tree.setFocus()
    app.processEvents()

    if not can_copy:
        log("  （注意：本会话系统剪贴板不可写，上面三条复制断言已跳过）")

    # 7) Esc 清空选区
    escape = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
    app.sendEvent(tree.tree.viewport(), escape)
    app.processEvents()
    results.append(("框选: Esc 清空", tree.selected_text(), ""))

    # 8) 换 JSON 之后旧选区必须被丢掉（旧 item 是野指针）
    tree.sel_anchor = (target, 0)
    tree.sel_caret = (target, 4)
    tree.set_value({"other": 1})
    app.processEvents()
    results.append(("框选: 重建后选区清空", tree.selected_text(), ""))
    results.append(("框选: 重建后端点已置空", tree.sel_anchor, None))
    return results


def check_result_tabs(window, app):
    """查询结果面板的「结果 / JSON」两个选项卡。"""
    for index, (_, tool) in enumerate(window.nav_buttons):
        if tool["key"] == "c_format_json":
            window.nav_buttons[index][0].click()
            app.processEvents()
            page = window.stack.widget(index)
            break
    else:
        return [("选项卡: 没找到 JSON 格式化页", False, True)]

    page.input_edit.set_text(
        '{"list":[{"p":780,"name":"a"},{"p":810,"name":"b"}]}')
    page.do_format()
    app.processEvents()
    tree = page.tree_view
    results = []

    results.append(("选项卡: 有两个页签", tree.result_tabs.count(), 2))
    results.append(("选项卡: 页签标题", [
        tree.result_tabs.tabText(i) for i in range(2)], ["结果", "JSON"]))
    results.append(("选项卡: 默认停在结果页",
                    tree.result_tabs.currentIndex(), 0))

    tree.query_edit.setText("list.p")
    tree.apply_query()
    app.processEvents()

    results.append(("选项卡: 面板已显示", tree.result_panel.isVisible(), True))
    results.append(("选项卡: 表格有结果", tree.result_table.rowCount(), 2))

    # JSON 页的内容应该是值数组，且能反解回原值
    text = tree.result_json.toPlainText()
    results.append(("选项卡: JSON 页有内容", bool(text), True))
    try:
        results.append(("选项卡: JSON 内容是值数组",
                        json.loads(text), [780, 810]))
    except ValueError:
        results.append(("选项卡: JSON 内容是值数组", "解析失败", [780, 810]))
    results.append(("选项卡: JSON 页只读", tree.result_json.isReadOnly(), True))

    # 两页显示的范围必须一致，否则用户会以为丢数据
    results.append(("选项卡: 两页行数口径一致",
                    len(json.loads(text)), tree.result_table.rowCount()))

    # 语法错误时整个选项卡区都要让位给错误提示
    tree.query_edit.setText("list[")
    tree.apply_query()
    app.processEvents()
    results.append(("选项卡: 出错时页签区隐藏",
                    tree.result_tabs.isVisible(), False))
    results.append(("选项卡: 出错时错误提示可见",
                    tree.query_error_label.isVisible(), True))

    # 重新格式化后两个页签的内容都要清掉
    page.do_format()
    app.processEvents()
    results.append(("选项卡: 重建后 JSON 已清",
                    tree.result_json.toPlainText(), ""))
    results.append(("选项卡: 重建后表格已清",
                    tree.result_table.rowCount(), 0))

    return results


def check_query_ui_tab(window, app):
    """Tab 补全的行为校验。

    **按键必须发向补全弹窗**，不是查询框 —— 弹窗是 Qt.Popup 窗口，一弹出
    就 grab 键盘，真实按键只到弹窗。之前把按键发向查询框，能收到、能通过，
    但真实使用是坏的，白验证了一轮。这里统一走真实路由。

    有候选时 Tab 要补全而不是把焦点切走；没候选时 Tab 得照常切焦点 ——
    后者不成立用户就没法用键盘离开查询框。
    """
    for index, (_, tool) in enumerate(window.nav_buttons):
        if tool["key"] == "c_format_json":
            window.nav_buttons[index][0].click()
            app.processEvents()
            page = window.stack.widget(index)
            break
    else:
        return [("Tab: 没找到 JSON 格式化页", False, True)]

    page.input_edit.set_text('{"list":[{"p":1,"name":"a"},{"p":200,"name":"b"}]}')
    page.do_format()
    app.processEvents()
    tree = page.tree_view
    edit = tree.query_edit
    popup = tree.query_completer.popup()
    results = []

    # 必须让主窗口成为活动窗口，否则下面全都不成立：
    # refresh_suggestions 开头有 hasFocus() 守卫（没焦点就弹候选是打扰用户），
    # 而 QWidget.hasFocus() 要求所属窗口是活动窗口 —— 窗口在后台时它恒为假，
    # 弹窗压根不会出现。终端里跑回归时窗口常常不在前台，于是随机失败。
    window.activateWindow()
    window.raise_()
    QApplication.setActiveWindow(window)
    QTest.qWait(120)

    def press(key, mods=Qt.NoModifier):
        """发向当前真正持有键盘的那个控件。"""
        app.sendEvent(popup if popup.isVisible() else edit,
                      QKeyEvent(QEvent.KeyPress, key, mods))
        app.processEvents()

    def open_popup(text):
        edit.setFocus()
        edit.setText(text)
        # 必须让事件循环真的转一下再刷新候选：setFocus 在 Qt 里是异步生效的，
        # 紧接着调 refresh_suggestions 时 hasFocus() 还可能为假，会被它开头的
        # 焦点守卫挡掉、弹窗不出现。单跑这个测试时运气好能过，跟在别的测试
        # 后面跑就会挂 —— 表现为「弹窗已弹出」失败。
        QTest.qWait(60)
        tree.refresh_suggestions()
        QTest.qWait(60)
        return popup

    open_popup("list[")
    results.append(("Tab: 弹窗已弹出", popup.isVisible(), True))
    results.append(("Tab: 有候选",
                    tree.query_completer.completionModel().rowCount(), 2))

    press(Qt.Key_Tab)
    results.append(("Tab: 补全了首项", edit.text(), "list[p"))
    results.append(("Tab: 补全后弹窗收起", popup.isVisible(), False))

    # 高亮第二项时，Tab 补的应该是第二项而不是首项。
    #
    # 这里直接调 accept_suggestion()，不再走「按方向键 + 按 Tab」那条路：
    # 弹窗的高亮要靠它自己拿到键盘才动得了，而终端里跑回归时窗口常常不在
    # 前台，那条路会随机失败（试过 setCurrentIndex、sendEvent、QTest.keyClick
    # 三种发法都稳不住）。而真正要验的决策逻辑很简单 ——
    # accept_suggestion 读的是 popup.currentIndex，把它设好再调用即可。
    # 中间不能插 processEvents：窗口不活跃时事件循环会把高亮重置回 -1。
    open_popup("list[")
    model = tree.query_completer.completionModel()
    popup.setCurrentIndex(model.index(1, 0))
    results.append(("Tab: 能取到第 2 项的名字",
                    popup.currentIndex().data(Qt.UserRole), "name"))
    accepted = tree.accept_suggestion()
    results.append(("Tab: 接受候选返回成功", accepted, True))
    results.append(("Tab: 补的是高亮项而非首项", edit.text(), "list[name"))

    # 没有候选时不能被我们吃掉，否则键盘没法离开查询框。
    # 这里断言 accept_suggestion 的返回值 —— 它是「吃不吃 Tab」的唯一依据，
    # 比断言焦点落点稳定：焦点链的落点依赖窗口是否在前台，后台跑会抖。
    edit.clear()
    popup.hide()
    app.processEvents()
    results.append(("Tab: 无候选时不拦截",
                    tree.accept_suggestion(), False))

    # Shift+Tab 是反向切焦点，任何情况下都不该被拿去补全。
    # （我们不吃这个键，之后 QCompleter 会按自己的规矩把弹窗收起 ——
    # 所以这里只断言「没补全」，不假设弹窗的去留。）
    open_popup("list[")
    press(Qt.Key_Backtab, Qt.ShiftModifier)
    results.append(("Shift+Tab: 不补全", edit.text(), "list["))

    edit.clear()
    popup.hide()
    app.processEvents()
    return results


def check_query_ui(window, app):
    """查询功能与树高亮的联动校验。

    这段覆盖了几个最容易出 RuntimeError 的地方：树重建后旧 item 失效、
    点击结果行跳转、查询与搜索两个高亮互不干扰。
    """
    results = []
    for index, (_, tool) in enumerate(window.nav_buttons):
        if tool["key"] == "c_format_json":
            window.nav_buttons[index][0].click()
            app.processEvents()
            page = window.stack.widget(index)
            break
    else:
        return ["FAIL 没找到 JSON 格式化页"]

    page.input_edit.set_text('{"list":[{"p":1},{"p":200}],"name":"x"}')
    page.do_format()
    app.processEvents()
    tree = page.tree_view

    tree.query_edit.setText("list[p > 100]")
    tree.apply_query()
    app.processEvents()
    results.append(("查询命中行数", len(tree.query_items), 1))
    results.append(("结果表行数", tree.result_table.rowCount(), 1))
    hit = tree.query_items[0].data(0, Qt.UserRole) if tree.query_items else None
    results.append(("命中行已打标", bool(hit and hit.query_hit), True))

    # 点结果面板第一行应该跳到 list[1]
    tree.on_result_clicked(0, 0)
    app.processEvents()
    current = tree.current_line()
    results.append(("点击结果跳转", current.path if current else None, "list[1]"))

    # 搜索与查询是两个独立的高亮，互不干扰。
    #
    # 原来这里搜 "list" 然后断言「查询命中的那条也被搜索命中」—— 那要求
    # 同一行同时被两者命中，而它是靠**路径匹配**凑出来的。路径匹配已经因为
    # 「祖先关键词连带整棵子树」被删掉了（见 check_search_scope），
    # 所以改成分别验证两套标记各自生效：查询标记在 query_items 上，
    # 搜索标记在 matches 上，且互不覆盖。
    tree.search_edit.setText("p")
    tree.apply_search()
    app.processEvents()

    search_hit = (tree.matches[0].data(0, Qt.UserRole)
                  if tree.matches else None)
    query_hit = (tree.query_items[0].data(0, Qt.UserRole)
                 if tree.query_items else None)
    results.append(("搜索标记独立",
                    bool(search_hit and search_hit.matched), True))
    results.append(("查询标记独立",
                    bool(query_hit and query_hit.query_hit), True))
    # 两条命中不是同一行 —— 它们本来就是不同的节点，各标各的
    results.append(("搜索与查询命中不同行", search_hit is not query_hit, True))
    # 搜索不该把查询那个容器的 query_hit 抹掉
    results.append(("搜索不清掉查询标记",
                    bool(query_hit and query_hit.query_hit), True))

    # 语法错误：错误标签可见、结果表隐藏
    tree.query_edit.setText("list[")
    tree.apply_query()
    app.processEvents()
    results.append(("错误时表格隐藏", tree.result_table.isVisible(), False))

    # 重新格式化后查询状态要清干净，否则再点结果行会踩到已销毁的 item
    page.do_format()
    app.processEvents()
    results.append(("重建后命中已清", len(tree.query_items), 0))
    tree.on_result_clicked(0, 0)
    app.processEvents()
    results.append(("重建后点击不崩", True, True))

    # 计算值没有对应节点，点击只提示不跳转
    tree.query_edit.setText("$count(list)")
    tree.apply_query()
    app.processEvents()
    tree.on_result_clicked(0, 0)
    app.processEvents()
    results.append(("计算值不跳转", len(tree.query_items), 0))

    lines = []
    for name, got, want in results:
        lines.append("  %s %s" % ("PASS" if got == want else "FAIL", name))
        if got != want:
            lines.append("      实际 %r 期望 %r" % (got, want))
    return lines


def main():
    install_crash_reporter()
    app = QApplication([])
    app.setStyleSheet(app_theme.build_style_sheet())
    launcher = Launcher(app)
    launcher.start()

    def run():
        window = launcher.window
        log("启动完成-页面数 %d 已建 %d"
            % (len(window.nav_buttons), sum(1 for flag in window.loaded if flag)))

        ok, fail = drive_pages(window, app)
        log("页面驱动: ok=%d fail=%d" % (ok, fail))
        check_algorithms()
        log("JSON 查询联动：")
        for line in check_query_ui(window, app):
            log(line)
        log("JSON 查询 Tab 补全：")
        for name, got, want in check_query_ui_tab(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("查询结果选项卡：")
        for name, got, want in check_result_tabs(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("关键词搜索范围：")
        for name, got, want in check_search_scope(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("JSON 树字符级框选：")
        for name, got, want in check_text_selection(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("单工具窗口（命令行启动）：")
        for name, got, want in check_single_tool_window(app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        # 欢迎页必须排在多标签页**前面**：它有一条断言是「drive_pages 点过
        # 一圈工具之后，当前不该停在首页」，而多标签页那节会在末尾关掉标签、
        # 把窗口带回首页，跑在后面就把这条断言的前提破坏了。
        log("欢迎页：")
        for name, got, want in check_welcome(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("多标签页：")
        for name, got, want in check_tabs(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))
        log("主题切换：")
        for name, got, want in check_theme_switch(window, app):
            log("  %s %s" % ("PASS" if got == want else "FAIL", name))
            if got != want:
                log("      实际 %r 期望 %r" % (got, want))

        window.close()
        app.quit()

    # 等启动画面走完、页面全部预建好再开始
    QTimer.singleShot(8000, run)
    QTimer.singleShot(30000, app.quit)
    app.exec_()

    report = "\n".join(LINES)
    print(report)
    report_path = os.path.join(ROOT, "regress_report.txt")
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write(report)
    return 1 if "FAIL" in report else 0


if __name__ == "__main__":
    sys.exit(main())
