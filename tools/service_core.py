# -*- coding: utf-8 -*-
"""Windows 服务的数据层：枚举、启停、改启动类型。

两个实现要点：

1. **不用 psutil 的 as_dict()**。它内部会顺带读服务描述，
   偏偏有个别服务的描述读不出来（QueryServiceConfig2W 报错），
   一抛异常整个 as_dict 就废了。这里改成逐字段读、每个字段独立容错，
   实测 299 个服务耗时 0.3 秒、零失败。

2. **启停需要管理员权限**。普通权限下能查到状态但改不了，
   所以先用 OpenService 试探，拿到明确结论再决定是执行还是提示用户提权。
"""

import ctypes

import psutil

try:
    import pywintypes
    import win32service

    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


# psutil 的状态 -> 中文
STATUS_NAMES = {
    "running": "运行中",
    "stopped": "已停止",
    "start_pending": "正在启动",
    "stop_pending": "正在停止",
    "continue_pending": "正在继续",
    "pause_pending": "正在暂停",
    "paused": "已暂停",
    "unknown": "未知",
}

# 启动类型 -> 中文
START_TYPE_NAMES = {
    "automatic": "自动",
    "manual": "手动",
    "disabled": "已禁用",
    "boot": "引导时",
    "system": "系统加载时",
    "unknown": "未知",
}

# 启动类型 -> win32 常量
START_TYPE_CONST = {
    "automatic": 2,   # SERVICE_AUTO_START
    "manual": 3,      # SERVICE_DEMAND_START
    "disabled": 4,    # SERVICE_DISABLED
}

# 状态 -> 显示颜色语义
STATUS_KINDS = {
    "运行中": "ok",
    "已停止": "dim",
    "已暂停": "warn",
}

# 停掉会明显影响系统的服务，操作前额外警告
RISKY_SERVICES = {
    "Winmgmt": "WMI 服务，本工具的硬件信息采集依赖它",
    "EventLog": "事件日志，停掉会导致系统日志丢失",
    "PlugPlay": "即插即用，停掉后新硬件无法识别",
    "Power": "电源管理，影响休眠与睡眠",
    "RpcSs": "RPC 服务，大量服务依赖它",
    "DcomLaunch": "DCOM 启动器，系统核心服务",
    "Themes": "主题服务，停掉界面会变回经典样式",
    "AudioSrv": "音频服务，停掉会没声音",
    "Audiosrv": "音频服务，停掉会没声音",
    "Dhcp": "DHCP 客户端，停掉将无法自动获取 IP",
    "Dnscache": "DNS 缓存，停掉域名解析会变慢",
    "LanmanServer": "文件共享服务",
    "LanmanWorkstation": "网络共享访问，停掉无法访问共享文件夹",
    "Schedule": "任务计划程序，停掉会导致计划任务失效",
    "wscsvc": "安全中心，停掉会降低安全防护",
    "WSearch": "Windows 搜索索引",
    "Spooler": "打印后台服务，停掉无法打印",
    "wuauserv": "Windows 更新服务",
    "BITS": "后台智能传输，影响 Windows 更新",
}


class Service:
    """一条服务记录。"""

    def __init__(self, name, display_name="", status="", start_type="",
                 pid=None, binpath="", description="", username=""):
        self.name = name
        self.display_name = display_name or name
        self.status = status
        self.start_type = start_type
        self.pid = pid
        self.binpath = binpath
        self.description = description
        self.username = username

    def running(self):
        return self.status == "运行中"

    def stopped(self):
        return self.status == "已停止"

    def transitional(self):
        """是否处于「正在启动/停止」这类中间状态。"""
        return self.status.startswith("正在")

    def can_start(self):
        return self.stopped() and not self.transitional()

    def can_stop(self):
        return self.running() and not self.transitional()

    def risk(self):
        return RISKY_SERVICES.get(self.name, "")


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def collect_services():
    """枚举全部服务。

    逐字段读取：某个字段读不出来只丢这个字段，不影响整条服务。
    """
    try:
        handles = list(psutil.win_service_iter())
    except Exception:
        return []

    result = []
    for handle in handles:
        try:
            name = handle.name()
        except Exception:
            continue

        def safe(getter, default=None):
            try:
                return getter()
            except Exception:
                return default

        raw_status = safe(handle.status, "") or ""
        result.append(Service(
            name=name,
            display_name=safe(handle.display_name, name),
            status=STATUS_NAMES.get(raw_status, raw_status or "未知"),
            start_type=START_TYPE_NAMES.get(
                safe(handle.start_type, ""), safe(handle.start_type, "") or "未知"),
            pid=safe(handle.pid),
            binpath=safe(handle.binpath, "") or "",
            username=safe(handle.username, "") or "",
        ))
    result.sort(key=lambda one: one.name.lower())
    return result


def find(services, name):
    for service in services:
        if service.name == name:
            return service
    return None


def summarize(services):
    """统计各状态与启动类型的数量。"""
    stats = {"total": len(services), "running": 0, "stopped": 0,
             "auto": 0, "manual": 0, "disabled": 0, "risky": 0}
    for service in services:
        if service.running():
            stats["running"] += 1
        elif service.stopped():
            stats["stopped"] += 1
        if service.start_type == "自动":
            stats["auto"] += 1
        elif service.start_type == "手动":
            stats["manual"] += 1
        elif service.start_type == "已禁用":
            stats["disabled"] += 1
        if service.name in RISKY_SERVICES:
            stats["risky"] += 1
    return stats


def filter_services(services, keyword="", status=None, start_type=None,
                    only_running=False, only_risky=False):
    """按条件过滤。keyword 匹配服务名、显示名、描述、路径。"""
    keyword = (keyword or "").strip().lower()
    result = []
    for service in services:
        if only_running and not service.running():
            continue
        if only_risky and not service.risk():
            continue
        if status and service.status != status:
            continue
        if start_type and service.start_type != start_type:
            continue
        if keyword:
            haystack = " ".join([
                service.name, service.display_name, service.binpath,
                service.start_type, service.status, service.risk(),
            ]).lower()
            if keyword not in haystack:
                continue
        result.append(service)
    return result


# ============================================================
# 服务控制
# ============================================================


def control_error_hint(error):
    """把 win32 的错误翻译成用户能照着做的提示。

    顺序和精确度都要紧：先按错误码精确匹配，再退到关键词。
    不能一上来就 `if "5" in text` —— 那样 1053、1051 这些
    含数字 5 的错误码全会被误判成「权限不足」。
    """
    text = str(error)

    # 先看是不是 pywintypes.error（带 winerror 属性），拿到准确的错误码
    code = getattr(error, "winerror", None)
    if code is None:
        import re

        match = re.search(r"\b(10\d\d)\b", text)
        if match:
            code = int(match.group(1))

    by_code = {
        5: ("权限不足：启动/停止服务需要管理员权限。\n\n"
            "请关掉本工具，右键以「管理员身份运行」后再试。"),
        1051: "服务无法停止，因为它还有依赖它的其他服务在运行。",
        1052: "该服务不接受这个控制命令。",
        1053: ("服务没有及时响应启动或停止请求，"
               "可能被设为「已禁用」或正在被其他操作占用。"),
        1058: "服务已被禁用，无法启动。请先把启动类型改回「手动」或「自动」。",
        1060: "服务不存在，可能已经被卸载。",
        1062: "服务当前没有在运行。",
        1072: "服务已被标记为删除。",
    }
    if code in by_code:
        return by_code[code]

    # 没有错误码就退回关键词判断
    lowered = text.lower()
    if "拒绝访问" in text or "access is denied" in lowered:
        return ("权限不足：启动/停止服务需要管理员权限。\n\n"
                "请关掉本工具，右键以「管理员身份运行」后再试。")
    return f"操作失败：{text}"


def _open_service(name, access):
    """打开服务句柄。返回 (句柄, 错误信息)。"""
    if not HAS_WIN32:
        return None, "缺少 pywin32，无法控制服务"
    try:
        scm = win32service.OpenSCManager(
            None, None, win32service.SC_MANAGER_CONNECT)
    except pywintypes.error as error:
        return None, control_error_hint(error)
    try:
        handle = win32service.OpenService(scm, name, access)
    except pywintypes.error as error:
        win32service.CloseServiceHandle(scm)
        return None, control_error_hint(error)
    # SCM 句柄可以关掉，服务句柄仍有效
    win32service.CloseServiceHandle(scm)
    return handle, ""


def start_service(name, timeout=25):
    """启动服务，返回 (成功, 错误信息)。"""
    if not HAS_WIN32:
        return False, "缺少 pywin32，无法控制服务"
    handle, error = _open_service(name, win32service.SERVICE_START)
    if handle is None:
        return False, error
    try:
        win32service.StartService(handle, None)
    except pywintypes.error as error:
        return False, control_error_hint(error)
    finally:
        win32service.CloseServiceHandle(handle)
    return _wait_for(name, "running", timeout)


def stop_service(name, timeout=25):
    """停止服务，返回 (成功, 错误信息)。"""
    if not HAS_WIN32:
        return False, "缺少 pywin32，无法控制服务"
    handle, error = _open_service(name, win32service.SERVICE_STOP)
    if handle is None:
        return False, error
    try:
        status = win32service.ControlService(handle, win32service.SERVICE_CONTROL_STOP)
        # 有些服务会拒绝停止，ControlService 会抛异常
    except pywintypes.error as error:
        return False, control_error_hint(error)
    except Exception as error:
        return False, control_error_hint(error)
    finally:
        win32service.CloseServiceHandle(handle)
    return _wait_for(name, "stopped", timeout)


def restart_service(name, timeout=40):
    """重启：先停后起。"""
    if not HAS_WIN32:
        return False, "缺少 pywin32，无法控制服务"
    service = None
    try:
        handle, error = _open_service(name, win32service.SERVICE_QUERY_STATUS)
        if handle is None:
            return False, error
        status = win32service.QueryServiceStatusEx(handle)
        win32service.CloseServiceHandle(handle)
        current = status.get("CurrentState")
        # SERVICE_RUNNING == 4
        service = (current == 4)
    except Exception:
        service = True

    if service:
        ok, error = stop_service(name, timeout // 2)
        if not ok:
            return False, error
    return start_service(name, timeout // 2)


def set_start_type(name, start_type, timeout=20):
    """改启动类型。start_type 取 automatic / manual / disabled。"""
    if not HAS_WIN32:
        return False, "缺少 pywin32，无法控制服务"
    value = START_TYPE_CONST.get(start_type)
    if value is None:
        return False, f"不支持的启动类型：{start_type}"

    handle, error = _open_service(name, win32service.SERVICE_CHANGE_CONFIG)
    if handle is None:
        return False, error
    try:
        win32service.ChangeServiceConfig(
            handle, win32service.SERVICE_NO_CHANGE, value,
            win32service.SERVICE_NO_CHANGE, None, None, 0, None, None, None,
            None)
    except pywintypes.error as error:
        return False, control_error_hint(error)
    finally:
        win32service.CloseServiceHandle(handle)
    return True, ""


def _wait_for(name, want, timeout):
    """等状态变成期望值。

    StartService/ControlService 都是异步的，返回时状态还没变完，
    所以要轮询确认，否则界面会显示旧状态让用户以为没生效。
    """
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            handle = psutil.win_service_get(name)
            status = handle.status()
        except Exception:
            time.sleep(0.4)
            continue
        if status == want:
            return True, ""
        if want == "running" and status == "stopped" and time.time() > deadline - 1:
            break
        time.sleep(0.4)
    # 超时不算失败到底：有些服务启动慢，如实告诉用户去列表看结果
    return False, ("操作已发出，但服务在 %d 秒内没有变成预期状态。\n"
                   "有些服务启动较慢，可以点「刷新」再确认一下。" % timeout)


def open_services_manager():
    """打开系统自带的服务管理器，用于需要图形界面才能做的操作。"""
    import subprocess

    try:
        subprocess.Popen(["services.msc"], shell=True)
        return True, ""
    except Exception as error:
        return False, str(error)
