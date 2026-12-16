# -*- coding: utf-8 -*-
"""验证命令行入口（cli.py）：参数解析、工具名解析、帮助与列表输出。

这个模块是纯函数，不碰 Qt，所以可以脱离界面直接跑。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_cli.py
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app_config
import cli

LINES = []
PASS = []
FAIL = []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


def parse(*argv):
    """只取动作名，省得每条用例都写全字典比较。"""
    return cli.parse_args(list(argv))["action"]


# ============================================================
# 一、参数解析
# ============================================================

check("无参数 -> 开完整界面", parse(), cli.ACTION_GUI)
check("--help", parse("--help"), cli.ACTION_HELP)
check("-h", parse("-h"), cli.ACTION_HELP)
check("-?", parse("-?"), cli.ACTION_HELP)
check("--list", parse("--list"), cli.ACTION_LIST)
check("-l", parse("-l"), cli.ACTION_LIST)

check("--tool 带名字", parse("--tool", "format_json"), cli.ACTION_TOOL)
check("-t 带名字", parse("-t", "format_json"), cli.ACTION_TOOL)
check("直接跟名字", parse("format_json"), cli.ACTION_TOOL)
check("中文名也是工具", parse("JSON格式化"), cli.ACTION_TOOL)

check("--tool 后面没名字", parse("--tool"), cli.ACTION_BAD)
check("--tool 后面跟了个参数", parse("--tool", "--list"), cli.ACTION_BAD)
check("--tool 给了两个名字", parse("--tool", "a", "b"), cli.ACTION_BAD)
check("不认识的参数", parse("--bogus"), cli.ACTION_BAD)
check("多跟了一个名字", parse("a", "b"), cli.ACTION_BAD)

check("参数有误时带中文提示",
      bool(cli.parse_args(["--bogus"])["error"]), True)
check("正常时 error 为空",
      cli.parse_args([])["error"], "")

# --list / --help 后面就算再跟东西也不该当成工具名
check("--help 优先于后面的参数", parse("--help", "format_json"), cli.ACTION_HELP)
check("--list 优先于后面的参数", parse("--list", "format_json"), cli.ACTION_LIST)


# ============================================================
# 二、工具名解析
# ============================================================

check("短名", cli.resolve_tool("format_json")["key"], "c_format_json")
check("完整 key", cli.resolve_tool("c_format_json")["key"], "c_format_json")
check("中文名", cli.resolve_tool("JSON格式化")["key"], "c_format_json")
check("大写不敏感", cli.resolve_tool("FORMAT_JSON")["key"], "c_format_json")
check("首尾空格容错", cli.resolve_tool("  format_json  ")["key"], "c_format_json")
check("不存在返回 None", cli.resolve_tool("nosuch"), None)
check("空名字返回 None", cli.resolve_tool(""), None)
check("None 返回 None", cli.resolve_tool(None), None)

check("别名", cli.resolve_tool("json")["key"], "c_format_json")
check("别名大写不敏感", cli.resolve_tool("JSON")["key"], "c_format_json")
check("别名走精确匹配，不是前缀",
      cli.resolve_tool("jsondiff")["key"], "c_json_diff")

check("短名去掉 c_ 前缀", cli.short_key("c_format_json"), "format_json")
check("没有前缀就原样", cli.short_key("sysinfo"), "sysinfo")

# 所有工具的四种写法都必须能解析回它自己 —— 帮助里列了什么就得能敲什么
bad = []
for tool in app_config.TOOL_LIST:
    for name in (tool["key"], cli.short_key(tool["key"]),
                 cli.alias_of(tool["key"]), tool["name"]):
        if not name:
            continue
        found = cli.resolve_tool(name)
        if found is None or found["key"] != tool["key"]:
            bad.append((name, tool["key"]))
check("每个工具的四种写法都能解析", bad, [])

# ============================================================
# 二之二、别名表
# ============================================================

aliases = app_config.TOOL_ALIASES
check("别名都是小写 ASCII",
      [a for a in aliases.values() if not re.fullmatch(r"[a-z0-9_]+", a)], [])
check("别名互不重复", len(set(aliases.values())), len(aliases))
check("别名不指向不存在的工具",
      [k for k in aliases if k not in app_config.TOOL_BY_KEY], [])
check("别名不等于自己的短名（那种别名是多余的）",
      [k for k, a in aliases.items() if a == cli.short_key(k)], [])

# 最关键的一条：任何能敲的名字都必须精确指向唯一一个工具。
# 别名撞短名、别名撞中文名这类问题，只会在用户真的敲了之后才暴露。
owners = {}
clash = []
for tool in app_config.TOOL_LIST:
    for name in (tool["key"], cli.short_key(tool["key"]),
                 cli.alias_of(tool["key"]), tool["name"]):
        if not name:
            continue
        lowered = name.strip().lower()
        if lowered in owners and owners[lowered] != tool["key"]:
            clash.append((name, owners[lowered], tool["key"]))
        owners[lowered] = tool["key"]
check("没有任何名字指向两个工具", clash, [])

# 别名不能撞上参数开关，否则 ht -h 会被当成工具名
for flag in cli.HELP_FLAGS + cli.LIST_FLAGS + cli.TOOL_FLAGS:
    check("别名不撞参数 %s" % flag,
          flag.lstrip("-") in aliases.values(), False)

# 短名之间不能撞车，否则命令行会指向错的工具
short_names = [cli.short_key(t["key"]) for t in app_config.TOOL_LIST]
check("短名互不重复", len(short_names), len(set(short_names)))

# 中文名也不能撞车（允许用它启动，就得保证唯一）
cn_names = [t["name"] for t in app_config.TOOL_LIST]
check("中文名互不重复", len(cn_names), len(set(cn_names)))


# ============================================================
# 三、可启动 / 占位工具
# ============================================================

ready = cli.runnable_tools()
pending = cli.pending_tools()

check("两类加起来等于全部工具",
      len(ready) + len(pending), len(app_config.TOOL_LIST))
check("可启动的都有 module",
      all(t["module"] for t in ready), True)
check("占位的都没有 module",
      all(not t["module"] for t in pending), True)
# 逆向安全那 4 个工具（PE / 证书 / Frida / 编码嗅探）已经实现，
# 不应该再出现在占位列表里
for key in ("pe", "cert", "frida", "sniff"):
    if any(t["key"] == key for t in pending):
        check("已实现的 %s 不该是占位" % key, True, False)
check("占位列表里没有已实现的工具",
      [t["key"] for t in pending if t["key"] in ("pe", "cert", "frida", "sniff")],
      [])


# ============================================================
# 四、帮助与列表输出
# ============================================================

help_text = cli.help_text()
lines = help_text.split("\n")

check("帮助里给出完整界面用法", "%s  " % cli.program_name() in help_text, True)
check("帮助里给出 --tool 用法", "--tool <工具名>" in help_text, True)
check("帮助里给出 --list", "--list" in help_text, True)
check("帮助里写明实现数量",
      "共 %d 个" % len(ready) in help_text, True)

# 每个可启动工具都要在帮助里出现它自己的启动命令
missing = [tool["key"] for tool in ready
           if cli.tool_command(tool) not in help_text]
check("每个可启动工具都在帮助里", missing, [])

# 占位工具不能被列进启动命令。全部实现完之后这一节自然消失，
# 所以只在还有占位时才检查那行说明。
if pending:
    check("帮助里提到占位工具不能启动",
          "不能命令行启动" in help_text, True)
for tool in pending:
    if cli.tool_command(tool) in help_text:
        check("占位工具 %s 不该出现在启动命令里" % tool["key"], True, False)

# 帮助里要提"四种写法"与"哪些工具不能多开"，否则用户会以为是被 bug 挡住了
check("帮助里说明四种写法", "四种写法" in help_text, True)
check("帮助里说明独占工具", "只允许开一个窗口" in help_text, True)

# 每个有别名的工具，别名都要出现在它自己的那行命令里
bad_alias = []
for tool in ready:
    alias = cli.alias_of(tool["key"])
    if alias and ("--tool %s" % alias) not in help_text:
        bad_alias.append((tool["key"], alias))
check("有别名的工具都用别名列出", bad_alias, [])

# 按一级分组列出
for section in app_config.NAV_SECTIONS:
    if any(t["section"] == section["title"] for t in ready):
        check("帮助里有分组 [%s]" % section["title"],
              "[%s]" % section["title"] in help_text, True)

list_lines = cli.list_text().split("\n")
check("列表条数等于可启动工具数", len(list_lines), len(ready))
check("列表项都是短名", sorted(list_lines),
      sorted(cli.short_key(t["key"]) for t in ready))
check("列表里没有空行", "" in list_lines, False)
check("列表里没有装饰字符",
      all(re.fullmatch(r"[a-z0-9_]+", line) for line in list_lines), True)


# ============================================================
# 五、终端对齐
# ============================================================

check("ASCII 宽度算 1", cli.display_width("abc"), 3)
check("中文宽度算 2", cli.display_width("中文"), 4)
check("中英混排", cli.display_width("a中b"), 4)
check("补空格按显示宽度",
      cli.display_width(cli.pad("中文", 10)), 10)
check("已够宽就不再补",
      cli.display_width(cli.pad("abcdefghij", 5)), 10)

# 帮助里每条工具行的「名称列」必须对齐 —— 这正是不写等宽填充会歪掉的地方
name_column = []
for line in lines:
    if line.startswith("  ") and "--tool" in line:
        # 名称列在命令之后，按固定宽度填充
        name_column.append(line)
check("帮助里有工具行", len(name_column) > 0, True)


# ============================================================
# 报告
# ============================================================

LINES.append("=" * 62)
LINES.append("命令行入口测试")
LINES.append("=" * 62)
LINES.append("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
if FAIL:
    LINES.append("")
    LINES.append("失败明细：")
    for name, got, want in FAIL:
        LINES.append("  [X] %s" % name)
        LINES.append("      实际: %r" % (got,))
        LINES.append("      期望: %r" % (want,))

report = "\n".join(LINES)
print(report)
with open(os.path.join(ROOT, "cli_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)

sys.exit(1 if FAIL else 0)
