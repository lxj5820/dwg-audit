#!/usr/bin/env python3
"""dwg-audit 云端更新器。

用法：
  python tools/update_skill.py --check
  python tools/update_skill.py --update --yes

环境变量 DWG_AUDIT_MANIFEST_URL 可覆盖本地 manifest.json 中的云端清单地址。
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


def fetch_bytes(url: str, timeout: int) -> Tuple[bytes, str]:
    url = normalize_url(url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        if PLACEHOLDER_HOST in url:
            raise UpdateError("manifest_url 仍是占位地址，请先替换成真实 HTTPS 地址")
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
                if getattr(info, "is_symlink", lambda: False)():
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

    kept = preserve_files(install_dir, extracted, preserve)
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


def choose_manifest_url(args: argparse.Namespace, local: Dict[str, Any]) -> str:
    explicit = args.manifest_url or os.environ.get("DWG_AUDIT_MANIFEST_URL")
    if explicit:
        return explicit.strip()
    configured = (local.get("update") or {}).get("manifest_url")
    if not configured:
        raise UpdateError(
            "未配置云端清单地址。请在 manifest.json 的 update.manifest_url 写入真实地址，"
            "或用 --manifest-url / DWG_AUDIT_MANIFEST_URL 指定"
        )
    if PLACEHOLDER_HOST in configured:
        raise UpdateError(
            "manifest.json 中的 update.manifest_url 仍是占位地址，请先替换为真实 HTTPS 地址"
        )
    return configured


def do_check(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    local_version = str(local.get("version") or read_local_version(install_dir))
    manifest_url = choose_manifest_url(args, local)
    data, final_url = fetch_bytes(manifest_url, args.timeout)
    remote = parse_remote_manifest(data)
    remote_version = str(remote["version"])
    cmp = compare_versions(local_version, remote_version)
    result = {
        "status": "ok",
        "name": SKILL_NAME,
        "install_dir": str(install_dir),
        "local_version": local_version,
        "remote_version": remote_version,
        "manifest_url": final_url,
        "available": cmp < 0,
        "up_to_date": cmp >= 0,
        "updated": remote.get("updated"),
        "changelog_url": remote.get("changelog_url"),
    }
    return result


def do_update(args: argparse.Namespace, install_dir: Path, local: Dict[str, Any]) -> Dict[str, Any]:
    if not args.yes and not args.force:
        raise UpdateError("实际更新需要显式加 --yes（仅检查请用 --check）")

    local_version = str(local.get("version") or read_local_version(install_dir))
    manifest_url = choose_manifest_url(args, local)
    data, final_url = fetch_bytes(manifest_url, args.timeout)
    remote = parse_remote_manifest(data)
    remote_version = str(remote["version"])

    cmp = compare_versions(local_version, remote_version)
    if cmp >= 0 and not args.force:
        return {
            "status": "up_to_date",
            "local_version": local_version,
            "remote_version": remote_version,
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
        print("下载安装包：%s" % package_url)
        payload, _ = fetch_bytes(package_url, args.timeout)
        zip_path.write_bytes(payload)

        if expected_sha:
            actual_sha = sha256_file(zip_path)
            if actual_sha != expected_sha:
                raise UpdateError(
                    "SHA256 校验失败：期望 %s，实际 %s" % (expected_sha, actual_sha)
                )
        else:
            actual_sha = sha256_file(zip_path)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="dwg-audit 云端更新器")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只检查云端是否有新版本")
    mode.add_argument("--update", action="store_true", help="执行更新")
    mode.add_argument("--clean-only", action="store_true",
                      help="只清理旧版本遗留目录（.bak-/.old-/.failed-），不联网、不改版本")
    parser.add_argument("--install-dir", default=str(default_install_dir()), help="skill 安装目录")
    parser.add_argument("--manifest-url", help="覆盖云端 manifest 地址")
    parser.add_argument("--timeout", type=int, default=30, help="网络超时秒数")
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
            print(json.dumps({"status": "cleaned", "install_dir": str(install_dir),
                              "cleanup": clean}, ensure_ascii=False, indent=2))
            return 0

        if not args.check and not args.update:
            print("本地版本：%s" % local_version)
            print("检查更新：python tools/update_skill.py --check")
            print("执行更新：python tools/update_skill.py --update --yes")
            print("清理旧版本：python tools/update_skill.py --clean-only")
            return 0

        result = do_check(args, install_dir, local) if args.check else do_update(args, install_dir, local)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except UpdateError as exc:
        print("更新失败：%s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
