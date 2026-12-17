#!/usr/bin/env python3
"""dwg-audit 云端更新器。

用法：
  python tools/update_skill.py --check
  python tools/update_skill.py --update --yes
  python tools/update_skill.py --auto

环境变量 DWG_AUDIT_MANIFEST_URL 可覆盖本地 manifest.json 中的云端清单地址。
环境变量 DWG_AUDIT_NO_AUTO_UPDATE=1 可彻底关闭 --auto 自动更新。
环境变量 DWG_AUDIT_UPDATE_PUBKEY 可提供可信公钥（hex/base64/密钥 JSON 文件路径）。
也可显式传 --manifest-url（支持 http/https/file:// 或本地路径，便于离线演练）。

安全策略（详见 docs/UPDATE_SECURITY.md）：
  · 资源上限：清单/安装包字节上限、下载+解压总时长、压缩包条目数、单文件与总解压上限、
    目标盘余量下限，可在本地 manifest.json 的 update.limits 覆盖；任何一项超限都直接失败，
    下载与解压只发生在临时文件/临时目录里，失败不会破坏现有安装。
  · 清单验签：默认 update.verify=required，本地固定公钥（update.public_key / --pubkey /
    DWG_AUDIT_UPDATE_PUBKEY）后必须验签通过才允许覆盖安装；缺少可信材料时自动更新直接拒绝
    （skipped_error），手动更新需显式 --allow-unverified，且结果如实标注 signature=unverified。
  · 防版本回退：安装目录同级的 <安装名>.update-state.json 记录历史最高版本，
    云端版本低于它时拒绝覆盖，除非显式 --allow-downgrade。

云端 manifest.json 约定：
{
  "name": "dwg-audit",
  "version": "1.2.1",
  "updated": "2026-11-19",
  "package_url": "https://example.com/dwg-audit/dwg-audit-1.2.1.zip",
  "sha256": "<zip 的 SHA256>",
  "changelog_url": "https://example.com/dwg-audit/CHANGELOG.md",
  "signature": {"alg": "ed25519", "key_id": "<公钥前 16 位 hex>", "value": "<base64 签名>"}
}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import manifest_crypto as mc
except ImportError:                      # 作为模块被别处导入时兜底
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import manifest_crypto as mc

SKILL_NAME = "dwg-audit"
ROOT_PREFIX = SKILL_NAME + "/"
VERSION_RE = re.compile(r"(?im)^version:\s*[\"']?v?([0-9]+(?:\.[0-9]+)*)[\"']?\s*$")
PRESERVE_DEFAULT: List[str] = ["_user_meta.json"]
PLACEHOLDER_HOST = "example.com"
DEFAULT_TIMEOUT = 30
AUTO_CHECK_TIMEOUT = 10
AUTO_DOWNLOAD_TIMEOUT = 120
ENV_NO_AUTO_UPDATE = "DWG_AUDIT_NO_AUTO_UPDATE"
ENV_PUBKEY = "DWG_AUDIT_UPDATE_PUBKEY"

# ── 资源上限（可被本地 manifest.json 的 update.limits 覆盖，必须为正整数）──
DEFAULT_LIMITS: Dict[str, int] = {
    "max_manifest_bytes": 1 * 1024 * 1024,            # 云端清单下载上限 1 MiB
    "max_package_bytes": 768 * 1024 * 1024,           # 安装包下载字节上限 768 MiB
    "max_total_seconds": 900,                         # 单次更新总时长（下载+校验+解压）
    "auto_max_total_seconds": 300,                    # --auto 总时长上限，防止开工前卡住
    "max_zip_entries": 100000,                        # 压缩包条目数上限
    "max_member_bytes": 512 * 1024 * 1024,            # 单个文件解压上限 512 MiB
    "max_uncompressed_bytes": 4 * 1024 * 1024 * 1024, # 解压后总大小上限 4 GiB
    "min_free_bytes": 512 * 1024 * 1024,              # 目标盘额外余量下限 512 MiB
}
LIMIT_KEYS = tuple(DEFAULT_LIMITS)

# ── 云端清单验签策略（本地 manifest.json 的 update.verify）──
VERIFY_REQUIRED = "required"                  # 默认：必须验签通过才允许覆盖安装
VERIFY_ALLOW_UNVERIFIED = "allow-unverified"  # 显式过渡开关：允许未验签，但结果如实标注
MIGRATION_HINT = (
    "缺少可信公钥，无法验证云端清单。迁移方式（三选一）："
    "1) 把发布方公布的公钥写进本地 manifest.json 的 update.public_key（或用 --pubkey 指定公钥文件）；"
    "2) 本次显式加 --allow-unverified 手动升级一次，升级后的包内 manifest.json 若已带公钥即自动完成固定；"
    "3) 在 manifest.json 里临时设 update.verify=\"allow-unverified\" 过渡。"
    "自动更新在缺少可信材料时不会静默覆盖安装。"
)
UNVERIFIED_WARNING = ("警告：本次更新未验签（%s）。已按显式策略放行，"
                      "请尽快固定发布方公钥以恢复自动验签。")


class UpdateError(Exception):
    pass


def version_tuple(value: str) -> Tuple[int, ...]:
    raw = (value or "").strip().lstrip("vV")
    match = re.match(r"^(\d+(?:\.\d+)*)", raw)
    if not match:
        raise UpdateError("无法识别版本号：%r" % value)
    parts = [int(x) for x in match.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    """left < right 返回 -1，相等 0，大于 1。"""
    a = version_tuple(left)
    b = version_tuple(right)
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    return (a > b) - (a < b)


def read_json(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise UpdateError("JSON 解析失败：%s（%s）" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise UpdateError("JSON 顶层必须是对象：%s" % path)
    return data


def local_manifest_path(root: Path) -> Path:
    return root / "manifest.json"


def read_local_version(root: Path) -> str:
    skill_md = root / "SKILL.md"
    if skill_md.is_file():
        match = VERSION_RE.search(skill_md.read_text(encoding="utf-8", errors="replace"))
        if match:
            return match.group(1)
    manifest = read_json(local_manifest_path(root))
    if manifest.get("version"):
        return str(manifest["version"])
    raise UpdateError("本地没有找到版本号：检查 SKILL.md frontmatter 或 manifest.json")


def _bundle_kind(obj: Any) -> str:
    """读取 bundle.kind；缺省/非对象/非法值一律按 full 处理（兼容历史清单与历史包）。"""
    bundle = obj.get("bundle") if isinstance(obj, dict) else None
    kind = str(bundle.get("kind") or "full").strip().lower() if isinstance(bundle, dict) else "full"
    return kind if kind in ("lite", "full") else "full"


def local_bundle_kind(local: Dict[str, Any]) -> str:
    return _bundle_kind(local)


def remote_bundle_kind(remote: Dict[str, Any]) -> str:
    return _bundle_kind(remote)


def needs_update(cmp: int, local_kind: str, remote_kind: str, force: bool = False) -> bool:
    """是否需要升级：有新版，或同版本但本地 lite、云端 full（lite 自动换完整版）。

    cmp > 0（本地版本更高）永不降级；force 仅用于显式手动更新。
    """
    if force:
        return True
    if cmp < 0:
        return True
    return cmp == 0 and local_kind == "lite" and remote_kind == "full"


def default_install_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def normalize_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise UpdateError("缺少 URL")
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme in ("http", "https", "file"):
        return value
    path = Path(value).expanduser()
    if path.exists():
        return path.resolve().as_uri()
    return value


def is_placeholder_url(url: str) -> bool:
    """判断 URL 是否仍指向占位域名（如 example.com 及其子域），对 http/https 及无协议写法均生效。"""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme == "file":
        return False
    if scheme in ("http", "https"):
        host = (parsed.hostname or "").lower()
        return host == PLACEHOLDER_HOST or host.endswith("." + PLACEHOLDER_HOST)
    if Path(raw).expanduser().exists():
        return False
    return PLACEHOLDER_HOST in raw.lower()


def resolve_limits(local: Dict[str, Any]) -> Dict[str, int]:
    """合并代码默认上限与本地 manifest.json 的 update.limits（只认已知键，必须为正整数）。"""
    update_cfg = local.get("update") if isinstance(local.get("update"), dict) else {}
    raw = update_cfg.get("limits") if isinstance(update_cfg.get("limits"), dict) else {}
    limits: Dict[str, int] = {}
    for key in LIMIT_KEYS:
        value = raw.get(key, DEFAULT_LIMITS[key])
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise UpdateError("update.limits.%s 必须是整数：%r" % (key, value)) from None
        if value <= 0:
            raise UpdateError("update.limits.%s 必须为正整数：%r" % (key, value))
        limits[key] = value
    return limits


def new_deadline(limits: Dict[str, int], auto: bool = False) -> float:
    """整体截止时间：下载、校验、解压共用一个预算，到点即失败。"""
    seconds = limits["auto_max_total_seconds"] if auto else limits["max_total_seconds"]
    return time.monotonic() + seconds


def check_deadline(deadline: Optional[float], what: str) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise UpdateError("更新超时：%s 已超过总时长上限，已中止且不改动安装" % what)


def _socket_timeout(timeout: int, deadline: Optional[float]) -> float:
    """单次读超时不超过剩余总预算，避免卡死在最后一次读上。"""
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    return max(1.0, min(float(timeout), remaining))


def _open_response(url: str, timeout: float):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "dwg-audit-updater/1.2"},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _declared_length(resp) -> int:
    try:
        return int(resp.headers.get("Content-Length") or -1)
    except (TypeError, ValueError):
        return -1


def fetch_bytes(url: str, timeout: int, max_bytes: Optional[int] = None,
                deadline: Optional[float] = None) -> Tuple[bytes, str]:
    """下载到内存（用于云端清单），分块读取并强制字节上限与整体截止时间。"""
    url = normalize_url(url)
    if is_placeholder_url(url):
        raise UpdateError("下载地址仍是占位地址（%s），请先替换成真实 HTTPS 地址" % url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        raise UpdateError("不支持的 URL 协议：%s" % (parsed.scheme or "空"))
    limit = DEFAULT_LIMITS["max_manifest_bytes"] if max_bytes is None else int(max_bytes)
    try:
        with _open_response(url, _socket_timeout(timeout, deadline)) as resp:
            final_url = resp.geturl()
            check_deadline(deadline, "下载 %s" % url)
            declared = _declared_length(resp)
            if declared > limit:
                raise UpdateError("下载内容超过字节上限（声明 %d 字节 > 上限 %d 字节）"
                                  % (declared, limit))
            buf = bytearray()
            while True:
                check_deadline(deadline, "下载 %s" % url)
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > limit:
                    raise UpdateError("下载内容超过字节上限（已收 %d 字节 > 上限 %d 字节）"
                                      % (len(buf), limit))
            return bytes(buf), final_url
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError("下载失败：%s（%s）" % (url, exc)) from exc


def download_to_file(url: str, dest: Path, timeout: int, max_bytes: int,
                     deadline: Optional[float] = None) -> Tuple[str, int]:
    """流式下载安装包到临时文件：不整包进内存，超字节/超时立即失败（调用方负责清理半成品）。"""
    url = normalize_url(url)
    if is_placeholder_url(url):
        raise UpdateError("下载地址仍是占位地址（%s），请先替换成真实 HTTPS 地址" % url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        raise UpdateError("不支持的 URL 协议：%s" % (parsed.scheme or "空"))
    written = 0
    try:
        with _open_response(url, _socket_timeout(timeout, deadline)) as resp:
            final_url = resp.geturl()
            check_deadline(deadline, "下载 %s" % url)
            declared = _declared_length(resp)
            if declared > max_bytes:
                raise UpdateError("安装包超过字节上限（声明 %d 字节 > 上限 %d 字节）"
                                  % (declared, max_bytes))
            with open(dest, "wb") as fh:
                while True:
                    check_deadline(deadline, "下载 %s" % url)
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise UpdateError("安装包超过字节上限（已收 %d 字节 > 上限 %d 字节）"
                                          % (written, max_bytes))
                    fh.write(chunk)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError("下载失败：%s（%s）" % (url, exc)) from exc
    return final_url, written


def resolve_reference(base_url: str, reference: str) -> str:
    reference = (reference or "").strip()
    if not reference:
        raise UpdateError("云端清单缺少 package_url")
    parsed = urllib.parse.urlparse(reference)
    if parsed.scheme in ("http", "https", "file"):
        return reference
    path = Path(reference).expanduser()
    if path.exists():
        return path.resolve().as_uri()
    return urllib.parse.urljoin(base_url, reference)


def decode_manifest(data: bytes) -> Dict[str, Any]:
    """只做解码与顶层类型检查，不改写任何字段（验签必须用这份原始对象）。"""
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("云端 manifest 不是合法 UTF-8 JSON：%s" % exc) from exc
    if not isinstance(obj, dict):
        raise UpdateError("云端 manifest 顶层必须是对象")
    return obj


def parse_remote_manifest(data: bytes) -> Dict[str, Any]:
    obj = decode_manifest(data)
    name = obj.get("name")
    if name and name != SKILL_NAME:
        raise UpdateError("云端清单 name=%r，与本地 skill=%r 不一致" % (name, SKILL_NAME))
    if not obj.get("version"):
        raise UpdateError("云端 manifest 缺少 version")
    version_tuple(str(obj["version"]))
    if not obj.get("package_url"):
        raise UpdateError("云端 manifest 缺少 package_url")
    sha = obj.get("sha256") or obj.get("package_sha256")
    obj["sha256"] = str(sha).strip().lower() if sha else ""
    return obj


def verify_then_parse(data: bytes, args: argparse.Namespace, local: Dict[str, Any],
                      strict: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any], str, str]:
    """先按**原始字节**验签，再做字段规范化。

    顺序不能反：parse_remote_manifest 会补写 sha256 等字段，先解析会改变签名覆盖的内容。
    返回 (规范化后的清单, 验签结果, 公钥来源, 验签策略)。
    """
    raw = decode_manifest(data)
    key, key_source = trusted_public_key(args, local)
    mode = verify_policy(args, local)
    sig_info = verify_remote_manifest(raw, key, mode, strict=strict)
    remote = parse_remote_manifest(data)
    return remote, sig_info, key_source, mode


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_member_name(name: str) -> str:
    return name.replace("\\", "/")


def validate_zip(zip_path: Path, limits: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """校验布局与成员安全，同时强制条目数/单文件/总解压上限，返回体积摘要。"""
    lim = limits or DEFAULT_LIMITS
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if not infos:
                raise UpdateError("安装包为空：%s" % zip_path)
            if len(infos) > lim["max_zip_entries"]:
                raise UpdateError("安装包条目数超过上限（%d > %d），拒绝解压"
                                  % (len(infos), lim["max_zip_entries"]))
            total_uncompressed = sum(int(i.file_size) for i in infos)
            if total_uncompressed > lim["max_uncompressed_bytes"]:
                raise UpdateError("安装包解压后总大小超过上限（%d > %d 字节），拒绝解压"
                                  % (total_uncompressed, lim["max_uncompressed_bytes"]))
            for info in infos:
                if not info.is_dir() and info.file_size > lim["max_member_bytes"]:
                    raise UpdateError("安装包内单文件超过上限：%s（%d > %d 字节）"
                                      % (info.filename, info.file_size, lim["max_member_bytes"]))
            names = [safe_member_name(i.filename) for i in infos if not i.is_dir()]
            # 布局自动识别：裸根（SKILL.md 在第一层）或包装（dwg-audit/ 下一层）
            wrapped = any(n.startswith(ROOT_PREFIX) for n in names)
            if not wrapped and "SKILL.md" not in names:
                raise UpdateError(
                    "安装包既非裸根（无 SKILL.md）也非 %s/ 包装布局" % SKILL_NAME)
            found_skill_md = False
            for info in infos:
                name = safe_member_name(info.filename)
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                    raise UpdateError("安装包含绝对路径成员：%s" % info.filename)
                if ".." in parts:
                    raise UpdateError("安装包含路径穿越成员：%s" % info.filename)
                if getattr(info, "is_symlink", lambda: False)() or stat.S_ISLNK(info.external_attr >> 16):
                    raise UpdateError("安装包含符号链接成员：%s" % info.filename)
                if info.is_dir():
                    continue
                rel = name[len(ROOT_PREFIX):] if (wrapped and name.startswith(ROOT_PREFIX)) else name
                if wrapped and not name.startswith(ROOT_PREFIX):
                    raise UpdateError("安装包根目录必须是 %s/，发现：%s" % (SKILL_NAME, info.filename))
                if not rel:
                    raise UpdateError("安装包含空名成员：%s" % info.filename)
                if rel == "SKILL.md":
                    found_skill_md = True
            if not found_skill_md:
                raise UpdateError("安装包缺少 SKILL.md（%s）"
                                  % ("应为 %sSKILL.md" % ROOT_PREFIX if wrapped else "应位于 zip 第一层"))
            return {"entries": len(infos), "files": len(names),
                    "total_uncompressed": total_uncompressed, "wrapped": wrapped}
    except zipfile.BadZipFile as exc:
        raise UpdateError("安装包不是合法 zip：%s" % exc) from exc


def extract_zip(zip_path: Path, parent: Path, limits: Optional[Dict[str, int]] = None,
                deadline: Optional[float] = None) -> Tuple[Path, Path]:
    """受控解压：逐条目写入并累计实际字节数，超条目/单文件/总量/时长立即失败并清场。"""
    lim = limits or DEFAULT_LIMITS
    stage = Path(tempfile.mkdtemp(prefix=".dwg-audit-stage-", dir=str(parent)))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > lim["max_zip_entries"]:
                raise UpdateError("安装包条目数超过上限（%d > %d），拒绝解压"
                                  % (len(infos), lim["max_zip_entries"]))
            wrapped = any(safe_member_name(i.filename).startswith(ROOT_PREFIX)
                          for i in infos if not i.is_dir())
            dest_root = stage if wrapped else stage / SKILL_NAME
            if not wrapped:
                dest_root.mkdir(parents=True, exist_ok=True)
            total_written = 0
            for info in infos:
                check_deadline(deadline, "解压 %s" % zip_path.name)
                name = safe_member_name(info.filename)
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                    raise UpdateError("安装包含绝对路径成员：%s" % info.filename)
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if ".." in parts:
                    raise UpdateError("安装包含路径穿越成员：%s" % info.filename)
                if getattr(info, "is_symlink", lambda: False)() or stat.S_ISLNK(info.external_attr >> 16):
                    raise UpdateError("安装包含符号链接成员：%s" % info.filename)
                if not parts:
                    raise UpdateError("安装包含空名成员：%s" % info.filename)
                if info.is_dir():
                    dest_root.joinpath(*parts).mkdir(parents=True, exist_ok=True)
                    continue
                if wrapped and not name.startswith(ROOT_PREFIX):
                    raise UpdateError("安装包根目录必须是 %s/，发现：%s" % (SKILL_NAME, info.filename))
                if info.file_size > lim["max_member_bytes"]:
                    raise UpdateError("安装包内单文件超过上限：%s（%d > %d 字节）"
                                      % (info.filename, info.file_size, lim["max_member_bytes"]))
                target = dest_root.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        check_deadline(deadline, "解压 %s" % zip_path.name)
                        chunk = src.read(128 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        total_written += len(chunk)
                        if written > lim["max_member_bytes"]:
                            raise UpdateError("解压内容超过单文件上限：%s（%d > %d 字节）"
                                              % (info.filename, written, lim["max_member_bytes"]))
                        if total_written > lim["max_uncompressed_bytes"]:
                            raise UpdateError("解压总大小超过上限（%d > %d 字节）"
                                              % (total_written, lim["max_uncompressed_bytes"]))
                        out.write(chunk)
        extracted = stage / SKILL_NAME
        if not extracted.is_dir():
            raise UpdateError("解压后未找到目录：%s" % extracted)
        return stage, extracted
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def ensure_disk_space(parent: Path, extra_bytes: int, limits: Dict[str, int]) -> None:
    """解压/备份前确认目标盘余量：本次解压量 + 现有安装体积 + 额外余量下限。"""
    try:
        free = shutil.disk_usage(str(parent)).free
    except OSError as exc:
        raise UpdateError("无法读取目标盘余量：%s" % exc) from exc
    need = int(extra_bytes) + int(limits["min_free_bytes"])
    if free < need:
        raise UpdateError("磁盘空间不足：本次更新至少需要 %.1f MB 可用余量，当前仅 %.1f MB，"
                          "已中止且不改动安装" % (need / 1048576.0, free / 1048576.0))


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for idx in range(1, 1000):
        candidate = path.with_name("%s-%d" % (path.name, idx))
        if not candidate.exists():
            return candidate
    raise UpdateError("无法为 %s 生成唯一路径" % path)


def preserve_files(source: Path, target: Path, preserve: Iterable[str]) -> List[str]:
    kept: List[str] = []
    for rel in preserve:
        parts = [p for p in safe_member_name(rel).split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            raise UpdateError("非法的保留文件配置：%r" % rel)
        src = source.joinpath(*parts)
        if not src.exists():
            continue
        dst = target.joinpath(*parts)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        kept.append(rel)
    return kept


def replace_install_dir(
    install_dir: Path,
    extracted: Path,
    expected_version: str,
    preserve: Iterable[str],
) -> Dict[str, Any]:
    parent = install_dir.parent
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    backup = unique_path(parent / ("%s.bak-%s-%s" % (install_dir.name, expected_version, stamp)))
    try:
        shutil.copytree(
            install_dir,
            backup,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    except Exception as exc:
        raise UpdateError("更新前备份失败，未改动原目录：%s（%s）" % (backup, exc)) from exc

    try:
        kept = preserve_files(install_dir, extracted, preserve)
    except Exception:
        shutil.rmtree(backup, ignore_errors=True)
        raise
    old_hold = unique_path(parent / ("%s.old-%s" % (install_dir.name, stamp)))

    try:
        os.rename(str(install_dir), str(old_hold))
    except OSError as exc:
        shutil.rmtree(backup, ignore_errors=True)
        raise UpdateError("原目录无法重命名，可能被编辑器占用：%s（%s）" % (install_dir, exc)) from exc

    try:
        os.rename(str(extracted), str(install_dir))
    except OSError as exc:
        os.rename(str(old_hold), str(install_dir))
        shutil.rmtree(backup, ignore_errors=True)
        raise UpdateError("新版本就位失败，已恢复原目录：%s" % exc) from exc

    try:
        actual = read_local_version(install_dir)
        if compare_versions(actual, expected_version) != 0:
            raise UpdateError("版本不一致：期望 %s，实际 %s" % (expected_version, actual))
    except Exception as exc:
        failed = unique_path(parent / ("%s.failed-%s" % (install_dir.name, stamp)))
        os.rename(str(install_dir), str(failed))
        os.rename(str(old_hold), str(install_dir))
        raise UpdateError(
            "升级后校验失败，已回滚到原版本；失败版本暂存：%s（%s）" % (failed, exc)
        ) from exc

    shutil.rmtree(old_hold, ignore_errors=True)
    return {
        "from": read_local_version(backup),
        "to": expected_version,
        "backup": str(backup),
        "preserved": kept,
    }


def dir_size_mb(path: str) -> float:
    """目录体积（MB），只用于打印「释放了多少」。算不出来就当 0。"""
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        return 0.0
    return total / 1048576.0


def cleanup_old_versions(install_dir: Path, keep: int = 0) -> Dict[str, Any]:
    """清理更新遗留的 `<安装目录名>.bak-* / .old-* / .failed-*`（2026-12-13）。

    为什么要有：
      - `replace_install_dir()` 会先整目录备份成 `.bak-<版本>-<时间戳>`，这是回滚保险；
        但升级成功后它就没用了，不删会每升一次堆 120MB。
      - `.old-*` 虽然在成功路径里 `rmtree` 了，Windows 上目录被占用（exe 正在跑、
        资源管理器停在里面）时 `rmtree` 会静默失败，残骸留在 `skills/` 下，
        **还会被 WorkBuddy 当成另一个技能扫描到**。
      - 所以统一在这里扫一遍：按 mtime 降序，保留最近 keep 份，其余删除。

    安全边界：只匹配**同一父目录**下、名字以「安装目录名 + 上述固定前缀」开头的**目录**，
    绝不递归删除父目录、不碰同级的其他技能、不碰 install_dir 本身。
    删除失败不抛异常（更新已经成功了，不能因为清理把结果改成失败），逐个记录到 failed。
    """
    parent, name = install_dir.parent, install_dir.name
    prefixes = tuple(name + suf for suf in (".bak-", ".old-", ".failed-"))
    try:
        cands = [p for p in parent.iterdir()
                 if p.is_dir() and p != install_dir and p.name.startswith(prefixes)]
    except OSError as exc:
        return {"removed": [], "kept": [], "failed": [], "error": str(exc)}
    try:
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        cands.sort(key=lambda p: p.name, reverse=True)

    keep = max(int(keep or 0), 0)
    removed, failed, freed = [], [], 0.0
    for p in cands[keep:]:
        # 体积必须在删之前量（删完再量恒为 0，之前就踩过这个坑）
        mb = dir_size_mb(str(p))
        try:
            shutil.rmtree(p)
            removed.append(str(p))
            freed += mb
        except Exception as exc:                      # 占用 / 只读 / 权限
            failed.append({"path": str(p), "error": str(exc)})
    return {"removed": removed, "kept": [str(p) for p in cands[:keep]],
            "failed": failed, "removed_mb": round(freed, 1)}


def resolve_timeouts(args: argparse.Namespace, auto: bool = False) -> Tuple[int, int]:
    """返回 (检查 manifest 超时秒数, 下载 zip 超时秒数)。

    常规模式默认 (30, 30)；--auto 模式未显式指定 --timeout 时默认 (10, 120)，
    避免断网/弱网时卡住开工同时给大包下载留足时间；显式传 --timeout N 时尊重用户设置。
    """
    raw = getattr(args, "timeout", None)
    if raw is not None:
        t = max(int(raw), 1)
        return t, t
    if auto:
        return AUTO_CHECK_TIMEOUT, AUTO_DOWNLOAD_TIMEOUT
    return DEFAULT_TIMEOUT, DEFAULT_TIMEOUT


def choose_manifest_url(args: argparse.Namespace, local: Dict[str, Any]) -> str:
    explicit_arg = (getattr(args, "manifest_url", None) or "").strip()
    explicit_env = (os.environ.get("DWG_AUDIT_MANIFEST_URL") or "").strip()
    if explicit_arg:
        url = explicit_arg
        source = "--manifest-url"
    elif explicit_env:
        url = explicit_env
        source = "DWG_AUDIT_MANIFEST_URL"
    else:
        configured = str((local.get("update") or {}).get("manifest_url") or "").strip()
        if not configured:
            raise UpdateError(
                "未配置云端清单地址。请在 manifest.json 的 update.manifest_url 写入真实地址，"
                "或用 --manifest-url / DWG_AUDIT_MANIFEST_URL 指定"
            )
        url = configured
        source = "manifest.json 中的 update.manifest_url"
    if is_placeholder_url(url):
        raise UpdateError(
            "%s 仍是占位地址（%s），请先替换为真实 HTTPS 地址" % (source, url)
        )
    return url


# ── 可信公钥与清单验签 ─────────────────────────────────────
def _as_key_text(value: Any) -> str:
    """把配置值当成密钥文本：是已存在文件就读文件，否则按裸公钥文本处理。"""
    text = str(value or "").strip()
    if not text:
        return ""
    path = Path(text).expanduser()
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return text


def trusted_public_key(args: argparse.Namespace,
                       local: Dict[str, Any]) -> Tuple[Optional[bytes], str]:
    """按优先级取可信公钥：--pubkey > 环境变量 > 本地 manifest.json update.public_key。"""
    sources = [
        ("--pubkey", getattr(args, "pubkey", None)),
        (ENV_PUBKEY, os.environ.get(ENV_PUBKEY)),
        ("manifest.json update.public_key",
         (local.get("update") or {}).get("public_key") if isinstance(local.get("update"), dict) else None),
    ]
    for source, value in sources:
        text = _as_key_text(value)
        if not text:
            continue
        try:
            return mc.parse_public_key(text), source
        except ValueError as exc:
            raise UpdateError("可信公钥无法解析（来源 %s）：%s" % (source, exc)) from exc
    return None, ""


def verify_policy(args: argparse.Namespace, local: Dict[str, Any]) -> str:
    """验签策略：默认 required；allow-unverified 只能显式配置或显式传参。"""
    if getattr(args, "allow_unverified", False):
        return VERIFY_ALLOW_UNVERIFIED
    update_cfg = local.get("update") if isinstance(local.get("update"), dict) else {}
    mode = str(update_cfg.get("verify") or VERIFY_REQUIRED).strip().lower()
    if mode not in (VERIFY_REQUIRED, VERIFY_ALLOW_UNVERIFIED):
        raise UpdateError("update.verify 只支持 %s / %s，收到 %r"
                          % (VERIFY_REQUIRED, VERIFY_ALLOW_UNVERIFIED, mode))
    return mode


def _verify_remote_manifest(remote: Dict[str, Any], key: Optional[bytes],
                            mode: str) -> Dict[str, Any]:
    """验签核心：返回 status=verified/unverified/invalid/blocked，不抛异常。"""
    info: Dict[str, Any] = {"policy": mode, "key_id": "", "reason": "", "detail": ""}
    if key is None:
        if mode == VERIFY_REQUIRED:
            info.update(status="blocked", reason="no_trusted_key", detail="更新清单无法验签：" + MIGRATION_HINT)
        else:
            info.update(status="unverified", reason="no_trusted_key",
                        detail="本地未固定可信公钥，按 allow-unverified 放行（未验签）")
        return info
    info["key_id"] = mc.key_id(key)
    sig = remote.get("signature")
    if not isinstance(sig, dict) or not sig.get("value"):
        if mode == VERIFY_REQUIRED:
            info.update(status="blocked", reason="manifest_unsigned",
                        detail="云端清单缺少签名，拒绝在未验签的情况下覆盖安装。" + MIGRATION_HINT)
        else:
            info.update(status="unverified", reason="manifest_unsigned",
                        detail="云端清单未签名，按 allow-unverified 放行（未验签）")
        return info
    if str(sig.get("alg") or "").strip().lower() != mc.ALG:
        reason = "unsupported_alg"
        detail = "清单签名算法不受支持：%r" % sig.get("alg")
        if mode == VERIFY_REQUIRED:
            info.update(status="blocked", reason=reason, detail=detail)
        else:
            info.update(status="unverified", reason=reason, detail=detail)
        return info
    ok, reason = mc.verify_manifest(remote, key)
    if not ok:
        # 有可信公钥却验不过：一律拒绝，allow-unverified 也不放行（这属于内容被改，不是「没材料」）
        info.update(status="invalid", reason="verify_failed", detail="清单签名校验失败：" + reason)
        return info
    info.update(status="verified", reason="ok", detail="清单签名有效")
    return info


def verify_remote_manifest(remote: Dict[str, Any], key: Optional[bytes], mode: str,
                           strict: bool = True) -> Dict[str, Any]:
    """验签入口。strict=True 时 invalid/blocked 抛 UpdateError；--check 用 strict=False 只报告。"""
    info = _verify_remote_manifest(remote, key, mode)
    if strict and info["status"] in ("invalid", "blocked"):
        raise UpdateError(info["detail"])
    return info


# ── 防版本回退：本机记录历史最高版本 ───────────────────────
def update_state_path(install_dir: Path) -> Path:
    """状态文件放在安装目录同级（更新替换安装目录时不会被覆盖）。"""
    return install_dir.parent / ("%s.update-state.json" % install_dir.name)


def load_update_state(install_dir: Path) -> Dict[str, Any]:
    try:
        data = json.loads(update_state_path(install_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def save_update_state(install_dir: Path, state: Dict[str, Any]) -> None:
    path = update_state_path(install_dir)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def highest_known_version(install_dir: Path, local_version: str) -> str:
    """本机已知的最高版本：状态文件与当前安装版本取较大者。"""
    highest = str(load_update_state(install_dir).get("highest_version") or "").strip()
    if not highest:
        return local_version
    try:
        return highest if compare_versions(highest, local_version) >= 0 else local_version
    except UpdateError:
        return local_version


def check_rollback(remote_version: str, install_dir: Path, local_version: str,
                   allow_downgrade: bool = False) -> str:
    """云端版本低于本机记录的最高版本时拒绝覆盖（防回滚），返回比较用的最高版本。"""
    highest = highest_known_version(install_dir, local_version)
    if compare_versions(remote_version, highest) < 0 and not allow_downgrade:
        raise UpdateError("防版本回退：云端版本 %s 低于本机记录的最高版本 %s，拒绝降级覆盖"
                          "（确需降级请显式加 --allow-downgrade）" % (remote_version, highest))
    return highest


def record_installed_version(install_dir: Path, version: str,
                             signature: str = "", key_id: str = "") -> None:
    """更新成功后记录最高版本与最近一次验签结果，供后续防回滚判断。"""
    state = load_update_state(install_dir)
    highest = version
    prev = str(state.get("highest_version") or "")
    if prev:
        try:
            if compare_versions(prev, version) > 0:
                highest = prev
        except UpdateError:
            pass
    save_update_state(install_dir, {
        "highest_version": highest,
        "last_installed": version,
        "last_installed_at": datetime.now().isoformat(timespec="seconds"),
        "last_signature": signature,
        "last_key_id": key_id,
    })


def do_check(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    local_version = str(local.get("version") or read_local_version(install_dir))
    limits = resolve_limits(local)
    deadline = new_deadline(limits, auto=False)
    manifest_url = choose_manifest_url(args, local)
    check_timeout, _ = resolve_timeouts(args, auto=False)
    data, final_url = fetch_bytes(manifest_url, check_timeout,
                                  max_bytes=limits["max_manifest_bytes"], deadline=deadline)
    remote, sig_info, key_source, mode = verify_then_parse(data, args, local, strict=False)
    remote_version = str(remote["version"])
    cmp = compare_versions(local_version, remote_version)
    local_kind = local_bundle_kind(local)
    remote_kind = remote_bundle_kind(remote)
    available = needs_update(cmp, local_kind, remote_kind)
    highest = highest_known_version(install_dir, local_version)
    rollback_blocked = compare_versions(remote_version, highest) < 0
    update_allowed = sig_info["status"] in ("verified", "unverified") and not rollback_blocked
    result = {
        "status": "ok",
        "name": SKILL_NAME,
        "install_dir": str(install_dir),
        "local_version": local_version,
        "remote_version": remote_version,
        "manifest_url": final_url,
        "available": available,
        "up_to_date": not available,
        "local_bundle": local_kind,
        "remote_bundle": remote_kind,
        "updated": remote.get("updated"),
        "changelog_url": remote.get("changelog_url"),
        "signature": sig_info["status"],
        "signature_policy": mode,
        "signature_key_id": sig_info.get("key_id") or "",
        "signature_source": key_source,
        "update_allowed": update_allowed,
        "highest_version": highest,
        "rollback_blocked": rollback_blocked,
    }
    if not update_allowed:
        reasons = []
        if sig_info["status"] in ("invalid", "blocked"):
            reasons.append(sig_info.get("detail") or "清单验签未通过")
        if rollback_blocked:
            reasons.append("云端版本 %s 低于本机记录的最高版本 %s" % (remote_version, highest))
        result["blocked_reason"] = "；".join(reasons)
    return result


def do_update(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    if not args.yes and not args.force:
        raise UpdateError("实际更新需要显式加 --yes（仅检查请用 --check）")

    quiet = bool(getattr(args, "quiet", False))
    limits = resolve_limits(local)
    deadline = new_deadline(limits, auto=False)
    check_timeout, download_timeout = resolve_timeouts(args, auto=False)
    local_version = str(local.get("version") or read_local_version(install_dir))
    manifest_url = choose_manifest_url(args, local)
    data, final_url = fetch_bytes(manifest_url, check_timeout,
                                  max_bytes=limits["max_manifest_bytes"], deadline=deadline)
    remote, sig_info, key_source, mode = verify_then_parse(data, args, local, strict=True)
    remote_version = str(remote["version"])

    cmp = compare_versions(local_version, remote_version)
    local_kind = local_bundle_kind(local)
    remote_kind = remote_bundle_kind(remote)
    if not needs_update(cmp, local_kind, remote_kind, force=bool(args.force)):
        return {
            "status": "up_to_date",
            "local_version": local_version,
            "remote_version": remote_version,
            "local_bundle": local_kind,
            "remote_bundle": remote_kind,
            "signature": sig_info["status"],
            "signature_policy": mode,
        }

    check_rollback(remote_version, install_dir, local_version,
                   allow_downgrade=bool(getattr(args, "allow_downgrade", False)))
    if sig_info["status"] != "verified":
        print(UNVERIFIED_WARNING % (sig_info.get("reason") or "缺少可信材料"), file=sys.stderr)

    package_url = resolve_reference(final_url, str(remote["package_url"]))
    expected_sha = remote.get("sha256") or ""
    if not expected_sha and not args.allow_no_sha256:
        raise UpdateError(
            "云端 manifest 未提供 sha256。请补上 zip 的 SHA256；如确需跳过，显式加 --allow-no-sha256"
        )

    parent = install_dir.parent
    fd, tmp_name = tempfile.mkstemp(prefix=".dwg-audit-download-", suffix=".zip", dir=str(parent))
    os.close(fd)
    zip_path = Path(tmp_name)
    stage: Optional[Path] = None
    try:
        if not quiet:
            print("下载安装包：%s" % package_url)
        download_to_file(package_url, zip_path, download_timeout,
                         limits["max_package_bytes"], deadline=deadline)

        if expected_sha:
            actual_sha = sha256_file(zip_path)
            if actual_sha != expected_sha:
                raise UpdateError(
                    "SHA256 校验失败：期望 %s，实际 %s" % (expected_sha, actual_sha)
                )
        else:
            actual_sha = sha256_file(zip_path)
            if not quiet:
                print("警告：云端清单未提供 sha256，当前仅记录实际值 %s" % actual_sha)

        summary = validate_zip(zip_path, limits)
        ensure_disk_space(parent, summary["total_uncompressed"]
                          + int(dir_size_mb(str(install_dir)) * 1048576), limits)
        stage, extracted = extract_zip(zip_path, parent, limits, deadline=deadline)

        preserve = (local.get("update") or {}).get("preserve") or PRESERVE_DEFAULT
        result = replace_install_dir(install_dir, extracted, remote_version, preserve)
        record_installed_version(install_dir, remote_version,
                                 signature=sig_info["status"], key_id=sig_info.get("key_id") or "")
        result.update(
            {
                "status": "updated",
                "manifest_url": final_url,
                "package_url": package_url,
                "sha256": actual_sha,
                "changelog_url": remote.get("changelog_url"),
                "bundle_from": local_kind,
                "bundle_to": remote_kind,
                "signature": sig_info["status"],
                "signature_policy": mode,
                "signature_key_id": sig_info.get("key_id") or "",
                "signature_source": key_source,
            }
        )
        # 更新成功后顺手清掉旧版本目录（备份 / 占用残留），避免 skills/ 越堆越大
        if not getattr(args, "no_clean", False):
            keep_n = max(int(getattr(args, "keep_backups", 0) or 0), 0)
            clean = cleanup_old_versions(install_dir, keep=keep_n)
            if keep_n:
                result["backup_retained"] = keep_n
            else:
                result["backup_removed"] = True     # 默认不留备份，result.backup 仅作记录
            result["cleanup"] = clean
            if not quiet:
                if clean.get("removed"):
                    print("已清理 %d 个旧版本目录（释放约 %.1f MB）"
                          % (len(clean["removed"]), clean.get("removed_mb") or 0.0))
                if clean.get("failed"):
                    print("警告：%d 个旧目录删不掉（可能被占用），可手动删：" % len(clean["failed"]))
                    for f in clean["failed"]:
                        print("  - %s" % f["path"])
        return result
    finally:
        zip_path.unlink(missing_ok=True)
        if stage is not None and stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def do_auto_update(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    """自动静默升级（含 5 条安全护栏），永不抛异常，始终返回结构化结果字典。

    护栏顺序：
      1. 环境变量 DWG_AUDIT_NO_AUTO_UPDATE=1 → skipped_disabled（不联网、不改文件）
      2. 本地 manifest.json 中 update.auto_update=false → skipped_disabled（不联网、不改文件）
      3. install_dir 含 .git → skipped_git_repo（保护本地开发仓库，不联网、不改文件）
      4. 云端检查与安全静默升级（清单验签、防版本回退、SHA256、资源上限内的下载与解压、
          备份保留与原子替换、失败回滚、旧目录清理）
      5. 任何异常一律捕获降级 → skipped_error（保持原目录完好、不阻断审图）
    """
    install_dir = Path(install_dir)
    local_cfg: Dict[str, Any] = local if isinstance(local, dict) else {}
    local_version = ""
    try:
        if local_cfg.get("version"):
            local_version = str(local_cfg["version"])
        else:
            local_version = read_local_version(install_dir)
    except Exception:
        local_version = str(local_cfg.get("version") or "")

    try:
        # 护栏 1：环境变量总开关
        if os.environ.get(ENV_NO_AUTO_UPDATE, "").strip() == "1":
            return {
                "status": "skipped_disabled",
                "local_version": local_version,
                "reason": "%s=1" % ENV_NO_AUTO_UPDATE,
            }

        # 护栏 2：本地配置开关（缺省默认 True，仅显式 False 关闭）
        update_cfg = local_cfg.get("update") if isinstance(local_cfg.get("update"), dict) else {}
        if update_cfg.get("auto_update", True) is False:
            return {
                "status": "skipped_disabled",
                "local_version": local_version,
                "reason": "auto_update=false",
            }

        # 护栏 3：开发 .git 仓库自保护
        if (install_dir / ".git").exists():
            return {
                "status": "skipped_git_repo",
                "local_version": local_version,
                "reason": "install_dir contains .git",
            }

        # 护栏 4：安全静默检查与升级（清单验签 → 防回滚 → 字节/时长上限下载 → 受控解压 → 原子替换）
        if not local_version:
            local_version = read_local_version(install_dir)

        limits = resolve_limits(local_cfg)
        deadline = new_deadline(limits, auto=True)
        check_timeout, download_timeout = resolve_timeouts(args, auto=True)
        manifest_url = choose_manifest_url(args, local_cfg)
        data, final_url = fetch_bytes(manifest_url, check_timeout,
                                      max_bytes=limits["max_manifest_bytes"], deadline=deadline)
        remote, sig_info, _key_source, mode = verify_then_parse(data, args, local_cfg, strict=True)
        remote_version = str(remote["version"])

        cmp = compare_versions(local_version, remote_version)
        local_kind = local_bundle_kind(local_cfg)
        remote_kind = remote_bundle_kind(remote)
        if not needs_update(cmp, local_kind, remote_kind):
            return {
                "status": "up_to_date",
                "local_version": local_version,
                "remote_version": remote_version,
                "local_bundle": local_kind,
                "remote_bundle": remote_kind,
                "signature": sig_info["status"],
                "signature_policy": mode,
            }

        # 防版本回退：云端低于本机记录的最高版本一律不覆盖
        check_rollback(remote_version, install_dir, local_version, allow_downgrade=False)
        if sig_info["status"] != "verified":
            print(UNVERIFIED_WARNING % (sig_info.get("reason") or "缺少可信材料"), file=sys.stderr)

        # --auto 模式下强制要求 SHA256，绝不允许跳过校验
        expected_sha = remote.get("sha256") or ""
        if not expected_sha:
            raise UpdateError("云端 manifest 缺少 sha256，--auto 模式拒绝无校验升级")

        package_url = resolve_reference(final_url, str(remote["package_url"]))
        parent = install_dir.parent
        fd, tmp_name = tempfile.mkstemp(prefix=".dwg-audit-download-", suffix=".zip", dir=str(parent))
        os.close(fd)
        zip_path = Path(tmp_name)
        stage: Optional[Path] = None
        try:
            download_to_file(package_url, zip_path, download_timeout,
                             limits["max_package_bytes"], deadline=deadline)

            actual_sha = sha256_file(zip_path)
            if actual_sha != expected_sha:
                raise UpdateError(
                    "SHA256 校验失败：期望 %s，实际 %s" % (expected_sha, actual_sha)
                )

            summary = validate_zip(zip_path, limits)
            ensure_disk_space(parent, summary["total_uncompressed"]
                              + int(dir_size_mb(str(install_dir)) * 1048576), limits)
            stage, extracted = extract_zip(zip_path, parent, limits, deadline=deadline)

            # 防环：云端声明 full 的包内 manifest 必须也是 full；lite 包自我声明 full 会造成升级后仍是 lite。
            # 抛错由护栏 5 静默回滚，原目录保持完好。
            packed_kind = _bundle_kind(read_json(extracted / "manifest.json"))
            if remote_kind == "full" and packed_kind != "full":
                raise UpdateError(
                    "升级包 bundle.kind=%s，与云端清单声明的 full 不一致，拒绝替换" % packed_kind
                )

            preserve = update_cfg.get("preserve") or PRESERVE_DEFAULT
            replaced = replace_install_dir(install_dir, extracted, remote_version, preserve)
            record_installed_version(install_dir, remote_version,
                                     signature=sig_info["status"],
                                     key_id=sig_info.get("key_id") or "")
            result: Dict[str, Any] = {
                "status": "updated",
                "from_version": local_version,
                "to_version": remote_version,
                "preserved": replaced.get("preserved", []),
                "sha256": actual_sha,
                "manifest_url": final_url,
                "package_url": package_url,
                "bundle_from": local_kind,
                "bundle_to": remote_kind,
                "signature": sig_info["status"],
                "signature_policy": mode,
                "signature_key_id": sig_info.get("key_id") or "",
            }
            if remote.get("changelog_url"):
                result["changelog_url"] = remote["changelog_url"]
            if not getattr(args, "no_clean", False):
                keep_n = max(int(getattr(args, "keep_backups", 0) or 0), 0)
                clean = cleanup_old_versions(install_dir, keep=keep_n)
                if keep_n:
                    result["backup_retained"] = keep_n
                else:
                    result["backup_removed"] = True
                result["cleanup"] = clean
            return result
        finally:
            zip_path.unlink(missing_ok=True)
            if stage is not None and stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
    except Exception as exc:
        # 护栏 5：任何失败一律静默降级，不阻断审图；
        # 确认原安装目录完好且未传 --no-clean 时，best-effort 清理回滚遗留的 .bak-/.old-/.failed- 残骸
        try:
            if (
                not getattr(args, "no_clean", False)
                and install_dir.is_dir()
                and (install_dir / "SKILL.md").is_file()
            ):
                cleanup_old_versions(install_dir, keep=0)
        except Exception:
            pass
        return {
            "status": "skipped_error",
            "local_version": local_version,
            "error": str(exc),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="dwg-audit 云端更新器")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只检查云端是否有新版本")
    mode.add_argument("--update", action="store_true", help="执行更新")
    mode.add_argument("--auto", action="store_true",
                      help="自动静默检查并在有新版时安全升级（失败降级，始终返回 0）")
    mode.add_argument("--clean-only", action="store_true",
                      help="只清理旧版本遗留目录（.bak-/.old-/.failed-），不联网、不改版本")
    parser.add_argument("--install-dir", default=str(default_install_dir()), help="skill 安装目录")
    parser.add_argument("--manifest-url", help="覆盖云端 manifest 地址")
    parser.add_argument("--timeout", type=int, default=None,
                        help="网络超时秒数（常规模式默认 30；--auto 模式默认检查 10s / 下载 120s）")
    parser.add_argument("--quiet", action="store_true",
                        help="静默模式：仅输出单段 JSON，不打印进度或清理日志（--auto 默认开启）")
    parser.add_argument("--force", action="store_true", help="忽略版本大小，强制重装")
    parser.add_argument("--yes", action="store_true", help="确认执行实际更新")
    parser.add_argument("--keep-backups", type=int, default=0, metavar="N",
                        help="更新后保留最近 N 个旧版本目录（默认 0 = 全部清理）")
    parser.add_argument("--no-clean", action="store_true",
                        help="更新后不清理旧版本目录（排查问题时用）")
    parser.add_argument(
        "--allow-no-sha256",
        action="store_true",
        help="云端清单未提供 sha256 时仍继续（不推荐）",
    )
    parser.add_argument(
        "--pubkey",
        metavar="FILE",
        help="可信公钥文件（hex/base64/密钥 JSON），优先于环境变量 %s 与 manifest.json 的 update.public_key" % ENV_PUBKEY,
    )
    parser.add_argument(
        "--allow-unverified",
        action="store_true",
        help="显式允许在未验签的情况下更新（会输出警告；结果标注 signature=unverified，不会标成 verified）",
    )
    parser.add_argument(
        "--allow-downgrade",
        action="store_true",
        help="显式允许安装低于本机记录最高版本的云端版本（防回滚默认拒绝）",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    auto_mode = bool(getattr(args, "auto", False))
    quiet = auto_mode or bool(getattr(args, "quiet", False))
    if auto_mode:
        local_version = ""
        try:
            install_dir = Path(args.install_dir).expanduser().resolve()
            if not install_dir.is_dir():
                raise UpdateError("安装目录不存在：%s" % install_dir)
            local = read_json(local_manifest_path(install_dir))
            try:
                local_version = str(local.get("version") or read_local_version(install_dir))
                local["version"] = local_version
            except Exception:
                local_version = str(local.get("version") or "")
            result = do_auto_update(args, install_dir, local)
        except KeyboardInterrupt:
            print("已取消", file=sys.stderr)
            return 130
        except Exception as exc:
            result = {
                "status": "skipped_error",
                "local_version": local_version,
                "error": str(exc),
            }
        print(json.dumps(result, ensure_ascii=False))
        return 0

    try:
        install_dir = Path(args.install_dir).expanduser().resolve()
        if not install_dir.is_dir():
            raise UpdateError("安装目录不存在：%s" % install_dir)
        local = read_json(local_manifest_path(install_dir))
        local_version = str(local.get("version") or read_local_version(install_dir))
        local["version"] = local_version

        if getattr(args, "clean_only", False):
            clean = cleanup_old_versions(install_dir,
                                         keep=max(int(args.keep_backups or 0), 0))
            payload = {"status": "cleaned", "install_dir": str(install_dir), "cleanup": clean}
            print(json.dumps(payload, ensure_ascii=False, indent=None if quiet else 2))
            return 0

        if not args.check and not args.update:
            print("本地版本：%s" % local_version)
            print("检查更新：python tools/update_skill.py --check")
            print("执行更新：python tools/update_skill.py --update --yes")
            print("自动更新：python tools/update_skill.py --auto")
            print("清理旧版本：python tools/update_skill.py --clean-only")
            return 0

        result = do_check(args, install_dir, local) if args.check else do_update(args, install_dir, local)
        print(json.dumps(result, ensure_ascii=False, indent=None if quiet else 2))
        return 0
    except UpdateError as exc:
        print("更新失败：%s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
