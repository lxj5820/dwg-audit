# -*- coding: utf-8 -*-
"""dwg-audit 运行环境体检与一键依赖安装（纯标准库，零第三方依赖）。

用法:
    python tools/check_env.py                         # 等同 --check，人读体检报告（只读，不安装）
    python tools/check_env.py --check                 # 检查 Python 版本、核心/可选依赖与转换器状态
    python tools/check_env.py --json                  # 以 JSON 输出结构化体检结果
    python tools/check_env.py --install               # 显式安装核心依赖（ezdxf / olefile / Pillow）
    python tools/check_env.py --install --with-visual # 显式安装核心依赖 + 可选视觉复核依赖 matplotlib

退出码:
    0  Python >= 3.10 且全部核心依赖齐全（即使缺少可选依赖 matplotlib 也返回 0）
    1  Python < 3.10 或缺少任一核心依赖，或安装失败
"""
import argparse
import glob
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys

# 防止 Windows GBK/cp936 控制台打印 Unicode 字符时抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
DEFAULT_VENDOR_CACHE = os.path.join(
    os.path.expanduser("~"), ".workbuddy", "cache", "dwg-audit", "vendor"
)

MIN_PYTHON = (3, 10)

# (pip 包名, Python 导入名, 用途说明)
CORE_DEPS = (
    ("ezdxf", "ezdxf", "DXF 解析与几何/文字抽取"),
    ("olefile", "olefile", "OLE 嵌入对象抽取"),
    ("Pillow", "PIL", "嵌入图像解码与输出"),
)

OPTIONAL_DEPS = (
    ("matplotlib", "matplotlib", "视觉复核（tools/visual_verify.py 导出 PNG）"),
)


def _normalize_version(version_info=None):
    vi = sys.version_info if version_info is None else version_info
    major = int(vi[0]) if len(vi) > 0 else 0
    minor = int(vi[1]) if len(vi) > 1 else 0
    micro = int(vi[2]) if len(vi) > 2 else 0
    return (major, minor, micro)


def _dist_version(package, import_name):
    for name in (package, import_name):
        try:
            return importlib.metadata.version(name)
        except Exception:
            continue
    return None


def _probe_dep(package, import_name, purpose, importer=None):
    installed = False
    version = None

    if importer is None:
        try:
            spec = importlib.util.find_spec(import_name)
        except (ImportError, ModuleNotFoundError, ValueError):
            spec = None
        if spec is not None:
            installed = True
            version = _dist_version(package, import_name)
    else:
        try:
            res = importer(import_name)
        except (ImportError, ModuleNotFoundError):
            res = None
        if res is False or res is None:
            installed = False
        elif isinstance(res, str):
            installed = True
            version = res if res.strip() else None
        elif res is True:
            installed = True
        else:
            installed = True
            ver = getattr(res, "__version__", None)
            if isinstance(ver, str) and ver.strip():
                version = ver

    return {
        "package": package,
        "import_name": import_name,
        "installed": installed,
        "version": version,
        "purpose": purpose,
    }


def _check_cadcraft(root):
    """只读检测 cadcraft 状态，绝不触发网络下载。"""
    manifest_path = os.path.join(root, "vendor", "vendor.json")
    manifest_exists = os.path.isfile(manifest_path)
    manifest_has_cadcraft = False
    autofetch_ready = False
    cache_dir = DEFAULT_VENDOR_CACHE

    if manifest_exists:
        try:
            with open(manifest_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                raw_cache = data.get("cache_dir")
                if isinstance(raw_cache, str) and raw_cache.strip():
                    cache_dir = os.path.abspath(
                        os.path.expanduser(os.path.expandvars(raw_cache))
                    )
                files = data.get("files")
                if isinstance(files, list):
                    for entry in files:
                        if not isinstance(entry, dict):
                            continue
                        epath = str(entry.get("path") or "").replace("\\", "/").lower()
                        if "cadcraft" in epath:
                            manifest_has_cadcraft = True
                            urls = entry.get("urls")
                            if urls is None or (
                                isinstance(urls, list)
                                and any(str(u).strip() for u in urls)
                            ):
                                autofetch_ready = True
                            break
        except Exception:
            pass

    found_path = None
    found_source = None

    env_path = os.environ.get("CADCRAFT_CLI")
    if env_path and os.path.isfile(env_path):
        found_path, found_source = env_path, "env"

    if not found_path:
        bundled = os.path.join(root, "vendor", "cadcraft", "cadcraft-cli.exe")
        if os.path.isfile(bundled):
            found_path, found_source = bundled, "bundled"

    if not found_path:
        cache_candidates = [os.path.join(cache_dir, "cadcraft", "cadcraft-cli.exe")]
        default_cached = os.path.join(
            DEFAULT_VENDOR_CACHE, "cadcraft", "cadcraft-cli.exe"
        )
        if default_cached not in cache_candidates:
            cache_candidates.append(default_cached)
        for cand in cache_candidates:
            if os.path.isfile(cand):
                found_path, found_source = cand, "cache"
                break

    if not found_path:
        for name in ("cadcraft-cli.exe", "cadcraft-cli"):
            hit = shutil.which(name)
            if hit:
                found_path, found_source = hit, "path"
                break

    if found_path:
        note = "已就位（来源：%s）" % found_source
    elif autofetch_ready:
        note = "本地未就位，但 vendor/vendor.json 含 cadcraft 清单，首次转 DWG 时支持按需自动下载"
    elif manifest_exists:
        note = "本地未就位，且 vendor/vendor.json 缺少有效的 cadcraft 清单项"
    else:
        note = "本地未就位，且缺少 vendor/vendor.json 清单，无法按需自动下载"

    return {
        "available": bool(found_path),
        "path": found_path,
        "source": found_source,
        "manifest_path": manifest_path,
        "manifest_exists": manifest_exists,
        "manifest_has_cadcraft": manifest_has_cadcraft,
        "autofetch_ready": autofetch_ready,
        "note": note,
    }


def _check_oda(root):
    """只读检测 ODA File Converter 状态。"""
    found_path = None
    found_source = None

    env_path = os.environ.get("ODA_CONVERTER")
    if env_path and os.path.isfile(env_path):
        found_path, found_source = env_path, "env"

    if not found_path:
        for cand in (
            os.path.join(root, "vendor", "odacvt", "ODAFileConverter.exe"),
            os.path.join(root, "vendor", "ODAFileConverter.exe"),
        ):
            if os.path.isfile(cand):
                found_path, found_source = cand, "bundled"
                break

    if not found_path:
        sys_candidates = [
            r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
            r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
        ]
        for pat in (
            r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
            r"C:\Program Files (x86)\ODA\ODAFileConverter*\ODAFileConverter.exe",
        ):
            for hit in sorted(glob.glob(pat)):
                if hit not in sys_candidates:
                    sys_candidates.append(hit)
        for cand in sys_candidates:
            if os.path.isfile(cand):
                found_path, found_source = cand, "system"
                break

    if not found_path:
        for name in ("ODAFileConverter.exe", "ODAFileConverter"):
            hit = shutil.which(name)
            if hit:
                found_path, found_source = hit, "path"
                break

    if found_path:
        note = "已就位（来源：%s）" % found_source
    else:
        note = "未检测到 ODA；lite 包跑天正/浩辰图需本机安装 ODA 或使用完整包"

    return {
        "available": bool(found_path),
        "path": found_path,
        "source": found_source,
        "note": note,
    }


def check_converters(skill_root=None):
    """只读检测 cadcraft 与 ODA 转换器状态（不触发下载）。"""
    root = os.path.abspath(skill_root or SKILL_ROOT)
    return {
        "cadcraft": _check_cadcraft(root),
        "oda": _check_oda(root),
    }


def _format_commands(skill_root=None):
    root = os.path.abspath(skill_root or SKILL_ROOT)
    check_script = os.path.join(root, "tools", "check_env.py")
    req_path = os.path.join(root, "requirements.txt")
    return {
        "install_cmd": 'python "%s" --install' % check_script,
        "install_pip_cmd": 'pip install -r "%s"' % req_path,
        "install_visual_cmd": 'python "%s" --install --with-visual' % check_script,
    }


def check_deps(importer=None, version_info=None, skill_root=None, include_converters=True):
    """检查 Python 版本、核心/可选依赖及转换器状态，返回结构化 dict。

    参数:
        importer: 可选注入函数 importer(import_name)，返回模块对象/True/版本字符串，
                  或返回 False/None、抛出 ImportError/ModuleNotFoundError 表示未安装。
                  默认走标准库 importlib.util.find_spec + importlib.metadata.version。
        version_info: 可选注入版本元组（如 (3, 9, 0)），默认 sys.version_info。
        skill_root: 可选技能根目录，默认当前仓库根。
        include_converters: 是否附带只读转换器检测结果，默认 True。
    """
    root = os.path.abspath(skill_root or SKILL_ROOT)
    major, minor, micro = _normalize_version(version_info)
    py_ok = (major, minor) >= MIN_PYTHON

    core = [
        _probe_dep(pkg, imp, purpose, importer=importer)
        for pkg, imp, purpose in CORE_DEPS
    ]
    optional = [
        _probe_dep(pkg, imp, purpose, importer=importer)
        for pkg, imp, purpose in OPTIONAL_DEPS
    ]

    missing_core = [item["package"] for item in core if not item["installed"]]
    missing_optional = [item["package"] for item in optional if not item["installed"]]
    ok = bool(py_ok and not missing_core)

    cmds = _format_commands(root)
    converters = check_converters(skill_root=root) if include_converters else {}

    return {
        "ok": ok,
        "skill_root": root,
        "python": {
            "ok": py_ok,
            "version": "%d.%d.%d" % (major, minor, micro),
            "version_tuple": [major, minor, micro],
            "min_version": list(MIN_PYTHON),
            "required": ">=3.10",
            "executable": sys.executable,
        },
        "core": core,
        "optional": optional,
        "missing_core": missing_core,
        "missing_optional": missing_optional,
        "converters": converters,
        "install_cmd": cmds["install_cmd"],
        "install_pip_cmd": cmds["install_pip_cmd"],
        "install_visual_cmd": cmds["install_visual_cmd"],
    }


def format_report(result, skill_root=None):
    """将 check_deps() 结果格式化为人读中文体检报告。"""
    root = skill_root or result.get("skill_root") or SKILL_ROOT
    cmds = _format_commands(root)
    py = result.get("python") or {}

    lines = ["=== dwg-audit 运行环境体检 ==="]
    py_mark = "OK  " if py.get("ok") else "FAIL"
    py_ver = py.get("version") or "未知"
    py_req = py.get("required") or ">=3.10"
    lines.append("[%s] Python %s（要求 %s）" % (py_mark, py_ver, py_req))

    lines.append("")
    lines.append("核心依赖（运行审图主流程必需）：")
    for item in result.get("core") or []:
        if item.get("installed"):
            ver = " (%s)" % item["version"] if item.get("version") else ""
            lines.append("  [OK  ] %s%s — %s" % (item["package"], ver, item.get("purpose", "")))
        else:
            imp_note = (
                " (导入名: %s)" % item["import_name"]
                if item.get("import_name") != item.get("package")
                else ""
            )
            lines.append("  [MISS] %s%s — %s" % (item["package"], imp_note, item.get("purpose", "")))

    lines.append("")
    lines.append("可选依赖（视觉复核用）：")
    for item in result.get("optional") or []:
        if item.get("installed"):
            ver = " (%s)" % item["version"] if item.get("version") else ""
            lines.append("  [OK  ] %s%s — %s" % (item["package"], ver, item.get("purpose", "")))
        else:
            lines.append("  [MISS] %s — %s（可选）" % (item["package"], item.get("purpose", "")))

    convs = result.get("converters") or {}
    if convs:
        lines.append("")
        lines.append("DWG 转换器（只读检测，不触发下载）：")
        cc = convs.get("cadcraft") or {}
        if cc.get("available"):
            lines.append("  [OK  ] cadcraft（%s）：%s" % (cc.get("source") or "local", cc.get("path")))
        elif cc.get("autofetch_ready"):
            lines.append("  [AUTO] cadcraft：%s" % cc.get("note", "支持按需自动下载"))
        else:
            lines.append("  [MISS] cadcraft：%s" % cc.get("note", "未检测到"))

        oda = convs.get("oda") or {}
        if oda.get("available"):
            lines.append("  [OK  ] ODA（%s）：%s" % (oda.get("source") or "local", oda.get("path")))
        else:
            lines.append(
                "  [WARN] ODA：%s"
                % oda.get("note", "未检测到 ODA；lite 包跑天正/浩辰图需本机安装 ODA 或使用完整包")
            )

    lines.append("")
    missing_core = result.get("missing_core") or []
    missing_optional = result.get("missing_optional") or []
    if not result.get("ok"):
        lines.append("结论：环境未就绪，请先处理以下问题：")
        if not py.get("ok"):
            lines.append("  · Python 版本过低（当前 %s，要求 >= 3.10），请升级 Python。" % py_ver)
        if missing_core:
            lines.append("  · 缺少核心依赖：%s" % "、".join(missing_core))
            lines.append("  · 一键安装：%s" % cmds["install_cmd"])
            lines.append("  · 手动安装：%s" % cmds["install_pip_cmd"])
    elif missing_optional:
        lines.append("结论：核心环境已就绪，可正常运行审图主流程。")
        lines.append(
            "提示：缺少可选依赖 %s；如需视觉复核（tools/visual_verify.py），可按需安装："
            % "、".join(missing_optional)
        )
        lines.append("  · 一键安装：%s" % cmds["install_visual_cmd"])
        lines.append("  · 手动安装：pip install matplotlib")
    else:
        lines.append("结论：环境检查全部通过（核心与可选依赖均已就位）。")

    return "\n".join(lines)


def format_missing_core_error(result, skill_root=None):
    """供 workflow/run_all.py 等入口使用的启动前友好报错文本。"""
    root = skill_root or result.get("skill_root") or SKILL_ROOT
    cmds = _format_commands(root)
    py = result.get("python") or {}
    missing_core = result.get("missing_core") or []

    lines = ["启动前环境检查未通过："]
    if not py.get("ok", True):
        lines.append(
            "  · Python 版本过低：当前 %s，要求 >= 3.10，请升级 Python 后重试。"
            % (py.get("version") or "未知")
        )
    if missing_core:
        lines.append("  · 缺少核心 Python 依赖：%s" % "、".join(missing_core))
        lines.append("请先安装依赖后重试（任选其一）：")
        lines.append("  1) 一键安装：%s" % cmds["install_cmd"])
        lines.append("  2) 手动安装：%s" % cmds["install_pip_cmd"])
    return "\n".join(lines)


def ensure_core_deps(importer=None, version_info=None, skill_root=None):
    """运行前校验 Python >= 3.10 与核心依赖；不满足时抛 SystemExit(友好中文提示)。"""
    result = check_deps(
        importer=importer,
        version_info=version_info,
        skill_root=skill_root,
        include_converters=False,
    )
    if not result["ok"]:
        raise SystemExit(format_missing_core_error(result, skill_root=skill_root))
    return result


def build_install_cmd(with_visual=False, skill_root=None):
    """构造 pip install 命令列表（优先使用 requirements.txt）。"""
    root = os.path.abspath(skill_root or SKILL_ROOT)
    req_path = os.path.join(root, "requirements.txt")
    cmd = [sys.executable, "-m", "pip", "install"]
    if os.path.isfile(req_path):
        cmd.extend(["-r", req_path])
    else:
        cmd.extend(pkg for pkg, _, _ in CORE_DEPS)
    if with_visual:
        cmd.extend(pkg for pkg, _, _ in OPTIONAL_DEPS)
    return cmd


def install_deps(with_visual=False, skill_root=None, runner=None):
    """显式执行依赖安装，返回退出码（0 表示成功）。"""
    cmd = build_install_cmd(with_visual=with_visual, skill_root=skill_root)
    run_fn = subprocess.run if runner is None else runner
    proc = run_fn(cmd)
    if hasattr(proc, "returncode"):
        return int(proc.returncode)
    if isinstance(proc, int):
        return proc
    return 0


def main(argv=None, importer=None, version_info=None, skill_root=None, runner=None):
    ap = argparse.ArgumentParser(description="dwg-audit 运行环境检查与一键依赖安装")
    ap.add_argument("--check", action="store_true", help="只读检查运行环境与依赖（默认）")
    ap.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出体检结果")
    ap.add_argument("--install", action="store_true", help="显式触发 pip 安装核心依赖")
    ap.add_argument(
        "--with-visual",
        action="store_true",
        help="配合 --install 一并安装视觉复核可选依赖 matplotlib",
    )
    args = ap.parse_args(argv)

    if args.install:
        cmd = build_install_cmd(with_visual=args.with_visual, skill_root=skill_root)
        if not args.as_json:
            print("正在安装依赖：%s" % " ".join(cmd))
        rc = install_deps(with_visual=args.with_visual, skill_root=skill_root, runner=runner)
        if rc != 0:
            if args.as_json:
                print(
                    json.dumps(
                        {"installed": False, "returncode": rc, "cmd": cmd},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print("依赖安装失败（退出码 %d），请检查网络或 pip 环境。" % rc, file=sys.stderr)
            return rc
        result = check_deps(
            importer=importer, version_info=version_info, skill_root=skill_root
        )
        if args.as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(format_report(result, skill_root=skill_root))
        return 0 if result["ok"] else 1

    # 默认 / --check / --json：纯只读检测，绝不执行 pip install
    result = check_deps(
        importer=importer, version_info=version_info, skill_root=skill_root
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result, skill_root=skill_root))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
