#!/usr/bin/env python3
"""dwg-audit 云端更新器。

用法：
  python tools/update_skill.py --check
  python tools/update_skill.py --update --yes
  python tools/update_skill.py --auto

环境变量 DWG_AUDIT_MANIFEST_URL 可覆盖本地 manifest.json 中的云端清单地址。
环境变量 DWG_AUDIT_NO_AUTO_UPDATE=1 可彻底关闭 --auto 自动更新。
也可显式传 --manifest-url（支持 http/https/file:// 或本地路径，便于离线演练）。

云端 manifest.json 约定：
{
  "name": "dwg-audit",
  "version": "1.2.1",
  "updated": "2026-11-19",
  "package_url": "https://example.com/dwg-audit/dwg-audit-1.2.1.zip",
  "sha256": "<zip 的 SHA256>",
  "changelog_url": "https://example.com/dwg-audit/CHANGELOG.md"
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
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SKILL_NAME = "dwg-audit"
ROOT_PREFIX = SKILL_NAME + "/"
VERSION_RE = re.compile(r"(?im)^version:\s*[\"']?v?([0-9]+(?:\.[0-9]+)*)[\"']?\s*$")
PRESERVE_DEFAULT: List[str] = ["_user_meta.json"]
PLACEHOLDER_HOST = "example.com"
DEFAULT_TIMEOUT = 30
AUTO_CHECK_TIMEOUT = 10
AUTO_DOWNLOAD_TIMEOUT = 120
ENV_NO_AUTO_UPDATE = "DWG_AUDIT_NO_AUTO_UPDATE"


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


def fetch_bytes(url: str, timeout: int) -> Tuple[bytes, str]:
    url = normalize_url(url)
    if is_placeholder_url(url):
        raise UpdateError("下载地址仍是占位地址（%s），请先替换成真实 HTTPS 地址" % url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        raise UpdateError("不支持的 URL 协议：%s" % (parsed.scheme or "空"))
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "dwg-audit-updater/1.2"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), resp.geturl()
    except Exception as exc:
        raise UpdateError("下载失败：%s（%s）" % (url, exc)) from exc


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


def parse_remote_manifest(data: bytes) -> Dict[str, Any]:
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("云端 manifest 不是合法 UTF-8 JSON：%s" % exc) from exc
    if not isinstance(obj, dict):
        raise UpdateError("云端 manifest 顶层必须是对象")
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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_member_name(name: str) -> str:
    return name.replace("\\", "/")


def validate_zip(zip_path: Path) -> None:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if not infos:
                raise UpdateError("安装包为空：%s" % zip_path)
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
    except zipfile.BadZipFile as exc:
        raise UpdateError("安装包不是合法 zip：%s" % exc) from exc


def extract_zip(zip_path: Path, parent: Path) -> Tuple[Path, Path]:
    stage = Path(tempfile.mkdtemp(prefix=".dwg-audit-stage-", dir=str(parent)))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            wrapped = any(safe_member_name(i.filename).startswith(ROOT_PREFIX)
                          for i in zf.infolist() if not i.is_dir())
            if wrapped:
                zf.extractall(str(stage))
            else:
                dest = stage / SKILL_NAME
                dest.mkdir(parents=True, exist_ok=True)
                zf.extractall(str(dest))
        extracted = stage / SKILL_NAME
        if not extracted.is_dir():
            raise UpdateError("解压后未找到目录：%s" % extracted)
        return stage, extracted
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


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


def do_check(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    local_version = str(local.get("version") or read_local_version(install_dir))
    manifest_url = choose_manifest_url(args, local)
    check_timeout, _ = resolve_timeouts(args, auto=False)
    data, final_url = fetch_bytes(manifest_url, check_timeout)
    remote = parse_remote_manifest(data)
    remote_version = str(remote["version"])
    cmp = compare_versions(local_version, remote_version)
    local_kind = local_bundle_kind(local)
    remote_kind = remote_bundle_kind(remote)
    available = needs_update(cmp, local_kind, remote_kind)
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
    }
    return result


def do_update(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    if not args.yes and not args.force:
        raise UpdateError("实际更新需要显式加 --yes（仅检查请用 --check）")

    quiet = bool(getattr(args, "quiet", False))
    check_timeout, download_timeout = resolve_timeouts(args, auto=False)
    local_version = str(local.get("version") or read_local_version(install_dir))
    manifest_url = choose_manifest_url(args, local)
    data, final_url = fetch_bytes(manifest_url, check_timeout)
    remote = parse_remote_manifest(data)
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
        }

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
        payload, _ = fetch_bytes(package_url, download_timeout)
        zip_path.write_bytes(payload)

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

        validate_zip(zip_path)
        stage, extracted = extract_zip(zip_path, parent)

        preserve = (local.get("update") or {}).get("preserve") or PRESERVE_DEFAULT
        result = replace_install_dir(install_dir, extracted, remote_version, preserve)
        result.update(
            {
                "status": "updated",
                "manifest_url": final_url,
                "package_url": package_url,
                "sha256": actual_sha,
                "changelog_url": remote.get("changelog_url"),
                "bundle_from": local_kind,
                "bundle_to": remote_kind,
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
      4. 云端检查与安全静默升级（强制 SHA256、validate_zip、备份保留与原子替换、回滚、旧目录清理）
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

        # 护栏 4：安全静默检查与升级
        if not local_version:
            local_version = read_local_version(install_dir)

        check_timeout, download_timeout = resolve_timeouts(args, auto=True)
        manifest_url = choose_manifest_url(args, local_cfg)
        data, final_url = fetch_bytes(manifest_url, check_timeout)
        remote = parse_remote_manifest(data)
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
            }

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
            payload, _ = fetch_bytes(package_url, download_timeout)
            zip_path.write_bytes(payload)

            actual_sha = sha256_file(zip_path)
            if actual_sha != expected_sha:
                raise UpdateError(
                    "SHA256 校验失败：期望 %s，实际 %s" % (expected_sha, actual_sha)
                )

            validate_zip(zip_path)
            stage, extracted = extract_zip(zip_path, parent)

            # 防环：云端声明 full 的包内 manifest 必须也是 full；lite 包自我声明 full 会造成升级后仍是 lite。
            # 抛错由护栏 5 静默回滚，原目录保持完好。
            packed_kind = _bundle_kind(read_json(extracted / "manifest.json"))
            if remote_kind == "full" and packed_kind != "full":
                raise UpdateError(
                    "升级包 bundle.kind=%s，与云端清单声明的 full 不一致，拒绝替换" % packed_kind
                )

            preserve = update_cfg.get("preserve") or PRESERVE_DEFAULT
            replaced = replace_install_dir(install_dir, extracted, remote_version, preserve)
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
