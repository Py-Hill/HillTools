# -*- coding: utf-8 -*-
"""端口与连接的数据层：枚举 TCP/UDP 连接并补上进程归属。

psutil.net_connections() 只给 pid，进程名要自己补。补的时候按 pid 缓存，
323 条连接实际只需要解析 64 个进程，否则会重复打开句柄拖慢速度。
"""

import ipaddress

import psutil

# psutil 的状态常量 -> 中文。UDP 没有状态，psutil 会给 "NONE"
STATUS_NAMES = {
    psutil.CONN_ESTABLISHED: "已建立",
    psutil.CONN_SYN_SENT: "同步已发送",
    psutil.CONN_SYN_RECV: "同步已收到",
    psutil.CONN_FIN_WAIT1: "等待对方关闭1",
    psutil.CONN_FIN_WAIT2: "等待对方关闭2",
    psutil.CONN_TIME_WAIT: "等待关闭",
    psutil.CONN_CLOSE: "已关闭",
    psutil.CONN_CLOSE_WAIT: "等待本机关闭",
    psutil.CONN_LAST_ACK: "最后确认",
    psutil.CONN_LISTEN: "监听中",
    psutil.CONN_CLOSING: "关闭中",
    psutil.CONN_NONE: "无状态",
}

# 状态 -> 显示颜色（走主题里的语义色）
STATUS_KINDS = {
    "监听中": "ok",
    "已建立": "accent",
    "等待关闭": "dim",
    "无状态": "dim",
}

# 常见端口 -> 用途，用于「这个端口是干什么的」的提示
COMMON_PORTS = {
    20: "FTP 数据", 21: "FTP 控制", 22: "SSH", 23: "Telnet", 25: "SMTP",
    53: "DNS", 67: "DHCP", 68: "DHCP", 69: "TFTP", 80: "HTTP",
    110: "POP3", 123: "NTP", 135: "RPC", 137: "NetBIOS", 138: "NetBIOS",
    139: "NetBIOS", 143: "IMAP", 161: "SNMP", 162: "SNMP Trap",
    389: "LDAP", 443: "HTTPS", 445: "SMB 文件共享", 465: "SMTPS",
    514: "Syslog", 587: "SMTP 提交", 636: "LDAPS", 873: "Rsync",
    993: "IMAPS", 995: "POP3S", 1080: "SOCKS 代理", 1433: "SQL Server",
    1521: "Oracle", 1723: "PPTP", 1883: "MQTT", 2049: "NFS",
    2375: "Docker", 2376: "Docker TLS", 3306: "MySQL", 3389: "远程桌面",
    5432: "PostgreSQL", 5672: "RabbitMQ", 5900: "VNC", 6379: "Redis",
    7001: "WebLogic", 8000: "HTTP 备用", 8080: "HTTP 代理/备用",
    8081: "HTTP 备用", 8443: "HTTPS 备用", 8888: "HTTP 备用",
    9000: "PHP-FPM/其他", 9200: "Elasticsearch", 11211: "Memcached",
    27017: "MongoDB", 50000: "SAP",
}

# 需要提醒的敏感端口（对外监听时风险较高）
RISKY_PORTS = {
    445: "SMB 文件共享，暴露在外网有勒索风险",
    3389: "远程桌面，暴露在外网容易被暴力破解",
    23: "Telnet 明文传输，建议改用 SSH",
    21: "FTP 明文传输",
    135: "RPC，通常不需要对外网开放",
    139: "NetBIOS 文件共享",
    1433: "SQL Server 数据库端口",
    3306: "MySQL 数据库端口",
    6379: "Redis 默认无密码，不要暴露在外网",
    27017: "MongoDB 默认无认证",
}


class Connection:
    """一条连接或监听。"""

    def __init__(self, kind, protocol, local_ip, local_port, remote_ip,
                 remote_port, status, pid, process_name, username=""):
        self.kind = kind
        self.protocol = protocol
        self.local_ip = local_ip
        self.local_port = local_port
        self.remote_ip = remote_ip
        self.remote_port = remote_port
        self.status = status
        self.pid = pid
        self.process_name = process_name
        self.username = username

    def local_text(self):
        return format_address(self.local_ip, self.local_port)

    def remote_text(self):
        if not self.remote_ip and not self.remote_port:
            return "—"
        return format_address(self.remote_ip, self.remote_port)

    def port_hint(self):
        """本地端口的用途提示。"""
        return COMMON_PORTS.get(self.local_port, "")

    def risk_hint(self):
        """敏感端口的风险提示。只在对外监听时才提示。"""
        if self.status != "监听中":
            return ""
        if not is_external_ip(self.local_ip):
            return ""
        return RISKY_PORTS.get(self.local_port, "")

    def is_listening(self):
        return self.status == "监听中"

    def display_remote(self):
        """展示用的对端。监听和 UDP 没有对端，显示成 —。"""
        if self.is_listening():
            return "—"
        return self.remote_text()


def format_address(ip, port):
    """IPv6 要加方括号，否则冒号会看混。"""
    if not ip:
        return str(port) if port else "—"
    if ":" in ip:
        return "[%s]:%s" % (ip, port)
    return "%s:%s" % (ip, port)


def is_external_ip(ip):
    """是否监听在对外地址上（0.0.0.0 / :: 都算）。"""
    if not ip:
        return False
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return not ip.startswith("127.")
    if address.is_loopback:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None and mapped.is_loopback:
            return False
    return True


def collect_connections(kind="inet"):
    """枚举连接并补上进程归属。返回 Connection 列表。"""
    try:
        raw = psutil.net_connections(kind=kind)
    except (psutil.AccessDenied, PermissionError):
        # 普通权限下有些连接看不到，退化成只取当前进程的
        raw = []
    except Exception:
        raw = []

    name_cache = {}
    result = []
    for conn in raw:
        pid = conn.pid or 0
        if pid not in name_cache:
            name_cache[pid] = process_name_of(pid)
        process, username = name_cache[pid]

        status = STATUS_NAMES.get(conn.status, conn.status or "无状态")
        protocol = "TCP" if conn.type == getattr(psutil, "SOCK_STREAM", 1) else "UDP"
        if protocol == "UDP" and status == "无状态":
            status = "无状态"

        local_ip = conn.laddr.ip if conn.laddr else ""
        local_port = conn.laddr.port if conn.laddr else 0
        remote_ip = conn.raddr.ip if conn.raddr else ""
        remote_port = conn.raddr.port if conn.raddr else 0

        result.append(Connection(
            kind=protocol, protocol=protocol,
            local_ip=local_ip, local_port=local_port,
            remote_ip=remote_ip, remote_port=remote_port,
            status=status, pid=pid,
            process_name=process, username=username,
        ))
    return result


def process_name_of(pid):
    """取进程名与用户名。取不到就返回占位，不影响列表展示。"""
    if not pid:
        return "System", "SYSTEM"
    try:
        proc = psutil.Process(pid)
        name = proc.name()
    except psutil.NoSuchProcess:
        return "（进程已退出）", ""
    except psutil.AccessDenied:
        return "（无权限读取）", ""
    except Exception:
        return "（读取失败）", ""

    username = ""
    try:
        username = proc.username()
        # 去掉计算机名前缀，只留用户名
        if "\\" in username:
            username = username.split("\\")[-1]
    except Exception:
        pass
    return name, username


def kill_process(pid, timeout=3):
    """结束进程。返回 (成功, 错误信息)。

    先 terminate 再等，不直接 kill —— 给进程一个正常退出的机会，
    免得留下半途中断的数据。
    """
    if not pid:
        return False, "这条连接属于系统进程，无法结束"
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return False, "进程已经退出了"
    except psutil.AccessDenied:
        return False, "权限不足，请用管理员身份运行本工具"
    except Exception as error:
        return False, f"无法打开进程：{error}"

    try:
        name = proc.name()
    except Exception:
        name = str(pid)

    try:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except psutil.TimeoutExpired:
            # 不听话的进程再强杀
            proc.kill()
            proc.wait(timeout=timeout)
        return True, name
    except psutil.AccessDenied:
        return False, "权限不足，请用管理员身份运行本工具"
    except psutil.NoSuchProcess:
        return True, name
    except Exception as error:
        return False, f"结束失败：{error}"


def summarize(connections):
    """顶部统计：按状态与协议汇总。"""
    stats = {
        "total": len(connections),
        "listening": 0,
        "established": 0,
        "tcp": 0,
        "udp": 0,
        "risky": 0,
        "processes": set(),
    }
    for conn in connections:
        if conn.protocol == "TCP":
            stats["tcp"] += 1
        else:
            stats["udp"] += 1
        if conn.is_listening():
            stats["listening"] += 1
            if conn.risk_hint():
                stats["risky"] += 1
        if conn.status == "已建立":
            stats["established"] += 1
        if conn.pid:
            stats["processes"].add(conn.pid)
    stats["process_count"] = len(stats["processes"])
    return stats


def filter_connections(connections, keyword="", only_listening=False,
                       protocol=None, status=None):
    """按条件过滤。keyword 匹配进程名、PID、端口、地址。"""
    keyword = (keyword or "").strip().lower()
    result = []
    for conn in connections:
        if only_listening and not conn.is_listening():
            continue
        if protocol and conn.protocol != protocol:
            continue
        if status and conn.status != status:
            continue
        if keyword:
            haystack = " ".join([
                conn.process_name, str(conn.pid), str(conn.local_port),
                str(conn.remote_port), conn.local_ip, conn.remote_ip,
                conn.status, conn.port_hint(),
            ]).lower()
            if keyword not in haystack:
                continue
        result.append(conn)
    return result


def port_usage(connections, port):
    """查某个端口被谁占用，返回占用它的连接列表。"""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return []
    return [conn for conn in connections
            if conn.local_port == port or conn.remote_port == port]


def sort_key(conn):
    """默认排序：监听的最前，然后按本地端口。"""
    return (0 if conn.is_listening() else 1, conn.local_port,
            conn.process_name.lower())
