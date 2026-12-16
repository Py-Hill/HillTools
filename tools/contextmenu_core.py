# -*- coding: utf-8 -*-
"""右键菜单管理的数据层：枚举、禁用（备份后移除）、恢复。

Windows 的右键菜单散在注册表好几处，按「在哪右键」分三类：

    HKEY_CLASSES_ROOT\\*\\shell                            所有文件的右键
    HKEY_CLASSES_ROOT\\Directory\\shell                    文件夹的右键
    HKEY_CLASSES_ROOT\\Drive\\shell                        驱动器的右键
    HKEY_CLASSES_ROOT\\DesktopBackground\\Shell            桌面空白处的右键
    HKEY_CLASSES_ROOT\\Directory\\Background\\shell        文件夹空白处的右键
    HKEY_CLASSES_ROOT\\.<扩展名>\\ShellNew                 右键「新建」菜单

每种又分两种实现方式：
    · shell / Shell  型：子键下有 (默认)=显示名、Icon=图标、Command\\=命令行。
      这是最常见的，菜单项是"静态"的。
    · shellex\\ContextMenuHandlers 型：子键的 (默认) 是 CLSID，真正的实现在
      某个 DLL 里（Explorer 加载 COM 组件）。图标要从 CLSID 的
      InprocServer32 拿到 DLL 再取。

**禁用一律采用「备份后删除」**：把这些注册表项（含所有子键和值）递归导出
到本地 JSON，再从注册表删掉。恢复时按原样重建。
之所以不靠某个"启用"标志位：shell 键根本没有这种标志，只能整个删。
"""

import json
import os
import winreg

import app_config

# ---------------------------------------------------------------
# 分类定义
# ---------------------------------------------------------------
# 每类是一组 (根键, 子键路径, 显示用来源, 是否 shellex 型)
MENU_GROUPS = [
    {
        "key": "file",
        "title": "文件右键管理",
        "desc": "右键点文件、文件夹、驱动器时弹出的菜单项",
        "roots": [
            (winreg.HKEY_CLASSES_ROOT, r"*\shell", "所有文件"),
            (winreg.HKEY_CLASSES_ROOT, r"*\shellex\ContextMenuHandlers", "所有文件（扩展）"),
            (winreg.HKEY_CLASSES_ROOT, r"Directory\shell", "文件夹"),
            (winreg.HKEY_CLASSES_ROOT,
             r"Directory\shellex\ContextMenuHandlers", "文件夹（扩展）"),
            # 文件夹空白处右键 —— 归这里而不是「新建菜单」：
            # 「新建」子菜单的内容来自 .<ext>\ShellNew，是另一套机制
            (winreg.HKEY_CLASSES_ROOT, r"Directory\Background\shell", "文件夹空白处"),
            (winreg.HKEY_CLASSES_ROOT,
             r"Directory\Background\shellex\ContextMenuHandlers", "文件夹空白处（扩展）"),
            (winreg.HKEY_CLASSES_ROOT, r"Drive\shell", "驱动器"),
            (winreg.HKEY_CLASSES_ROOT,
             r"Drive\shellex\ContextMenuHandlers", "驱动器（扩展）"),
        ],
    },
    {
        "key": "desktop",
        "title": "桌面右键管理",
        "desc": "在桌面空白处右键时弹出的菜单项",
        "roots": [
            (winreg.HKEY_CLASSES_ROOT, r"DesktopBackground\Shell", "桌面空白处"),
            (winreg.HKEY_CLASSES_ROOT,
             r"DesktopBackground\shellex\ContextMenuHandlers", "桌面空白处（扩展）"),
        ],
    },
    {
        "key": "new",
        "title": "新建菜单管理",
        "desc": "右键「新建」子菜单里列出的文件类型",
        # 没有 roots：「新建」菜单完全由各扩展名下的 ShellNew 构成，
        # 见 list_shellnew()
        "roots": [],
    },
]

# 「新建」菜单是另一套机制：每种可新建的文件类型在 .<扩展名>\ShellNew 下声明
SHELLNEW_ROOT = r"Directory\Background\ShellNew"

GROUP_BY_KEY = {group["key"]: group for group in MENU_GROUPS}


def group_of(key):
    return GROUP_BY_KEY.get(key)


# ---------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------


def clean_display(text):
    """清掉显示名里的控制字符。

    Windows 允许在菜单文字前放 `\\x01` 之类的标记（表示"用默认图标"
    或加粗），这些字符直接画到界面上就是一个个小方块。
    """
    if not text:
        return text
    return "".join(ch for ch in text if ch >= " " or ch in "\t").strip()


def list_group(group_key):
    """枚举某一类右键菜单项。"""
    group = group_of(group_key)
    if group is None:
        return []

    entries = []
    for hive, root_path, source in group["roots"]:
        is_shellex = "shellex" in root_path.lower()
        for name in _subkey_names(hive, root_path):
            if is_shellex:
                entry = _entry_from_shellex(hive, root_path, source,
                                            group_key, name)
                # CLSID 为空的 shellex 项是坏的残留，列出来也没法管
                if not entry.clsid:
                    continue
            else:
                entry = _entry_from_shell(hive, root_path, source,
                                          group_key, name)
            entries.append(entry)

    # 「新建菜单」还包括各扩展名下的 ShellNew
    if group_key == "new":
        entries.extend(list_shellnew())

    entries.sort(key=lambda one: (one.source, one.display.lower()))
    return entries


def list_shellnew():
    """枚举右键「新建」里的文件类型（.<ext>\\ShellNew）。"""
    entries = []
    for ext in _subkey_names(winreg.HKEY_CLASSES_ROOT, ""):
        if not ext.startswith("."):
            continue
        shell_new = ext + r"\ShellNew"
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, shell_new):
                pass
        except OSError:
            continue
        # 这种文件类型叫什么（.txt -> 文本文档）。默认值常常是
        # 「txtfile」这种 ProgID，真正的显示名在 <ProgID> 的默认值里
        display = _read_value(winreg.HKEY_CLASSES_ROOT, ext)
        if display and not display.startswith("@"):
            friendly = _read_value(winreg.HKEY_CLASSES_ROOT, display)
            display = resolve_indirect(friendly) or display
        else:
            display = resolve_indirect(display) or ext
        entries.append(MenuEntry(
            name=ext, display=display or ext,
            command=_read_value(winreg.HKEY_CLASSES_ROOT, shell_new, "FileName"),
            source="新建菜单", group="new", kind="shellnew",
            path="",             # ShellNew 的父键就是 .<ext>，单独处理
            icon=_read_value(winreg.HKEY_CLASSES_ROOT, ext + r"\DefaultIcon"),
        ))
    return entries


def list_all(group_key=None):
    """列出全部，或指定某一类。"""
    if group_key:
        return list_group(group_key)
    entries = []
    for group in MENU_GROUPS:
        entries.extend(list_group(group["key"]))
    return entries

class MenuEntry:
    """一条右键菜单项。

    kind:
        "shell"    —— <verb> 子键，值是显示名/图标/命令都在本机可读
        "shellex"  —— COM 处理器，真正的实现在 DLL 里
        "shellnew" —— 「新建」菜单里的文件类型
    """

    def __init__(self, name, display="", command="", source="", group="",
                 kind="shell", path="", clsid="", dll="", icon="",
                 enabled=True):
        self.name = name             # 子键名（禁用/恢复时用）
        self.display = clean_display(display) or name
        self.command = command
        self.source = source         # 比如「所有文件」「桌面空白处」
        self.group = group           # file / desktop / new
        self.kind = kind
        self.path = path             # 父键的注册表路径（不含子键名）
        self.clsid = clsid
        self.dll = dll
        self.icon = icon             # Icon 值（可能带 ,索引）
        self.enabled = enabled

    def icon_source(self):
        """取图标该看哪个文件。"""
        if self.icon:
            path = self.icon.split(",")[0].strip().strip('"')
            path = os.path.expandvars(path)
            if os.path.exists(path):
                return path
        if self.dll and os.path.exists(self.dll):
            return self.dll
        target = self.command_path()
        if target and os.path.exists(target):
            return target
        return ""

    def command_path(self):
        """从命令行里抠出 exe。"""
        text = (self.command or "").strip().strip('"')
        if not text:
            return ""
        lowered = text.lower()
        for suffix in (".exe", ".dll", ".com"):
            index = lowered.find(suffix)
            if index > 0:
                return text[:index + len(suffix)].strip().strip('"')
        return text.split(" ")[0].strip('"') if " " in text else text

    def signature(self):
        """唯一标识：同一条目在不同时间扫出来要能对上。"""
        return (self.group, self.kind, self.path.lower(), self.name.lower())

    def to_dict(self):
        return {
            "name": self.name, "display": self.display,
            "command": self.command, "source": self.source,
            "group": self.group, "kind": self.kind, "path": self.path,
            "clsid": self.clsid, "dll": self.dll, "icon": self.icon,
        }

    @staticmethod
    def from_dict(data):
        return MenuEntry(
            name=data.get("name", ""), display=data.get("display", ""),
            command=data.get("command", ""), source=data.get("source", ""),
            group=data.get("group", ""), kind=data.get("kind", "shell"),
            path=data.get("path", ""), clsid=data.get("clsid", ""),
            dll=data.get("dll", ""), icon=data.get("icon", ""),
            enabled=False,
        )


# ---------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------


def resolve_indirect(text):
    """把 `@C:\\x\\a.dll,-101` 这种**间接字符串**解析成真正的文字。

    注册表里大量菜单项的显示名不自接存文字，而是指向某个 DLL 里的字符串
    资源（`@路径,-资源ID`）。不解析的话界面上全是 `@efscore.dll,-101`，
    用户根本不知道那是什么。

    用 SHLoadIndirectString，它就是这个格式的官方解析器；解析不了就原样返回。
    **注意它在 shlwapi.dll 里，不在 shell32** —— 放错 DLL 会 AttributeError。
    """
    text = (text or "").strip()
    if not text.startswith("@"):
        return text
    # SHLoadIndirectString 不认 %SystemRoot% 这类环境变量（实测原样返回），
    # 得先自己展开
    text = os.path.expandvars(text)
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(1024)
        shlwapi = ctypes.WinDLL("shlwapi", use_last_error=True)
        shlwapi.SHLoadIndirectString.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.UINT,
            ctypes.c_void_p,
        ]
        shlwapi.SHLoadIndirectString.restype = ctypes.c_long
        if shlwapi.SHLoadIndirectString(text, buf, 1024, None) == 0:
            return buf.value
    except Exception:
        pass
    return text


def _read_value(hive, subkey, name=""):
    """读一个值，读不到返回空串。"""
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return "" if value is None else str(value)
    except OSError:
        return ""


def _subkey_names(hive, subkey):
    """列出一个键下的所有子键名。键不存在就返回空。"""
    names = []
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, index))
                    index += 1
                except OSError:
                    break
    except OSError:
        pass
    return names


def _clsid_dll(clsid):
    """从 CLSID 找到它实现的 DLL。取不到返回空串。"""
    if not clsid:
        return ""
    for subkey in (r"CLSID\{}\InprocServer32".format(clsid.strip("{}")),
                   r"CLSID\{}\InprocServer32".format(clsid)):
        value = _read_value(winreg.HKEY_CLASSES_ROOT, subkey)
        if value:
            return os.path.expandvars(value.strip('"'))
    return ""


def _entry_from_shell(hive, root_path, source, group, verb):
    """shell 型：<root>\\<verb> 下面直接放显示名/图标/Command。"""
    base = root_path + "\\" + verb
    display = _read_value(hive, base)
    icon = _read_value(hive, base, "Icon")
    command = _read_value(hive, base + r"\Command")
    # MUIVerb 优先：很多项默认值是空的，显示名放在 MUIVerb 里，
    # 而且常常是 @dll,-id 形式，得解析
    mui = _read_value(hive, base, "MUIVerb")
    display = mui or display or verb
    resolved = resolve_indirect(display)
    if resolved.startswith("@"):
        # 解析不出来（资源 ID 在本机不存在时会返回 E_FAIL）——
        # 退回子键名，总比给用户看 `@display.dll,-100` 强
        resolved = verb
    return MenuEntry(
        name=verb, display=resolved,
        command=command, source=source, group=group, kind="shell",
        path=root_path, icon=icon,
    )


def _entry_from_shellex(hive, root_path, source, group, name):
    """shellex 型：<root>\\<name> 的默认值是 CLSID，实现放在那个 COM 里。"""
    base = root_path + "\\" + name
    clsid = _read_value(hive, base)
    dll = _clsid_dll(clsid)
    # 扩展处理器没有自己的显示名，CLSID 下通常有个友好的名字
    display = _read_value(hive, r"CLSID\{}".format(clsid.strip("{}"))) if clsid else ""
    return MenuEntry(
        name=name, display=resolve_indirect(display) or name, command=dll,
        source=source, group=group, kind="shellex", path=root_path,
        clsid=clsid, dll=dll,
    )




# ---------------------------------------------------------------
# 备份 / 恢复
# ---------------------------------------------------------------


def entry_key(entry):
    """这条菜单项在注册表里的完整路径。"""
    if entry.kind == "shellnew":
        return entry.name + r"\ShellNew"
    return entry.path + "\\" + entry.name


def export_tree(hive, subkey):
    """递归导出一个注册表项（含所有子键和值），返回可 JSON 化的结构。

    结构：{"values": [(名字, 类型, 数据)], "keys": {子键名: 同结构}}
    """
    values = []
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while True:
                try:
                    name, value, value_type = winreg.EnumValue(key, index)
                    values.append([name, value_type, _jsonable(value)])
                    index += 1
                except OSError:
                    break
    except OSError:
        return None

    children = {}
    for child in _subkey_names(hive, subkey):
        exported = export_tree(hive, subkey + "\\" + child)
        if exported is not None:
            children[child] = exported
    return {"values": values, "keys": children}


def _jsonable(value):
    """二进制值转成可 JSON 的形式。"""
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    return value


def _from_jsonable(value):
    if isinstance(value, dict) and "__bytes__" in value:
        return bytes.fromhex(value["__bytes__"])
    return value


def import_tree(hive, subkey, tree):
    """按导出的结构重建注册表项。返回 (成功, 错误信息)。"""
    try:
        with winreg.CreateKeyEx(hive, subkey, 0, winreg.KEY_WRITE) as key:
            for name, value_type, value in tree.get("values", []):
                winreg.SetValueEx(key, name, 0, value_type, _from_jsonable(value))
    except OSError as error:
        return False, "重建 {} 失败：{}".format(subkey, error)

    for child, child_tree in (tree.get("keys") or {}).items():
        ok, error = import_tree(hive, subkey + "\\" + child, child_tree)
        if not ok:
            return False, error
    return True, ""


def delete_tree(hive, subkey):
    """递归删除一个注册表项。返回 (成功, 错误信息)。"""
    for child in _subkey_names(hive, subkey):
        ok, error = delete_tree(hive, subkey + "\\" + child)
        if not ok:
            return False, error
    try:
        winreg.DeleteKey(hive, subkey)
    except FileNotFoundError:
        return True, ""          # 已经不在了，算成功
    except OSError as error:
        return False, "删除 {} 失败：{}".format(subkey, error)
    return True, ""


# ---------------------------------------------------------------
# 启用 / 禁用 / 删除
# ---------------------------------------------------------------


def disable_operations(entry):
    """禁用：把整个注册表项导出并备份，返回 (要执行的操作, 备份记录, 错误)。

    跟启动项一样是「备份后删除」。导出和删除都必须在提权进程里做吗？
    导出不需要（HKCR 可读），删除需要（HKCR 写要管理员）。
    所以导出在调用方（普通权限）做，只把删除交给提权。
    """
    key = entry_key(entry)
    tree = export_tree(winreg.HKEY_CLASSES_ROOT, key)
    if tree is None:
        return None, None, "读不到这一项的注册表内容"

    record = entry.to_dict()
    record["tree"] = tree
    operations = [{"action": "registry_tree_delete", "key": key}]
    return operations, record, ""


def enable_operations(entry):
    """恢复：把备份的整棵子树写回去。"""
    tree = getattr(entry, "backup_tree", None) or {}
    if not tree:
        return None, "这条收藏没有可恢复的注册表内容"
    return ([{"action": "registry_tree_write",
              "key": entry_key(entry), "tree": tree}], "")


def delete_operations(entry):
    """彻底删除（不保留备份）。"""
    return [{"action": "registry_tree_delete", "key": entry_key(entry)}]


def needs_admin(entry):
    """改 HKCR 下的项需要管理员权限。"""
    return True


def is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _apply(operations):
    """执行操作：需要提权就走提权，否则就地做。

    提权机制完全复用启动项那一套（tools/startup_core.run_elevated），
    免得同一个程序里有两套 UAC 逻辑。
    """
    from tools import startup_core

    if is_admin():
        from tools.startup_elevate import perform_operation
        for operation in operations:
            ok, error = perform_operation(operation)
            if not ok:
                return False, error
        return True, ""
    return startup_core.run_elevated(operations)


def _apply_results(operations):
    """执行操作并返回逐条结果：(是否启动成功, 启动错误, 结果列表)。

    批量操作里可能前面的条目成功、后面的失败，调用方要按逐条结果记账，
    不能只拿一个总成败。
    """
    from tools import startup_core

    if is_admin():
        from tools.startup_elevate import perform_operation

        results = []
        for operation in operations:
            ok, error = perform_operation(operation)
            results.append({"ok": ok, "error": error})
        return True, "", results
    return startup_core._run_elevated_raw(operations)


def disable(entry, disabled_list):
    """禁用一条右键菜单项，返回 (成功, 错误信息)。"""
    return disable_many([entry], disabled_list)


def enable(entry, disabled_list):
    """恢复一条右键菜单项。"""
    return enable_many([entry], disabled_list)


def disable_many(entries, disabled_list):
    """批量禁用。**所有操作合并成一次提权** —— 三处注册只弹一次 UAC。

    每条操作单独记账：整批里有几条成功、几条失败都如实反映到备份列表里。
    """
    operations = []
    pending = []       # [(entry, 备份记录, 这条占几个操作)]
    failures = []
    for entry in entries:
        ops, record, error = disable_operations(entry)
        if ops is None:
            failures.append("%s：%s" % (entry.display, error))
            continue
        operations.extend(ops)
        pending.append((entry, record, len(ops)))

    if operations:
        started, error, results = _apply_results(operations)
        if not started:
            return False, error
        offset = 0
        for entry, record, count in pending:
            chunk = results[offset:offset + count]
            offset += count
            if chunk and all(one.get("ok") for one in chunk):
                stored = MenuEntry.from_dict(record)
                stored.enabled = False
                stored.backup_tree = record.get("tree") or {}
                disabled_list.append(stored)
            else:
                reason = chunk[0].get("error") if chunk else "没有返回结果"
                failures.append("%s：%s" % (entry.display, reason or "操作失败"))
        save_disabled(disabled_list)

    if failures:
        return False, "\n".join(failures)
    return True, ""


def enable_many(entries, disabled_list):
    """批量恢复，同样只提权一次。"""
    operations = []
    pending = []
    failures = []
    for entry in entries:
        ops, error = enable_operations(entry)
        if ops is None:
            failures.append("%s：%s" % (entry.display, error))
            continue
        operations.extend(ops)
        pending.append((entry, len(ops)))

    if operations:
        started, error, results = _apply_results(operations)
        if not started:
            return False, error
        offset = 0
        for entry, count in pending:
            chunk = results[offset:offset + count]
            offset += count
            if chunk and all(one.get("ok") for one in chunk):
                if entry in disabled_list:
                    disabled_list.remove(entry)
            else:
                reason = chunk[0].get("error") if chunk else "没有返回结果"
                failures.append("%s：%s" % (entry.display, reason or "操作失败"))
        save_disabled(disabled_list)

    if failures:
        return False, "\n".join(failures)
    return True, ""


def remove(entry):
    """彻底删除（连备份也不要了）。"""
    return _apply(delete_operations(entry))


def discard_backup(entry, disabled_list):
    if entry in disabled_list:
        disabled_list.remove(entry)
        save_disabled(disabled_list)


# ---------------------------------------------------------------
# 禁用记录
# ---------------------------------------------------------------


def disabled_file():
    return os.path.join(app_config.DATA_DIR, "contextmenu_disabled.json")


def load_disabled():
    path = disabled_file()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return []
    result = []
    for record in data if isinstance(data, list) else []:
        if not isinstance(record, dict):
            continue
        entry = MenuEntry.from_dict(record)
        entry.enabled = False
        # tree 是恢复时要写回去的内容，挂在对象上一起带着
        entry.backup_tree = record.get("tree") or {}
        result.append(entry)
    return result


def save_disabled(entries):
    os.makedirs(app_config.DATA_DIR, exist_ok=True)
    payload = []
    for entry in entries:
        record = entry.to_dict()
        record["tree"] = getattr(entry, "backup_tree", {}) or {}
        payload.append(record)
    path = disabled_file()
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
    os.replace(temp, path)
