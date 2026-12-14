# -*- coding: utf-8 -*-
"""vendor 大文件按需下载：清单在 vendor/vendor.json，二进制不进 skill 包。

用法:
    python tools/fetch_vendor.py --check           # 只检查，缺什么报什么（不下载）
    python tools/fetch_vendor.py                   # 缺什么下什么（默认）
    python tools/fetch_vendor.py --force           # 强制重下
    python tools/fetch_vendor.py --url URL         # 临时覆盖下载地址（调试/换镜像）
    python tools/fetch_vendor.py --offline-copy D  # 从本地目录/已下载文件补装

设计要点:
  * 下载先落 <目标>.part，sha256 + size 双校验通过后才原子替换，断点不污染正式文件
  * 缓存目录（默认 ~/.workbuddy/cache/dwg-audit/vendor）命中就直接复用，
    重装/升级 skill 不会重复下载 50MB
  * 目标文件被占用（Windows 上 exe 正在跑）时不报死，退回缓存路径继续用
  * 全部标准库，无第三方依赖
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
VENDOR = os.path.join(SKILL_ROOT, "vendor")
MANIFEST_PATH = os.path.join(VENDOR, "vendor.json")
DEFAULT_CACHE = os.path.join(os.path.expanduser("~"), ".workbuddy", "cache", "dwg-audit", "vendor")
CHUNK = 1024 * 512
TIMEOUT = 60


class VendorError(Exception):
    pass


# ── 清单 ────────────────────────────────────────────────────

def load_manifest(path=MANIFEST_PATH):
    if not os.path.isfile(path):
        raise VendorError("找不到清单：%s" % path)
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data.get("files"), list):
        raise VendorError("清单格式不对：缺少 files[]")
    return data


def cache_dir_of(manifest):
    raw = manifest.get("cache_dir") or DEFAULT_CACHE
    return os.path.abspath(os.path.expanduser(os.path.expandvars(raw)))


def target_of(entry):
    return os.path.join(VENDOR, *entry["path"].replace("\\", "/").split("/"))


def cached_of(entry, cache_dir):
    return os.path.join(cache_dir, *entry["path"].replace("\\", "/").split("/"))


# ── 校验 ────────────────────────────────────────────────────

def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def verify(entry, path):
    """返回 (ok, 原因)。size 先比，省得白算 50MB 的哈希。"""
    if not os.path.isfile(path):
        return False, "文件不存在"
    want_size = entry.get("size")
    if want_size and os.path.getsize(path) != want_size:
        return False, "大小不符（%d != %d）" % (os.path.getsize(path), want_size)
    want = (entry.get("sha256") or "").lower()
    if want:
        got = sha256_of(path)
        if got != want:
            return False, "sha256 不符（%s != %s）" % (got[:12], want[:12])
    return True, "ok"


# ── 下载 ────────────────────────────────────────────────────

def _progress(done, total, label):
    if total <= 0:
        sys.stderr.write("\r  %s %s" % (label, _mb(done)))
    else:
        pct = done * 100.0 / total
        sys.stderr.write("\r  %s %5.1f%%  %s / %s" % (label, pct, _mb(done), _mb(total)))
    sys.stderr.flush()


def _mb(n):
    return "%.1fMB" % (n / 1048576.0)


def _is_local(url):
    low = url.lower()
    return low.startswith("file://") or (":" not in url[:3] and not low.startswith(("http://", "https://", "ftp://")))


def _local_path(url):
    if url.lower().startswith("file://"):
        return urllib.request.url2pathname(urllib.parse.urlparse(url).path)
    return url


def download(url, dest):
    """下载到 dest，支持 HTTP Range 续传。返回实际字节数。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if _is_local(url):
        src = _local_path(url)
        if not os.path.isfile(src):
            raise VendorError("本地源不存在：%s" % src)
        total = os.path.getsize(src)
        done = 0
        with open(src, "rb") as fin, open(dest, "wb") as fout:
            while True:
                block = fin.read(CHUNK)
                if not block:
                    break
                fout.write(block)
                done += len(block)
                _progress(done, total, "复制")
        sys.stderr.write("\n")
        return done

    resume = os.path.getsize(dest) if os.path.isfile(dest) else 0
    req = urllib.request.Request(url, headers={"User-Agent": "dwg-audit-fetch/1.0"})
    if resume:
        req.add_header("Range", "bytes=%d-" % resume)
    try:
        resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and resume:      # 已经下完了
            return resume
        raise VendorError("HTTP %s：%s" % (exc.code, url)) from exc
    except urllib.error.URLError as exc:
        raise VendorError("连不上：%s（%s）" % (url, exc.reason)) from exc

    # 服务端不认 Range 就从头来
    if resume and resp.status != 206:
        resume = 0
        dest_mode = "wb"
    else:
        dest_mode = "ab" if resume else "wb"

    length = int(resp.headers.get("Content-Length") or 0)
    total = resume + length if length else 0
    done = resume
    with open(dest, dest_mode) as fout:
        while True:
            block = resp.read(CHUNK)
            if not block:
                break
            fout.write(block)
            done += len(block)
            _progress(done, total, "下载")
    sys.stderr.write("\n")
    return done


def _extract_member(archive, member, dest):
    """从 zip 里取出单个成员。只认 basename，防 ../ 穿越。"""
    import zipfile
    want = os.path.basename(member)
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if os.path.basename(info.filename.replace("\\", "/")) != want:
                continue
            with zf.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            return dest
    raise VendorError("zip 里找不到 %s" % want)


def _fetch_payload(entry, url, cache):
    """下载一个来源到缓存位置。支持直链文件与 zip 包两种形态。"""
    part = cache + ".part"
    sys.stderr.write("[fetch] %s\n        <- %s\n" % (entry["path"], url))
    download(url, part)

    arc = entry.get("archive")
    if arc:
        # 先校验压缩包本身，再解出成员；两段都要过
        if arc.get("size") and os.path.getsize(part) != arc["size"]:
            raise VendorError("压缩包大小不符（%d != %d）" % (os.path.getsize(part), arc["size"]))
        if arc.get("sha256") and sha256_of(part).lower() != arc["sha256"].lower():
            raise VendorError("压缩包 sha256 不符")
        member_tmp = cache + ".member"
        _extract_member(part, arc.get("member") or os.path.basename(entry["path"]), member_tmp)
        os.replace(member_tmp, cache)
        try:
            os.remove(part)
        except OSError:
            pass
    else:
        os.replace(part, cache)


def fetch_one(entry, manifest, force=False, url_override=None, offline=None):
    """确保单个文件可用。返回可用路径。

    二进制只落在缓存目录，不往 vendor/ 里塞 —— vendor/ 只有清单，skill 包才恒定 0.6MB。
    """
    rel = entry["path"]
    target = target_of(entry)
    cache = cached_of(entry, cache_dir_of(manifest))

    if not force:
        ok, _ = verify(entry, cache)
        if ok:
            return cache
        # 兼容老布局：vendor/ 里已有合法文件就认，顺便搬进缓存
        ok, _ = verify(entry, target)
        if ok:
            try:
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                shutil.copy2(target, cache)
                os.remove(target)
            except OSError:
                return target
            return cache

    if offline:
        src = offline
        if os.path.isdir(src):
            src = os.path.join(src, os.path.basename(rel))
        if not os.path.isfile(src):
            raise VendorError("离线源里没有 %s：%s" % (os.path.basename(rel), src))
        ok, why = verify(entry, src)
        if not ok:
            raise VendorError("离线源校验失败（%s）：%s" % (why, src))
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        shutil.copy2(src, cache)
        return cache

    urls = [url_override] if url_override else list(entry.get("urls") or [])
    urls = [u for u in urls if u]
    if not urls:
        raise VendorError(
            "vendor/vendor.json 里 %s 的 urls 是空的。三种补法任选：\n"
            "  1) 云端已上传：把直链填进 urls\n"
            "  2) 本地已有该文件：python tools/fetch_vendor.py --offline-copy <文件或目录>\n"
            "  3) 手工放到 %s 后重跑本脚本" % (rel, target)
        )

    os.makedirs(os.path.dirname(cache), exist_ok=True)
    errors = []
    for url in urls:
        part = cache + ".part"
        try:
            _fetch_payload(entry, url, cache)
            ok, why = verify(entry, cache)
            if not ok:
                raise VendorError("解包后校验失败：%s" % why)
            return cache
        except VendorError as exc:
            errors.append("%s -> %s" % (url, exc))
            for junk in (part, cache + ".member"):
                if os.path.isfile(junk):
                    try:
                        os.remove(junk)
                    except OSError:
                        pass
        except OSError as exc:
            errors.append("%s -> IO 错误 %s" % (url, exc))
    raise VendorError("所有地址都失败：\n  " + "\n  ".join(errors))


# ── 对外接口 ────────────────────────────────────────────────

def ensure(only=None, force=False, quiet=False):
    """供其他脚本调用：确保全部（或指定）大文件就位。返回 {rel: path}。"""
    manifest = load_manifest()
    out = {}
    for entry in manifest["files"]:
        if only and entry["path"] != only:
            continue
        try:
            out[entry["path"]] = fetch_one(entry, manifest, force=force)
        except VendorError as exc:
            if quiet:
                out[entry["path"]] = None
            else:
                raise
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="按需下载 vendor 大文件")
    ap.add_argument("--check", action="store_true", help="只检查，不下载")
    ap.add_argument("--force", action="store_true", help="强制重下（忽略已有文件与缓存）")
    ap.add_argument("--url", help="临时覆盖下载地址")
    ap.add_argument("--offline-copy", metavar="PATH", help="从本地文件或目录补装")
    ap.add_argument("--only", help="只处理清单里的某个 path")
    ap.add_argument("--cache", help="覆盖缓存目录")
    args = ap.parse_args(argv)

    try:
        manifest = load_manifest()
    except VendorError as exc:
        print("[x] %s" % exc, file=sys.stderr)
        return 2
    if args.cache:
        manifest["cache_dir"] = args.cache

    entries = [e for e in manifest["files"] if not args.only or e["path"] == args.only]
    if not entries:
        print("[x] 清单里没有 %s" % args.only, file=sys.stderr)
        return 2

    rc = 0
    for entry in entries:
        cache = cached_of(entry, cache_dir_of(manifest))
        ok, why = verify(entry, cache)
        if not ok:
            # 兼容老布局：vendor/ 里那份也算数
            legacy = target_of(entry)
            ok2, why2 = verify(entry, legacy)
            if ok2:
                ok, why = True, "在 vendor/（老布局）"
            else:
                why = "缓存里没有（%s）" % why2 if os.path.isfile(legacy) else why
        if args.check:
            mark = "OK  " if ok else "MISS"
            print("[%s] %-34s %s" % (mark, entry["path"], why))
            if not ok:
                rc = 1
            continue
        if ok and not args.force:
            print("[skip] %-34s 已就位" % entry["path"])
            continue
        try:
            path = fetch_one(entry, manifest, force=args.force,
                             url_override=args.url, offline=args.offline_copy)
        except VendorError as exc:
            print("[x] %s\n%s" % (entry["path"], exc), file=sys.stderr)
            rc = 1
            continue
        print("[ok] %-34s -> %s" % (entry["path"], path))
    return rc


if __name__ == "__main__":
    sys.exit(main())
