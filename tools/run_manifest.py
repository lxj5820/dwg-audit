# -*- coding: utf-8 -*-
"""运行记录（<工作目录>/run_manifest.json）：为 --resume 校验输入、有效参数、上游产物和版本。

原则：
  - 没有可信清单或清单格式不符（旧工作目录）时，不以文件存在为由复用任何旧产物。
  - 每一步的指纹 = sha256(规范化 JSON：inputs + params + versions)。
  - 只有「指纹一致」且「上次记录的所有输出文件仍在且哈希一致」才跳过。
  - 版本包含 manifest.json 的技能版本 + 相关工具脚本内容哈希。
"""
import hashlib
import json
import os

from review_meta import atomic_write_json, sha256_file, sha256_obj, skill_version, utc_now

SCHEMA = 1
MANIFEST_FILE = "run_manifest.json"


def rel_path(path):
    return path.replace("\\", "/")


def hash_path(path):
    """文件哈希；目录按相对路径逐文件汇总；不存在返回 None。"""
    if not path:
        return None
    if os.path.isfile(path):
        return sha256_file(path)
    if os.path.isdir(path):
        entries = {}
        for base, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".git"))
            for fn in sorted(files):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(base, fn)
                if not os.path.isfile(full):
                    continue
                rel = rel_path(os.path.relpath(full, path))
                entries[rel] = sha256_file(full)
        return sha256_obj(entries)
    return None


def code_fingerprint(root, rel_files):
    items = {}
    for rel in sorted(rel_files):
        full = os.path.join(root, rel.replace("/", os.sep))
        items[rel] = sha256_file(full) if os.path.isfile(full) else "missing"
    return sha256_obj(items)


def build_step(root, workdir, inputs, params, code_files, outputs):
    versions = {"skill": skill_version(root),
                "code": code_fingerprint(root, code_files)}
    outs = {}
    for rel in outputs:
        rel_n = rel_path(rel)
        full = rel_n if os.path.isabs(rel_n) else os.path.join(workdir, rel_n)
        outs[rel_n] = sha256_file(full) if os.path.isfile(full) else None
    fingerprint = sha256_obj({"inputs": inputs, "params": params, "versions": versions})
    return {"fingerprint": fingerprint, "inputs": inputs, "params": params,
            "versions": versions, "outputs": outs}


def manifest_path(workdir):
    return os.path.join(workdir, MANIFEST_FILE)


def load_manifest(workdir):
    path = manifest_path(workdir)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except Exception:
        return None
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        return None
    if not isinstance(obj.get("steps"), dict):
        return None
    return obj


def save_manifest(workdir, manifest):
    manifest = dict(manifest)
    manifest["schema"] = SCHEMA
    manifest["updated_at"] = utc_now()
    atomic_write_json(manifest_path(workdir), manifest)
    return manifest


def outputs_valid(workdir, step):
    if not isinstance(step, dict):
        return False
    outs = step.get("outputs")
    if not isinstance(outs, dict) or not outs:
        return False
    for rel, expected in outs.items():
        if expected is None:
            # 该步骤在此输入下本来就不产出此文件（如无 OLE 时 ole_overlay 不写 ole_pages.json）
            continue
        if not isinstance(expected, str):
            return False
        full = rel if os.path.isabs(rel) else os.path.join(workdir, rel)
        if not os.path.isfile(full):
            return False
        try:
            if sha256_file(full) != expected:
                return False
        except OSError:
            return False
    return True


def can_reuse(prev_steps, name, step, workdir, extra_check=None):
    """指纹一致、输出哈希一致（及额外资产存在）时才允许复用。返回 (bool, 原因)。"""
    if not isinstance(prev_steps, dict):
        return False, "无运行清单"
    prev = prev_steps.get(name)
    if not isinstance(prev, dict):
        return False, "上次无此步骤记录"
    if prev.get("fingerprint") != step.get("fingerprint"):
        return False, "输入/参数/版本指纹变化"
    if not outputs_valid(workdir, prev):
        return False, "旧产物缺失或哈希不符"
    if extra_check is not None and not extra_check():
        return False, "关联图片资源缺失"
    return True, "校验一致"


def render_assets_present(workdir):
    """校验 render_pages 记录的 pages.json 所引用的页面图片都还在。"""
    pj = os.path.join(workdir, "img", "pages.json")
    try:
        with open(pj, encoding="utf-8") as fh:
            data = json.load(fh)
        pages = data.get("pages") if isinstance(data, dict) else data
    except Exception:
        return False
    if not isinstance(pages, list):
        return False
    imgdir = os.path.dirname(pj)
    for pg in pages:
        if not isinstance(pg, dict):
            return False
        names = [pg.get("img")]
        variants = pg.get("variants")
        if isinstance(variants, dict):
            names.extend(variants.values())
        for name in names:
            if not isinstance(name, str) or not name:
                return False
            cand = name if os.path.isabs(name) else os.path.join(workdir, name)
            if not os.path.isfile(cand):
                cand = os.path.join(imgdir, os.path.basename(name))
                if not os.path.isfile(cand):
                    return False
    return True


def hash_if_exists(path):
    return sha256_file(path) if path and os.path.isfile(path) else None
