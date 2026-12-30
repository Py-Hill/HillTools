# -*- coding: utf-8 -*-
"""界面动效烟测：淡入上浮、快捷卡片悬停、主按钮光晕、主题按钮脉冲。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_ui_motion.py
"""

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget

import app_config
import ui_motion
from tools.page_welcome import HeroEmblem, QuickToolCard
from widgets import GlowButton, PageHeader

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


app = QApplication([])

# 测试的是动画路径本身；无论当前 Windows 是否开启系统动画，都强制走动画分支。
os.environ.pop(ui_motion.REDUCE_MOTION_ENV, None)
original_motion_enabled = ui_motion.motion_enabled
ui_motion.motion_enabled = lambda: True


def wait(milliseconds):
    deadline = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)


# ---------- 淡入 + 上浮 ----------
box = QWidget()
box.setGeometry(100, 100, 180, 70)
box.show()
app.processEvents()
final_y = box.y()
group = ui_motion.reveal(box, delay=60, duration=240, offset=12)
app.processEvents()
effect = box.graphicsEffect()
check_true("reveal-创建了淡入效果", isinstance(effect, QGraphicsOpacityEffect), str(type(effect)))
check("reveal-初始透明", effect.opacity() if effect else None, 0.0)
wait(125)
check_true("reveal-延迟结束后向下偏移", box.y() > final_y, "%s vs %s" % (box.y(), final_y))
check_true("reveal-中途透明度介于 0 和 1", 0.0 < effect.opacity() < 1.0,
           str(effect.opacity()) if effect else "None")
wait(360)
check("reveal-结束后摘掉 effect", box.graphicsEffect(), None)
check("reveal-结束后回到最终位置", box.y(), final_y)
check("reveal-结束后释放动画引用", getattr(box, "_reveal_group", None), None)
check_true("reveal-淡入期间真的在动", group is not None and group.state() == 0, "应已结束")

# 快速来回切页时，上一轮还没结束就重播：终点不能被“半路坐标”带偏
box2 = QWidget()
box2.setGeometry(140, 140, 180, 70)
box2.show()
app.processEvents()
final_y2 = box2.y()
ui_motion.reveal(box2, delay=0, duration=180, offset=12)
app.processEvents()
wait(55)
ui_motion.reveal(box2, delay=0, duration=120, offset=8)
wait(260)
check("reveal-中途重播不漂移", box2.y(), final_y2)
check("reveal-中途重播最终摘掉 effect", box2.graphicsEffect(), None)
box2.close()

# ---------- Hero 数字环扫入 ----------
emblem = HeroEmblem(35)
emblem.show()
app.processEvents()
emblem.play_sweep(160)
app.processEvents()
mid = emblem.progress
check_true("emblem-扫入从 0 开始", mid < 1.0, str(mid))
wait(260)
check("emblem-扫入结束在 1", emblem.progress, 1.0)

# ---------- 快捷卡片悬停 ----------
card = QuickToolCard(app_config.TOOL_BY_KEY["c_format_json"])
card.resize(250, 68)
card.show()
app.processEvents()
QApplication.sendEvent(card, QEvent(QEvent.Enter))
wait(250)
check_true("quick-悬停进度到 1", card._hover > 0.95, str(card._hover))

shot = card.grab()
check_true("quick-自绘卡片有内容", not shot.isNull() and shot.width() >= 250, str(shot.size()))
QApplication.sendEvent(card, QEvent(QEvent.Leave))
wait(240)
check_true("quick-离开后收回", card._hover < 0.05, str(card._hover))

# ---------- 主按钮光晕 ----------
button = GlowButton("执行")
button.resize(100, 36)
button.show()
app.processEvents()
QApplication.sendEvent(button, QEvent(QEvent.Enter))
wait(240)
check_true("glow-悬停创建阴影", button._glow is not None, "应为有效 effect")
check_true("glow-悬停出现光晕", button._glow is not None and button._glow.blurRadius() > 20,
           str(button._glow.blurRadius() if button._glow else None))
QApplication.sendEvent(button, QEvent(QEvent.Leave))
wait(250)
check_true("glow-离开后收起", button._glow is not None and button._glow.blurRadius() < 1.0,
           str(button._glow.blurRadius() if button._glow else None))

# ---------- 页头按钮点击高亮 ----------
header = PageHeader("测试", "描述")
first_button = header.add_button("加密")
second_button = header.add_button("解密")
header.resize(420, 60)
header.show()
app.processEvents()
check("header-初始无高亮", first_button.property("active"), None)
QTest.mouseClick(first_button, Qt.LeftButton)
app.processEvents()
check("header-点击后高亮", first_button.property("active"), "true")
check("header-未点击不高亮", second_button.property("active"), None)
QTest.mouseClick(second_button, Qt.LeftButton)
app.processEvents()
check("header-高亮跟着点击转移", second_button.property("active"), "true")
check("header-上一个取消高亮", first_button.property("active"), "false")
header.close()
app.processEvents()

# ---------- 侧栏折叠缓动 ----------
from main import ToolWindow

window = ToolWindow()
window.show()
app.processEvents()
wait(120)
check("sidebar-初始宽度", window.sidebar.width(), app_config.SIDEBAR_WIDTH)
window.toggle_sidebar()
app.processEvents()
wait(70)
mid = window.sidebar.width()
check_true("sidebar-折叠是渐进变窄", 0 < mid < app_config.SIDEBAR_WIDTH, str(mid))
wait(260)
check("sidebar-折叠后隐藏", window.sidebar.isVisible(), False)
window.toggle_sidebar()
app.processEvents()
wait(70)
mid = window.sidebar.width()
check_true("sidebar-展开是渐进变宽", 0 < mid < app_config.SIDEBAR_WIDTH, str(mid))
wait(260)
check("sidebar-展开后回到原宽度", window.sidebar.width(), app_config.SIDEBAR_WIDTH)
check("sidebar-展开后可见", window.sidebar.isVisible(), True)
window.close()
app.processEvents()

# ---------- 减少动画开关 ----------
os.environ[ui_motion.REDUCE_MOTION_ENV] = "1"
check("reduce-环境变量关闭动画", original_motion_enabled(), False)
ui_motion.motion_enabled = original_motion_enabled
os.environ.pop(ui_motion.REDUCE_MOTION_ENV, None)

# 收尾：把窗口清掉，避免残留顶层窗口拖住进程退出
for widget in (box, emblem, card, button, header):
    widget.close()
app.processEvents()

lines = [
    "=" * 62,
    "界面动效烟测",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
for name, got, want in FAIL:
    lines.append("  [X] %s：实际 %r，期望 %r" % (name, got, want))
report = "\n".join(lines)
print(report)
with open(os.path.join(ROOT, "ui_motion_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)
sys.exit(1 if FAIL else 0)
