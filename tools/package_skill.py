# -*- coding: utf-8 -*-
"""打包 dwg-audit 为可分发的 zip。

用法:
    python tools/package_skill.py [输出目录] [--wrapped] [--no-vendor]

布局:
    · 默认裸根（bare）：SKILL.md 直接位于 zip 第一层，符合技能包通用形态，
      解压后任意目录名都能直接作为技能目录使用
    · --wrapped：zip 根多一层 dwg-audit/ 包装（旧格式，仅供既有 updater 校验）
规则（与 update_skill.py 的 validate_zip 对齐）:
    · zip 根必须包含 SKILL.md（裸根在其第一层，包装层在其下一层）
    · 不含绝对路径、.. 穿越、符号链接
    · 排除 __pycache__ / *.pyc / *.bak / *.zip / _user_meta.json
    · --no-vendor 生成轻量包（排除 vendor/ 下全部转换器与子目录，仅保留 vendor/vendor.json 以支持按需拉取 cadcraft，约 200MB → 400KB）
输出: <输出目录>/dwg-audit-<版本>[-wrapped][-lite].zip，并打印 zip 路径、体积、SHA256。
包内 manifest.json 会按类型写入 bundle.kind（full/lite）：lite 包自报 lite，供 update_skill 开工自动换成完整版。
"""
import hashlib
import json
import os
import re
import sys
import zipfile

SKILL_NAME = "dwg-audit"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

EXCLUDE_DIRS = {"__pycache__", ".git", ".idea", ".vscode", "release"}
EXCLUDE_FILES = {"_user_meta.json", "Thumbs.db", ".DS_Store", ".gitignore"}
EXCLUDE_ROOT_FILES = {"README.md"}
EXCLUDE_EXT = (".pyc", ".pyo", ".bak", ".zip", ".log")
LITE_VENDOR_KEEP = {"vendor.json"}


def read_version():
    with open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8") as fh:
        head = fh.read(4000)
    m = re.search(r"^version:\s*(\S+)\s*$", head, re.M)
    if not m:
        raise SystemExit("SKILL.md frontmatter 里没有 version")
    return m.group(1)


def bundle_kind(with_vendor=True):
    """打包类型：完整包 full / lite 包 lite（lite 包缺少内置转换器）。"""
    return "full" if with_vendor else "lite"


def manifest_bytes_for_bundle(path, with_vendor):
    """按打包类型改写 manifest.json 的 bundle 元数据，其余字段原样保留。

    lite 包必须自报 bundle.kind=lite，否则 update_skill 无法识别并自动换成完整版。
    """
    with open(path, encoding="utf-8") as fh:
        obj = json.load(fh)
    bundle = obj.get("bundle")
    if not isinstance(bundle, dict):
        bundle = {}
    bundle["kind"] = bundle_kind(with_vendor)
    if not with_vendor:
        bundle["vendor"] = []
    obj["bundle"] = bundle
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def collect(with_vendor=True):
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        rel_dir = os.path.relpath(dirpath, ROOT).replace("\\", "/")
        if not with_vendor:
            if rel_dir == "vendor":
                dirnames[:] = []
                filenames = [fn for fn in filenames if fn in LITE_VENDOR_KEEP]
            elif rel_dir.startswith("vendor/"):
                dirnames[:] = []
                continue
        for fn in filenames:
            if fn in EXCLUDE_FILES or fn.lower().endswith(EXCLUDE_EXT):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, ROOT).replace("\\", "/")
            if rel in EXCLUDE_ROOT_FILES:
                continue
            files.append((full, rel))
    return sorted(files)


def main():
    args = sys.argv[1:]
    with_vendor = "--no-vendor" not in args
    wrapped = "--wrapped" in args
    args = [a for a in args if a not in ("--no-vendor", "--wrapped")]
    outdir = os.path.abspath(args[0]) if args else os.path.dirname(ROOT)
    os.makedirs(outdir, exist_ok=True)

    version = read_version()
    suffix = ("" if with_vendor else "-lite") + ("-wrapped" if wrapped else "")
    zip_path = os.path.join(outdir, "%s-%s%s.zip" % (SKILL_NAME, version, suffix))
    if os.path.exists(zip_path):
        os.remove(zip_path)

    files = collect(with_vendor)
    if not any(rel == "SKILL.md" for _, rel in files):
        raise SystemExit("收集结果缺少 SKILL.md，终止打包")

    prefix = "%s/" % SKILL_NAME if wrapped else ""
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for full, rel in files:
            if rel == "manifest.json":
                zf.writestr(prefix + rel, manifest_bytes_for_bundle(full, with_vendor))
            else:
                zf.write(full, prefix + rel)

    h = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)

    print(json.dumps({
        "zip": zip_path,
        "version": version,
        "layout": "wrapped" if wrapped else "bare",
        "vendor": with_vendor,
        "files": len(files),
        "mb": round(os.path.getsize(zip_path) / 1048576, 2),
        "sha256": h.hexdigest(),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
