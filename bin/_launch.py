# -*- coding: utf-8 -*-
"""GUI 启动转发器：用 CREATE_NO_WINDOW 起主程序，避免多出一个黑窗口。

为什么需要它：本项目用 uv 建的 venv，`venv\\Scripts\\pythonw.exe` 是个
45KB 的启动器桩，它转调基础解释器时用的是 `python.exe`（控制台子系统程序），
于是系统给它分配了一个控制台窗口 —— 用户看到的就是「莫名多出一个黑窗口」。

试过但不可行的两条路：
  · 直接用基础解释器的 pythonw.exe —— 它依赖同目录的 python312.dll，
    单独复制过来会报 "cannot open shared object file"。
  · 基础 pythonw + PYTHONPATH 指向 venv 的 site-packages —— 能 import 大部分
    包，但 .pth 文件不会被处理（site 模块只处理真正的 site-packages 目录），
    pywin32 的 wmi / pythoncom 因此加载失败。

所以这里换个思路：用 python.exe 起（它会自己认 venv，一切正常），
但带上 CREATE_NO_WINDOW —— 子进程不分配控制台，黑窗口就不会出现。
代价只是一个 5MB 的常驻 python.exe 进程，比多一个黑窗口划算。

用法（ht.bat 调）：python _launch.py <项目根> [main.py 的参数...]
"""

import os
import subprocess
import sys

# 0x08000000 = CREATE_NO_WINDOW：不给子进程分配控制台
CREATE_NO_WINDOW = 0x08000000


def main():
    if len(sys.argv) < 2:
        return 2
    root = sys.argv[1]
    main_py = os.path.join(root, "main.py")

    # 用 venv 的 python.exe：它认得 venv（pyvenv.cfg 就在旁边），
    # site-packages / .pth / pywin32 的 DLL 注册全都正常。
    python = os.path.join(root, "venv", "Scripts", "python.exe")
    if not os.path.isfile(python):
        python = sys.executable

    command = [python, main_py] + sys.argv[2:]
    try:
        subprocess.Popen(command, cwd=root,
                         creationflags=CREATE_NO_WINDOW,
                         close_fds=True)
    except OSError as error:
        # 这里必须让用户看到 —— 它是 ht 的主路径，静默失败等于命令没反应
        sys.stderr.write("启动失败: %s\n" % error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
