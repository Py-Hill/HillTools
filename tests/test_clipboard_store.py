# -*- coding: utf-8 -*-
"""剪贴板历史的容量与淘汰规则测试。

这里盯的是一个真实发生过的 bug：trim() 从**旧到新**遍历，结果存满之后
留住的是最旧的一批、把刚复制的丢掉 —— 现象是剪贴板历史彻底不再更新，
永远停在最早的 N 条。改动 trim() 或上限相关逻辑后必跑。

不碰磁盘上的真实存档：Store 的存取走临时文件。

运行：venv\\Scripts\\python.exe tests\\test_clipboard_store.py
"""

import os
import sys
import tempfile
import time
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app_config
from tools.clipboard_core import ClipItem, ClipStore

PASSED = 0
FAILED = []


def check(name, condition, detail=""):
    global PASSED
    if condition:
        PASSED += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def make(index, pinned=False, kind="text"):
    """造一条测试条目。text 用「第N条」便于断言。"""
    item = ClipItem(kind=kind, text="第%d条" % index,
                    created=time.time() + index, pinned=pinned)
    item.digest = "digest-%d" % index
    return item


def section(title):
    print("\n=== %s ===" % title)


def test_trim_keeps_newest():
    """核心回归：存满之后必须留下最新的，而不是最旧的。"""
    section("容量淘汰：留新不留旧")

    store = ClipStore(max_items=5)
    for index in range(1, 9):
        store.add(make(index))

    texts = [item.text for item in store.items]
    check("上限 5 复制 8 条后剩 5 条", len(store.items) == 5, str(texts))
    check("留下的是最新的 5 条",
          texts == ["第8条", "第7条", "第6条", "第5条", "第4条"], str(texts))
    check("最新的排在最前", store.items[0].text == "第8条", str(texts))

    # 隔一段时间再来一条，必须仍然进得来
    for index in range(9, 15):
        store.add(make(index))
    texts = [item.text for item in store.items]
    check("持续复制时列表一直在更新",
          texts == ["第14条", "第13条", "第12条", "第11条", "第10条"], str(texts))
    check("长度始终不超上限", len(store.items) == 5, str(len(store.items)))


def test_pinned_counts_toward_limit():
    """固定项占名额，但优先保留。"""
    section("固定项：占名额、优先保留")

    store = ClipStore(max_items=5)
    for index in (1, 2, 3):
        store.add(make(index, pinned=True))
    for index in range(4, 12):
        store.add(make(index))

    pinned = sorted(item.text for item in store.items if item.pinned)
    loose = [item.text for item in store.items if not item.pinned]
    check("总数不超过上限", len(store.items) == 5, str(len(store.items)))
    check("三条固定项全在", pinned == ["第1条", "第2条", "第3条"], str(pinned))
    check("普通条目留最新的、补满名额",
          loose == ["第11条", "第10条"], str(loose))
    check("固定项排在前面（排序口径）",
          store.search("")[0].pinned and store.search("")[1].pinned)


def test_pinned_exceeds_limit():
    """固定项本身就超过上限时，全部保留，不放普通条目进来。"""
    section("固定项超过上限")

    store = ClipStore(max_items=2)
    for index in range(1, 6):
        store.add(make(index, pinned=True))
    store.add(make(9))

    check("固定项全保留", len(store.items) == 5, str(len(store.items)))
    check("普通条目一条都不留",
          all(item.pinned for item in store.items),
          str([(i.text, i.pinned) for i in store.items]))


def test_set_max_items():
    """调小上限：丢最旧的普通条目。"""
    section("调小上限")

    store = ClipStore(max_items=6)
    store.add(make(1, pinned=True))
    for index in range(2, 7):
        store.add(make(index))

    removed = store.set_max_items(3)
    texts = [item.text for item in store.items]
    check("总数收敛到新上限", len(store.items) == 3, str(texts))
    check("返回值是删掉的条数", removed == 3, str(removed))
    check("固定项保留", any(item.pinned for item in store.items), str(texts))
    check("留下的是较新的", "第6条" in texts and "第2条" not in texts, str(texts))

    # 上限最小为 1
    store.set_max_items(0)
    check("上限有下限 1", store.max_items == 1, str(store.max_items))


def test_dedup():
    """连续复制同样的内容不算新条目。"""
    section("去重")

    store = ClipStore(max_items=5)
    store.add(make(1))
    again = store.add(make(1))
    store.add(make(2))

    check("重复内容返回 False", again is False)
    texts = [item.text for item in store.items]
    check("重复的不入列", texts == ["第2条", "第1条"], str(texts))


def test_empty_and_clear():
    section("空列表与清空")

    store = ClipStore(max_items=3)
    check("空列表 trim 不报错", store.trim() is None)

    store.add(make(1, pinned=True))
    store.add(make(2))
    store.clear(keep_pinned=True)
    check("清空保留固定项", [i.text for i in store.items] == ["第1条"],
          str([i.text for i in store.items]))

    store.add(make(3))
    store.clear(keep_pinned=False)
    check("强制清空清干净", store.items == [], str(store.items))


def test_persistence():
    """存取往返：上限要跟着一起存，读回来能接上。"""
    section("持久化")

    handle, path = tempfile.mkstemp(suffix=".json")
    os.close(handle)
    os.remove(path)
    original = app_config.CLIPBOARD_FILE
    try:
        app_config.CLIPBOARD_FILE = path

        store = ClipStore(max_items=4)
        for index in range(1, 7):
            store.add(make(index))
        store.save()

        loaded = ClipStore()
        loaded.load()
        check("上限被持久化", loaded.max_items == 4, str(loaded.max_items))
        check("条目数不超过上限", len(loaded.items) <= 4, str(len(loaded.items)))
        check("最新的在列表里",
              any(item.text == "第6条" for item in loaded.items),
              str([i.text for i in loaded.items]))

        # 存档不存在时给默认值，不能崩
        os.remove(path)
        fresh = ClipStore()
        fresh.load()
        check("无存档时用默认上限",
              fresh.max_items == app_config.CLIPBOARD_MAX_ITEMS,
              str(fresh.max_items))
    finally:
        app_config.CLIPBOARD_FILE = original
        if os.path.exists(path):
            os.remove(path)


def test_image_file_cleanup():
    """被淘汰的图片，文件要一起删掉，不能留垃圾。"""
    section("淘汰图片时清理文件")

    handle, path = tempfile.mkstemp(suffix=".png")
    os.write(handle, b"\x89PNG\r\n\x1a\n" + b"x" * 64)
    os.close(handle)

    store = ClipStore(max_items=1)
    image = ClipItem(kind="image", image_path=path, created=time.time())
    image.digest = "img-1"
    store.add(image)
    check("图片文件已记录", os.path.exists(path))

    store.add(make(2))
    check("图片被淘汰后文件也删了", not os.path.exists(path))


def test_image_path_remap():
    """旧数据目录迁移后，clipboard.json 里的绝对图片路径要按文件名找回。"""
    section("图片路径迁移兼容")
    original_file = app_config.CLIPBOARD_FILE
    original_dir = app_config.CLIPBOARD_IMAGE_DIR
    with tempfile.TemporaryDirectory() as root:
        image_dir = os.path.join(root, "clipboard_images")
        os.makedirs(image_dir)
        image_name = "abc123.png"
        with open(os.path.join(image_dir, image_name), "wb") as handle:
            handle.write(b"png")
        archive = os.path.join(root, "clipboard.json")
        with open(archive, "w", encoding="utf-8") as handle:
            json.dump({
                "max_items": 10,
                "items": [{
                    "kind": "image",
                    "image_path": r"C:\Old\AppData\HillTools\clipboard_images\%s"
                                  % image_name,
                    "width": 10,
                    "height": 10,
                    "created": time.time(),
                    "pinned": False,
                    "digest": "img-1",
                }],
            }, handle)
        app_config.CLIPBOARD_FILE = archive
        app_config.CLIPBOARD_IMAGE_DIR = image_dir
        try:
            store = ClipStore()
            store.load()
            check("按文件名找回迁移后的图片",
                  len(store.items) == 1
                  and store.items[0].image_path == os.path.join(image_dir, image_name),
                  str([item.image_path for item in store.items]))
        finally:
            app_config.CLIPBOARD_FILE = original_file
            app_config.CLIPBOARD_IMAGE_DIR = original_dir


def main():
    test_trim_keeps_newest()
    test_pinned_counts_toward_limit()
    test_pinned_exceeds_limit()
    test_set_max_items()
    test_dedup()
    test_empty_and_clear()
    test_persistence()
    test_image_file_cleanup()
    test_image_path_remap()

    print("\n" + "=" * 56)
    if FAILED:
        print("失败 %d 项，通过 %d 项：" % (len(FAILED), PASSED))
        for item in FAILED:
            print("  ✗ %s" % item)
        return 1
    print("全部通过：%d 项" % PASSED)
    return 0


if __name__ == "__main__":
    sys.exit(main())
