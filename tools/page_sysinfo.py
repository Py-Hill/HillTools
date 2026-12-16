# -*- coding: utf-8 -*-
"""配置信息查看器：硬件 / 系统 / 网络全维度采集与展示。

采集走 psutil + WMI，wmi 模块不可用时自动退回 PowerShell CIM 查询；
静态信息采集较慢（约 5 秒），全部放在后台线程里跑。
"""

import os
import platform
import socket
import threading
import time
from datetime import datetime

import psutil
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QMenu, QMessageBox, QVBoxLayout, QWidget

import app_config
import app_theme
from app_utils import (
    as_list,
    human_bytes,
    human_time,
    human_uptime,
    now_text,
    powershell_json,
    text_of,
    to_int,
)
from widgets import Card, KeyValueTree, PageHeader, StatCard

# ============================================================
# 采集层
# ============================================================

# Windows 11 起始内部版本号。注册表的 ProductName 至今仍写着
# "Windows 10"，只能靠版本号判断，这个阈值就是唯一的依据。
WINDOWS_11_BUILD = 22000

_WMI_CACHE = {"conn": None, "failed": False, "thread": None}


def registry_text(key, name):
    """读注册表字符串值，读不到返回空串。

    老版本系统会缺 DisplayVersion 这类键，逐键兜底可以避免一个键缺失
    就把整次读取判为失败。
    """
    try:
        import winreg

        return text_of(winreg.QueryValueEx(key, name)[0])
    except Exception:
        return ""


def windows_release_name():
    """返回 (系统名称, 版本号)，例如 ("Windows 11 家庭中文版", "23H2")。

    platform.release() 在 Windows 上恒为 "10"（它只认内核主版本），
    注册表 ProductName 同样谎报 "Windows 10"，所以读 CurrentBuildNumber
    自己纠正。全失败时退回 platform，至少不显示空白。
    """
    fallback = f"{platform.system()} {platform.release()}"
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        ) as key:
            product = registry_text(key, "ProductName")
            build_text = registry_text(key, "CurrentBuildNumber")
            # Win10 1709 之前没有 DisplayVersion，退回 ReleaseId
            version = registry_text(key, "DisplayVersion") \
                or registry_text(key, "ReleaseId")
    except Exception:
        return fallback, ""

    if build_text.isdigit() and int(build_text) >= WINDOWS_11_BUILD:
        product = product.replace("Windows 10", "Windows 11")
    return product or fallback, version


def com_initialize():
    """WMI 在工作线程里必须先初始化 COM，否则 wmi.WMI() 直接抛
    x_wmi_uninitialised_thread。返回是否由本次调用完成初始化。"""
    try:
        import pythoncom

        pythoncom.CoInitialize()
        return True
    except Exception:
        return False


def com_uninitialize(initialized):
    """与 com_initialize 配对。不配对的话解释器退出时会刷
    'Win32 exception occurred releasing IUnknown'。"""
    if not initialized:
        return
    try:
        import pythoncom

        pythoncom.CoUninitialize()
    except Exception:
        pass


def get_wmi():
    """取得当前线程的 WMI 连接，连不上返回 None（自动退回 PowerShell）。

    COM 连接不能跨线程复用：在 A 线程建立、B 线程使用、A 线程结束后再释放，
    pywin32 会报 'Win32 exception occurred releasing IUnknown'。
    所以连接按线程缓存，采集线程退出前调用 release_wmi() 就地释放。
    """
    if _WMI_CACHE["failed"]:
        return None
    if _WMI_CACHE["conn"] is None or _WMI_CACHE["thread"] != threading.get_ident():
        release_wmi()
        try:
            import wmi

            _WMI_CACHE["conn"] = wmi.WMI()
            _WMI_CACHE["thread"] = threading.get_ident()
        except Exception:
            _WMI_CACHE["failed"] = True
            return None
    return _WMI_CACHE["conn"]


def release_wmi():
    """退出前主动释放 WMI 连接。

    不释放的话，pywin32 会在解释器退出阶段回收 COM 对象，
    控制台上会冒出 'Win32 exception occurred releasing IUnknown' 噪声。
    """
    conn = _WMI_CACHE.get("conn")
    if conn is None:
        return
    try:
        conn._namespace = None  # 断开底层 COM 命名空间引用
    except Exception:
        pass
    _WMI_CACHE["conn"] = None
    _WMI_CACHE["thread"] = None


def wmi_query(class_name, fields):
    """查 WMI 类并整理成 [(中文名, 值)]，失败返回空列表。"""
    results = []
    try:
        conn = get_wmi()
        if conn is None:
            return results
        for obj in conn.query(f"SELECT * FROM {class_name}"):
            for field, label in fields:
                value = getattr(obj, field, None)
                if value in (None, ""):
                    continue
                results.append((label, value))
            results.append(("---", "---"))
        if results:
            results.pop()
    except Exception:
        return []
    return results


def collect_system():
    """系统概览。"""
    boot = psutil.boot_time()
    release_name, display_version = windows_release_name()
    build = platform.version().split(".")[-1]
    version_line = f"{display_version}（内部版本 {build}）" if display_version \
        else platform.version()
    items = [
        ("计算机名", socket.gethostname()),
        ("当前用户", os.environ.get("USERNAME", "-")),
        ("操作系统", release_name),
        ("系统版本", version_line),
        ("内部版本号", platform.win32_ver()[1] or platform.release()),
        ("系统架构", f"{platform.machine()} / {platform.architecture()[0]}"),
        ("处理器标识", platform.processor() or "-"),
        ("开机时间", human_time(boot)),
        ("已运行时长", human_uptime(time.time() - boot)),
        ("Python 版本", platform.python_version()),
        ("系统目录", os.environ.get("SystemRoot", "-")),
        ("时区", time.tzname[0]),
    ]
    # 不取 WMI 的 Caption：它跟注册表 ProductName 同源，内容与「操作系统」
    # 重复，而且同样谎报 Windows 10
    for key, value in wmi_query(
        "Win32_OperatingSystem",
        [("OSArchitecture", "系统位数"), ("InstallDate", "安装日期"),
         ("SerialNumber", "系统序列号"), ("WindowsDirectory", "Windows 目录"),
         ("SystemDrive", "系统盘")],
    ):
        if key == "安装日期" and value:
            try:
                value = datetime.strptime(str(value)[:8], "%Y%m%d").strftime("%Y-%m-%d")
            except Exception:
                pass
        items.append((key, value))
    for key, value in wmi_query(
        "Win32_ComputerSystem",
        [("Manufacturer", "整机厂商"), ("Model", "整机型号"),
         ("SystemType", "系统类型"), ("TotalPhysicalMemory", "内存总量")],
    ):
        if key == "内存总量":
            value = human_bytes(to_int(value))
        items.append((key, value))
    return items


def collect_cpu():
    """处理器信息 + 缓存 + 实时频率。"""
    items = []
    for key, value in wmi_query(
        "Win32_Processor",
        [("Name", "型号"), ("Manufacturer", "厂商"), ("NumberOfCores", "物理核心"),
         ("NumberOfLogicalProcessors", "逻辑核心"), ("MaxClockSpeed", "最大频率(MHz)"),
         ("CurrentClockSpeed", "当前频率(MHz)"), ("L2CacheSize", "二级缓存(KB)"),
         ("L3CacheSize", "三级缓存(KB)"), ("SocketDesignation", "插槽"),
         ("Architecture", "架构代号"), ("ProcessorId", "处理器 ID")],
    ):
        items.append((key, value))
    if not items:
        items.append(("型号", platform.processor() or "-"))
        items.append(("物理核心", psutil.cpu_count(logical=False)))
        items.append(("逻辑核心", psutil.cpu_count()))
    freq = None
    try:
        freq = psutil.cpu_freq()
    except Exception:
        freq = None
    if freq:
        items.append(("当前实测频率", f"{freq.current:.0f} MHz（最大 {freq.max:.0f} MHz）"))
    items.append(("每核使用率", format_per_cpu()))
    return items


def format_per_cpu():
    """每个逻辑核心的使用率概览。"""
    values = psutil.cpu_percent(interval=None, percpu=True)
    return "  ".join(f"#{i}:{v:.0f}%" for i, v in enumerate(values))


def collect_board():
    """主板 / BIOS / 机箱。"""
    items = []
    for key, value in wmi_query(
        "Win32_BaseBoard",
        [("Manufacturer", "主板厂商"), ("Product", "主板型号"),
         ("SerialNumber", "主板序列号"), ("Version", "主板版本")],
    ):
        items.append((key, value))
    for key, value in wmi_query(
        "Win32_BIOS",
        [("Manufacturer", "BIOS 厂商"), ("SMBIOSBIOSVersion", "BIOS 版本"),
         ("ReleaseDate", "BIOS 日期"), ("SerialNumber", "BIOS 序列号"),
         ("SMBIOSMajorVersion", "SMBIOS 主版本")],
    ):
        if key == "BIOS 日期" and value:
            try:
                value = datetime.strptime(str(value)[:8], "%Y%m%d").strftime("%Y-%m-%d")
            except Exception:
                pass
        items.append((key, value))
    return items


MEMORY_TYPE_MAP = {
    20: "DDR",
    21: "DDR2",
    22: "DDR2 FB-DIMM",
    24: "DDR3",
    26: "DDR4",
    34: "DDR5",
    0: "未知",
}


def collect_memory_detail():
    """内存条明细 + 主板插槽总数。"""
    items = []
    total_slots = 0
    for obj in as_list(wmi_query_raw("Win32_PhysicalMemoryArray")):
        total_slots = to_int(getattr(obj, "MemoryDevices", 0))

    modules = wmi_query_raw("Win32_PhysicalMemory")
    if not modules:
        return [("内存条", "未获取到（需要管理员权限或 WMI 不可用）")]
    for index, obj in enumerate(modules, start=1):
        capacity = to_int(getattr(obj, "Capacity", 0))
        speed = to_int(getattr(obj, "Speed", 0))
        configured = to_int(getattr(obj, "ConfiguredClockSpeed", 0))
        memory_type = MEMORY_TYPE_MAP.get(to_int(getattr(obj, "SMBIOSMemoryType", 0)), "未知")
        items.append((f"内存条 {index}", getattr(obj, "DeviceLocator", "-")))
        items.append(("    容量", human_bytes(capacity)))
        items.append(("    类型", memory_type))
        items.append(("    标称频率", f"{speed} MHz"))
        items.append(("    实际频率", f"{configured} MHz"))
        items.append(("    厂商", getattr(obj, "Manufacturer", "-")))
        items.append(("    型号", str(getattr(obj, "PartNumber", "-")).strip()))
        items.append(("    序列号", str(getattr(obj, "SerialNumber", "-")).strip()))
        items.append(("    位宽", f"{to_int(getattr(obj, 'DataWidth', 0))} bit"))
    if total_slots:
        items.append(("主板内存插槽", f"共 {total_slots} 个，已使用 {len(modules)} 个"))
    total = sum(to_int(getattr(obj, "Capacity", 0)) for obj in modules)
    items.append(("内存条合计", human_bytes(total)))
    return items


def wmi_date(value):
    """WMI 的 CIM 时间戳 20250611000000.000000-000 转成 2025-06-11。"""
    text = str(value or "")
    if len(text) < 8 or not text[:8].isdigit():
        return "-"
    try:
        return datetime.strptime(text[:8], "%Y%m%d").strftime("%Y-%m-%d")
    except Exception:
        return text


def collect_gpu():
    """显卡与显示输出。"""
    items = []
    for index, obj in enumerate(as_list(wmi_query_raw("Win32_VideoController")), start=1):
        items.append((f"显卡 {index}", getattr(obj, "Name", "-")))
        items.append(("    显存", f"{human_bytes(to_int(getattr(obj, 'AdapterRAM', 0)))}"
                                  "（WMI 上限 4G，仅供参考）"))
        items.append(("    驱动版本", getattr(obj, "DriverVersion", "-")))
        items.append(("    驱动日期", wmi_date(getattr(obj, "DriverDate", None))))
        width = getattr(obj, "CurrentHorizontalResolution", None)
        height = getattr(obj, "CurrentVerticalResolution", None)
        items.append(("    当前分辨率", f"{width} x {height}" if width and height else "-"))
        refresh = getattr(obj, "CurrentRefreshRate", None)
        items.append(("    刷新率", f"{refresh} Hz" if refresh else "-"))
        items.append(("    视频处理器", getattr(obj, "VideoProcessor", "-")))
        items.append(("    状态", getattr(obj, "Status", "-")))
    if not items:
        items.append(("显卡", "未获取到（WMI 不可用）"))
    return items


def wmi_query_raw(class_name):
    """只取原始 WMI 对象，交给调用方自己挑字段。"""
    try:
        conn = get_wmi()
        if conn is None:
            return []
        return list(conn.query(f"SELECT * FROM {class_name}"))
    except Exception:
        return []


def collect_disk():
    """分区使用情况 + 物理磁盘型号。"""
    items = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        items.append((f"{part.device}  文件系统 {part.fstype}", ""))
        items.append(("    总容量", human_bytes(usage.total)))
        items.append(("    已使用", f"{human_bytes(usage.used)}（{usage.percent}%）"))
        items.append(("    剩余", human_bytes(usage.free)))
        items.append(("    挂载选项", part.opts))
    for index, obj in enumerate(as_list(wmi_query_raw("Win32_DiskDrive")), start=1):
        items.append((f"物理磁盘 {index}", str(getattr(obj, "Model", "-")).strip()))
        items.append(("    接口类型", getattr(obj, "InterfaceType", "-")))
        items.append(("    容量", human_bytes(to_int(getattr(obj, "Size", 0)))))
        items.append(("    分区数", getattr(obj, "Partitions", "-")))
        items.append(("    序列号", str(getattr(obj, "SerialNumber", "-")).strip()))
        items.append(("    状态", getattr(obj, "Status", "-")))
    return items


def collect_network():
    """网卡、IP、网关、DNS。"""
    items = [
        ("主机名", socket.gethostname()),
        ("本机内网 IP", get_local_ip()),
    ]
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    gateway_map = get_gateway_map()
    for name, addr_list in addrs.items():
        stat = stats.get(name)
        if stat and not stat.isup:
            continue
        if "loopback" in name.lower():  # 回环网卡没有排查价值
            continue
        items.append((name, f"{'已连接' if stat and stat.isup else '未连接'}"
                            f"{f' · {stat.speed} Mbps' if stat and stat.speed else ''}"))
        for addr in addr_list:
            if addr.family == socket.AF_INET:
                items.append(("    IPv4", addr.address))
                items.append(("    子网掩码", addr.netmask))
            elif addr.family == psutil.AF_LINK:
                items.append(("    MAC", addr.address))
        gateway, dns = lookup_gateway(gateway_map, name)
        items.append(("    默认网关", gateway))
        items.append(("    DNS", dns))
    counters = psutil.net_io_counters()
    items.append(("累计发送", human_bytes(counters.bytes_sent)))
    items.append(("累计接收", human_bytes(counters.bytes_recv)))
    return items


def get_local_ip():
    """拿本机对外通信时使用的内网 IP，不实际发包。"""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except Exception:
        return "-"
    finally:
        if sock is not None:
            sock.close()


GATEWAY_SCRIPT = (
    'Get-NetIPConfiguration | Select-Object InterfaceAlias,'
    '@{n="Gateway";e={($_.IPv4DefaultGateway.NextHop) -join ","}},'
    '@{n="DNS";e={(($_.DNSServer | Where-Object {$_.AddressFamily -eq 2} | '
    'ForEach-Object {$_.ServerAddresses})) -join ","}} | ConvertTo-Json -Compress'
)


def get_gateway_map():
    """网卡名 -> (默认网关, DNS)。Get-NetIPConfiguration 的别名和 psutil 网卡名一致。"""
    result = {}
    for item in as_list(powershell_json(GATEWAY_SCRIPT, timeout=25)):
        alias = str(item.get("InterfaceAlias") or "").strip()
        if not alias:
            continue
        result[alias] = (join_text(item.get("Gateway")), join_text(item.get("DNS")))
    return result


def join_text(value):
    """PowerShell 返回的可能是字符串、列表或嵌套列表，统一拼成逗号分隔文本。"""
    if value is None or value == "":
        return "-"
    if isinstance(value, (list, tuple)):
        parts = [join_text(item) for item in value]
        parts = [p for p in parts if p != "-"]
        return ", ".join(parts) if parts else "-"
    return str(value).strip() or "-"


def lookup_gateway(gateway_map, adapter_name):
    """先精确匹配网卡名，匹配不上再退回子串匹配。"""
    if adapter_name in gateway_map:
        return gateway_map[adapter_name]
    for key, value in gateway_map.items():
        if key and (key in adapter_name or adapter_name in key):
            return value
    return ("-", "-")


def collect_display():
    """显示器与分辨率。Win32_DesktopMonitor 在 Win10+ 常返回空，退回显示器 PnP 信息。"""
    items = []
    for index, obj in enumerate(as_list(wmi_query_raw("Win32_DesktopMonitor")), start=1):
        width = text_of(getattr(obj, "ScreenWidth", None))
        height = text_of(getattr(obj, "ScreenHeight", None))
        items.append((f"显示器 {index}", getattr(obj, "Name", "-")))
        items.append(("    屏幕分辨率", f"{width} x {height}"))
    for index, obj in enumerate(as_list(wmi_query_raw("Win32_VideoController")), start=1):
        width = getattr(obj, "CurrentHorizontalResolution", None)
        height = getattr(obj, "CurrentVerticalResolution", None)
        if width and height:
            items.append(("当前主显示模式", f"{width} x {height} @ "
                                            f"{text_of(getattr(obj, 'CurrentRefreshRate', None))} Hz"))
        break
    if not items:
        items.append(("显示器", "未获取到显示器信息"))
    return items


def collect_battery():
    """电池状态，台式机返回空。"""
    try:
        battery = psutil.sensors_battery()
    except Exception:
        battery = None
    if battery is None:
        return [("电池", "未检测到电池（台式机或驱动不支持）")]
    items = [
        ("电量", f"{battery.percent:.0f}%"),
        ("供电状态", "已接通电源" if battery.power_plugged else "使用电池中"),
    ]
    if battery.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
        items.append(("预计可用", human_uptime(battery.secsleft)))
    return items


def collect_runtime():
    """运行环境类信息。"""
    items = [
        ("进程总数", len(psutil.pids())),
        ("逻辑核心", psutil.cpu_count()),
        ("内存总量", human_bytes(psutil.virtual_memory().total)),
        ("交换分区", human_bytes(psutil.swap_memory().total)),
        ("当前时间", now_text()),
    ]
    try:
        items.append(("本工具句柄数", psutil.Process().num_handles()))
    except Exception:
        pass
    try:
        items.append(("本工具线程数", psutil.Process().num_threads()))
    except Exception:
        pass
    return items


def collect_static_sections():
    """一次性采集全部静态信息，供后台线程调用（内部负责 COM 初始化）。"""
    initialized = com_initialize()
    try:
        return collect_static_sections_inner()
    finally:
        release_wmi()
        com_uninitialize(initialized)


def collect_static_sections_inner():
    builders = [
        ("系统概览", collect_system),
        ("处理器", collect_cpu),
        ("主板与 BIOS", collect_board),
        ("内存条明细", collect_memory_detail),
        ("显卡与显示", collect_gpu),
        ("磁盘", collect_disk),
        ("网络", collect_network),
        ("显示器", collect_display),
        ("电池", collect_battery),
        ("运行环境", collect_runtime),
    ]
    sections = []
    for title, builder in builders:
        try:
            sections.append((title, builder()))
        except Exception as error:
            sections.append((title, [("采集失败", str(error))]))
    return sections


def collect_live_sections():
    """实时负载信息，刷新频率高，只走 psutil。"""
    cpu_total = psutil.cpu_percent(interval=None)
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    net = psutil.net_io_counters()
    io = psutil.disk_io_counters()

    overview = [
        ("CPU 总使用率", f"{cpu_total:.1f}%"),
        ("每核使用率", format_per_cpu()),
    ]
    try:
        freq = psutil.cpu_freq()
        if freq:
            overview.append(("当前频率", f"{freq.current:.0f} MHz"))
    except Exception:
        pass

    mem_items = [
        ("物理内存总量", human_bytes(memory.total)),
        ("已使用", f"{human_bytes(memory.used)}（{memory.percent}%）"),
        ("可用", human_bytes(memory.available)),
        ("交换分区总量", human_bytes(swap.total)),
        ("交换分区使用率", f"{swap.percent}%"),
    ]

    disk_items = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disk_items.append((f"{part.device}", f"{human_bytes(usage.used)} / "
                                            f"{human_bytes(usage.total)}（{usage.percent}%）"))
    if io:
        disk_items.append(("累计读", human_bytes(io.read_bytes)))
        disk_items.append(("累计写", human_bytes(io.write_bytes)))

    net_items = [
        ("累计上传", human_bytes(net.bytes_sent)),
        ("累计下载", human_bytes(net.bytes_recv)),
        ("上行数据包", f"{net.packets_sent:,}"),
        ("下行数据包", f"{net.packets_recv:,}"),
    ]

    counters = [
        ("进程总数", len(psutil.pids())),
        ("开机时长", human_uptime(time.time() - psutil.boot_time())),
        ("刷新时间", now_text()),
    ]
    return [
        ("实时负载", overview),
        ("内存", mem_items),
        ("磁盘占用", disk_items),
        ("网络流量", net_items),
        ("计数", counters),
    ]


def safe_call(func, default=None):
    try:
        return func()
    except Exception:
        return default


def collect_overview_cards():
    """顶部统计卡需要的原始数值。"""
    memory = psutil.virtual_memory()
    cpu_total = psutil.cpu_percent(interval=None)
    disks = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disks.append((part.device, usage))
    total = sum(u.total for _, u in disks)
    used = sum(u.used for _, u in disks)
    disk_percent = (used / total * 100) if total else 0
    # 卡片只放「Windows 11」这种短名，完整名称在详细列表里
    os_name = " ".join(windows_release_name()[0].split()[:2])
    return {
        "cpu": cpu_total,
        "cpu_count": psutil.cpu_count(),
        "memory_percent": memory.percent,
        "memory_used": memory.used,
        "memory_total": memory.total,
        "disk_percent": disk_percent,
        "disk_used": used,
        "disk_total": total,
        "disk_count": len(disks),
        "uptime": time.time() - psutil.boot_time(),
        "os_name": os_name,
        "process_count": len(psutil.pids()),
    }


# ============================================================
# 页面：配置信息查看器
# ============================================================


class SysInfoPage(QWidget):
    """硬件 / 系统 / 网络体检页。"""

    static_ready = pyqtSignal(list)
    live_ready = pyqtSignal(list, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.static_sections = []
        self.live_sections = []
        self.loading = False
        self.live_loading = False
        self.alive = True
        self.worker_threads = []

        self.static_ready.connect(self._on_static_ready)
        self.live_ready.connect(self._on_live_ready)

        self._build_ui()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(2000)
        self.refresh_timer.timeout.connect(self.reload_live)
        # 定时器和首次采集都交给 on_show 触发：只有页面可见时才干活，
        # 否则多个页面同时轮询会互相抢线程，把静态采集拖到十几秒。
        self.static_loaded = False

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(14)

        header = PageHeader(
            "配置信息查看器",
            "硬件 · 系统 · 网络 全维度体检，静态信息采集较慢，实时数据每 2 秒刷新",
            self,
        )
        self.refresh_button = header.add_button("重新采集", self.reload_static, "primary")
        header.add_button("复制全部", self.copy_all)
        header.add_button("导出报告", self.export_report)
        layout.addWidget(header)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_cpu = StatCard("处理器负载", "-", "正在采集…", self)
        self.card_memory = StatCard("内存占用", "-", "正在采集…", self)
        self.card_disk = StatCard("磁盘占用", "-", "正在采集…", self)
        self.card_system = StatCard("系统", "-", "正在采集…", self)
        for card in (self.card_cpu, self.card_memory, self.card_disk, self.card_system):
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        card = Card(self, padding=14)
        self.tree = KeyValueTree()
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_menu)
        card.body.addWidget(self.tree)
        layout.addWidget(card, 1)

        self.status_label = QLabel("正在采集系统信息…")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def set_status(self, text):
        """主窗口会把这个方法包一层，同时把信息打到状态栏。"""
        self.status_label.setText(text)

    def on_show(self):
        self.refresh_timer.start()
        if not self.static_loaded:
            self.static_loaded = True
            self.reload_static()
        self.reload_live()

    def on_hide(self):
        self.refresh_timer.stop()

    def stop(self):
        """关窗时调用：停掉轮询，阻止后台线程发信号，并释放 WMI 连接。"""
        self.alive = False
        self.refresh_timer.stop()
        release_wmi()

    # ---------------- 采集 ----------------
    def start_worker(self, target, *args):
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        self.worker_threads = [t for t in self.worker_threads if t.is_alive()]
        self.worker_threads.append(thread)
        return thread

    def reload_static(self):
        if self.loading or not self.alive:
            return
        self.loading = True
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("采集中…")
        self.set_status("正在采集静态信息（WMI 较慢，请稍候）…")
        self.start_worker(self._static_worker)

    def _static_worker(self):
        sections = collect_static_sections()  # 内部已处理 COM 初始化与释放
        if self.alive:
            self.static_ready.emit(sections)

    def _on_static_ready(self, sections):
        self.static_sections = sections
        self.loading = False
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("重新采集")
        self._render()
        self.set_status(f"静态信息采集完成 · {now_text()}")

    def reload_live(self):
        """实时采集和静态采集是两条独立线程，互不阻塞。"""
        if self.live_loading or not self.alive:
            return
        self.live_loading = True
        self.start_worker(self._live_worker)

    def _live_worker(self):
        try:
            sections = collect_live_sections()
            cards = collect_overview_cards()
        except Exception as error:
            sections = [("实时负载", [("采集失败", str(error))])]
            cards = {}
        if self.alive:
            self.live_ready.emit(sections, cards)

    def _on_live_ready(self, live_sections, cards):
        self.live_loading = False
        self.live_sections = live_sections
        if cards:
            self._update_cards(cards)
        self._render()

    def _update_cards(self, cards):
        self.card_cpu.set_value(
            f"{cards['cpu']:.1f}%",
            cards["cpu"],
            f"{cards['cpu_count']} 个逻辑核心",
        )
        self.card_memory.set_value(
            human_bytes(cards["memory_used"]),
            cards["memory_percent"],
            f"共 {human_bytes(cards['memory_total'])} · 已用 {cards['memory_percent']}%",
        )
        self.card_disk.set_value(
            human_bytes(cards["disk_used"]),
            cards["disk_percent"],
            f"{cards['disk_count']} 个分区 · 共 {human_bytes(cards['disk_total'])}",
        )
        self.card_system.set_value(
            f"{cards['os_name']}",
            None,
            f"已开机 {human_uptime(cards['uptime'])} · {cards['process_count']} 个进程",
        )

    def _render(self):
        if not self.static_sections:
            return
        sections = list(self.static_sections)
        sections.insert(0, ("实时负载", self.live_sections[0][1]) if self.live_sections else ("实时负载", []))
        for title, items in self.live_sections[1:]:
            sections.append((title, items))
        self.tree.set_sections(sections)

    # ---------------- 交互 ----------------
    def _on_tree_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        menu = QMenu(self)
        copy_row = menu.addAction("复制此项（项目 + 值）")
        copy_value = menu.addAction("仅复制值")
        action = menu.exec_(self.tree.viewport().mapToGlobal(position))
        if action == copy_row:
            self._to_clipboard(f"{item.text(0)}: {item.text(1)}")
        elif action == copy_value:
            self._to_clipboard(item.text(1))

    def _to_clipboard(self, text):
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
        self.set_status(f"已复制到剪贴板：{text[:40]}")

    def copy_all(self):
        self._to_clipboard(self.tree.all_text())
        self.set_status("全部配置信息已复制到剪贴板")

    def export_report(self):
        from PyQt5.QtWidgets import QFileDialog

        default_name = f"config_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "导出配置报告", default_name, "文本文件 (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(f"{app_config.APP_NAME} 配置报告  {now_text()}\n")
                file.write("=" * 60 + "\n")
                file.write(self.tree.all_text())
            self.set_status(f"报告已导出：{path}")
        except Exception as error:
            QMessageBox.warning(self, "导出失败", str(error))
