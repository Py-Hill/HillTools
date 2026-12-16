# -*- coding: utf-8 -*-
"""命令行单启全量审计 + 首页命令行卡片回归。

覆盖：35 个工具全部有可解析的命令；每个工具都能构建独立窗口的页面；
首页的下拉框列出全部工具、切换后命令同步、复制写入剪贴板。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("HILLTOOLS_REDUCE_MOTION", "1")

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

import app_config
import app_theme
import cli

PASS = []
FAIL = []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


def check_true(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append((name, detail, "应为真"))


QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication.instance() or QApplication([])
app.setStyleSheet(app_theme.build_style_sheet())

ready = cli.runnable_tools()
check("工具总数", len(app_config.TOOL_LIST), 35)
check("全部工具都能命令行单启（没有待开发的占位项）", len(ready), len(app_config.TOOL_LIST))

unresolved = []
for tool in app_config.TOOL_LIST:
    names = [tool["key"], cli.short_key(tool["key"]), tool["name"]]
    alias = cli.alias_of(tool["key"])
    if alias:
        names.append(alias)
    for name in names:
        found = cli.resolve_tool(name)
        if not found or found["key"] != tool["key"]:
            unresolved.append((tool["key"], name))
check("四种写法（key / 短名 / 中文名 / 别名）都唯一指向同工具", unresolved, [])

# 每个工具的单工具窗口都真正构建出对应页面，而非错误页/占位页
from main import SingleToolWindow

build_failed = []
for tool in ready:
    window = None
    try:
        window = SingleToolWindow(tool)
        window.show_welcome()
        app.processEvents()
        page = window.stack.currentWidget()
        if getattr(page, "is_error_page", False):
            build_failed.append((tool["key"], page.error_detail))
        elif type(page).__name__ != tool["cls"]:
            build_failed.append((tool["key"], type(page).__name__))
    except Exception as error:
        build_failed.append((tool["key"], repr(error)))
    finally:
        if window is not None:
            window.close()
            app.processEvents()
check("35 个工具都能构建可用的单工具窗口", build_failed, [])

# 首页命令行卡片：列出全部工具 + 选择后命令同步 + 复制
from tools.page_welcome import WelcomePage

welcome = WelcomePage()
welcome.show()
app.processEvents()
check("首页命令下拉框包含全部可启动工具", welcome.cli_combo.count(), len(ready))
combo_keys = {welcome.cli_combo.itemData(i) for i in range(welcome.cli_combo.count())}
check("首页命令下拉框 key 与工具清单一致", combo_keys,
      {tool["key"] for tool in ready})

idx = welcome.cli_combo.findData("c_text_diff")
welcome.cli_combo.setCurrentIndex(idx)
app.processEvents()
check("首页选择文本对比后显示对应命令", welcome.cli_command.text(), "ht textdiff")

idx = welcome.cli_combo.findData("c_fix_encode")
welcome.cli_combo.setCurrentIndex(idx)
app.processEvents()
check("首页无别名工具也显示短名命令", welcome.cli_command.text(), "ht fix_encode")

app.clipboard().clear()
welcome._copy_cli_command()
app.processEvents()
check("首页复制命令写入剪贴板", app.clipboard().text(), "ht fix_encode")
check("复制按钮给出反馈", welcome.cli_copy.text(), "已复制")
welcome.close()
app.processEvents()

lines = [
    "=" * 62,
    "命令行单启全量审计 / 首页命令行卡片",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
for name, got, want in FAIL:
    lines.append("  [X] %s：实际 %r，期望 %r" % (name, got, want))
report = "\n".join(lines)
print(report)
with open(os.path.join(ROOT, "cli_all_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)
sys.exit(1 if FAIL else 0)
