# -*- coding: utf-8 -*-
"""快捷便签的数据层：便签模型与本地 JSON 存取。

便签存成单个 JSON 文件，每次改动整体重写 —— 便签量级很小（几十条），
整写比维护增量日志简单可靠得多。写盘走「临时文件 + 替换」，
中途断电也不会把原文件写坏。
"""

import json
import os
import time
import uuid

import app_config


class Note:
    """一条便签。"""

    def __init__(self, title="", content="", created=None, updated=None,
                 pinned=False, note_id=None):
        self.title = title
        self.content = content
        self.created = created or time.time()
        self.updated = updated or self.created
        self.pinned = pinned
        self.note_id = note_id or uuid.uuid4().hex[:12]

    def display_title(self):
        """列表里显示的名字：没填标题就用正文首行。"""
        if self.title.strip():
            return self.title.strip()
        first = self.content.strip().split("\n")[0] if self.content.strip() else ""
        if first:
            limit = app_config.NOTE_PREVIEW_CHARS
            return first[:limit] + ("…" if len(first) > limit else "")
        return "空便签"

    def preview(self):
        """正文摘要，跳过第一行（第一行已经在标题里体现过）。"""
        lines = [line for line in self.content.split("\n")[1:] if line.strip()]
        if not lines:
            return ""
        text = " ".join(lines)[:app_config.NOTE_PREVIEW_CHARS * 2]
        return text

    def char_count(self):
        return len(self.content)

    def to_dict(self):
        return {
            "note_id": self.note_id,
            "title": self.title,
            "content": self.content,
            "created": self.created,
            "updated": self.updated,
            "pinned": self.pinned,
        }

    @staticmethod
    def from_dict(data):
        return Note(
            title=data.get("title", ""),
            content=data.get("content", ""),
            created=data.get("created", 0),
            updated=data.get("updated", 0),
            pinned=data.get("pinned", False),
            note_id=data.get("note_id"),
        )


class NoteStore:
    """便签集合 + 落盘。"""

    def __init__(self):
        self.notes = []

    def load(self):
        """从文件读。文件不存在或损坏时给一条空白便签，界面不会是空的。"""
        path = app_config.NOTES_FILE
        if not os.path.exists(path):
            self.notes = [Note(content="")]
            return self.notes
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            # 损坏时先备份，再给一条空便签，别让用户以为数据没了
            self.backup_broken(path)
            self.notes = [Note(content="")]
            return self.notes

        notes = [Note.from_dict(entry) for entry in data if isinstance(entry, dict)]
        self.notes = notes or [Note(content="")]
        self._dedupe_ids()
        return self.notes

    def _dedupe_ids(self):
        """修复老版本按毫秒时间戳生成 id 留下的重复值。"""
        seen = set()
        for note in self.notes:
            if not note.note_id or note.note_id in seen:
                note.note_id = uuid.uuid4().hex[:12]
            seen.add(note.note_id)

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
        data = [note.to_dict() for note in self.notes]
        temp = app_config.NOTES_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(temp, app_config.NOTES_FILE)

    def ordered(self):
        """固定项在前，然后按更新时间从新到旧。"""
        result = sorted(self.notes, key=lambda one: one.updated, reverse=True)
        result.sort(key=lambda one: not one.pinned)
        return result

    def search(self, keyword):
        """按标题和正文搜索，忽略大小写。"""
        keyword = keyword.strip().lower()
        if not keyword:
            return self.ordered()
        return [note for note in self.ordered()
                if keyword in note.title.lower() or keyword in note.content.lower()]

    def find(self, note_id):
        for note in self.notes:
            if note.note_id == note_id:
                return note
        return None

    def add(self):
        note = Note(content="")
        self.notes.append(note)
        return note

    def remove(self, note):
        if note in self.notes and len(self.notes) > 1:
            self.notes.remove(note)
            return True
        return False

    def toggle_pin(self, note):
        note.pinned = not note.pinned
        return note.pinned

    def counts(self):
        return {
            "total": len(self.notes),
            "pinned": sum(1 for note in self.notes if note.pinned),
            "chars": sum(note.char_count() for note in self.notes),
        }
