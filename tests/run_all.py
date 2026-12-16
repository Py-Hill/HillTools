# -*- coding: utf-8 -*-
"""Run every HillTools test script sequentially.

Usage:
    .\\venv\\Scripts\\python.exe tests\\run_all.py
    .\\venv\\Scripts\\python.exe tests\\run_all.py --list
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"


def discover_tests():
    """Return the full regression first, then individual test scripts."""
    tests = []
    regression = TESTS_DIR / "regress_all.py"
    if regression.is_file():
        tests.append(regression)
    tests.extend(sorted(TESTS_DIR.glob("test_*.py")))
    return tests


def main():
    parser = argparse.ArgumentParser(description="运行 HillTools 全部测试")
    parser.add_argument("--list", action="store_true", help="只列出测试脚本，不执行")
    args = parser.parse_args()

    tests = discover_tests()
    if not tests:
        print("没有找到测试脚本。")
        return 1
    if args.list:
        for path in tests:
            print(path.relative_to(ROOT).as_posix())
        return 0

    print("=" * 64)
    print(f"HillTools 测试：共 {len(tests)} 组")
    print("=" * 64)
    failed = []
    started = time.monotonic()
    for index, path in enumerate(tests, 1):
        name = path.relative_to(ROOT).as_posix()
        print(f"\n[{index}/{len(tests)}] {name}", flush=True)
        item_started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(path)],
            cwd=str(ROOT),
        )
        elapsed = time.monotonic() - item_started
        if result.returncode == 0:
            print(f"[PASS] {name} · {elapsed:.1f}s", flush=True)
        else:
            failed.append(name)
            print(f"[FAIL] {name} · 退出码 {result.returncode} · {elapsed:.1f}s",
                  flush=True)

    total_elapsed = time.monotonic() - started
    print("\n" + "=" * 64)
    print(f"结果：通过 {len(tests) - len(failed)} / {len(tests)}，"
          f"失败 {len(failed)} · 用时 {total_elapsed:.1f}s")
    if failed:
        print("失败脚本：")
        for name in failed:
            print("  - " + name)
    print("=" * 64)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
