# -*- coding: utf-8 -*-
r"""把 bin\ 目录加进用户环境变量 PATH，之后就能在任意目录敲 ht。

用法：
    python scripts\setup_cli.py              安装（幂等，重复运行不会重复添加）
    python scripts\setup_cli.py --uninstall  卸载

只改 HKEY_CURRENT_USER，不需要管理员权限。安装前会把原 PATH 备份到
项目根目录 data\path_backup.txt（已存在就不覆盖，保住最初那一份）。

装完**必须新开一个 cmd 窗口**才生效：cmd.exe 不响应 WM_SETTINGCHANGE，
它用的是自己启动时那份环境变量副本，这个没法绕过。
"""

import ctypes
import os
import sys
import winreg
from ctypes import wintypes

# ---------------- 配置区（值直接写死为最终值） ----------------
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import app_config

SHIM_DIR = os.path.join(PROJECT_DIR, "bin")
SHIM_FILE = os.path.join(SHIM_DIR, "ht.bat")
ENV_KEY = "Environment"                     # HKCU 下的子键
PATH_VALUE = "Path"
PATH_BACKUP = os.path.join(app_config.DATA_DIR, "path_backup.txt")
# 用户 PATH 合并进系统 PATH 后的历史长度上限。超了会被截断，得提醒一下
PATH_LENGTH_WARN = 2047


def ask_confirm(message):
    """命令行里最简单的 Y/N 询问，避免额外依赖。"""
    answer = input(f"{message} [y/N]: ").strip().lower()
    return answer in ("y", "yes")


def read_user_path():
    """读用户 PATH，返回 (原值, 值类型)。没有就返回 ("", REG_EXPAND_SZ)。"""
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, ENV_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            value, value_type = winreg.QueryValueEx(key, PATH_VALUE)
        except FileNotFoundError:
            return "", winreg.REG_EXPAND_SZ
    return value, value_type


def write_user_path(value, value_type):
    """写回用户 PATH。

    类型必须原样传回。绝不能因为「我们加的那段没有 %VAR%」就统一写成
    REG_SZ —— 用户 PATH 里常带 %USERPROFILE%\\... 这类条目，类型一降级
    它们就不再展开了，等于改坏了别人的环境变量。反向也不能把 REG_SZ
    升成 REG_EXPAND_SZ：有人可能正拿 % 当字面量用。
    """
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, ENV_KEY, 0,
                            winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, PATH_VALUE, 0, value_type, value)


def split_entries(value):
    """按 ; 切分 PATH，丢掉空段。

    空段（连续分号、结尾分号）留着会写坏别人的 PATH —— 拼回去时会多出
    一个空条目，某些程序解析 PATH 就此打住。
    """
    return [part for part in (value or "").split(";") if part.strip()]


def norm_path(text):
    """PATH 段落归一化，用于比较：去两端空白与引号、统一大小写与分隔符。"""
    text = (text or "").strip().strip('"')
    return os.path.normcase(os.path.normpath(text)) if text else ""


def same_entry(one, two):
    """两条 PATH 段落是不是同一个目录。

    这样 D:\\x\\bin、d:\\x\\bin\\、"D:\\x\\bin" 都算同一条，
    重复运行安装脚本才不会越加越多。
    """
    return norm_path(one) == norm_path(two)


def entry_text():
    """要写进 PATH 的那一段。路径含空格时必须带引号，否则会被当成两段。"""
    return '"%s"' % SHIM_DIR if " " in SHIM_DIR else SHIM_DIR


def save_backup(value):
    """备份原 PATH，返回备份路径。

    **已存在就不覆盖**：重复运行安装脚本会把「已经装好的 PATH」当成原始值，
    那份真正的原始值就永远找不回来了。
    """
    if os.path.exists(PATH_BACKUP):
        return PATH_BACKUP
    os.makedirs(os.path.dirname(PATH_BACKUP), exist_ok=True)
    with open(PATH_BACKUP, "w", encoding="utf-8") as handle:
        handle.write(value)
    return PATH_BACKUP


def broadcast_environment_change():
    """广播 WM_SETTINGCHANGE，让监听它的进程刷新环境块。

    注意：Explorer 会响应（之后从资源管理器启动的程序能拿到新 PATH），
    但 **cmd.exe 不响应** —— 已经开着的 cmd 用的是自己那份旧环境，
    只能新开一个。这一点在提示里要说清楚，免得用户以为装了没生效。

    argtypes 必须显式声明：64 位下不声明的话指针参数会被当 32 位整数截断，
    广播会静默失效。
    """
    user32 = ctypes.windll.user32
    user32.SendMessageTimeoutW.restype = wintypes.LPARAM
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_ulonglong)]
    result = ctypes.c_ulonglong()
    user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002,
                               5000, ctypes.byref(result))


def install():
    if not os.path.isfile(SHIM_FILE):
        print("找不到 %s，请先确认 bin\\ht.bat 存在。" % SHIM_FILE)
        return 1

    original, value_type = read_user_path()
    entries = split_entries(original)
    if any(same_entry(part, SHIM_DIR) for part in entries):
        print("已在 PATH 中，无需重复添加：%s" % SHIM_DIR)
        return 0

    # %VAR% 一个字都不动：读进来什么样就写回什么样，绝不 expandvars 之后再存
    # （那会把手写的可移植条目烧成固定路径）。别人的条目顺序也不动。
    new_value = ";".join(entries + [entry_text()])
    if len(new_value) > PATH_LENGTH_WARN:
        print("提示：用户 PATH 已超过 %d 字符，合并进系统 PATH 时可能被截断。"
              % PATH_LENGTH_WARN)

    backup = save_backup(original)
    print("原 PATH 已备份：%s" % backup)
    if not ask_confirm("将把 %s 追加到用户环境变量 Path，继续？" % SHIM_DIR):
        print("已取消，未做任何修改。")
        return 0

    try:
        write_user_path(new_value, value_type)
    except OSError as error:
        print("写入注册表失败：%s" % error)
        try:
            write_user_path(original, value_type)
            print("已还原为原 PATH。")
        except OSError:
            print("回滚也失败了，请手动从 %s 还原。" % backup)
        return 1

    # 复核：写完再读一次，确认真的落进注册表了
    check, _ = read_user_path()
    ok = any(same_entry(part, SHIM_DIR) for part in split_entries(check))
    if not ok:
        print("写入后复核失败，请手动检查用户环境变量 Path。")
        return 1

    broadcast_environment_change()
    print("安装完成。")
    print("")
    print("  新开一个 cmd 窗口后即可在任意目录敲：")
    print("    ht              打开完整界面")
    print("    ht json         只开 JSON格式化的独立窗口")
    print("    ht --help       看全部工具与别名")
    print("")
    print("  已经开着的 cmd 不会生效 —— cmd.exe 不响应环境变更广播，")
    print("  它用的是启动时那份环境变量副本，只能新开窗口。")
    return 0


def uninstall():
    original, value_type = read_user_path()
    entries = split_entries(original)
    kept = [part for part in entries if not same_entry(part, SHIM_DIR)]
    if len(kept) == len(entries):
        print("用户 PATH 里没有 %s，无需卸载。" % SHIM_DIR)
        return 0

    try:
        write_user_path(";".join(kept), value_type)
    except OSError as error:
        print("写入注册表失败：%s" % error)
        return 1

    broadcast_environment_change()
    print("已从用户 PATH 移除 %s。" % SHIM_DIR)
    print("备份仍在 %s，需要时可手动还原。" % PATH_BACKUP)
    print("同样要新开 cmd 窗口才生效。")
    return 0


def main():
    app_config.migrate_legacy_data()
    if "--uninstall" in sys.argv[1:]:
        return uninstall()
    if [arg for arg in sys.argv[1:] if arg.startswith("-")]:
        print("用法：python scripts\\setup_cli.py [--uninstall]")
        return 2
    return install()


if __name__ == "__main__":
    sys.exit(main())
