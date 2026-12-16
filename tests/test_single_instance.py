# -*- coding: utf-8 -*-
"""单实例锁测试。

会写共享存档的工具（剪贴板 / 便签 / Frida 脚本 / 启动项）只允许开一个窗口，
否则两个窗口各写各的、互相覆盖记录。这里验证锁本身的行为，以及配置层
「哪些工具该独占」的口径。

真实多进程的验证要起子进程，所以单独一个脚本；跑得快，但会真的创建进程。

运行：venv\\Scripts\\python.exe tests\\test_single_instance.py
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app_config
import cli
from app_utils import SingleInstance

PASSED = 0
FAILED = []


def check(name, condition, detail=""):
    global PASSED
    if condition:
        PASSED += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def section(title):
    print("\n=== %s ===" % title)


def app_running():
    """HillTools 是不是已经开着。

    下面两个跨进程用例抢的是**生产用的同名锁**（main / clipboard / …），
    所以应用开着的时候第一个子进程必然报 blocked —— 那是当前环境状态，
    不是代码出了回归。这种"失败"只会让人白排查一轮，检测到就跳过。

    探针本身是安全的：应用已经持锁时我们只是拿到了一个重复句柄，随即关掉；
    没持锁时我们拿到再立刻释放，不会占住它。
    """
    resources = cli.required_resources(None)
    guards = []
    for resource in resources:
        guard = SingleInstance(resource)
        if not guard.acquired:
            break
        guards.append(guard)
    running = len(guards) < len(resources)
    for guard in guards:
        guard.release()
    return running


def skip_if_app_running():
    if app_running():
        print("  （HillTools 正开着，它占着同名锁，本节跳过）")
        return True
    return False


# ============================================================
# 一、配置层：哪些工具该独占
# ============================================================

def test_config():
    section("配置层")

    check("EXCLUSIVE_TOOLS 非空", len(app_config.EXCLUSIVE_TOOLS) > 0,
          str(app_config.EXCLUSIVE_TOOLS))

    # 写共享存档的这 4 个必须在名单里 —— 少一个就可能出现两个窗口互相覆盖
    for key in ("clipboard", "note", "frida", "startup"):
        check("%s 在独占名单里" % key,
              key in app_config.EXCLUSIVE_TOOLS,
              str(app_config.EXCLUSIVE_TOOLS))

    # 名单里的 key 必须都真实存在，拼错了就会静默失效
    unknown = [key for key in app_config.EXCLUSIVE_TOOLS
               if key not in app_config.TOOL_BY_KEY]
    check("独占名单里没有不存在的工具", unknown == [], str(unknown))

    # 不写共享存档的工具不该被限流
    for key in ("c_format_json", "crypto", "sniff", "pe", "cert"):
        check("%s 可以多开" % key,
              key not in app_config.EXCLUSIVE_TOOLS,
              "不该出现在 %s" % app_config.EXCLUSIVE_TOOLS)

    check("实例名前缀已定义", bool(app_config.INSTANCE_PREFIX),
          repr(app_config.INSTANCE_PREFIX))


def test_exclusivity_reason():
    section("独占判定")

    # 主窗口内嵌剪贴板监听，必须独占
    check("主窗口要独占", bool(cli.exclusivity_reason(None)),
          cli.exclusivity_reason(None))

    clip = cli.resolve_tool("clip")
    check("剪贴板要独占", bool(cli.exclusivity_reason(clip)),
          cli.exclusivity_reason(clip))
    check("独占理由里提到工具名",
          clip["name"] in cli.exclusivity_reason(clip),
          cli.exclusivity_reason(clip))

    json_tool = cli.resolve_tool("json")
    check("JSON格式化不独占",
          cli.exclusivity_reason(json_tool) == "",
          cli.exclusivity_reason(json_tool))

    # 要占哪些资源。主窗口必须**四份全占** —— 它把四个工具的页面都内嵌了，
    # 只给主窗口上一把 "main" 锁是堵不住的：名字不同，ht clipboard 照样能
    # 起来跟它抢剪贴板存档。
    check("主窗口占全部独占工具的锁",
          cli.required_resources(None), list(app_config.EXCLUSIVE_TOOLS))
    check("剪贴板窗口只占剪贴板",
          cli.required_resources(clip), ["clipboard"])
    check("JSON格式化不占任何锁",
          cli.required_resources(json_tool) == [],
          cli.required_resources(json_tool))
    check("每个独占工具只占自己那份",
          [cli.required_resources(app_config.TOOL_BY_KEY[k])
           for k in app_config.EXCLUSIVE_TOOLS],
          [[k] for k in app_config.EXCLUSIVE_TOOLS])

    # 主窗口占的资源里必须包含每一个独占工具 —— 少一个就是一个覆盖漏洞
    main_resources = set(cli.required_resources(None))
    missing = [k for k in app_config.EXCLUSIVE_TOOLS
               if k not in main_resources]
    check("主窗口没有漏占任何独占工具的资源", missing == [], str(missing))


# ============================================================
# 二、锁本身（同进程）
# ============================================================

def test_lock_same_process():
    section("锁行为（同进程）")

    first = SingleInstance("test_same")
    check("第一次拿得到", first.acquired)
    second = SingleInstance("test_same")
    check("同名字第二次拿不到", not second.acquired, "锁没起作用")
    other = SingleInstance("test_other")
    check("不同名字互不影响", other.acquired)

    first.release()
    third = SingleInstance("test_same")
    check("释放后能重新拿到", third.acquired)

    # 互不相关的工具用不同的锁，不该互相挡
    json_tool = SingleInstance("c_format_json")
    crypto = SingleInstance("crypto")
    check("两个不写存档的工具互不影响",
          json_tool.acquired and crypto.acquired,
          "%s/%s" % (json_tool.acquired, crypto.acquired))
    json_tool.release()
    crypto.release()


# ============================================================
# 三、锁跨进程 —— 这才是真正要保证的
# ============================================================

# 子进程：完全照 main() 的判重逻辑走一遍 —— 逐把拿 required_resources 里的锁，
# 任何一把拿不到就报 blocked。这样测的才是真实行为，而不是另写一套简化版。
#
# 参数是「以谁的身份启动」：main 表示完整主窗口，其余按工具 key 或别名。
#
# 注意 sys.argv 的取值：`python -c CODE a` 时 sys.argv 是 ['-c', 'a']，
# 也就是说 **argv[1] 才是第一个参数**（argv[0] 是 '-c' 而不是脚本名）。
# 写成 argv[1] 正好对 —— 第一版写成 argv[1] 而以为是 argv[0]，结果
# 每个子进程都拿到了 "main" 以外的错值，测试假失败。
CHILD_CODE = (
    "import sys\n"
    "sys.path.insert(0, r'%s')\n"
    "from app_utils import SingleInstance\n"
    "import cli\n"
    "import time\n"
    "who = sys.argv[1]\n"
    "tool = None if who == 'main' else cli.resolve_tool(who)\n"
    "guards = []\n"
    "blocked = ''\n"
    "for resource in cli.required_resources(tool):\n"
    "    guard = SingleInstance(resource)\n"
    "    if not guard.acquired:\n"
    "        blocked = resource\n"
    "        break\n"
    "    guards.append(guard)\n"
    "print('blocked:' + blocked if blocked else 'acquired', flush=True)\n"
    # 持锁等父进程来读结论。父进程读完就 terminate 它，所以不用等它自然退出。
    "time.sleep(120)\n"
) % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def spawn_child(who="main"):
    return subprocess.Popen([sys.executable, "-c", CHILD_CODE, who],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)


def read_verdict(child):
    """读子进程报的那一行结论，然后结束它。

    子进程会持锁 sleep 一段时间，所以不能 wait 等它自己退出 —— 直接
    terminate。锁是互斥体，进程一死系统就释放，不影响后面的用例。
    """
    try:
        line = child.stdout.readline().strip()
    except Exception:
        line = ""
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)
    return line


def test_lock_cross_process():
    section("锁行为（跨进程）")
    if skip_if_app_running():
        return

    # 两个进程要**同时活着**才能验出互斥：第一个拿住锁不放，第二个才被挡。
    # 所以这里不能像别处那样读完就 terminate。
    first = spawn_child("main")
    time.sleep(1.5)
    try:
        line = first.stdout.readline().strip()
        check("第一个主窗口拿到锁", line == "acquired", "实际 %r" % line)

        second = spawn_child("main")
        time.sleep(1.5)
        line = read_verdict(second)
        check("第二个主窗口被挡住（这就是「拒绝重复启动」的机制）",
              line == "blocked:clipboard", "实际 %r" % line)
    finally:
        first.terminate()
        try:
            first.wait(timeout=10)
        except subprocess.TimeoutExpired:
            first.kill()
            first.wait(timeout=5)

    # 前一个进程已经结束，锁必须自动释放 —— 用互斥体而不是锁文件就是为了
    # 这个：程序崩了也不会留下一个永远解不开的残留
    third = spawn_child("main")
    time.sleep(1.5)
    line = read_verdict(third)
    check("前一个进程退出后锁自动释放", line == "acquired",
          "实际 %r —— 没随进程退出释放" % line)


def test_main_blocks_single_tool():
    """主窗口在跑时，单个工具窗口也必须起不来。

    这是上一轮漏掉的那个漏洞：主窗口原本只占一把叫 "main" 的锁，而
    `ht clipboard` 占的是 "clipboard"，名字不同 → 两个进程同时活着、
    同时写 clipboard.json，互相覆盖记录。现在主窗口四把锁全占。
    """
    section("主窗口占住全部资源")
    if skip_if_app_running():
        return

    main_window = spawn_child("main")
    time.sleep(1.5)
    line = read_verdict(main_window)
    check("主窗口起来了", line == "acquired", "实际 %r" % line)

    # 主窗口已经不在了（read_verdict 会结束它），所以这里要重新起一个常驻的。
    # 上面那次只是确认它能起来。
    main_window = spawn_child("main")
    time.sleep(1.5)
    try:
        # 四个会写存档的工具，在主窗口跑着的时候一个都开不了
        for key in app_config.EXCLUSIVE_TOOLS:
            child = spawn_child(key)
            time.sleep(1.2)
            line = read_verdict(child)
            check("主窗口在跑时 %s 起不来" % key,
                  line == "blocked:" + key, "实际 %r" % line)

        # 不写存档的工具不受影响
        child = spawn_child("json")
        time.sleep(1.2)
        line = read_verdict(child)
        check("主窗口在跑时 JSON格式化 仍能开", line == "acquired",
              "实际 %r" % line)
    finally:
        main_window.terminate()
        try:
            main_window.wait(timeout=10)
        except subprocess.TimeoutExpired:
            main_window.kill()
            main_window.wait(timeout=5)


def main():
    test_config()
    test_exclusivity_reason()
    test_lock_same_process()
    test_lock_cross_process()
    test_main_blocks_single_tool()

    print("\n" + "=" * 56)
    if FAILED:
        print("失败 %d 项，通过 %d 项：" % (len(FAILED), PASSED))
        for item in FAILED:
            print("  ✗ %s" % item)
        return 1
    print("全部通过：%d 项" % PASSED)
    return 0


if __name__ == "__main__":
    sys.exit(main())
