# -*- coding: utf-8 -*-
"""验证启动流程：圆环转动、分批预建、完成后打开主窗口。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_startup.py
"""

import os
import sys

# 本脚本在 tests/ 下，把项目根目录加进 import 路径
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LINES = []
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


from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QApplication

import app_config
import app_theme
from main import Launcher

# 必须在建 QApplication 之前设 —— HTML渲染页要用 QtWebEngine，它要求共享
# OpenGL 上下文提前声明，晚了 import 会抛 ImportError。
# 主程序在 main.py 里设，测试脚本是自己的入口，得自己设一份。
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

app = QApplication([])
app.setStyleSheet(app_theme.build_style_sheet())

launcher = Launcher(app)
splash = launcher.splash
state = {"frames": 0, "during": False}


def write_report():
    LINES.append("=" * 62)
    LINES.append("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        LINES.append("失败明细：")
        for name, got, want in FAIL:
            LINES.append("  [X] %s" % name)
            LINES.append("      实际: %r" % (got,))
            LINES.append("      期望: %r" % (want,))
    path = os.path.join(ROOT, "startup_report.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(LINES))


# ---------- 启动画面自身 ----------
check_true("启动画面-已创建", splash is not None, "")
check("启动画面-宽度", splash.width(), 420)
check_true("启动画面-无边框",
           bool(splash.windowFlags() & Qt.FramelessWindowHint), "应有该标志")

launcher.start()
check_true("start 后-圆环在转", splash.timer.isActive(), "定时器未启动")


def watch():
    state["frames"] += 1
    window = launcher.window
    if splash.isVisible() and window is not None and \
            window.preload_index < len(window.nav_buttons):
        state["during"] = True


watcher = QTimer()
watcher.setInterval(10)
watcher.timeout.connect(watch)
watcher.start()


def finish_check():
    watcher.stop()
    window = launcher.window
    if window is None:
        FAIL.append(("启动", "主窗口未创建", "应有窗口"))
        write_report()
        app.quit()
        return

    check("完成-页面全部建好", sum(1 for x in window.loaded if x),
          len(window.nav_buttons))
    check("完成-进度为 100", splash.percent, 100)
    check("完成-圆环已停", splash.timer.isActive(), False)
    check_true("完成-启动画面已关闭", not splash.isVisible(), "仍可见")
    check_true("完成-主窗口已显示", window.isVisible(), "未显示")
    check_true("过程-启动画面刷新过多次", state["frames"] > 5,
               state["frames"])
    check_true("过程-转圈与加载同时发生", state["during"], "圆环期间未在加载")
    check_true("启动画面-显示了足够时长", state["frames"] >= 60,
               f"仅刷新 {state['frames']} 次")

    # 不应有占位残留
    placeholders = [tool["name"] for i, (_, tool) in enumerate(window.nav_buttons)
                    if hasattr(window.stack.widget(i), "tool")]
    check("完成-无占位残留", placeholders, [])

    # 启动后应当停在欢迎页，而不是第一个工具（配置信息查看器）
    check_true("完成-停在欢迎页",
               window.stack.currentWidget() is window.welcome, "不在欢迎页")
    check("完成-侧栏没有按钮被勾选",
          window.nav_group.checkedButton(), None)

    # ---------------- 全局热键归谁注册 ----------------
    # 只验过滤逻辑，不去真注册：真注册会占住用户的热键，还会和其他窗口打架。
    check("热键-主窗口注册全部",
          len(window.registered_hotkeys()), len(app_config.GLOBAL_HOTKEYS))

    # 热键表里的 key 必须都指向真实工具，拼错了热键就静默失效
    check("热键-都指向真实工具",
          [k for k in app_config.GLOBAL_HOTKEYS
           if k not in app_config.TOOL_BY_KEY], [])

    # 单工具窗口只注册自己那一个 —— 否则多开时会互抢组合键，
    # 抢不到就退化成「按了热键弹出窗口却什么都不开」
    from main import SingleToolWindow
    json_window = SingleToolWindow(app_config.TOOL_BY_KEY["c_format_json"])
    check("热键-单工具窗口只注册自己的",
          json_window.registered_hotkeys(), [("c_format_json", "Ctrl+Alt+J")])
    clip_window = SingleToolWindow(app_config.TOOL_BY_KEY["clipboard"])
    check("热键-剪贴板窗口只注册自己的",
          clip_window.registered_hotkeys(), [("clipboard", "Ctrl+Alt+C")])
    # 没有热键的工具，一个都不该注册
    plain_window = SingleToolWindow(app_config.TOOL_BY_KEY["sysinfo"])
    check("热键-没热键的工具一个都不注册",
          plain_window.registered_hotkeys(), [])
    json_window.close()
    clip_window.close()
    plain_window.close()

    # ---------------- HTML渲染：预览与纯文本要能来回切 ----------------
    # 这里出过一个「点了重新渲染没反应」的 bug：右侧是同一个位置上的两个
    # 控件（网页预览 + 纯文本框），点过「提取纯文本」之后纯文本框盖在上面，
    # 再点「重新渲染」只调 setHtml 而不把它藏起来 —— 渲染其实成功了、
    # 状态栏也显示成功，但用户看不见。所以断言的是**可见性**而不只是内容。
    index = next(i for i, (_, t) in enumerate(window.nav_buttons)
                 if t["key"] == "c_render_html")
    page = window.load_page(index)
    window.nav_buttons[index][0].click()
    app.processEvents()
    check_true("渲染页-引擎可用", page.ensure_engine(), "引擎没起来")

    page.input_edit.set_text("<html><body><h1>启动测试标题</h1></body></html>")
    page.do_render()
    app.processEvents()
    check_true("渲染页-首次渲染露出预览",
               page.web_view is not None and page.web_view.isVisible(),
               "预览没显示")
    check("渲染页-预览接管后隐藏文本框",
          page.output_edit.isVisible(), False)

    # 点「提取纯文本」→ 文本框接管
    page.extract_text()
    app.processEvents()
    check("渲染页-提取纯文本后文本框可见",
          page.output_edit.isVisible(), True)
    check("渲染页-提取纯文本后预览让位",
          page.web_view.isVisible(), False)

    # 再点「重新渲染」→ **必须切回预览**，这就是被修掉的那个 bug
    page.do_render()
    app.processEvents()
    check("渲染页-重新渲染要切回预览（修过的 bug）",
          page.web_view.isVisible(), True)
    check("渲染页-切回预览后文本框让位",
          page.output_edit.isVisible(), False)

    # 欢迎页挂在堆栈末尾，工具页下标才能与侧栏一一对应
    check("完成-欢迎页在堆栈末尾",
          window.welcome_index(), len(window.nav_buttons))

    # 配置信息页的采集**不该**在启动时白跑 —— 用户可能根本不去那个页。
    # 切过去之后才该开始轮询。
    first = window.stack.widget(0)
    check_true("完成-首页工具未提前采集",
               not (hasattr(first, "refresh_timer") and first.refresh_timer.isActive()),
               "启动时就把配置信息页的轮询开起来了")

    # 切换零延迟
    for i in range(len(window.nav_buttons)):
        window.nav_buttons[i][0].click()
        app.processEvents()
    check("切换-全部可用", sum(1 for x in window.loaded if x),
          len(window.nav_buttons))
    PASS.append("反复切换-无异常")

    # 切到配置信息页应开始轮询
    window.nav_buttons[0][0].click()
    app.processEvents()
    check_true("切到配置信息页-轮询启动",
               first.refresh_timer.isActive(), "定时器未启动")

    # 点左上角 logo 回欢迎页，且不该再有工具按钮处于勾选态
    window.logo_button.click()
    app.processEvents()
    check_true("点 logo-回到欢迎页",
               window.stack.currentWidget() is window.welcome, "没回到欢迎页")
    check("点 logo-侧栏取消勾选", window.nav_group.checkedButton(), None)

    window.close()
    write_report()
    app.quit()


QTimer.singleShot(12000, finish_check)
QTimer.singleShot(25000, app.quit)
app.exec_()
