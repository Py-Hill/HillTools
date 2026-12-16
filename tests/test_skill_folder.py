# -*- coding: utf-8 -*-
"""Skills 收藏：目录导入/导出与 assets/scripts 附件测试。

用法：
    venv\\Scripts\\python.exe tests\\test_skill_folder.py
"""

import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app_config
from tools import skill_core

PASS = 0
FAILED = []


def check(name, condition, detail=""):
    global PASS
    if condition:
        PASS += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def write(path, content, binary=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if binary:
        with open(path, "wb") as handle:
            handle.write(content)
    else:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)


def test_folder_roundtrip():
    print("\n=== Skill 目录：assets/scripts 导入与导出 ===")
    with tempfile.TemporaryDirectory() as root:
        skill_dir = os.path.join(root, "my-skill")
        skill_md = os.path.join(skill_dir, "SKILL.md")
        write(skill_md,
              "---\nname: 测试技能\ndescription: 验证附件\n---\n\n正文内容\n")
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(64))
        write(os.path.join(skill_dir, "assets", "icon.png"), png, binary=True)
        write(os.path.join(skill_dir, "assets", "config.yaml"), "a: 1\r\nb: 2\r\n")
        write(os.path.join(skill_dir, "assets", "nested", "data.bin"),
              b"\x00\x01\x02\xff", binary=True)
        write(os.path.join(skill_dir, "assets", "readme"), "没有扩展名的文本\n")
        script = "print('中文')\r\n# 保留 CRLF\r\n"
        write(os.path.join(skill_dir, "scripts", "run.py"), script)
        write(os.path.join(skill_dir, "Thumbs.db"), b"junk", binary=True)

        store = skill_core.SkillStore(path=os.path.join(root, "skills.json"))
        skill = store.import_skill_dir(skill_dir)
        check("名称取 frontmatter", skill.name == "测试技能", skill.name)
        expected = {
            "assets/icon.png",
            "assets/config.yaml",
            "assets/nested/data.bin",
            "assets/readme",
            "scripts/run.py",
        }
        check("assets/scripts 全部收进来", set(skill.files) == expected,
              sorted(skill.files))
        check("PNG 存成 base64",
              skill.files["assets/icon.png"]["kind"] == "base64")
        check("无扩展名文本按文本收",
              skill.files["assets/readme"]["kind"] == "text")
        check("Thumbs.db 被跳过", "Thumbs.db" not in skill.files)

        store.add(skill)
        store.save()
        loaded = skill_core.SkillStore(path=os.path.join(root, "skills.json"))
        loaded.load()
        check("存取往返附件不丢",
              len(loaded.skills) == 1
              and set(loaded.skills[0].files) == expected)
        loaded_skill = loaded.skills[0]
        check("存取往返正文正确", "正文内容" in loaded_skill.body)
        check("脚本 CRLF 原样保留",
              loaded_skill.files["scripts/run.py"]["data"] == script)

        out_dir = os.path.join(root, "out")
        saved, failed = loaded.export_many([loaded_skill], out_dir)
        check("导出成功", len(saved) == 1 and not failed, failed)
        exported_dir = os.path.dirname(saved[0])
        with open(os.path.join(exported_dir, "assets", "icon.png"), "rb") as handle:
            check("导出的 PNG 字节一致", handle.read() == png)
        with open(os.path.join(exported_dir, "scripts", "run.py"), "rb") as handle:
            check("导出的脚本 CRLF 一致", handle.read() == script.encode("utf-8"))
        check("导出保留嵌套目录",
              os.path.exists(os.path.join(exported_dir, "assets", "nested",
                                          "data.bin")))
        with open(os.path.join(exported_dir, "assets", "config.yaml"), "rb") as handle:
            check("导出的配置内容一致", handle.read() == b"a: 1\r\nb: 2\r\n")

        check("目录直接导入仍可用",
              len(store.import_path(skill_dir)) == 1)


def test_single_md_and_materialize():
    print("\n=== Skill：选中 SKILL.md 自动带同目录附件 / 生成路径 ===")
    with tempfile.TemporaryDirectory() as root:
        skill_dir = os.path.join(root, "single")
        skill_md = os.path.join(skill_dir, "SKILL.md")
        write(skill_md, "---\nname: 单文件导入\n---\n\n正文\n")
        write(os.path.join(skill_dir, "assets", "a.json"), "{}")
        write(os.path.join(skill_dir, "scripts", "s.py"), "print(1)\n")

        store = skill_core.SkillStore(path=os.path.join(root, "skills.json"))
        imported = store.import_path(skill_md)
        check("选中 SKILL.md 返回一条", len(imported) == 1)
        skill = imported[0]
        check("自动收同目录 assets/scripts",
              set(skill.files) == {"assets/a.json", "scripts/s.py"},
              sorted(skill.files))

        other = os.path.join(root, "other")
        other_md = os.path.join(other, "notes.md")
        write(other_md, "只有说明没有 frontmatter\n")
        write(os.path.join(other, "assets", "x.txt"), "x")
        single = store.import_path(other_md)[0]
        check("普通 .md 仍按单文件导入", single.files == {})

        paths_root = os.path.join(root, "paths")
        target = store.materialize_skill(skill, parent_dir=paths_root)
        check("生成独立目录", os.path.isdir(target), target)
        check("独立目录含 SKILL.md 与附件",
              os.path.exists(os.path.join(target, "SKILL.md"))
              and os.path.exists(os.path.join(target, "assets", "a.json"))
              and os.path.exists(os.path.join(target, "scripts", "s.py")))

        # 名称和正文改了之后再复制，目录内容要跟着更新
        skill.name = "改名后的技能"
        skill.body = "新的正文"
        target2 = store.materialize_skill(skill, parent_dir=paths_root)
        check("改名后生成新目录路径", target2 != target)
        with open(os.path.join(target2, "SKILL.md"), "r", encoding="utf-8") as handle:
            check("生成的 SKILL.md 是最新正文", "新的正文" in handle.read())


def test_zip_import():
    print("\n=== Skill：ZIP 压缩包导入 ===")
    with tempfile.TemporaryDirectory() as root:
        source = os.path.join(root, "pack", "zip-skill")
        write(os.path.join(source, "SKILL.md"),
              "---\nname: zip技能\ndescription: zip导入\n---\n\nzip 正文\n")
        write(os.path.join(source, "assets", "a.txt"), "asset")
        write(os.path.join(source, "scripts", "run.py"), "print(1)\n")
        archive = os.path.join(root, "skill.zip")
        with zipfile.ZipFile(archive, "w") as zip_file:
            for base, _dirs, files in os.walk(source):
                for name in files:
                    path = os.path.join(base, name)
                    rel = os.path.relpath(path, os.path.dirname(source))
                    zip_file.write(path, rel)

        old_data_dir = app_config.DATA_DIR
        try:
            app_config.DATA_DIR = os.path.join(root, "data")
            store = skill_core.SkillStore(path=os.path.join(root, "skills.json"))
            imported = store.import_path(archive)
            check("ZIP 返回一条", len(imported) == 1)
            skill = imported[0]
            check("ZIP 正文和名称正确",
                  skill.name == "zip技能" and "zip 正文" in skill.body)
            check("ZIP 附件完整",
                  set(skill.files) == {"assets/a.txt", "scripts/run.py"},
                  sorted(skill.files))
            check("ZIP 临时目录已清理",
                  not os.path.exists(os.path.join(root, "data", "tmp"))
                  or not os.listdir(os.path.join(root, "data", "tmp")))
        finally:
            app_config.DATA_DIR = old_data_dir


def test_scan_local_skills():
    print("\n=== Skill：扫描本机目录 ===")
    with tempfile.TemporaryDirectory() as root:
        write(os.path.join(root, "alpha", "SKILL.md"),
              "---\nname: alpha\n---\n\nalpha 正文\n")
        write(os.path.join(root, "beta", "SKILL.md"),
              "---\nname: beta\ndescription: 本机扫描\n---\n\nbeta 正文\n")
        write(os.path.join(root, "empty", "SKILL.md"),
              "---\nname: empty\n---\n\n")
        imported, skipped, failed, roots = skill_core.scan_local_skills(
            existing_sources=set(), existing_names={"alpha"}, roots=[root])
        check("扫描根目录正确", roots == [os.path.abspath(root)], roots)
        check("已存在的同名 Skill 被跳过", skipped == 1, skipped)
        check("只导入新的 Skill",
              [skill.name for skill in imported] == ["beta"],
              [skill.name for skill in imported])
        check("空正文记为失败而不是导入",
              len(failed) == 1 and not any(s.name == "empty" for s in imported),
              failed)


def main():
    test_folder_roundtrip()
    test_single_md_and_materialize()
    test_zip_import()
    test_scan_local_skills()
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
