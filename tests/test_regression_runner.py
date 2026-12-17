# -*- coding: utf-8 -*-
"""run_regression.ps1 解释器选择回归：优先级、占位符跳过、失败提示与退出码。

用法:
    python tests/test_regression_runner.py

覆盖：
  1. 显式 -Python → 采用（[source=arg]）；
  2. 环境变量 DWG_AUDIT_PYTHON → 采用（[source=env]）；
  3. 两者皆无 → 自动探测成功（[source=auto]，跳过 WindowsApps 占位符）；
  4. 优先级：-Python > 环境变量（env 为坏路径时仍按 -Python 正常跑）；
  5. -Python 指向不存在路径 → [no-python] 明确提示 + exit 1；
  6. 环境变量指向不存在路径 → [no-python] 明确提示（含 DWG_AUDIT_PYTHON 字样）+ exit 1；
  7. -Python 指向 WindowsApps 占位符（存在时）→ 不执行占位符、exit 1 + 占位符提示；
  8. -Filter 无匹配 → 保留原行为 exit 2；
  9. 脚本不硬编码本机用户名、不安装不改环境（静态检查）。

内层回归统一用 -Filter report_marker_scale（不匹配本文件，杜绝递归）。
全部离线。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PS1 = os.path.join(HERE, "run_regression.ps1")
PY = sys.executable
TARGET = "report_marker_scale"      # 快速且不匹配 test_regression_runner.py 自身
POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                          r"System32\WindowsPowerShell\v1.0\powershell.exe")

RESULTS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def run_ps1(args, env_extra=None, drop_env=()):
    env = os.environ.copy()
    env.pop("DWG_AUDIT_PYTHON", None)
    for k in drop_env:
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    cmd = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-File", PS1] + list(args)
    return subprocess.run(cmd, capture_output=True, env=env, cwd=ROOT, timeout=180)


def main():
    # 1. 显式 -Python
    cp = run_ps1(["-Python", PY, "-Filter", TARGET])
    check(cp.returncode == 0, "显式 -Python：回归退出 0", cp.returncode)
    check(b"source=arg" in cp.stdout, "显式 -Python：来源标记 [source=arg]",
          cp.stdout[-200:])
    check(PY.encode() in cp.stdout, "显式 -Python：输出解释器路径本身", cp.stdout[-200:])

    # 2. 环境变量
    cp = run_ps1(["-Filter", TARGET], env_extra={"DWG_AUDIT_PYTHON": PY})
    check(cp.returncode == 0, "环境变量 DWG_AUDIT_PYTHON：回归退出 0", cp.returncode)
    check(b"source=env" in cp.stdout, "环境变量：来源标记 [source=env]", cp.stdout[-200:])
    check(PY.encode() in cp.stdout, "环境变量：输出解释器路径本身", cp.stdout[-200:])

    # 3. 默认（自动探测；继承环境里已剔除 DWG_AUDIT_PYTHON）
    cp = run_ps1(["-Filter", TARGET])
    check(cp.returncode == 0, "默认无参数：自动探测到解释器并退出 0", cp.returncode)
    check(b"source=auto" in cp.stdout, "默认：来源标记 [source=auto]", cp.stdout[-200:])
    check(b"PYTHONUTF8=1" in cp.stdout, "默认：PYTHONUTF8=1 生效提示", cp.stdout[-200:])

    # 4. 优先级 -Python > 环境变量
    cp = run_ps1(["-Python", PY, "-Filter", TARGET],
                 env_extra={"DWG_AUDIT_PYTHON": r"C:\nonexistent\python.exe"})
    check(cp.returncode == 0 and b"source=arg" in cp.stdout and PY.encode() in cp.stdout,
          "优先级：-Python 覆盖坏的 DWG_AUDIT_PYTHON", cp.stdout[-200:])

    # 5. 坏 -Python
    cp = run_ps1(["-Python", r"C:\nonexistent\python.exe"])
    check(cp.returncode == 1, "坏 -Python：exit 1", cp.returncode)
    check(b"[no-python]" in cp.stdout, "坏 -Python：[no-python] 标记", cp.stdout[-300:])
    check(b"-Python" in cp.stdout, "坏 -Python：提示回显 -Python 来源", cp.stdout[-300:])

    # 6. 坏环境变量
    cp = run_ps1([], env_extra={"DWG_AUDIT_PYTHON": r"C:\nonexistent\python.exe"})
    check(cp.returncode == 1, "坏环境变量：exit 1", cp.returncode)
    check(b"[no-python]" in cp.stdout and b"DWG_AUDIT_PYTHON" in cp.stdout,
          "坏环境变量：[no-python] + DWG_AUDIT_PYTHON 字样", cp.stdout[-400:])

    # 7. WindowsApps 占位符（存在才测；不存在记为跳过通过）
    wa = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                      "Microsoft", "WindowsApps", "python.exe")
    if os.path.isfile(wa):
        cp = run_ps1(["-Python", wa])
        check(cp.returncode == 1, "WindowsApps 占位符：exit 1", cp.returncode)
        # PowerShell 管道输出编码随宿主变化：本机 powershell 多为 GBK，CI(pwsh) 为 UTF-8，两种都接受
        enc_ok = ("占位符".encode("gbk") in cp.stdout
                  or "占位符".encode("utf-8") in cp.stdout)
        check(b"[no-python]" in cp.stdout and enc_ok,
              "WindowsApps 占位符：[no-python] + 占位符提示", cp.stdout[-400:])
    else:
        check(True, "WindowsApps 占位符：本机不存在，跳过（记通过）")

    # 8. -Filter 无匹配 → exit 2（原行为保留）
    cp = run_ps1(["-Filter", "zzz_no_such_filter"])
    check(cp.returncode == 2, "-Filter 无匹配：exit 2（原行为保留）", cp.returncode)

    # 9. 静态检查：不硬编码本机用户名、不写环境
    text = open(PS1, "rb").read().decode("utf-8-sig")
    user = os.environ.get("USERNAME", "")
    if len(user) >= 4:
        check(user not in text, "脚本不硬编码本机用户名（%s）" % user)
    check("WindowsApps" in text, "脚本包含跳过 WindowsApps 占位符的逻辑")
    check("DWG_AUDIT_PYTHON" in text and "-Python" in text,
          "脚本保留 -Python > 环境变量 优先级声明")
    for bad in ("pip install", "setx", "Set-ItemProperty", "[Environment]::SetEnvironmentVariable"):
        check(bad not in text, "脚本不安装、不修改系统环境（无 %s）" % bad)

    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg
              + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n解释器选择测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
