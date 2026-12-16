# -*- coding: utf-8 -*-
"""提权结果回传回归测试：作业目录的 ACL 必须能让普通用户读回结果。

背景：Python 3.12 的 tempfile.mkdtemp 在 Windows 上会按 0o700 建目录，
DACL 只剩 SYSTEM / Administrators / OWNER RIGHTS。提权助手写出的 result.json
owner 是 Administrators，普通进程读它会持续 Permission denied [Errno 13]。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_startup_uac.py
"""

import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import ntsecuritycon
import win32security

import app_config
from tools import startup_core
from tools import startup_elevate

PASS = []
FAIL = []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


def check_true(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append((name, detail, "应为真"))


def _aces(path):
    """返回 [(ace_type, ace_flags, mask, sid字符串), ...]。"""
    sd = win32security.GetNamedSecurityInfo(
        path, win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION,
    )
    dacl = sd.GetSecurityDescriptorDacl()
    entries = []
    for index in range(dacl.GetAceCount()):
        (ace_type, ace_flags), mask, sid = dacl.GetAce(index)
        entries.append((ace_type, ace_flags, mask,
                        win32security.ConvertSidToStringSid(sid)))
    return entries


parent = os.path.join(app_config.DATA_DIR, "uac_work")

# ---------- 1. 新作业目录要继承 Authenticated Users 的可读写权限 ----------
folder = None
try:
    folder = startup_core._make_job_dir(parent)
    entries = _aces(folder)
    auth_masks = [
        mask for ace_type, _flags, mask, sid in entries
        if sid == "S-1-5-11" and ace_type == ntsecuritycon.ACCESS_ALLOWED_ACE_TYPE
    ]
    check_true("作业目录带 Authenticated Users 允许 ACE", bool(auth_masks), str(entries))
    if auth_masks:
        mask = auth_masks[0]
        check_true("普通用户能读作业目录", bool(mask & ntsecuritycon.FILE_GENERIC_READ), hex(mask))
        check_true("普通用户能写作业目录", bool(mask & ntsecuritycon.FILE_GENERIC_WRITE), hex(mask))
        check_true("普通用户能删目录内文件", bool(mask & ntsecuritycon.DELETE), hex(mask))

    # 旧实现用 tempfile.mkdtemp：确认它确实没有给普通用户继承权限（防回归）。
    legacy = os.path.join(parent, "legacy_probe_" + os.path.basename(folder))
    os.mkdir(legacy, 0o700)
    try:
        legacy_sids = {sid for _t, _f, _m, sid in _aces(legacy)}
        check_true("旧 0o700 目录不含 Authenticated Users（复现根因）",
                   "S-1-5-11" not in legacy_sids, str(legacy_sids))
    finally:
        shutil.rmtree(legacy, ignore_errors=True)
finally:
    if folder and os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)


# ---------- 2. 用假提权壳走完整 job → result 回传链路 ----------
seen = {}


def fake_shell(executable, parameters, workdir):
    """替代真实 UAC：直接运行本机提权助手的 run_job（不改变系统）。"""
    match = re.search(r'"([^"]+)"', parameters or "")
    if not match:
        return False, "假提权壳找不到 job 路径"
    job_path = match.group(1)
    seen["job"] = job_path
    with open(job_path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    seen["operations"] = payload.get("operations")
    seen["result"] = payload.get("result", "")
    return startup_elevate.run_job(job_path) == 0, ""


old_shell = startup_core._shell_execute_as_admin
try:
    startup_core._shell_execute_as_admin = fake_shell
    started, error, results = startup_core._run_elevated_raw(
        [{"action": "__acl_probe__"}], timeout=5,
    )
    check("作业已执行并读取到结果", started, True)
    check("结果读取无错误信息", error, "")
    check("逐条结果原样回传", results,
          [{"ok": False, "error": "不支持的操作：__acl_probe__"}])
    check_true("job 文件路径在 uac_work 下",
               seen.get("job", "").startswith(parent + os.sep), seen.get("job", ""))
    check("job 文件内容完整", seen.get("operations"), [{"action": "__acl_probe__"}])
    check_true("结果文件曾存在于 job 目录",
               seen.get("result", "").endswith("result.json"), seen.get("result", ""))
    check("作业目录用完即清理", os.listdir(parent) if os.path.isdir(parent) else [], [])
finally:
    startup_core._shell_execute_as_admin = old_shell


# ---------- 3. 服务项禁 / 启生成的 sc 参数 ----------
service_item = startup_core.StartupItem(
    "示例服务", command="", location="服务", scope="所有用户",
    kind="service", enabled=False, path="HillTools-Sample-Service", extra="自动",
)
off_ops, off_error = startup_core._disable_operations(service_item)
check("服务禁用生成 sc config disabled",
      (off_ops, off_error),
      ([{"action": "service", "name": "HillTools-Sample-Service",
         "start_type": "disabled"}], ""))
on_ops, on_error = startup_core._enable_operations(service_item)
check("服务恢复按备份里的原自动类型写回",
      (on_ops, on_error),
      ([{"action": "service", "name": "HillTools-Sample-Service",
         "start_type": "auto"}], ""))


lines = [
    "=" * 62,
    "启动项提权结果回传回归测试",
    "=" * 62,
    "通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)),
]
for name, got, want in FAIL:
    lines.append("  [X] %s：实际 %r，期望 %r" % (name, got, want))
report = "\n".join(lines)
print(report)
with open(os.path.join(ROOT, "startup_uac_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)
sys.exit(1 if FAIL else 0)
