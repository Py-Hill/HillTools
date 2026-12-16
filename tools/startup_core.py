# -*- coding: utf-8 -*-
"""启动项的数据层：枚举、禁用/启用、删除。

启动项散在三个地方：注册表 Run 键、启动文件夹、计划任务。
本模块只取「登录时自动运行」这一类，并统一成一个结构给界面用。

禁用不删原值，而是把它连同位置信息备份到自己的数据目录，
同时从注册表/文件夹里移除 —— 这样「恢复」能精确还原，
不需要用户自己去注册表里找。
"""

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
import winreg

import app_config

# 项目根目录。提权子进程要拿它当工作目录（`python -m tools.startup_elevate`
# 得能找到 tools 包）。
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 注册表里的自启位置。Wow6432Node 是 32 位程序在 64 位系统上的重定向位置
RUN_LOCATIONS = [
    (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
     "HKCU\\Run", "当前用户"),
    (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
     "HKCU\\RunOnce", "当前用户（仅一次）"),
    (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run",
     "HKLM\\Run", "所有用户"),
    (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
     "HKLM\\RunOnce", "所有用户（仅一次）"),
    (winreg.HKEY_LOCAL_MACHINE,
     r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run",
     "HKLM\\Run(32位)", "所有用户（32位）"),
    (winreg.HKEY_LOCAL_MACHINE,
     r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\RunOnce",
     "HKLM\\RunOnce(32位)", "所有用户（32位、仅一次）"),
]

# 计划任务里需要排除的目录（微软自己的任务不归用户管）
TASK_FOLDER_SKIP = ("\\Microsoft\\",)

STARTUP_FOLDER_TAG = "启动文件夹"


def startup_folders():
    """两个启动文件夹：当前用户 与 所有用户。"""
    folders = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        folders.append((os.path.join(
            appdata, r"Microsoft\Windows\Start Menu\Programs\Startup"), "当前用户"))
    programdata = os.environ.get("PROGRAMDATA")
    if programdata:
        folders.append((os.path.join(
            programdata, r"Microsoft\Windows\Start Menu\Programs\Startup"), "所有用户"))
    return folders


class StartupItem:
    """一条启动项。

    kind 取值：registry / folder / task
    enabled 为 False 表示已被本工具禁用（只可能出现在备份列表里）
    """

    def __init__(self, name, command="", location="", scope="", kind="registry",
                 enabled=True, path="", extra=""):
        self.name = name
        self.command = command
        self.location = location     # 显示用的来源，如 "HKCU\Run"
        self.scope = scope           # 当前用户 / 所有用户
        self.kind = kind
        self.enabled = enabled
        self.path = path             # 注册表子键路径 或 文件完整路径
        self.extra = extra           # 计划任务的额外信息

    def target(self):
        """从命令行里抠出可执行文件路径，用于「打开所在位置」。

        顺便展开 %windir% 这类环境变量 —— 启动项里很常见，
        不展开的话路径判断会失败，还会被误标成「文件缺失」。
        """
        if self.kind == "folder":
            # 启动文件夹里存的是 .lnk 的完整路径，路径里可能带空格
            #（Start Menu/Programs/Startup），不能再按命令行去截。
            return self.command or self.path
        if self.kind == "task":
            return ""
        return expand_env(extract_exe_path(self.command))

    def exists(self):
        """可执行文件是否还在。"""
        target = self.target()
        return bool(target) and os.path.exists(target)

    def icon_source(self):
        """取图标该看哪个文件。

        注册表项看它启动的那个 exe；启动文件夹里的 .lnk 看快捷方式本身
        （Windows 的 shell 图标接口会把 lnk 解析到目标程序，直接给 lnk
        路径就能拿到对的图标）。计划任务没有命令，返回空串 → 用通用图标。
        """
        if self.kind == "task":
            return ""
        target = self.target()
        if target and os.path.exists(target):
            return target
        # 目标没了就退到备份/快捷方式路径，至少还能显示个文件类型图标
        return self.path if self.path and os.path.exists(self.path) else ""

    def to_dict(self):
        return {
            "name": self.name, "command": self.command,
            "location": self.location, "scope": self.scope,
            "kind": self.kind, "path": self.path, "extra": self.extra,
        }

    @staticmethod
    def from_dict(data):
        return StartupItem(
            name=data.get("name", ""), command=data.get("command", ""),
            location=data.get("location", ""), scope=data.get("scope", ""),
            kind=data.get("kind", "registry"), enabled=False,
            path=data.get("path", ""), extra=data.get("extra", ""),
        )


def extract_exe_path(command):
    """从命令行里取出 exe 路径。

    命令行形态很杂：
        "C:\\Program Files\\App\\a.exe" --flag
        C:\\Windows\\system32\\x.exe /background
        rundll32.exe xxx.dll,Entry
    引号包裹的优先，否则取第一个 .exe/.com/.bat/.cmd 结尾的片段。
    """
    text = (command or "").strip()
    if not text:
        return ""
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 0:
            return text[1:end]
    lowered = text.lower()
    for suffix in (".exe", ".com", ".bat", ".cmd"):
        index = lowered.find(suffix)
        if index > 0:
            return text[:index + len(suffix)].strip().strip('"')
    # 没有扩展名就取第一个空格前的部分
    return text.split(" ")[0].strip('"')


def expand_env(text):
    """展开 %windir% 这类环境变量，让路径能直接判断存在性。"""
    if not text:
        return ""
    try:
        return os.path.expandvars(text)
    except Exception:
        return text


# ============================================================
# 枚举
# ============================================================


def list_registry_items():
    """枚举注册表 Run / RunOnce 下的启动项。"""
    items = []
    for hive, subkey, tag, scope in RUN_LOCATIONS:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[1]
                for index in range(count):
                    try:
                        name, value, _ = winreg.EnumValue(key, index)
                    except OSError:
                        continue
                    items.append(StartupItem(
                        name=name, command=str(value),
                        location=tag, scope=scope,
                        kind="registry", path=subkey,
                    ))
        except FileNotFoundError:
            continue
        except PermissionError:
            # 某些键需要管理员权限，跳过而不是让整个列表失败
            continue
        except OSError:
            continue
    return items


def list_folder_items():
    """枚举启动文件夹里的快捷方式与程序。"""
    items = []
    for folder, scope in startup_folders():
        if not os.path.isdir(folder):
            continue
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            # desktop.ini 是文件夹的显示配置，不是启动项
            if name.lower() == "desktop.ini":
                continue
            full = os.path.join(folder, name)
            items.append(StartupItem(
                name=os.path.splitext(name)[0],
                command=full, location=STARTUP_FOLDER_TAG, scope=scope,
                kind="folder", path=full,
            ))
    return items


# MSFT_TaskState：0 未知、1 已禁用、2 排队、3 就绪、4 运行中
TASK_STATE_NAMES = {0: "未知", 1: "已禁用", 2: "排队中", 3: "就绪", 4: "运行中"}


def list_task_items(timeout=60):
    """枚举全部计划任务（不含微软自带目录）。

    **不按触发器过滤**。以前只留「登录触发 / 开机触发」的，结果 25 个
    非微软任务只剩 4 个 —— 用户跟火绒一比就发现少了一大截。每日检查、
    定时更新这类任务同样属于"开机之后自己会跑的东西"，该列出来。
    火绒也是这个口径。

    用 PowerShell 的 Get-ScheduledTask，它比 schtasks 的输出好解析。
    取不到就返回空列表 —— 计划任务只是启动项的一部分，
    拿不到不该影响注册表与启动文件夹的结果展示。
    """
    script = (
        "Get-ScheduledTask | "
        "Select-Object TaskName, TaskPath, State | ConvertTo-Json -Compress"
    )
    from app_utils import powershell_json, as_list

    data = powershell_json(script, timeout=timeout)
    items = []
    for entry in as_list(data):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("TaskName", "")).strip()
        path = str(entry.get("TaskPath", "")).strip()
        if not name:
            continue
        # 微软自带的任务不归用户管，列出来只会干扰
        if any(skip in path for skip in TASK_FOLDER_SKIP):
            continue

        state = entry.get("State")
        try:
            state_number = int(state)
        except (TypeError, ValueError):
            state_number = None
        items.append(StartupItem(
            name=name, command="", location="计划任务", scope="所有用户",
            kind="task", path=f"{path}{name}",
            extra=TASK_STATE_NAMES.get(state_number, str(state or "")),
        ))
    return items


# 自动启动的服务才属于「开机自启」的范畴；手动和已禁用的不算
AUTO_START_TYPES = ("自动",)


def list_service_items():
    """枚举自动启动、且不属于 Windows 自身的服务。

    服务和启动项本质是一回事（开机自动运行），只是载体不同。火绒把它们
    并成三个页签，这里也保持一致。

    排除系统自带的服务：判据是 binpath 落在 Windows 目录下。系统服务
    有几十个（RPC、驱动宿主之类），混进来只会把用户真正装的软件淹没。
    """
    from tools import service_core

    windows_dir = (os.environ.get("SYSTEMROOT") or r"C:\Windows").lower() + os.sep

    items = []
    for service in service_core.collect_services():
        if not any(mark in service.start_type for mark in AUTO_START_TYPES):
            continue
        binpath = (service.binpath or "").lower()
        if (binpath.startswith("%systemroot%")
                or windows_dir in binpath
                or binpath.startswith("\\??\\" + windows_dir)
                or binpath.startswith("\\\\?\\" + windows_dir)):
            continue
        items.append(StartupItem(
            name=service.display_name,
            command=service.binpath or "",
            location="服务", scope="所有用户", kind="service",
            path=service.name,
            # extra 留着原始启动类型，恢复时按它写回去
            extra=service.start_type,
        ))
    return items


def list_all(include_tasks=True, include_services=True):
    """列出全部启动项。"""
    items = list_registry_items() + list_folder_items()
    if include_tasks:
        items.extend(list_task_items())
    if include_services:
        try:
            items.extend(list_service_items())
        except Exception:
            # 服务枚举失败不该拖垮另外三类
            pass
    # 按来源排，同来源按名字排
    items.sort(key=lambda one: (one.kind, one.name.lower()))
    return items


# ============================================================
# 禁用 / 恢复
# ============================================================


def disabled_file():
    return os.path.join(app_config.DATA_DIR, "startup_disabled.json")


def load_disabled():
    """读取被本工具禁用过的启动项。"""
    path = disabled_file()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return []
    return [StartupItem.from_dict(entry) for entry in data if isinstance(entry, dict)]


def save_disabled(items):
    os.makedirs(app_config.DATA_DIR, exist_ok=True)
    payload = [item.to_dict() for item in items]
    path = disabled_file()
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
    os.replace(temp, path)


def is_admin():
    """当前进程是否有管理员权限。改 HKLM 与计划任务需要它。"""
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def needs_admin(item):
    """这个启动项的改动是否需要管理员。"""
    if item.kind in ("task", "service"):
        return True
    if item.location.startswith("HKLM"):
        return True
    if item.kind == "folder":
        # 所有用户的启动文件夹在 ProgramData 下，往那儿写同样要管理员
        program_data = os.environ.get("PROGRAMDATA", "")
        if program_data:
            prefix = os.path.join(program_data, "").lower()
            if item.path.lower().startswith(prefix):
                return True
    return False


# ============================================================
# 按需提权
# ============================================================
# 主程序一直是普通权限：只有真要改 HKLM / 计划任务时，才拉一个临时的
# 管理员进程干完就退。用户看到的是那一次 UAC，而不是「请用管理员重开」。
# 具体见 tools/startup_elevate.py。


def _elevated_command(job_path):
    """拼出提权子进程的 (可执行文件, 参数, 工作目录)。"""
    if getattr(sys, "frozen", False):
        # 打包后没有 python 解释器可用，让 exe 自己带参数跑助手模式
        return sys.executable, '--elevate-job "%s"' % job_path, PROJECT_DIR

    pythonw = os.path.join(PROJECT_DIR, "venv", "Scripts", "pythonw.exe")
    executable = pythonw if os.path.isfile(pythonw) else sys.executable
    return executable, '-m tools.startup_elevate "%s"' % job_path, PROJECT_DIR


def run_elevated(operations, timeout=120):
    """以管理员身份执行一组操作，返回 (全部成功, 第一条错误信息)。

    会弹一次 UAC。用户点了「否」就返回「已取消」，不做任何改动。
    """
    started, error, results = _run_elevated_raw(operations, timeout)
    if not started:
        return False, error
    for entry in results:
        if not entry.get("ok"):
            return False, entry.get("error") or "操作失败"
    return True, ""


def _run_elevated_raw(operations, timeout=120):
    """执行提权，返回 (是否成功启动, 启动错误的说明, 逐条结果)。

    逐条结果要留着：批量操作里可能前面几条成功、后面一条失败，
    只返回一个总成败的话，调用方没法把成功的那些从备份里摘掉，
    备份就跟系统实际状态对不上了。
    """
    if not sys.platform.startswith("win"):
        return False, "提权只能在 Windows 上使用", []
    if not operations:
        return True, "", []

    parent = os.path.join(app_config.DATA_DIR, "uac_work")
    folder = _make_job_dir(parent)
    job_path = os.path.join(folder, "job.json")
    result_path = os.path.join(folder, "result.json")
    try:
        with open(job_path, "w", encoding="utf-8") as handle:
            json.dump({"operations": operations, "result": result_path},
                      handle, ensure_ascii=False)

        executable, parameters, workdir = _elevated_command(job_path)
        started, error = _shell_execute_as_admin(executable, parameters, workdir)
        if not started:
            return False, error, []

        # 等结果文件可读。**不能只看文件是否存在**：
        #  · venv\Scripts\pythonw.exe 是个 launcher stub，它会 re-exec 真正的
        #    解释器。WaitForSingleObject 等到的是 stub，stub 一退出真进程
        #    可能还没写完。
        #  · 就算没有 stub，文件被创建和写完之间也有间隙（JSON 可能截断）。
        # 所以判据是「能读出完整可解析的 JSON」，读不了就继续等。
        # 注意：目录权限导致的持续 Permission denied 由 _make_job_dir 从根上避免，
        # 不能靠这里的重试兜底（那只会白等满整个 timeout）。
        payload = None
        last_error = ""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(result_path, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
                break
            except FileNotFoundError:
                pass                    # 还没开始写，正常
            except (OSError, ValueError) as error:
                # 文件在但读不了（写入中）或还没写完（JSON 截断）—— 都继续等
                last_error = str(error)
            time.sleep(0.05)

        if payload is None:
            if os.path.exists(result_path):
                return False, f"提权进程写的结果读不出来：{last_error}", []
            return False, "提权操作超时，未完成", []

        return True, "", payload.get("results", [])
    finally:
        # 临时任务文件用完就删，别堆在 temp 里
        for path in (job_path, result_path):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _make_job_dir(parent):
    """给提权作业建临时目录，返回完整路径。

    **不要用 tempfile.mkdtemp**：Python 3.12 在 Windows 上按 0o700 创建目录时，
    生成的 DACL 只有 SYSTEM / Administrators / OWNER RIGHTS。当前普通用户建
    目录时是 owner，还能读写；但提权助手用高权限令牌写出的 result.json，
    owner 变成 BUILTIN\\Administrators，普通进程既不是 owner 也不在启用状态的
    Administrators 组里，读结果就会一直 Permission denied [Errno 13]。

    这里用不带限制 mode 的 os.mkdir，让目录正常继承父目录的 ACL
    （Authenticated Users 可修改）。这样即使文件由提权进程创建，普通进程也
    能读回结果。目录名用 uuid 防撞，避免 tempfile 的随机名逻辑。
    """
    os.makedirs(parent, exist_ok=True)
    for _ in range(20):
        folder = os.path.join(parent, "job_" + uuid.uuid4().hex[:12])
        try:
            os.mkdir(folder)
            return folder
        except FileExistsError:
            continue
    raise OSError("无法创建提权作业目录：%s" % parent)


def _shell_execute_as_admin(executable, parameters, workdir):
    """用 UAC 拉起一个进程并**等它结束**。返回 (是否成功启动, 错误信息)。

    用 ShellExecuteExW 而不是 ShellExecuteW：后者不返回进程句柄，
    只能靠轮询文件猜它做完了没有；前者能直接 wait，而且用户点了「否」
    会立刻返回错误码 1223，不用干等超时。
    """
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    SW_HIDE = 0
    ERROR_CANCELLED = 1223
    INFINITE = 0xFFFFFFFF

    # use_last_error=True 是必须的：不然 ShellExecuteExW 失败后
    # ctypes.get_last_error() 拿到的是 0，分不清「用户点了否」和别的失败
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"          # 这一项就是「要 UAC」
    info.lpFile = executable
    info.lpParameters = parameters
    info.lpDirectory = workdir
    info.nShow = SW_HIDE

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        if code == ERROR_CANCELLED:
            return False, "已取消管理员权限请求，没有做任何改动"
        return False, f"无法启动提权进程（错误码 {code}）"

    if not info.hProcess:
        return False, "提权进程没有启动"

    try:
        kernel32.WaitForSingleObject(info.hProcess, INFINITE)
    finally:
        kernel32.CloseHandle(info.hProcess)
    return True, ""


def _apply(operations, item, timeout=120):
    """执行操作：需要管理员且当前不是，就走提权，否则就地做。"""
    if needs_admin(item) and not is_admin():
        return run_elevated(operations, timeout)
    from tools.startup_elevate import perform_operation
    for operation in operations:
        ok, error = perform_operation(operation)
        if not ok:
            return False, error
    return True, ""


def _disable_operations(item):
    if item.kind == "registry":
        if hive_of(item.location) is None:
            return None, "无法识别的注册表位置"
        return [_registry_op("registry_delete", item)], ""
    if item.kind == "folder":
        return [{"action": "folder_move", "src": item.path,
                 "dst": os.path.join(app_config.DATA_DIR,
                                     os.path.basename(item.path))}], ""
    if item.kind == "task":
        return [{"action": "task",
                 "args": ["/Change", "/TN", item.path, "/DISABLE"]}], ""
    if item.kind == "service":
        # 启动类型改成「已禁用」。不顺手停掉正在跑的实例 —— 有些服务有
        # 依赖关系，强停会失败，而"下次开机不再启动"这件事已经达成了。
        return [{"action": "service", "name": item.path,
                 "start_type": "disabled"}], ""
    return None, "不支持的启动项类型"


def _enable_operations(item):
    if item.kind == "registry":
        if hive_of(item.location) is None:
            return None, "无法识别的注册表位置"
        operation = _registry_op("registry_write", item)
        operation["value"] = item.command
        return [operation], ""
    if item.kind == "folder":
        stored = os.path.join(app_config.DATA_DIR, os.path.basename(item.path))
        if not os.path.exists(stored):
            return None, "备份文件已丢失，无法恢复"
        return [{"action": "folder_move", "src": stored, "dst": item.path}], ""
    if item.kind == "task":
        return [{"action": "task",
                 "args": ["/Change", "/TN", item.path, "/ENABLE"]}], ""
    if item.kind == "service":
        # 备份里 extra 存的是禁用前的启动类型，按原样写回去；
        # 老数据没有这个字段就退回「自动」，总比写死更好
        original = (item.extra or "").strip()
        if "自动" in original:
            start_type = "auto"
        elif "手动" in original:
            start_type = "demand"
        else:
            start_type = "auto"
        return [{"action": "service", "name": item.path,
                 "start_type": start_type}], ""
    return None, "不支持的启动项类型"


def _delete_operations(item):
    if item.kind == "registry":
        if hive_of(item.location) is None:
            return None, "无法识别的注册表位置"
        return [_registry_op("registry_delete", item)], ""
    if item.kind == "folder":
        return [{"action": "folder_delete", "path": item.path}], ""
    if item.kind == "task":
        return [{"action": "task",
                 "args": ["/Delete", "/TN", item.path, "/F"]}], ""
    if item.kind == "service":
        return [{"action": "service_delete", "name": item.path}], ""
    return None, "不支持的启动项类型"


def _registry_op(action, item):
    """注册表操作描述。hive 用 "HKCU"/"HKLM" 字符串传 ——
    句柄数值跨进程传没有意义，子进程要自己按标签重新打开。"""
    hive = "HKLM" if item.location.startswith("HKLM") else "HKCU"
    return {"action": action, "hive": hive,
            "subkey": item.path, "name": item.name}


def disable_item(item, disabled_list):
    """禁用一个启动项，返回 (成功, 错误信息)。

    做法是备份后移除，而不是改注册表值 —— Run 项没有「禁用」这个状态，
    只能整个删掉；先备份才能保证「恢复」能精确还原。
    """
    operations, error = _disable_operations(item)
    if operations is None:
        return False, error

    ok, error = _apply(operations, item)
    if not ok:
        return False, error

    disabled_list.append(item)
    save_disabled(disabled_list)
    return True, ""


def enable_item(item, disabled_list):
    """把之前禁用的启动项恢复回来。"""
    operations, error = _enable_operations(item)
    if operations is None:
        return False, error

    ok, error = _apply(operations, item)
    if not ok:
        return False, error

    if item in disabled_list:
        disabled_list.remove(item)
        save_disabled(disabled_list)
    return True, ""


def enable_items(items, disabled_list):
    """批量恢复。全部操作合并成**一次**提权 —— 恢复四五条只弹一次 UAC。"""
    if not items:
        return True, ""

    operations = []
    pending = []       # [(item, 这条占几个操作)]
    failures = []
    for item in items:
        one, error = _enable_operations(item)
        if one is None:
            # 一条准备不了（比如备份文件被手工删了）不该拖累其它条目 ——
            # 记下它继续走，最后一起汇报
            failures.append("%s：%s" % (item.name, error))
            continue
        operations.extend(one)
        pending.append((item, len(one)))

    if not operations:
        return False, "\n".join(failures)

    # 只要里面有一条需要提权，就整批走提权：分批走会弹好几次 UAC
    if any(needs_admin(item) for item in items) and not is_admin():
        started, error, results = _run_elevated_raw(operations, timeout=180)
        if not started:
            return False, error
    else:
        from tools.startup_elevate import perform_operation
        results = []
        for operation in operations:
            ok, error = perform_operation(operation)
            results.append({"ok": ok, "error": error})

    # 逐条对照结果：成功的才从备份里摘掉。整批里有一条失败时，
    # 其余成功的还得照常记账，否则备份会跟系统实际状态对不上。
    # 注意 failures 里已经有「准备阶段」失败的那几条了，别重置。
    offset = 0
    for item, count in pending:
        chunk = results[offset:offset + count]
        offset += count
        if chunk and all(entry.get("ok") for entry in chunk):
            if item in disabled_list:
                disabled_list.remove(item)
        else:
            reason = chunk[0].get("error") if chunk else "没有返回结果"
            failures.append("%s：%s" % (item.name, reason or "操作失败"))
    save_disabled(disabled_list)

    if failures:
        return False, "\n".join(failures)
    return True, ""


def delete_item(item):
    """彻底删除启动项（不可恢复），返回 (成功, 错误信息)。"""
    operations, error = _delete_operations(item)
    if operations is None:
        return False, error
    return _apply(operations, item)


def discard_backup(item, disabled_list):
    """禁用后又彻底删掉：把备份也清了。"""
    if item.kind == "folder":
        stored = os.path.join(app_config.DATA_DIR, os.path.basename(item.path))
        try:
            if os.path.exists(stored):
                os.remove(stored)
        except OSError:
            pass
    if item in disabled_list:
        disabled_list.remove(item)
        save_disabled(disabled_list)


HIVE_BY_TAG = {
    tag: hive for hive, _subkey, tag, _scope in RUN_LOCATIONS
}


def hive_of(location):
    return HIVE_BY_TAG.get(location)


def run_schtasks(args, timeout=20):
    """调 schtasks 并返回 (返回码, 输出)。"""
    startupinfo = None
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    try:
        proc = subprocess.run(
            ["schtasks"] + args, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=timeout,
            startupinfo=startupinfo,
        )
        output = proc.stdout.decode("gbk", errors="ignore").strip()
        return proc.returncode, output
    except Exception as error:
        return -1, str(error)


def open_location(item):
    """在资源管理器里定位到该启动项。返回 (成功, 错误信息)。"""
    if item.kind == "registry":
        # 注册表项没有「所在位置」可打开，退而打开它的程序目录
        target = item.target()
        if target and os.path.exists(target):
            return open_in_explorer(target)
        return False, "找不到对应的可执行文件"
    if item.kind == "folder":
        if os.path.exists(item.path):
            return open_in_explorer(item.path)
        return False, "文件已不存在"
    return False, "计划任务没有可打开的位置"


def open_in_explorer(path):
    try:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return True, ""
    except Exception as error:
        return False, str(error)
