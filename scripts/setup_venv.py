# -*- coding: utf-8 -*-
r"""一次性初始化脚本：在项目根目录创建可运行的独立虚拟环境。

用法：
    python scripts\setup_venv.py

做三件事：
1. 找到独立 CPython 3.12 解释器（优先 uv 下载的独立版本，避免依赖本机 Anaconda）
2. 用它在当前目录建 venv/
3. 装好 requirements.txt 里的依赖，并做一次导入自检

已存在 venv/ 时会先问一下，不会直接覆盖。
"""

import os
import shutil
import subprocess
import sys

# ---------------- 配置区（值直接写死为最终值） ----------------
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_DIR = "venv"
PYTHON_VERSION = "3.12"
PIP_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
# 版本号写全到补丁位：uv 的目录名带补丁号，写 "3.12" 找不到。
# 换版本时这里和 PYTHON_VERSION 要一起改。
PYTHON_PATCH_VERSION = "3.12.13"
MANAGED_PYTHON_DIR = os.path.join(
    os.environ.get("APPDATA", ""), "uv", "python",
    "cpython-%s-windows-x86_64-none" % PYTHON_PATCH_VERSION, "python.exe",
)
REQUIRED_MODULES = ["psutil", "wmi", "pythoncom", "PyQt5"]


def run(command, **kwargs):
    print("» " + " ".join(str(c) for c in command))
    return subprocess.run(command, **kwargs)


def ask_confirm(message):
    """命令行里最简单的 Y/N 询问，避免额外依赖。"""
    answer = input(f"{message} [y/N]: ").strip().lower()
    return answer in ("y", "yes")


def find_uv():
    """uv 可能不在 PATH 上，额外探一下 Cherry Studio 的 bin 目录。"""
    found = shutil.which("uv")
    if found:
        return found
    guess = os.path.join(os.path.expanduser("~"), ".cherrystudio", "bin", "uv.exe")
    if os.path.exists(guess):
        return guess
    return None


def ensure_managed_python():
    """返回一个不依赖本机 Anaconda 的 CPython 3.12 解释器路径。

    优先用 uv 下载的独立版本；没有 uv 就退回当前解释器（可能耦合 Anaconda）。
    """
    if os.path.exists(MANAGED_PYTHON_DIR):
        print(f"[1/3] 使用已有的独立解释器：{MANAGED_PYTHON_DIR}")
        return MANAGED_PYTHON_DIR

    uv = find_uv()
    if uv is None:
        print("[1/3] 未找到 uv，将使用当前解释器建环境（会依赖本机 Python 安装）")
        return sys.executable

    print(f"[1/3] 用 uv 下载独立 CPython {PYTHON_VERSION} …")
    run([uv, "python", "install", PYTHON_VERSION, "--python-preference", "only-managed"])
    if os.path.exists(MANAGED_PYTHON_DIR):
        return MANAGED_PYTHON_DIR
    print("      下载未成功，退回当前解释器")
    return sys.executable


def create_venv(base_python):
    if os.path.exists(VENV_DIR):
        if not ask_confirm(f"目录 {VENV_DIR}/ 已存在，是否重建？会删除里面所有内容"):
            print("已取消，保留原有环境。")
            sys.exit(0)
        shutil.rmtree(VENV_DIR)
        print(f"      已删除旧的 {VENV_DIR}/")

    uv = find_uv()
    if uv is not None:
        run([uv, "venv", "--python", base_python, VENV_DIR])
    else:
        run([base_python, "-m", "venv", VENV_DIR])
    return os.path.join(VENV_DIR, "Scripts", "python.exe")


def install_deps(venv_python):
    print("[2/3] 安装依赖 …")
    uv = find_uv()
    if uv is not None:
        run([uv, "pip", "install", "--python", venv_python,
             "--index-url", PIP_INDEX, "-r", "requirements.txt"])
        return
    run([venv_python, "-m", "ensurepip", "--upgrade"])
    run([venv_python, "-m", "pip", "install", "-U", "pip",
         "-i", PIP_INDEX])
    run([venv_python, "-m", "pip", "install", "-i", PIP_INDEX,
         "-r", "requirements.txt"])


def self_check(venv_python):
    print("[3/3] 导入自检 …")
    code = (
        "import psutil, wmi, pythoncom, PyQt5;"
        "import segno, zxingcpp, PIL;"
        "from PyQt5.QtCore import QT_VERSION_STR;"
        "import sys;"
        "leak=[p for p in sys.path if 'site-packages' in p and 'venv' not in p];"
        "assert not leak, leak;"
        # HTML渲染页的内置浏览器。这里能 import 就说明包装上了，
        # 但运行期还要求 AA_ShareOpenGLContexts 在 QApplication 之前设好
        # （由 main.py 负责），两件事是分开的。
        "from PyQt5.QtWebEngineWidgets import QWebEngineView;"
        # 二维码要真的跑一遍生成+识别，光能 import 不代表二进制扩展可用
        "from tools import qrcode_core as qc;"
        "found, err = qc.decode_image(qc.make_qrcode('self-check'));"
        "assert found and found[0]['text'] == 'self-check', err;"
        "print('  python :', sys.executable);"
        "print('  Qt     :', QT_VERSION_STR);"
        "print('  二维码 :', '生成+识别 OK');"
        "print('  浏览器 :', 'QtWebEngine OK');"
        "print('  依赖来源:', psutil.__file__);"
        "print('  PASS')"
    )
    result = run([venv_python, "-c", code])
    return result.returncode == 0


def main():
    os.chdir(PROJECT_DIR)
    if not os.path.exists("requirements.txt"):
        print("未找到 requirements.txt，请确认脚本位于项目的 scripts\\ 目录。")
        sys.exit(1)

    base_python = ensure_managed_python()
    venv_python = create_venv(base_python)
    install_deps(venv_python)
    ok = self_check(venv_python)

    print()
    if ok:
        print("环境创建完成，运行方式：")
        print(f"    {VENV_DIR}\\Scripts\\python.exe main.py")
        print()
        print("激活后运行（cmd）：")
        print(f"    {VENV_DIR}\\Scripts\\activate.bat")
        print("    python main.py")
        print()
        print("打包 exe：双击 build.bat（会自动使用本环境）")
    else:
        print("依赖导入自检失败，请检查上面的报错。")
        sys.exit(1)


if __name__ == "__main__":
    main()
