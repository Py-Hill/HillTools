# -*- coding: utf-8 -*-
"""回归：Python 字面量里内嵌 JSON 字符串时，不能只格式化内层片段。

用户粘贴的整份数据可能是 Python repr（单引号 dict、True/None），其中又包含
合法的 JSON 字符串，例如接口返回里的 `extInfo.proxies`。过去会先用
extract_json() 从整段文本里抠出那个内层对象，导致外层字段全部丢失。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import crawler_core as core

PASS = []
FAIL = []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


EMBEDDED = (
    '{"expires_at": 1.5, "http": "http://proxy.example:8080", '
    '"ports": [80, 443]}'
)
LITERAL = (
    "{'code': 0, 'ok': True, 'payload': {'proxies': '" + EMBEDDED
    + "'}, 'items': [1, None, False]}"
)
EXPECTED = {
    "code": 0,
    "ok": True,
    "payload": {"proxies": EMBEDDED},
    "items": [1, None, False],
}

parsed = core.load_json_any(LITERAL)
check("外层 Python 字面量完整解析", parsed, EXPECTED)
check("内嵌 JSON 字符串保持原值", parsed["payload"]["proxies"], EMBEDDED)
check(
    "先去除转义再格式化仍保留外层对象",
    core.load_json_any(core.json_unescape(LITERAL)),
    EXPECTED,
)
formatted = json.loads(core.json_format(LITERAL))
check("格式化结果包含外层全部字段", sorted(formatted), sorted(EXPECTED))
check("格式化后内嵌 JSON 仍是字符串", formatted["payload"]["proxies"], EMBEDDED)

array_literal = "['" + EMBEDDED + "', {'ok': True}]"
check(
    "外层数组中的内嵌 JSON 不被单独提取",
    core.load_json_any(array_literal),
    [EMBEDDED, {"ok": True}],
)
check(
    "标准 JSON 仍优先于 Python 字面量路径",
    core.load_json_any('{"a": "{\\"b\\": 1}"}'),
    {"a": '{"b": 1}'},
)
check("日志里的标准 JSON 片段仍能提取", core.extract_json('日志 {"a":1} 尾'), {"a": 1})
check("日志里的 Python 字面量仍能提取", core.load_json_any("日志 {'a': 1} 尾"), {"a": 1})

report = [
    "=" * 62,
    "JSON格式化：Python 字面量内嵌 JSON 回归",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
if FAIL:
    report.append("")
    report.append("失败明细：")
    for name, got, want in FAIL:
        report.append("  [X] %s" % name)
        report.append("      实际: %r" % (got,))
        report.append("      期望: %r" % (want,))

text = "\n".join(report)
print(text)
with open(os.path.join(ROOT, "json_literal_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(text)

sys.exit(1 if FAIL else 0)
