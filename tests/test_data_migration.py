# -*- coding: utf-8 -*-
"""旧数据目录迁移测试：%APPDATA%\\HillTools -> 项目 data/。

用法：
    venv\\Scripts\\python.exe tests\\test_data_migration.py
"""

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app_config

PASS = 0
FAILED = []


def check(name, condition, detail=""):
    global PASS
    if condition:
        PASS += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def test_migration():
    print("\n=== 旧数据目录迁移 ===")
    old_dir = app_config.LEGACY_DATA_DIR
    new_dir = app_config.DATA_DIR
    moved_before = app_config.LAST_MIGRATION_MOVED
    errors_before = app_config.LAST_MIGRATION_ERRORS
    with tempfile.TemporaryDirectory() as root:
        old = os.path.join(root, "old")
        new = os.path.join(root, "new")
        write(os.path.join(old, "notes.json"), "old notes")
        write(os.path.join(old, "clipboard_images", "a.png"), "png")
        write(os.path.join(old, "skill_paths", "demo_1", "SKILL.md"), "skill")
        write(os.path.join(old, "uac_work", "job_x", "job.json"), "{}")
        write(os.path.join(old, "same.json"), "same")
        write(os.path.join(old, "diff.json"), "old diff")
        write(os.path.join(old, "newer.json"), "old newer")
        write(os.path.join(new, "same.json"), "same")
        write(os.path.join(new, "diff.json"), "new diff")
        write(os.path.join(new, "newer.json"), "new older")
        os.utime(os.path.join(old, "newer.json"), (time.time() + 100,
                                                   time.time() + 100))

        app_config.LEGACY_DATA_DIR = old
        app_config.DATA_DIR = new
        try:
            moved, errors = app_config.migrate_legacy_data()
            check("没有错误", errors == [], errors)
            check("数据已搬过来", read(os.path.join(new, "notes.json")) == "old notes")
            check("子目录图片已搬过来",
                  os.path.exists(os.path.join(new, "clipboard_images", "a.png")))
            check("skill_paths 目录已搬过来",
                  os.path.exists(os.path.join(new, "skill_paths", "demo_1", "SKILL.md")))
            check("uac_work 临时目录不迁移",
                  not os.path.exists(os.path.join(new, "uac_work")))
            check("内容相同的旧文件被删除",
                  not os.path.exists(os.path.join(old, "same.json"))
                  and read(os.path.join(new, "same.json")) == "same")
            check("内容不同的新文件不覆盖",
                  read(os.path.join(new, "diff.json")) == "new diff")
            check("内容不同的旧文件保留为 .legacy",
                  read(os.path.join(new, "diff.json.legacy")) == "old diff")
            check("旧文件更新时以旧文件为准",
                  read(os.path.join(new, "newer.json")) == "old newer")
            check("旧文件更新时新位置旧版本也保留",
                  read(os.path.join(new, "newer.json.legacy")) == "new older")
            check("旧目录已清理掉", not os.path.exists(old))
            check("迁移计数包含搬过来的文件", moved >= 4, moved)
            check("返回结果保存到全局",
                  app_config.LAST_MIGRATION_MOVED == moved
                  and app_config.LAST_MIGRATION_ERRORS == [])
        finally:
            app_config.LEGACY_DATA_DIR = old_dir
            app_config.DATA_DIR = new_dir
            app_config.LAST_MIGRATION_MOVED = moved_before
            app_config.LAST_MIGRATION_ERRORS = errors_before


def test_default_data_dir():
    print("\n=== 默认数据目录 ===")
    expected = os.path.join(app_config.PROJECT_ROOT, "data")
    if os.environ.get("HILLTOOLS_DATA_DIR"):
        return
    check("默认数据目录在项目根目录 data/",
          os.path.normcase(os.path.abspath(app_config.DATA_DIR))
          == os.path.normcase(os.path.abspath(expected)),
          app_config.DATA_DIR)


def main():
    test_migration()
    test_default_data_dir()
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
