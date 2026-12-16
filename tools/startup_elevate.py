# -*- coding: utf-8 -*-
"""启动项管理的提权助手：以管理员身份执行一组操作，然后退出。

**为什么要有这个模块**：改 HKLM 下的启动项和计划任务需要管理员权限，
但用户不该为了偶尔删一条启动项就把整个 HillTools 用管理员身份跑起来 ——
那样所有操作都带着最高权限，风险更大，而且每次启动都要过 UAC。

所以主程序始终保持普通权限，**只在真的要改系统时**用 ShellExecuteExW
带 "runas" 拉一个新的、只干活不显示的临时进程（就是这个模块），
让它做那一件事然后退出。用户看到的只是那一次 UAC 确认框。

进程间用文件通信而不是命令行参数：要传的是注册表路径和命令，里面有
引号、空格、反斜杠，塞进命令行既难转义又会出现在进程列表里。
"""

import json
import os
import subprocess
import sys
import time

import winreg

# 主程序会把操作列表写进 job 文件，我们做完把结果写回 result 文件。
# 用文件而不是退出码：一次可能要执行好几步，得逐条回报哪一步失败了、
# 为什么失败。
JOB_OPERATIONS = "operations"
JOB_RESULT = "result"

HIVES = {
    "HKCU": winreg.HKEY_CURRENT_USER,
    "HKLM": winreg.HKEY_LOCAL_MACHINE,
}


def perform_operation(operation):
    """执行一条操作，返回 (成功, 错误信息)。

    这里只做系统层面的事，不碰备份 JSON —— 备份始终由主程序（普通权限）
    维护，提权进程只管改注册表 / 搬文件 / 调 schtasks。
    """
    action = operation.get("action")

    if action == "registry_delete":
        hive = HIVES.get(operation.get("hive"))
        if hive is None:
            return False, "无法识别的注册表位置"
        try:
            with winreg.OpenKey(hive, operation["subkey"], 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, operation["name"])
        except FileNotFoundError:
            return False, "该启动项已经不存在了"
        except PermissionError:
            return False, "权限不足"
        except OSError as error:
            return False, "删除注册表值失败：%s" % error
        return True, ""

    if action == "registry_write":
        hive = HIVES.get(operation.get("hive"))
        if hive is None:
            return False, "无法识别的注册表位置"
        try:
            with winreg.CreateKeyEx(hive, operation["subkey"], 0,
                                    winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, operation["name"], 0, winreg.REG_SZ,
                                  operation.get("value", ""))
        except PermissionError:
            return False, "权限不足"
        except OSError as error:
            return False, "写回注册表失败：%s" % error
        return True, ""

    if action == "folder_move":
        import shutil
        source = operation.get("src", "")
        target = operation.get("dst", "")
        if not source or not target:
            return False, "移动参数不完整"
        if not os.path.exists(source):
            return False, "该文件已经不存在了"
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(source, target)
        except PermissionError:
            return False, "权限不足"
        except OSError as error:
            return False, "移动文件失败：%s" % error
        return True, ""

    if action == "folder_delete":
        path = operation.get("path", "")
        if not path:
            return False, "删除参数不完整"
        try:
            os.remove(path)
        except FileNotFoundError:
            return False, "该文件已经不存在了"
        except PermissionError:
            return False, "权限不足"
        except OSError as error:
            return False, "删除失败：%s" % error
        return True, ""

    if action == "task":
        args = operation.get("args") or []
        if not args:
            return False, "计划任务参数不完整"
        return _run_tool("schtasks", list(args), "计划任务")

    if action in ("registry_tree_delete", "registry_tree_write"):
        # 右键菜单管理用：整个子键（含所有子键和值）递归删 / 递归写回。
        # 具体实现放在 contextmenu_core 里，那边已经有 export/import/delete。
        from tools import contextmenu_core as menu
        key = operation.get("key", "")
        if not key:
            return False, "注册表键路径为空"
        if action == "registry_tree_delete":
            return menu.delete_tree(winreg.HKEY_CLASSES_ROOT, key)
        return menu.import_tree(winreg.HKEY_CLASSES_ROOT, key,
                                operation.get("tree") or {})

    if action in ("service", "service_delete"):
        name = operation.get("name", "")
        if not name:
            return False, "服务名不完整"
        if action == "service_delete":
            return _run_tool("sc", ["delete", name], "服务")
        start_type = operation.get("start_type", "auto")
        return _run_tool("sc", ["config", name, "start=", start_type], "服务")

    return False, "不支持的操作：%s" % action


def _run_tool(executable, args, label):
    """调一个系统命令行工具，返回 (成功, 错误信息)。

    schtasks / sc 的 `start=` 这类参数必须和值分成两个 argv 项传，
    拼成一个字符串会被当成非法参数。
    """
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    try:
        proc = subprocess.run(
            [executable] + list(args), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=30, startupinfo=startupinfo)
    except Exception as error:
        return False, "调用 %s 失败：%s" % (executable, error)
    if proc.returncode != 0:
        output = proc.stdout.decode("gbk", errors="ignore").strip()
        return False, "%s 返回 %d：%s" % (label, proc.returncode, output)
    return True, ""


def run_job(job_path):
    """读 job 文件 → 逐条执行 → 把结果写回。返回进程退出码。"""
    try:
        with open(job_path, "r", encoding="utf-8") as handle:
            job = json.load(handle)
    except Exception as error:
        # 连 job 都读不了，没法回报，只能靠退出码
        sys.stderr.write("读取任务文件失败：%s\n" % error)
        return 2

    result_path = job.get(JOB_RESULT, "")
    results = []
    for operation in job.get(JOB_OPERATIONS, []):
        try:
            ok, error = perform_operation(operation)
        except Exception as exc:                       # 兜底，别让进程崩掉
            ok, error = False, "执行出错：%s" % exc
        results.append({"ok": ok, "error": error})

    if result_path:
        temp = result_path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump({"results": results}, handle, ensure_ascii=False)
        except OSError:
            return 3
        # 主进程在轮询读这个文件，写的那一刻即使撞上也只会占用几十微秒。
        # os.replace 遇到目标被打开会失败，重试几次就好 —— 不重试的话
        # 结果就丢了，主进程只能等到超时。
        for _ in range(40):
            try:
                os.replace(temp, result_path)
                return 0
            except OSError:
                time.sleep(0.05)
        return 3
    return 0


def main():
    """`python -m tools.startup_elevate <job.json>` 的入口。"""
    if len(sys.argv) < 2:
        sys.stderr.write("用法：python -m tools.startup_elevate <job.json>\n")
        return 2
    return run_job(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
