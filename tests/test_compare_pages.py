# -*- coding: utf-8 -*-
"""对比工具回归：JSON/文本行对齐、行高亮、可拖拽分栏、点击定位与重置。"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PyQt5.QtWidgets import QApplication

import app_theme
from tools import crawler_core as core
from tools.crawler_compare import JsonDiffPage, TextDiffPage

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


def wait(milliseconds):
    deadline = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


# ---------- 纯数据：行号映射 / 左右对齐 ----------
sample = {"a": {"x": 1}, "b": [2, 3], "empty": {}, "list": []}
check("json_line_map: 嵌套对象与数组", core.json_line_map(sample),
      {"$": 0, "a": 1, "a.x": 2, "b": 4, "b[0]": 5, "b[1]": 6,
       "empty": 8, "list": 9})
aligned = core.text_diff_aligned("same\nold\nkeep\nlast",
                                 "same\nnew\nkeep\nlast\nextra")
check("text_diff_aligned: 标记序列",
      [one["tag"] for one in aligned],
      ["equal", "replace", "equal", "equal", "insert"])
check("text_diff_aligned: replace 两侧原文分开保留",
      (aligned[1]["left"], aligned[1]["right"]), ("old", "new"))
check("text_diff_aligned: insert 左侧为空",
      (aligned[4]["left_no"], aligned[4]["left"]), (None, ""))
check("text_diff: 旧扁平结构保持兼容",
      core.text_diff("same\nold\nkeep\nlast", "same\nnew\nkeep\nlast\nextra")[1],
      ("replace", 2, 2, "old  →  new"))

app = QApplication.instance() or QApplication([])
app.setStyleSheet(app_theme.build_style_sheet())

# ---------- JSON 对比页面 ----------
json_page = JsonDiffPage()
json_page.resize(1000, 720)
json_page.show()
wait(80)

check("JSON: 顶层水平分栏有左右两块", json_page.top_splitter.count(), 2)
check("JSON: 垂直分栏有编辑区与差异清单两块", json_page.main_splitter.count(), 2)
before_top = json_page.top_splitter.sizes()
json_page.top_splitter.setSizes([260, 660])
wait(40)
check_true("JSON: 左右宽度可拖动改变",
           json_page.top_splitter.sizes()[0] != before_top[0],
           "%s -> %s" % (before_top, json_page.top_splitter.sizes()))
before_main = json_page.main_splitter.sizes()
json_page.main_splitter.setSizes([300, 300])
wait(40)
check_true("JSON: 上下高度可拖动改变",
           json_page.main_splitter.sizes()[0] != before_main[0],
           "%s -> %s" % (before_main, json_page.main_splitter.sizes()))

left = {"a": 1, "b": [1, 2], "left_only": "x"}
right = {"a": 2, "b": [1], "right_only": "y"}
json_page.left_edit.set_text(json.dumps(left, separators=(",", ":")))
json_page.right_edit.set_text(json.dumps(right, separators=(",", ":")))
json_page.do_compare()
wait(40)
check_true("JSON: 对比时自动格式化", "\n" in json_page.left_edit.text(),
           json_page.left_edit.text())
check("JSON: 左侧高亮行", sorted(json_page.left_edit._line_tags), [1, 2, 6])
check("JSON: 右侧高亮行", sorted(json_page.right_edit._line_tags), [1, 2, 5])
check("JSON: 差异条数", json_page.result_table.rowCount(), 4)
check("JSON: 点击定位目标数", len(json_page._jump_lines), 4)
check_true("JSON: 摘要显示 4 处不一致", "4 处不一致" in json_page.summary_label.text(),
           json_page.summary_label.text())

# 点差异后光标要跳到对应的差异行
json_page._jump_to_diff(2)     # left_only 在左侧第 7 行（1 起）
check("JSON: 点击差异跳转到左侧行", json_page.left_edit.textCursor().blockNumber() + 1, 7)
json_page.left_edit.insertPlainText(" ")
wait(40)
check("JSON: 修改输入后旧高亮清除", json_page.left_edit.has_tags(), False)
check("JSON: 修改输入后旧差异表清除", json_page.result_table, None)

# 语义相同、空白不同 → 格式化后完全一致
json_page.left_edit.set_text('{"k": [1, 2]}')
json_page.right_edit.set_text('{ "k": [1,2] }')
json_page.do_compare()
wait(40)
check("JSON: 语义相同不标差异", (json_page.left_edit.has_tags(), json_page.right_edit.has_tags()),
      (False, False))
check_true("JSON: 一致时摘要明确", "完全一致" in json_page.summary_label.text(),
           json_page.summary_label.text())

# 非法 JSON 不崩，给出错误态并清空旧标记
json_page.right_edit.set_text("{bad json")
json_page.do_compare()
wait(40)
check("JSON: 解析失败不保留旧标记", json_page.left_edit.has_tags(), False)
check_true("JSON: 解析失败有错误文案", json_page.summary_label.text() == "对比失败",
           json_page.summary_label.text())

# 顶层就是 null 的合法 JSON 也要能映射到第 0 行（不能把 None 当解析失败哨兵）
json_page.left_edit.set_text("null")
json_page.right_edit.set_text("1")
json_page.do_compare()
wait(40)
check("JSON: 顶层 null 也能标出差异行",
      (sorted(json_page.left_edit._line_tags), sorted(json_page.right_edit._line_tags)),
      ([0], [0]))

json_page.swap()
json_page.clear_all()
check("JSON: 清空后两侧都空",
      (json_page.left_edit.text(), json_page.right_edit.text()), ("", ""))
json_page.close()

# ---------- 文本对比页面 ----------
text_page = TextDiffPage()
text_page.resize(1000, 720)
text_page.show()
wait(80)
text_page.left_edit.set_text("same\nold\nkeep\nlast")
text_page.right_edit.set_text("same\nnew\nkeep\nlast\nextra")
text_page.do_compare()
wait(40)
check("文本: 左侧高亮行", sorted(text_page.left_edit._line_tags), [1])
check("文本: 右侧高亮行", sorted(text_page.right_edit._line_tags), [1, 4])
check("文本: 差异清单只列差异行", text_page.result_table.rowCount(), 2)
check("文本: 定位目标", text_page._jump_lines, [(2, 2), (None, 5)])
check_true("文本: 统计行正确",
           "相同 3 行 · 删除 0 行 · 新增 1 行 · 修改 1 行" in text_page.stats_label.text(),
           text_page.stats_label.text())
check_true("文本: 摘要显示 2 行差异", "共 2 行存在差异" in text_page.summary_label.text(),
           text_page.summary_label.text())

text_page._jump_to_diff(0)
check("文本: 点击修改条目跳到右栏第 2 行",
      text_page.right_edit.textCursor().blockNumber() + 1, 2)
text_page.case_check.setChecked(True)
text_page.left_edit.set_text("A\nb\nc")
text_page.right_edit.set_text("a\nb\nc")
text_page.do_compare()
wait(40)
check("文本: 忽略大小写后无高亮",
      (text_page.left_edit.has_tags(), text_page.right_edit.has_tags()),
      (False, False))
check_true("文本: 忽略大小写后摘要一致", "内容一致" in text_page.summary_label.text(),
           text_page.summary_label.text())
text_page.clear_all()
check("文本: 清空后两侧都空",
      (text_page.left_edit.text(), text_page.right_edit.text()), ("", ""))
text_page.close()

lines = [
    "=" * 62,
    "JSON / 文本对比页面回归",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
for name, got, want in FAIL:
    lines.append("  [X] %s：实际 %r，期望 %r" % (name, got, want))
report = "\n".join(lines)
print(report)
with open(os.path.join(ROOT, "compare_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)
sys.exit(1 if FAIL else 0)
