# -*- coding: utf-8 -*-
"""网址收藏夹的数据层：收藏模型、本地 JSON 存取、浏览器书签互转。

收藏量级很小（几十到几百条），跟便签一样每次整体重写，
写盘走「临时文件 + 替换」，中途断电不会把原文件写坏。
"""

import html
import json
import os
import time
import uuid
from html.parser import HTMLParser

import app_config


def new_id():
    """收藏的唯一标识。

    以前用的是「创建时间毫秒数」，导入浏览器书签时会出事：导入是个紧循环，
    几十上百条挤在同一毫秒里，生成的 id 全一样。之后按 id 查找（选中、编辑、
    删除都靠它）永远命中第一条 —— 表现就是「选的是 A，删掉的是 B」。
    用户实测导入 98 条后踩到了。

    uuid4 不依赖时钟，紧循环里也不可能撞。
    """
    return uuid.uuid4().hex[:12]


def normalize_url(text):
    """把用户填的网址补成可打开的完整 URL。

    只补协议前缀，不做别的规范化 —— 把 github.com/a 和 github.com/a/
    当成不同条目是可以接受的，擅自去尾斜杠反而可能改坏本来有意义的地址。
    返回空串表示看起来不像网址。
    """
    url = (text or "").strip()
    if not url:
        return ""
    # javascript: / data: 这类贴进浏览器没意义的，直接拒绝
    lowered = url.lower()
    for scheme in ("javascript:", "data:", "vbscript:"):
        if lowered.startswith(scheme):
            return ""
    if "://" not in url:
        url = "https://" + url
    rest = url.split("://", 1)[1]
    if not rest or " " in rest:
        return ""
    host = rest.split("/", 1)[0]
    # 主机名至少要像那么回事：通常带点，localhost 和带端口的也算
    if "." not in host.split(":")[0] and host.split(":")[0].lower() != "localhost":
        return ""
    return url


def host_of(url):
    """从 URL 里取主机名，只为显示用。"""
    text = (url or "").strip()
    if "://" in text:
        text = text.split("://", 1)[1]
    host = text.split("/", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


class Bookmark:
    """一条收藏。"""

    def __init__(self, title="", url="", note="", category="",
                 created=None, updated=None, bookmark_id=None):
        self.title = title
        self.url = url
        self.note = note
        self.category = category
        self.created = created or time.time()
        self.updated = updated or self.created
        self.bookmark_id = bookmark_id or new_id()

    def display_title(self):
        """列表里显示的名字：没填就用域名，再不行用网址本身。"""
        if self.title.strip():
            return self.title.strip()
        return host_of(self.url) or self.url or "未命名收藏"

    def display_category(self):
        return self.category.strip() or "未分类"

    def to_dict(self):
        return {
            "bookmark_id": self.bookmark_id,
            "title": self.title,
            "url": self.url,
            "note": self.note,
            "category": self.category,
            "created": self.created,
            "updated": self.updated,
        }

    @staticmethod
    def from_dict(data):
        return Bookmark(
            title=data.get("title", ""),
            url=data.get("url", ""),
            note=data.get("note", ""),
            category=data.get("category", ""),
            created=data.get("created", 0),
            updated=data.get("updated", 0),
            bookmark_id=data.get("bookmark_id"),
        )


class BookmarkStore:
    """收藏集合 + 落盘。"""

    def __init__(self):
        self.bookmarks = []

    def load(self):
        """从文件读。文件不存在就是空的 —— 收藏夹空着是正常状态，
        不像便签那样需要塞一条占位。"""
        path = app_config.BOOKMARKS_FILE
        if not os.path.exists(path):
            self.bookmarks = []
            return self.bookmarks
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            self.backup_broken(path)
            self.bookmarks = []
            return self.bookmarks
        if not isinstance(data, list):
            self.backup_broken(path)
            self.bookmarks = []
            return self.bookmarks

        self.bookmarks = [Bookmark.from_dict(entry)
                          for entry in data if isinstance(entry, dict)]
        self._dedupe_ids()
        return self.bookmarks

    def _dedupe_ids(self):
        """把重复的 id 重新分配。

        老版本按毫秒时间戳生成 id，导入过的数据里可能有一大批重复的。
        不修的话，那批条目里有几条会永远选不中、删不掉。
        """
        seen = set()
        for one in self.bookmarks:
            if not one.bookmark_id or one.bookmark_id in seen:
                one.bookmark_id = new_id()
            seen.add(one.bookmark_id)

    def backup_broken(self, path):
        try:
            backup = path + ".broken"
            if os.path.exists(backup):
                os.remove(backup)
            os.rename(path, backup)
        except OSError:
            pass

    def save(self):
        os.makedirs(app_config.DATA_DIR, exist_ok=True)
        data = [one.to_dict() for one in self.bookmarks]
        temp = app_config.BOOKMARKS_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(temp, app_config.BOOKMARKS_FILE)

    def ordered(self):
        """按更新时间从新到旧。"""
        return sorted(self.bookmarks, key=lambda one: one.updated, reverse=True)

    def search(self, keyword, category=None):
        """按标题、网址、备注搜索；category 为 None 表示不限分类。

        category 传空串表示「只看未分类」—— 跟界面上的筛选项对应。
        """
        keyword = (keyword or "").strip().lower()
        result = []
        for one in self.ordered():
            if category is not None and one.category.strip() != category:
                continue
            if keyword:
                haystack = "%s %s %s" % (one.title.lower(), one.url.lower(),
                                         one.note.lower())
                if keyword not in haystack:
                    continue
            result.append(one)
        return result

    def categories(self):
        """{分类名: 条数}。空串这一项表示「未分类」。"""
        counts = {}
        for one in self.bookmarks:
            name = one.category.strip()
            counts[name] = counts.get(name, 0) + 1
        return counts

    def find(self, bookmark_id):
        for one in self.bookmarks:
            if one.bookmark_id == bookmark_id:
                return one
        return None

    def has_url(self, url):
        """网址是否已经收藏过。导入时用来去重。

        两边都要先 normalize：用户手填的可能是 `github.com`（没写协议），
        而浏览器导出的永远是 `https://github.com`。直接比字符串会认为这是
        两条不同的收藏，导入一次就多一份重复。
        """
        target = normalize_url(url).rstrip("/").lower()
        if not target:
            return False
        return any(normalize_url(one.url).rstrip("/").lower() == target
                   for one in self.bookmarks)

    def add(self, title="", url="", note="", category=""):
        one = Bookmark(title=title, url=url, note=note, category=category)
        self.bookmarks.append(one)
        return one

    def remove(self, one):
        if one in self.bookmarks:
            self.bookmarks.remove(one)
            return True
        return False

    def counts(self):
        return {"total": len(self.bookmarks)}


# ============================================================
# 浏览器书签（Netscape Bookmark File 格式）
# ============================================================
# Chrome / Edge / Firefox 导出的 bookmarks.html 都是这个格式：
#   <DT><H3>文件夹名</H3><DL><p>
#       <DT><A HREF="https://...">标题</A>
#       <DD>描述
#   </DL><p>
# 用标准库的 HTMLParser 解析，不引第三方依赖。


class BookmarkHtmlParser(HTMLParser):
    """从书签 HTML 里抠出 [{title, url, category, note}]。

    文件夹就是浏览器的目录，映射成收藏的「分类」。嵌套目录用 ` / ` 连成
    完整路径（`书签栏 / 开发 / Python`），跟浏览器里看到的位置一致。
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.folders = []      # 当前所在的目录链
        self._folder_frames = []   # 每层 <DL> 是否对应一个目录
        self._pending_folder = None
        self._in_folder_title = False
        self._folder_text = []

        self._in_link = False
        self._href = ""
        self._link_text = []

        # <DD> 在 Netscape 格式里通常没有闭合标签，所以只在遇到下一个
        # 标签时收尾
        self._dd_active = False
        self._dd_text = []

    # ---- 目录 ----
    def _flush_dd(self):
        if not self._dd_active:
            return
        self._dd_active = False
        note = " ".join("".join(self._dd_text).split())
        self._dd_text = []
        if note and self.links:
            self.links[-1]["note"] = note

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        self._flush_dd()
        if tag == "h3":
            self._in_folder_title = True
            self._folder_text = []
        elif tag == "dl":
            if self._pending_folder is not None:
                self.folders.append(self._pending_folder)
                self._pending_folder = None
                self._folder_frames.append(True)
            else:
                self._folder_frames.append(False)
        elif tag == "a":
            attributes = dict(attrs)
            href = (attributes.get("href") or "").strip()
            # 只有带 http(s) 的才算收藏；javascript: 书签小工具、chrome://
            # 这类导进来在别的机器上也点不开
            if not href.lower().startswith(("http://", "https://")):
                return
            self._in_link = True
            self._href = href
            self._link_text = []
        elif tag == "dd":
            self._dd_active = True
            self._dd_text = []

    def handle_data(self, data):
        if self._in_folder_title:
            self._folder_text.append(data)
        elif self._in_link:
            self._link_text.append(data)
        elif self._dd_active:
            self._dd_text.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "h3" and self._in_folder_title:
            self._in_folder_title = False
            name = " ".join("".join(self._folder_text).split())
            self._pending_folder = name or None
            self._folder_text = []
        elif tag == "dl":
            if self._folder_frames and self._folder_frames.pop():
                if self.folders:
                    self.folders.pop()
        elif tag == "a" and self._in_link:
            title = " ".join("".join(self._link_text).split())
            self.links.append({
                "title": title,
                "url": self._href,
                "category": " / ".join(self.folders),
                "note": "",
            })
            self._in_link = False
            self._href = ""
            self._link_text = []
        elif tag == "dd":
            self._flush_dd()

    def close(self):
        super().close()
        self._flush_dd()


def parse_bookmarks_html(text):
    """解析书签 HTML，返回 [{title, url, category, note}]。解析不了返回空列表。"""
    parser = BookmarkHtmlParser()
    try:
        parser.feed(text or "")
        parser.close()
    except Exception:
        # HTMLParser 极少抛异常，但真抛了也不能让整次导入崩掉
        return parser.links
    return parser.links


def to_bookmarks_html(bookmarks):
    """导出成浏览器能直接导入的 Netscape 书签文件。

    按分类分目录，跟浏览器里的组织方式一致；备注写成 <DD>。
    """
    groups = {}
    for one in bookmarks:
        groups.setdefault(one.category.strip(), []).append(one)

    lines = [
        '<!DOCTYPE NETSCAPE-Bookmark-file-1>',
        '<!-- This is an automatically generated file.',
        '     It will be read and overwritten.',
        '     DO NOT EDIT! -->',
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
        '<TITLE>Bookmarks</TITLE>',
        '<H1>Bookmarks</H1>',
        '<DL><p>',
    ]

    def write_links(items, indent):
        pad = " " * indent
        for one in items:
            title = html.escape(one.title or host_of(one.url) or one.url)
            lines.append('%s<DT><A HREF="%s">%s</A>'
                         % (pad, html.escape(one.url), title))
            if one.note.strip():
                lines.append("%s<DD>%s" % (pad, html.escape(one.note.strip())))

    # 先写无分类的，再按名字排序列出各分类 —— 顺序稳定，导出的文件可读
    write_links(groups.pop("", []), 4)
    for name in sorted(groups):
        lines.append('    <DT><H3>%s</H3>' % html.escape(name))
        lines.append('    <DL><p>')
        write_links(groups[name], 8)
        lines.append('    </DL><p>')

    lines += ['</DL><p>', '']
    return "\n".join(lines)
