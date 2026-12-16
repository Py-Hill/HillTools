# -*- coding: utf-8 -*-
"""批量重命名的规则引擎。

所有规则都是「字符串进、字符串出」的纯函数，跟界面无关，
这样预览和真正执行走的是同一套逻辑，预览看到什么执行就是什么。
"""

import os
import re

# 规则类型 -> 中文名。界面下拉框直接用这个顺序。
RULE_TYPES = [
    "查找替换",
    "添加前缀",
    "添加后缀",
    "序号",
    "大小写",
    "删除字符",
    "扩展名",
]

CASE_MODES = ["转为小写", "转为大写", "首字母大写"]

# 序号补零后可能的位数
SEQUENCE_PADDING = 3


def split_name(filename):
    """拆成 (主名, 扩展名)，扩展名带点。没有扩展名时返回空串。"""
    stem, ext = os.path.splitext(filename)
    return stem, ext


def apply_find_replace(stem, ext, rule):
    """查找替换。支持正则与「只替换第一个」。"""
    old = rule.get("old", "")
    if not old:
        return stem
    new = rule.get("new", "")
    if rule.get("regex"):
        try:
            count = 1 if rule.get("first_only") else 0
            return re.sub(old, new, stem, count=count)
        except re.error:
            return stem
    if rule.get("first_only"):
        return stem.replace(old, new, 1)
    return stem.replace(old, new)


def apply_prefix(stem, ext, rule):
    return f"{rule.get('prefix', '')}{stem}"


def apply_suffix(stem, ext, rule):
    return f"{stem}{rule.get('suffix', '')}"


def apply_sequence(stem, ext, rule, index):
    """序号：可以只当序号、或加在原名前后。"""
    start = rule.get("start", 1)
    step = rule.get("step", 1)
    padding = rule.get("padding", SEQUENCE_PADDING)
    number = start + index * step
    text = str(number).zfill(max(0, padding))
    text = f"{rule.get('seq_prefix', '')}{text}{rule.get('seq_suffix', '')}"

    position = rule.get("position", "替换原名")
    if position == "放在原名前":
        return f"{text}{stem}"
    if position == "放在原名后":
        return f"{stem}{text}"
    return text


def apply_case(stem, ext, rule):
    mode = rule.get("case", CASE_MODES[0])
    if mode == "转为大写":
        return stem.upper()
    if mode == "首字母大写":
        return stem.title()
    return stem.lower()


def apply_delete(stem, ext, rule):
    """删除字符：按位置区间或按内容。"""
    mode = rule.get("delete_mode", "删除前 N 个")
    count = rule.get("delete_count", 0)
    if mode == "删除前 N 个":
        return stem[count:] if count > 0 else stem
    if mode == "删除后 N 个":
        return stem[:-count] if count > 0 else stem
    text = rule.get("delete_text", "")
    return stem.replace(text, "") if text else stem


def apply_extension(stem, ext, rule):
    """扩展名规则改的是扩展名，主名不动。"""
    mode = rule.get("ext_mode", "改为")
    value = rule.get("ext_value", "")
    if mode == "删除":
        return stem, ""
    if not value:
        return stem, ext
    value = value.lstrip(".")
    value = sanitize(value)
    if not value:
        return stem, ext
    return stem, "." + value


def compute_parts(filename, rule, index=0):
    """按规则算出 (主名, 扩展名)。分开返回是因为主名是否为空要靠它判断，
    而 ".txt" 这种结果用 splitext 拆会被当成「无扩展名」。"""
    stem, ext = split_name(filename)
    kind = rule.get("type", RULE_TYPES[0])

    if kind == "扩展名":
        stem, ext = apply_extension(stem, ext, rule)
    elif kind == "查找替换":
        stem = apply_find_replace(stem, ext, rule)
    elif kind == "添加前缀":
        stem = apply_prefix(stem, ext, rule)
    elif kind == "添加后缀":
        stem = apply_suffix(stem, ext, rule)
    elif kind == "序号":
        stem = apply_sequence(stem, ext, rule, index)
    elif kind == "大小写":
        stem = apply_case(stem, ext, rule)
    elif kind == "删除字符":
        stem = apply_delete(stem, ext, rule)

    return sanitize(stem), ext


def new_name(filename, rule, index=0):
    """按规则算出新文件名。规则类型不认识时原样返回。"""
    stem, ext = compute_parts(filename, rule, index)
    return f"{stem}{ext}"


def sanitize(name):
    """去掉 Windows 文件名里的非法字符，避免执行时才失败。"""
    for char in '\\/:*?"<>|':
        name = name.replace(char, "_")
    return name.rstrip(" .")


def rename_plan(files, rule):
    """生成重命名计划：[{"dir","old","new","target","status"}, ...]

    status 取值：ok / unchanged / empty / conflict（重名或撞已有文件）
    """
    plan = []
    for index, path in enumerate(files):
        folder = os.path.dirname(path)
        old = os.path.basename(path)
        try:
            stem, ext = compute_parts(old, rule, index)
        except Exception:
            stem, ext = split_name(old)
        target = f"{stem}{ext}"

        if not stem:
            status = "empty"
        elif target == old:
            status = "unchanged"
        else:
            status = "ok"
        plan.append({
            "dir": folder,
            "old": old,
            "new": target,
            "source": path,
            "target": os.path.join(folder, target),
            "status": status,
        })

    mark_conflicts(plan)
    return plan


def mark_conflicts(plan):
    """标出重名：同一目录下算出来的新名字重复，或撞上没被重命名的文件。"""
    pending = {}   # (目录, 小写新名) -> 第一条计划
    sources = set()  # 本次真的会被移走的原文件名（状态为 ok 的条目）

    for item in plan:
        if item["status"] == "ok":
            sources.add((item["dir"].lower(), item["old"].lower()))

    for item in plan:
        if item["status"] in ("unchanged", "empty"):
            continue
        key = (item["dir"].lower(), item["new"].lower())
        if key in pending:
            item["status"] = "conflict"
            item["conflict_with"] = pending[key]["old"]
            continue
        # 目标已存在、且这个文件不参与本次重命名（否则可以被覆盖）
        if os.path.exists(item["target"]) and key not in sources:
            # 目标名的那个文件自己如果不动（unchanged/empty），它不会让位
            # 给本次重命名，所以这里必须当成冲突。
            item["status"] = "conflict"
            item["conflict_with"] = "已存在同名文件"
            continue
        pending[key] = item


def plan_summary(plan):
    """统计各类数量，给界面显示。"""
    counts = {"ok": 0, "unchanged": 0, "empty": 0, "conflict": 0}
    for item in plan:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    counts["total"] = len(plan)
    return counts


def execute_plan(plan):
    """执行重命名，返回 (成功数, 失败列表, 撤销记录)。

    分两步走：先全部改成临时名，再改成目标名。这样 A→B、B→A
    这种互换不会互相覆盖。临时名带前缀，避免和已有文件撞上。
    """
    todo = [item for item in plan if item["status"] == "ok"]
    if not todo:
        return 0, [], []

    stamp = f".hilltmp{os.getpid()}_"
    errors = []
    staged = []

    # 第一步：真实文件 → 临时名
    for index, item in enumerate(todo):
        temp = os.path.join(item["dir"], f"{stamp}{index}{os.path.splitext(item['old'])[1]}")
        try:
            os.rename(item["source"], temp)
            staged.append((item, temp))
        except Exception as error:
            errors.append((item["old"], str(error)))

    # 第二步：临时名 → 目标名
    done = []
    for item, temp in staged:
        try:
            os.rename(temp, item["target"])
            done.append((item["target"], item["source"]))
        except Exception as error:
            errors.append((item["old"], str(error)))
            # 目标写不回去就退回原名，别把文件卡在临时名上
            try:
                os.rename(temp, item["source"])
            except Exception:
                pass

    return len(done), errors, done


def undo_renames(records):
    """按撤销记录改回原名，返回 (成功数, 失败列表, 仍未恢复的记录)。"""
    ok = 0
    errors = []
    failed = []
    for current, original in records:
        if not os.path.exists(current):
            errors.append((os.path.basename(current), "文件不存在，可能已被移动或改名"))
            failed.append((current, original))
            continue
        try:
            os.rename(current, original)
            ok += 1
        except Exception as error:
            errors.append((os.path.basename(current), str(error)))
            failed.append((current, original))
    return ok, errors, failed


def list_files(folder, recursive=False, pattern="", include_dirs=False):
    """列出文件夹里待处理的文件。pattern 为空表示全部。

    文件夹排在文件前面，保证序号规则下的顺序符合直觉。
    """
    import fnmatch

    result = []
    folders = []

    if recursive:
        for root, dirnames, filenames in os.walk(folder):
            dirnames.sort()
            for name in sorted(filenames):
                if pattern and not fnmatch.fnmatch(name.lower(), pattern.lower()):
                    continue
                result.append(os.path.join(root, name))
            if include_dirs:
                for name in sorted(dirnames):
                    if pattern and not fnmatch.fnmatch(name.lower(), pattern.lower()):
                        continue
                    folders.append(os.path.join(root, name))
    else:
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            return []
        for name in entries:
            path = os.path.join(folder, name)
            if os.path.isdir(path):
                if include_dirs and (not pattern or fnmatch.fnmatch(name.lower(), pattern.lower())):
                    folders.append(path)
                continue
            if pattern and not fnmatch.fnmatch(name.lower(), pattern.lower()):
                continue
            result.append(path)

    return folders + result
