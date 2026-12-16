# -*- coding: utf-8 -*-
"""本次维护修复的回归用例（只测纯逻辑，不碰用户数据）。

用法：
    venv\\Scripts\\python.exe tests\\test_maintenance.py
"""

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import clipboard_core
from tools import contextmenu_core
from tools import crawler_core
from tools import crawler_crypto
from tools import crawler_url
from tools import jsonata_lite
from tools import note_core
from tools import rename_core
from tools import sniff_core
from tools import startup_core
from tools import curl_codegen

PASS = 0
FAILED = []


def check(name, condition, detail=""):
    global PASS
    if condition:
        PASS += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def test_clipboard_digest():
    print("\n=== 剪贴板：长文本指纹 ===")
    left = "前缀相同" * 2000 + "A"
    right = "前缀相同" * 2000 + "B"
    check("长文本前 4KB 相同也不当成重复",
          clipboard_core.digest_text(left) != clipboard_core.digest_text(right))


def test_note_ids():
    print("\n=== 便签：id 唯一 ===")
    notes = [note_core.Note(content="x") for _ in range(50)]
    check("连续新建 id 不重复", len({note.note_id for note in notes}) == 50)


def test_rename_safety():
    print("\n=== 批量重命名：扩展名与冲突 ===")
    rule = {"type": "扩展名", "ext_mode": "改为", "ext_value": "a/b"}
    check("扩展名里的路径分隔符被替换",
          rename_core.new_name("x.txt", rule) == "x.a_b")

    with tempfile.TemporaryDirectory() as folder:
        open(os.path.join(folder, "a.txt"), "w").close()
        open(os.path.join(folder, "ba.txt"), "w").close()
        plan = rename_core.rename_plan(
            [os.path.join(folder, "a.txt"), os.path.join(folder, "ba.txt")],
            {"type": "查找替换", "old": "b", "new": ""})
        check("不会覆盖一个不会动的同名文件",
              [item["status"] for item in plan] == ["unchanged", "conflict"])


def test_crawler_fixes():
    print("\n=== 开发调试：字面量、压缩、哈希、时间 ===")
    original = 'var s = "a = b"; var x = /a b/g;'
    check("JS 压缩保留字符串与正则内容",
          'a = b' in crawler_core.js_minify(original)
          and '/a b/g' in crawler_core.js_minify(original))

    literal = crawler_core.python_literal({"a": [True, False, None],
                                           "s": "key: true"})
    value = eval(literal)
    check("Python 字面量里的数组布尔值正确",
          value["a"] == [True, False, None], value)
    check("字符串里的 : true 不被误改", value["s"] == "key: true", value)

    for text in ("line1\nline2", "a'b", "c\\d", "tab\there"):
        quoted = curl_codegen.quote_python(text)
        check("Python 字符串转义可还原", eval(quoted) == text, repr(quoted))

    code = crawler_core.regex_to_code("a'b\\", dotall=True)
    line = [one for one in code.splitlines() if "re.compile" in one][0]
    check("含引号/反斜杠的正则生成合法字面量",
          "re.DOTALL" in line and "re.compile(" in line, line)

    # Base64 输入必须先解码再算 HMAC
    check("HMAC 尊重输入格式（Base64 与同内容的 Utf8 结果一致）",
          crawler_crypto.encrypt(
              "HmacSHA256", "YWJj", "1234567890123456", input_format="Base64")
          == crawler_crypto.encrypt(
              "HmacSHA256", "abc", "1234567890123456"))

    try:
        crawler_core.datetime_to_timestamp("1960-01-01")
        check("1970 年以前的日期给出明确提示", False)
    except ValueError:
        check("1970 年以前的日期给出明确提示", True)


def test_jsonata_errors():
    print("\n=== JSON 查询：错误类型统一 ===")
    cases = [
        ("a in \"abc\"", {"a": [1, 2]}),
        ("$abs(missing)", {}),
        ("$substring(\"abc\", \"x\")", {}),
    ]
    for expression, root in cases:
        try:
            jsonata_lite.run_query(expression, root)
            check("表达式报 QueryError：%s" % expression, False)
        except jsonata_lite.QueryError:
            check("表达式报 QueryError：%s" % expression, True)
        except Exception as error:
            check("表达式报 QueryError：%s" % expression, False,
                  type(error).__name__)

    results, _ = jsonata_lite.run_query("$split('a,b', ',')[0]", {})
    check("计算出来的子节点没有假文档路径", results[0]["path"] is None,
          results[0]["path"])


def test_url_and_sniff():
    print("\n=== 其他纯逻辑 ===")
    check("URL 编码层数从 0 开始", crawler_url.count_layers("abc") == 0)
    check("一层编码算 1 层", crawler_url.count_layers("a%20b") == 1)

    encoded = ("你好世界" * 20).encode("utf-16-le")
    check("没有 NUL 的 UTF-16 中文不误判成 ASCII",
          sniff_core.sniff(encoded)["best"] == "utf-16-le")

    result = sniff_core.sniff("你好世界".encode("utf-16"))
    check("BOM 编码的候选列表只保留该编码",
          [row["encoding"] for row in result["candidates"]] == ["utf-16"])

    item = startup_core.StartupItem(
        "x", command=r"C:\Start Menu\Programs\Startup\x.lnk", kind="folder")
    check("启动文件夹里的快捷方式不按空格截断",
          item.target() == r"C:\Start Menu\Programs\Startup\x.lnk")


def test_contextmenu_partial():
    print("\n=== 右键菜单：批量部分失败记账 ===")
    class Entry:
        def __init__(self, name):
            self.display = name
            self.group = "g"
            self.kind = "file"

        def command_path(self):
            return ""

        def signature(self):
            return (self.group, self.display)

        def to_dict(self):
            return {"display": self.display, "group": self.group, "kind": self.kind}

    first, second = Entry("one"), Entry("two")
    original_ops = contextmenu_core.disable_operations
    original_apply = contextmenu_core._apply_results
    original_save = contextmenu_core.save_disabled
    saved = []
    try:
        contextmenu_core.disable_operations = lambda entry: (
            [{"action": "x"}], entry.to_dict(), "")
        contextmenu_core._apply_results = lambda operations: (
            True, "", [{"ok": True}, {"ok": False, "error": "boom"}])
        contextmenu_core.save_disabled = lambda entries: saved.append(list(entries))
        disabled = []
        ok, error = contextmenu_core.disable_many([first, second], disabled)
        check("部分失败整体返回 False", ok is False and "boom" in error)
        check("成功的那条仍写入备份列表",
              [entry.display for entry in disabled] == ["one"])
        check("成功部分已落盘", saved and len(saved[-1]) == 1)
    finally:
        contextmenu_core.disable_operations = original_ops
        contextmenu_core._apply_results = original_apply
        contextmenu_core.save_disabled = original_save


def main():
    test_clipboard_digest()
    test_note_ids()
    test_rename_safety()
    test_crawler_fixes()
    test_jsonata_errors()
    test_url_and_sniff()
    test_contextmenu_partial()
    print("\n" + "=" * 56)
    if FAILED:
        print("失败 %d 项，通过 %d 项：" % (len(FAILED), PASS))
        for name in FAILED:
            print("  ✗ %s" % name)
        return 1
    print("全部通过：%d 项" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
