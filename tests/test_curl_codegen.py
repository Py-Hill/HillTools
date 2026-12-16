# -*- coding: utf-8 -*-
"""验证 curl 转代码的 body 处理。

重点在 Python 这一门：requests 有 data= 和 json= 两种传法，语义不同 ——
传错了服务器收到的编码就不一样（json= 会序列化并补 Content-Type，
data=+字符串 是原样按字节发）。其余语言没有这个区分，发原始字符串是对的，
这里只做回归确认。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_curl_codegen.py
"""

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import crawler_core as core
from tools import curl_codegen as cg

PASS = []
FAIL = []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


def request_of(command):
    """只取解析出的请求描述，不关心代码文本。"""
    return cg.build_request(command)


def python_body_keyword(command):
    """从生成的代码里判断用的是 data= 还是 json=。"""
    code, _ = cg.generate(command, "python")
    if "    json=data," in code:
        return "json"
    if "    data=data," in code:
        return "data"
    return "none"


def curl(url="http://a.com", header="", data=""):
    parts = ["curl", "'%s'" % url]
    if header:
        parts += ["-H", "'%s'" % header]
    if data:
        parts += ["-d", "'%s'" % data]
    return " ".join(parts)


JSON_HEADER = "Content-Type: application/json"
FORM_HEADER = "Content-Type: application/x-www-form-urlencoded"


# ============================================================
# 一、Python 的三种 body 各走哪条路
# ============================================================

check("JSON + 声明 -> json=",
      python_body_keyword(curl(header=JSON_HEADER, data='{"a":1}')), "json")
check("JSON + 无声明 -> json=",
      python_body_keyword(curl(data='{"a":1}')), "json")
check("JSON 数组 -> json=",
      python_body_keyword(curl(header=JSON_HEADER, data="[1,2,3]")), "json")
check("带 charset 的声明也算 JSON",
      python_body_keyword(curl(header=JSON_HEADER + "; charset=utf-8",
                               data='{"a":1}')), "json")

check("表单 -> data=",
      python_body_keyword(curl(data="a=1&b=2")), "data")
check("表单 + 声明 -> data=",
      python_body_keyword(curl(header=FORM_HEADER, data="a=1&b=2")), "data")
check("纯文本 -> data=",
      python_body_keyword(curl(header="Content-Type: text/plain",
                               data="hello")), "data")
check("无 body -> 不传 body",
      python_body_keyword(curl()), "none")

# 这几个是「看着像 JSON 但不当 JSON 处理」的情况，必须保持原样发
check("非法 JSON -> 原样发",
      python_body_keyword(curl(header=JSON_HEADER, data="{a:1,}")), "data")
check("裸数字 -> 原样发",
      python_body_keyword(curl(header=JSON_HEADER, data="123")), "data")
check("声明成表单的 JSON -> 尊重声明",
      python_body_keyword(curl(header=FORM_HEADER, data='{"a":1}')), "data")


# ============================================================
# 二、解析出的 JSON 内容要对
# ============================================================

check("JSON 解析出 dict",
      request_of(curl(header=JSON_HEADER, data='{"a":1,"b":"x"}'))["json_body"],
      {"a": 1, "b": "x"})
check("JSON 解析出嵌套结构",
      request_of(curl(header=JSON_HEADER,
                      data='{"p":[{"n":1},{"n":2}]}'))["json_body"],
      {"p": [{"n": 1}, {"n": 2}]})
check("非法 JSON 时 json_body 为 None",
      request_of(curl(header=JSON_HEADER, data="{a:1,}"))["json_body"], None)
check("表单时 json_body 为 None",
      request_of(curl(data="a=1"))["json_body"], None)
check("无 body 时 json_body 为 None",
      request_of(curl())["json_body"], None)


# ============================================================
# 三、生成的 Python 字面量能真的跑起来
# ============================================================

body_code = cg.generate(
    curl(header=JSON_HEADER,
         data='{"ok":true,"no":false,"nil":null,"n":1.5,"s":"中文","list":[1,2]}'),
    "python")[0]
# 取出 data = ... 那一段，用 eval 验证它是合法 Python 字面量
start = body_code.index("data = ") + len("data = ")
end = body_code.index("\n\n", start)
literal = body_code[start:end]
try:
    value = eval(literal)          # noqa: S307 —— 就是要在测试里求值验证
    check("生成的字面量是合法 Python", True, True)
    check("布尔转成 Python 写法", value["ok"], True)
    check("false 也转了", value["no"], False)
    check("null 转成 None", value["nil"], None)
    check("浮点保留", value["n"], 1.5)
    check("中文不被转义", value["s"], "中文")
    check("数组保留", value["list"], [1, 2])
except SyntaxError as error:
    check("生成的字面量是合法 Python", "语法错误: %s" % error, True)

check("生成的代码里有 json=data", "    json=data," in body_code, True)


# ============================================================
# 五、其余语言不受影响（它们都是发原始字符串）
# ============================================================

for lang, marker in (("java", "String body ="),
                     ("go", "payload := strings.NewReader"),
                     ("php", "CURLOPT_POSTFIELDS"),
                     ("cpp", "CURLOPT_POSTFIELDS")):
    code = cg.generate(curl(header=JSON_HEADER, data='{"a":1}'), lang)[0]
    check("%s 仍发原始 body" % lang, marker in code, True)


# ============================================================
# 六、摘要与实际一致
# ============================================================

check("摘要说参数有",
      "参数 有" in cg.summary(request_of(curl(header=JSON_HEADER,
                                             data='{"a":1}'))), True)
check("摘要说参数无",
      "参数 无" in cg.summary(request_of(curl())), True)


# ============================================================
# 报告
# ============================================================

LINES = [
    "=" * 62,
    "curl 转代码测试",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
if FAIL:
    LINES.append("")
    LINES.append("失败明细：")
    for name, got, want in FAIL:
        LINES.append("  [X] %s" % name)
        LINES.append("      实际: %r" % (got,))
        LINES.append("      期望: %r" % (want,))

report = "\n".join(LINES)
print(report)
with open(os.path.join(ROOT, "curlgen_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)

sys.exit(1 if FAIL else 0)
