# -*- coding: utf-8 -*-
"""剪贴板历史的数据层：条目模型、去重、持久化。

图片不直接存 JSON（base64 会把文件撑得很大），而是单独存成 PNG，
JSON 里只记路径和缩略图尺寸。
"""

import hashlib
import json
import os
import time
import uuid

import app_config


def ensure_dirs():
    os.makedirs(app_config.DATA_DIR, exist_ok=True)
    os.makedirs(app_config.CLIPBOARD_IMAGE_DIR, exist_ok=True)


def digest_text(text):
    """给整段文本算指纹。

    以前只取前 4KB：两段很长、开头相同的文本会得到同一个指纹，
    后一段就被当成重复内容丢掉了。单条文本最多 10 万字，全量哈希很快。
    """
    return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()


def digest_image(png_bytes):
    return hashlib.sha1(png_bytes).hexdigest()


class ClipItem:
    """一条剪贴板记录。kind 为 text 或 image。"""

    def __init__(self, kind, text="", image_path="", width=0, height=0,
                 created=None, pinned=False, digest=""):
        self.kind = kind
        self.text = text
        self.image_path = image_path
        self.width = width
        self.height = height
        self.created = created or time.time()
        self.pinned = pinned
        self.digest = digest

    def preview(self, limit=None):
        """列表里显示的一行摘要。"""
        limit = limit or app_config.CLIPBOARD_PREVIEW_CHARS
        if self.kind == "image":
            return f"[图片] {self.width}×{self.height}"
        flat = " ".join(self.text.split())
        if len(flat) > limit:
            return flat[:limit] + "…"
        return flat or "(空白)"

    def size_text(self):
        if self.kind == "image":
            try:
                size = os.path.getsize(self.image_path)
            except OSError:
                return "-"
            if size >= 1024 * 1024:
                return f"{size / 1048576:.1f} MB"
            if size >= 1024:
                return f"{size / 1024:.1f} KB"
            return f"{size} B"
        count = len(self.text)
        if count > 999:
            return f"{count / 1000:.1f}k 字"
        return f"{count} 字"

    def to_dict(self):
        return {
            "kind": self.kind,
            "text": self.text,
            "image_path": self.image_path,
            "width": self.width,
            "height": self.height,
            "created": self.created,
            "pinned": self.pinned,
            "digest": self.digest,
        }

    @staticmethod
    def from_dict(data):
        return ClipItem(
            kind=data.get("kind", "text"),
            text=data.get("text", ""),
            image_path=data.get("image_path", ""),
            width=data.get("width", 0),
            height=data.get("height", 0),
            created=data.get("created", 0),
            pinned=data.get("pinned", False),
            digest=data.get("digest", ""),
        )


class ClipStore:
    """条目列表 + 落盘。固定项不参与上限淘汰。"""

    def __init__(self, max_items=None):
        self.items = []
        # 上限跟着实例走，用户可以随时改，改完立即生效并落盘
        self.max_items = max_items or app_config.CLIPBOARD_MAX_ITEMS

    def add(self, item):
        """新条目插到最前。与上一条内容相同时跳过（复制两遍不算两条）。

        返回 True 表示真的新增了。
        """
        if item.digest:
            for existing in self.items[:3]:
                if existing.digest == item.digest and existing.kind == item.kind:
                    existing.created = item.created
                    return False
        self.items.insert(0, item)
        self.trim()
        return True

    def set_max_items(self, value):
        """改上限并立即裁剪，返回这次删掉了多少条。"""
        before = len(self.items)
        self.max_items = max(1, int(value))
        self.trim()
        return before - len(self.items)

    def trim(self):
        """超出上限时丢掉最旧的，保证新复制的内容一定进得来。

        两条规则：
          1. 从**新到旧**遍历（self.items[0] 是最新的），先到先留。
             之前是从旧到新遍历的，结果留住了最旧的一批、把刚复制的丢掉 ——
             现象就是存满之后剪贴板历史彻底不再更新，一直停在最早的 50 条。
          2. 固定项优先保留，但**占名额**：总数不超过上限。
             极限情况是固定项本身就超过了上限（比如上限 3 条、固定了 5 条），
             这时全部固定项都留着、普通条目一条不留 —— 固定是用户的明确意图，
             不能因为调小了上限就把它们删掉。

        遍历两遍是刻意的：先数出固定项占掉多少名额，才知道还能留几条普通的。
        一遍遍历做不到 —— 固定项可能散落在任何位置。
        """
        limit = self.max_items
        pinned = [item for item in self.items if item.pinned]
        room = max(0, limit - len(pinned))

        keep = []
        for item in self.items:
            if item.pinned:
                keep.append(item)
            elif room > 0:
                keep.append(item)
                room -= 1
            else:
                remove_image_file(item)
        self.items = keep

    def remove(self, item):
        if item in self.items:
            self.items.remove(item)
            remove_image_file(item)

    def clear(self, keep_pinned=True):
        """清空历史。默认保留固定项。"""
        if keep_pinned:
            keep = []
            for item in self.items:
                if item.pinned:
                    keep.append(item)
                else:
                    remove_image_file(item)
            self.items = keep
        else:
            for item in self.items:
                remove_image_file(item)
            self.items = []

    def toggle_pin(self, item):
        item.pinned = not item.pinned

    def search(self, keyword, only_pinned=False):
        """按关键词过滤，忽略大小写。

        排序：固定项优先，其次按时间从新到旧。用 created 而不是列表
        顺序，这样从文件载入或外部改动后顺序依然正确。
        """
        result = []
        keyword = keyword.strip().lower()
        # 分两段排：固定的在前，各自内部按时间从新到旧
        ordered = sorted(self.items, key=lambda one: one.created, reverse=True)
        ordered.sort(key=lambda one: not one.pinned)
        for item in ordered:
            if only_pinned and not item.pinned:
                continue
            if keyword and keyword not in item.preview(limit=100000).lower():
                continue
            result.append(item)
        return result

    def counts(self):
        images = sum(1 for item in self.items if item.kind == "image")
        return {
            "total": len(self.items),
            "text": len(self.items) - images,
            "image": images,
            "pinned": sum(1 for item in self.items if item.pinned),
        }

    # ---------------- 持久化 ----------------
    def save(self):
        ensure_dirs()
        # 上限跟条目存在一起，下次打开还是用户设的那个值
        payload = {
            "max_items": self.max_items,
            "items": [item.to_dict() for item in self.items],
        }
        temp = app_config.CLIPBOARD_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(temp, app_config.CLIPBOARD_FILE)

    def load(self):
        ensure_dirs()
        if not os.path.exists(app_config.CLIPBOARD_FILE):
            self.items = []
            return 0
        try:
            with open(app_config.CLIPBOARD_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            # 兼容早期只存一个列表的格式
            if isinstance(data, list):
                entries = data
            elif isinstance(data, dict):
                entries = data.get("items", [])
                saved_max = data.get("max_items")
                if saved_max is not None:
                    self.max_items = max(1, int(saved_max))
            else:
                raise ValueError("存档格式不对")
            if not isinstance(entries, list):
                raise ValueError("条目列表格式不对")

            loaded = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                item = ClipItem.from_dict(entry)
                if item.kind == "image":
                    if not os.path.exists(item.image_path or ""):
                        # 数据目录迁移过（%APPDATA% -> 项目 data/）后，旧存档里的
                        # image_path 还是绝对路径；按文件名到新的图片目录里找回来。
                        filename = os.path.basename(item.image_path or "")
                        candidate = os.path.join(app_config.CLIPBOARD_IMAGE_DIR,
                                                 filename) if filename else ""
                        if not candidate or not os.path.exists(candidate):
                            # 图片文件被外部删掉的记录直接丢弃，免得列表里点开是空白
                            continue
                        item.image_path = candidate
                loaded.append(item)
        except Exception:
            self.items = []
            return 0
        self.items = loaded
        self.trim()
        return len(self.items)


def remove_image_file(item):
    if item.kind != "image" or not item.image_path:
        return
    try:
        if os.path.exists(item.image_path):
            os.remove(item.image_path)
    except OSError:
        pass


def save_image_bytes(png_bytes, digest):
    """把 PNG 落盘，返回路径。"""
    ensure_dirs()
    # 文件名带随机后缀：同一条图片过一阵再复制一次、又没被去重时，
    # 两条记录不能共用同一个 PNG，否则删掉其中一条会把另一条也弄坏。
    name = "%s_%s.png" % (digest[:16], uuid.uuid4().hex[:8])
    path = os.path.join(app_config.CLIPBOARD_IMAGE_DIR, name)
    with open(path, "wb") as handle:
        handle.write(png_bytes)
    return path


def image_to_png_bytes(qimage):
    """QImage -> PNG bytes。"""
    from PyQt5.QtCore import QBuffer

    buffer = QBuffer()
    buffer.open(QBuffer.ReadWrite)
    qimage.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data


def png_bytes_to_image(png_bytes):
    from PyQt5.QtGui import QImage

    image = QImage()
    image.loadFromData(png_bytes, "PNG")
    return image
