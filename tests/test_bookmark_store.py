# -*- coding: utf-8 -*-
"""网址收藏夹数据层测试：URL 规范化、书签 HTML 互转、存取与去重。

不碰用户真实存档 —— 把 app_config.DATA_DIR / BOOKMARKS_FILE 指到临时目录
（模块属性在运行时才读取，所以运行期改有效）。

运行：venv\\Scripts\\python.exe tests\\test_bookmark_store.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app_config

# 必须在 import bookmark_core 之前改，虽然它也是运行期读 app_config，
# 但放在最前面最不容易出错
_TEMP_DIR = tempfile.mkdtemp(prefix="hilltools_bm_test_")
app_config.DATA_DIR = _TEMP_DIR
app_config.BOOKMARKS_FILE = os.path.join(_TEMP_DIR, "bookmarks.json")

from tools import bookmark_core as core  # noqa: E402

PASSED = 0
FAILED = []


def check(name, got, want):
    global PASSED
    if got == want:
        PASSED += 1
    else:
        FAILED.append("%s -> %r（期望 %r）" % (name, got, want))
        print("  ✗ %s -> %r（期望 %r）" % (name, got, want))


def section(title):
    print("\n=== %s ===" % title)


# ============================================================
# 一、URL 规范化
# ============================================================

def test_normalize():
    section("URL 规范化")

    check("补 https", core.normalize_url("github.com/a/b"),
          "https://github.com/a/b")
    check("已有协议不动", core.normalize_url("http://example.com"),
          "http://example.com")
    check("带端口", core.normalize_url("localhost:8080"),
          "https://localhost:8080")
    check("空串", core.normalize_url("  "), "")

    # 这些贴进浏览器没有意义，必须拒绝
    check("javascript 拒绝", core.normalize_url("javascript:alert(1)"), "")
    check("data 拒绝", core.normalize_url("data:text/html,hi"), "")
    check("不像网址拒绝", core.normalize_url("not a url"), "")
    check("没有点拒绝", core.normalize_url("没有点"), "")

    check("取域名", core.host_of("https://www.github.com/a/b"), "github.com")
    check("取域名（无协议）", core.host_of("example.com/x"), "example.com")


# ============================================================
# 二、浏览器书签 HTML
# ============================================================

SAMPLE = '''<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<DL><p>
    <DT><H3>书签栏</H3>
    <DL><p>
        <DT><A HREF="https://github.com/microsoft/terminal">Terminal &amp; Console</A>
        <DT><A HREF="https://example.com/a?b=1&amp;c=2">带参数的</A>
        <DD>描述文字
    </DL><p>
</DL><p>
'''


def test_bookmarks_html():
    section("浏览器书签 HTML")

    links = core.parse_bookmarks_html(SAMPLE)
    check("解析出 2 条", len(links), 2)
    # HTMLParser 传 convert_charrefs=True，实体自动还原
    check("实体已解", links[0]["title"], "Terminal & Console")
    check("URL 里的 &amp; 已还原", links[1]["url"],
          "https://example.com/a?b=1&c=2")

    check("javascript 书签被过滤",
          core.parse_bookmarks_html('<A HREF="javascript:void(0)">x</A>'), [])
    check("chrome:// 被过滤",
          core.parse_bookmarks_html('<A HREF="chrome://settings">x</A>'), [])
    check("空文本不崩", core.parse_bookmarks_html(""), [])
    # 截断的 HTML 是最常见的坏输入（文件没下完），不能抛异常
    check("坏 HTML 不崩", isinstance(core.parse_bookmarks_html("<a href="), list),
          True)


def test_export_roundtrip():
    section("导出再导入")

    store = core.BookmarkStore()
    store.load()
    store.add(title="GitHub", url="https://github.com", note="代码托管")
    store.add(title="", url="https://example.com", note="")

    exported = core.to_bookmarks_html(store.ordered())
    check("导出的文件名头正确",
          exported.startswith("<!DOCTYPE NETSCAPE-Bookmark-file-1>"), True)

    back = core.parse_bookmarks_html(exported)
    check("往返条数一致", len(back), 2)
    check("往返网址一致",
          sorted(item["url"] for item in back),
          sorted(one.url for one in store.bookmarks))


# ============================================================
# 三、存取
# ============================================================

def test_store():
    section("存取")

    path = app_config.BOOKMARKS_FILE
    if os.path.exists(path):
        os.remove(path)

    store = core.BookmarkStore()
    store.load()
    check("文件不存在时是空列表（收藏夹空着是正常状态）", store.bookmarks, [])

    one = store.add(title="PyPI", url="https://pypi.org", note="包索引")
    store.save()
    check("读回来 1 条", len(core.BookmarkStore().load() or []), 1)

    reloaded = core.BookmarkStore()
    reloaded.load()
    check("备注保留", reloaded.find(one.bookmark_id).note, "包索引")

    check("没填标题时用域名",
          reloaded.add(title="", url="https://example.com").display_title(),
          "example.com")

    section("搜索")
    check("搜标题", len(reloaded.search("pypi")), 1)
    check("搜网址", len(reloaded.search("pypi.org")), 1)
    check("搜备注", len(reloaded.search("包索引")), 1)
    check("搜不存在的", len(reloaded.search("zzz")), 0)
    check("空关键词返回全部", len(reloaded.search("")), len(reloaded.bookmarks))


def test_dedupe():
    section("去重（导入时最要紧）")

    store = core.BookmarkStore()
    store.load()
    store.bookmarks = []
    store.add(title="GitHub", url="github.com")     # 手填的，没写协议

    # 浏览器导出的永远带协议 —— 这两条必须认成同一条，
    # 否则每导入一次就多一份重复（我第一版就是这么错的）
    check("手填 vs 导入的算同一条", store.has_url("https://github.com"), True)
    check("尾斜杠算同一条", store.has_url("https://github.com/"), True)
    check("大小写不敏感", store.has_url("HTTPS://GITHUB.COM"), True)
    check("没收藏的查不到", store.has_url("https://nothere.com"), False)
    check("非法 URL 不算命中", store.has_url("not a url"), False)


def test_unique_ids():
    section("唯一 id（曾经导致「选 A 删 B」）")

    # 老版本用「创建时间毫秒数」当 id。导入浏览器书签是个紧循环，
    # 几十上百条挤在同一毫秒里，id 全一样 —— 之后按 id 查找永远命中第一条，
    # 用户点选 A、删掉的却是 B。改成 uuid 后必须整批都不同。
    store = core.BookmarkStore()
    store.bookmarks = []
    ids = [store.add(title="t%d" % i, url="https://a%d.com" % i).bookmark_id
           for i in range(500)]
    check("连续新建 500 条 id 全不同", len(set(ids)), 500)

    # 已经存坏的老数据：加载时要把重复的 id 拆开，不能让那批条目永远选不中
    import json
    legacy = [{"bookmark_id": "1700000000000", "title": name,
               "url": "https://%s.com" % name.lower(), "created": 1, "updated": 1}
              for name in ("A", "B", "C")]
    with open(app_config.BOOKMARKS_FILE, "w", encoding="utf-8") as handle:
        json.dump(legacy, handle)

    repaired = core.BookmarkStore()
    repaired.load()
    new_ids = [one.bookmark_id for one in repaired.bookmarks]
    check("重复 id 已拆开", len(set(new_ids)), 3)
    check("条目一条没少", len(repaired.bookmarks), 3)
    check("每条都能按 id 找回自己",
          [repaired.find(bid).title for bid in new_ids], ["A", "B", "C"])


def test_categories():
    section("分类")

    store = core.BookmarkStore()
    store.bookmarks = []
    store.add(title="a", url="https://a.com", category="GitHub")
    store.add(title="b", url="https://b.com", category="工具站")
    store.add(title="c", url="https://c.com")

    check("不筛就是全部", len(store.search("")), 3)
    check("按分类筛", len(store.search("", "GitHub")), 1)
    check("筛未分类", len(store.search("", "")), 1)
    check("分类 + 关键词同时生效", len(store.search("a", "GitHub")), 1)
    check("分类不存在时为空", len(store.search("", "没有这个")), 0)
    check("分类统计", store.categories(),
          {"GitHub": 1, "工具站": 1, "": 1})

    # 浏览器的目录就是分类
    html_text = ('<DL><p><DT><H3>书签栏</H3><DL><p>'
                 '<DT><A HREF="https://a.com">A</A><DD>说明文字'
                 '<DT><H3>子目录</H3><DL><p>'
                 '<DT><A HREF="https://b.com">B</A>'
                 '</DL><p></DL><p></DL><p>')
    links = core.parse_bookmarks_html(html_text)
    check("顶层目录成为分类", links[0]["category"], "书签栏")
    check("嵌套目录连成完整路径", links[1]["category"], "书签栏 / 子目录")
    check("<DD> 描述成为备注", links[0]["note"], "说明文字")

    # 目录闭合之后，后面的条目不该还挂着那个分类
    closed = ('<DL><p><DT><H3>X</H3><DL><p>'
              '<DT><A HREF="https://a.com">a</A></DL><p>'
              '<DT><A HREF="https://b.com">b</A></DL><p>')
    check("目录闭合后分类清空",
          [item["category"] for item in core.parse_bookmarks_html(closed)],
          ["X", ""])

    # 导出按分类分目录，导回去分类不丢
    exported = core.to_bookmarks_html(store.ordered())
    check("导出里有 GitHub 目录", "<H3>GitHub</H3>" in exported, True)
    back = core.parse_bookmarks_html(exported)
    check("往返后分类还在",
          sorted(item["category"] for item in back),
          sorted(["GitHub", "工具站", ""]))


def test_broken_file():
    section("坏文件处理")

    path = app_config.BOOKMARKS_FILE
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{这不是 JSON")

    store = core.BookmarkStore()
    store.load()
    check("坏文件读成空列表，不抛异常", store.bookmarks, [])
    check("坏文件已备份成 .broken", os.path.exists(path + ".broken"), True)

    store.add(title="恢复后", url="https://a.com")
    store.save()
    again = core.BookmarkStore()
    again.load()
    check("坏文件之后仍能正常写读", len(again.bookmarks), 1)


def main():
    test_normalize()
    test_bookmarks_html()
    test_export_roundtrip()
    test_store()
    test_dedupe()
    test_unique_ids()
    test_categories()
    test_broken_file()

    print("\n" + "=" * 56)
    if FAILED:
        print("失败 %d 项，通过 %d 项：" % (len(FAILED), PASSED))
        for line in FAILED:
            print("  ✗ " + line)
        return 1
    print("全部通过：%d 项" % PASSED)
    return 0


if __name__ == "__main__":
    sys.exit(main())
