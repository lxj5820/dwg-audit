# -*- coding: utf-8 -*-
"""把 vendor 大文件推到云端，并把下载直链回写进 vendor/vendor.json。

三种推送方式：
  1) WebDAV（绿联 NAS / 群晖 / Nextcloud / 坚果云 都支持）
       export DWG_AUDIT_WEBDAV_URL="https://nas.local:5006/dwg-audit"
       export DWG_AUDIT_WEBDAV_USER="your-account"
       export DWG_AUDIT_WEBDAV_PASS="your-password"
       python tools/publish_vendor.py --webdav

  2) 本地目录（配合同步盘 / 对象存储客户端 / 手动上传）
       python tools/publish_vendor.py --to-dir D:/sync/dwg-audit

  3) 只回写直链（已经用别的方式传好了）
       python tools/publish_vendor.py --set-url "https://cdn.example.com/cadcraft-cli.exe"

HTTPS 证书策略：默认用系统证书校验（含主机名校验）；自签 NAS 用
--cacert <pem> 追加可信证书；只有受控调试环境才用 --insecure（会打印警告）。

推送成功后会把直链写进清单的 urls[]，技能首次调用时自动下载。
"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import shutil
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
VENDOR = os.path.join(SKILL_ROOT, "vendor")
MANIFEST_PATH = os.path.join(VENDOR, "vendor.json")
CHUNK = 1024 * 512


class PublishError(Exception):
    pass


def load_manifest():
    with open(MANIFEST_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def save_manifest(data):
    tmp = MANIFEST_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, MANIFEST_PATH)


def local_of(entry):
    return os.path.join(VENDOR, *entry["path"].replace("\\", "/").split("/"))


# ── WebDAV ──────────────────────────────────────────────────

def ssl_context(cacert=None, insecure=False):
    """HTTPS 证书策略：默认按系统证书校验（含主机名校验）。

    · --cacert <pem>：在系统证书之外追加指定的可信证书（自签 NAS 用）。
    · --insecure：显式关闭校验，仅限内网调试；会打印警告。
    """
    import ssl

    if insecure:
        print("警告：--insecure 已关闭 HTTPS 证书校验，Basic 凭据可能被中间人截获，"
              "仅限受控调试环境使用", file=sys.stderr)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ctx = ssl.create_default_context()          # 系统 CA + 主机名校验
    if cacert:
        path = os.path.expanduser(cacert)
        if not os.path.isfile(path):
            raise PublishError("--cacert 文件不存在：%s" % path)
        try:
            ctx.load_verify_locations(path)
        except (OSError, ssl.SSLError, ValueError) as exc:
            raise PublishError("--cacert 无法加载证书 %s：%s" % (path, exc)) from exc
    return ctx


def _conn_for(base, cacert=None, insecure=False):
    u = urllib.parse.urlparse(base)
    if u.scheme not in ("http", "https"):
        raise PublishError("WebDAV 地址必须是 http/https：%s" % base)
    if u.scheme == "https":
        ctx = ssl_context(cacert, insecure)
        return http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=120,
                                           context=ctx), u
    print("[warn] WebDAV 地址是明文 http，Basic 凭据会在网络上明文传输，建议改用 https",
          file=sys.stderr)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=120), u


def _auth_header(user, pwd):
    raw = ("%s:%s" % (user, pwd)).encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _request(conn, method, path, headers=None, body=None):
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    return resp.status, data


def webdav_upload(base, remote_dir, entry, user, pwd, public_base=None,
                  cacert=None, insecure=False):
    local = local_of(entry)
    if not os.path.isfile(local):
        raise PublishError("本地缺文件，先跑 fetch_vendor.py：%s" % local)

    conn, u = _conn_for(base, cacert=cacert, insecure=insecure)
    auth = {"Authorization": _auth_header(user, pwd)}
    base_path = u.path.rstrip("/")
    dirs = [d for d in (remote_dir or "").strip("/").split("/") if d]
    name = os.path.basename(entry["path"])

    # 逐层建目录，405/301 表示已存在
    cur = base_path
    for d in dirs:
        cur += "/" + urllib.parse.quote(d)
        status, _ = _request(conn, "MKCOL", cur, auth)
        if status not in (201, 405, 301, 302, 200):
            raise PublishError("建目录失败 %s -> HTTP %s" % (cur, status))

    target = cur + "/" + urllib.parse.quote(name)
    size = os.path.getsize(local)
    headers = dict(auth)
    headers["Content-Type"] = "application/octet-stream"
    headers["Content-Length"] = str(size)

    # 流式 PUT，避免 50MB 全进内存
    conn.putrequest("PUT", target)
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.endheaders()
    sent = 0
    with open(local, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            conn.send(block)
            sent += len(block)
            pct = sent * 100.0 / size
            sys.stderr.write("\r  上传 %5.1f%%  %.1fMB / %.1fMB" % (pct, sent / 1048576.0, size / 1048576.0))
            sys.stderr.flush()
    sys.stderr.write("\n")
    resp = conn.getresponse()
    resp.read()
    if resp.status not in (200, 201, 204):
        raise PublishError("上传失败 HTTP %s" % resp.status)
    conn.close()

    if public_base:
        url = public_base.rstrip("/") + "/" + "/".join(dirs + [name])
    else:
        url = base.rstrip("/") + "/" + "/".join(dirs + [name])
    return url


# ── 本地目录 ────────────────────────────────────────────────

def copy_to_dir(out_dir, entry):
    local = local_of(entry)
    if not os.path.isfile(local):
        raise PublishError("本地缺文件：%s" % local)
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, os.path.basename(entry["path"]))
    shutil.copy2(local, dest)
    print("[copy] %s -> %s" % (local, dest))
    return dest


# ── 清单回写 ────────────────────────────────────────────────

def add_url(entry, url, replace=False):
    urls = [] if replace else list(entry.get("urls") or [])
    if url not in urls:
        urls.insert(0, url)          # 新地址放最前，下载器优先试
    entry["urls"] = urls


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 vendor 大文件推到云端并回写直链")
    ap.add_argument("--webdav", action="store_true", help="推送到 WebDAV（读 DWG_AUDIT_WEBDAV_* 环境变量）")
    ap.add_argument("--remote-dir", default="", help="WebDAV 下的子目录，如 cadcraft")
    ap.add_argument("--public-base", help="对外可访问的基地址（NAS 内网地址不能给别的机器用时填）")
    ap.add_argument("--to-dir", metavar="DIR", help="复制到本地目录")
    ap.add_argument("--set-url", metavar="URL", help="只回写下载直链，不上传")
    ap.add_argument("--replace", action="store_true", help="清掉旧 urls 只留新地址")
    ap.add_argument("--only", help="只处理某个 path")
    ap.add_argument("--cacert", metavar="PEM",
                    default=os.environ.get("DWG_AUDIT_WEBDAV_CACERT"),
                    help="HTTPS 追加的可信证书 PEM（默认读环境变量 DWG_AUDIT_WEBDAV_CACERT）；"
                         "不传则只用系统证书校验")
    ap.add_argument("--insecure", action="store_true",
                    help="关闭 HTTPS 证书校验（仅限内网调试，会打印警告）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    manifest = load_manifest()
    entries = [e for e in manifest["files"] if not args.only or e["path"] == args.only]
    if not entries:
        print("[x] 清单里没有 %s" % args.only, file=sys.stderr)
        return 2

    if args.set_url:
        for entry in entries:
            add_url(entry, args.set_url, replace=args.replace)
            print("[url] %-34s %s" % (entry["path"], args.set_url))
        if not args.dry_run:
            save_manifest(manifest)
        return 0

    if args.to_dir:
        for entry in entries:
            copy_to_dir(args.to_dir, entry)
        print("\n传到云端后，用 --set-url 把直链写回清单：")
        print("  python tools/publish_vendor.py --set-url \"https://你的域名/cadcraft-cli.exe\"")
        return 0

    if not args.webdav:
        ap.print_help()
        return 2

    base = os.environ.get("DWG_AUDIT_WEBDAV_URL")
    user = os.environ.get("DWG_AUDIT_WEBDAV_USER")
    pwd = os.environ.get("DWG_AUDIT_WEBDAV_PASS")
    missing = [k for k, v in (("DWG_AUDIT_WEBDAV_URL", base),
                              ("DWG_AUDIT_WEBDAV_USER", user),
                              ("DWG_AUDIT_WEBDAV_PASS", pwd)) if not v]
    if missing:
        print("[x] 缺少环境变量：%s" % ", ".join(missing), file=sys.stderr)
        return 2

    rc = 0
    for entry in entries:
        try:
            url = webdav_upload(base, args.remote_dir, entry, user, pwd, args.public_base,
                                cacert=args.cacert, insecure=args.insecure)
        except (PublishError, OSError) as exc:
            print("[x] %s：%s" % (entry["path"], exc), file=sys.stderr)
            rc = 1
            continue
        print("[ok] %-34s %s" % (entry["path"], url))
        add_url(entry, url, replace=args.replace)
    if rc == 0 and not args.dry_run:
        save_manifest(manifest)
        print("\n直链已写入 vendor/vendor.json，技能首次调用会自动下载。")
    return rc


if __name__ == "__main__":
    sys.exit(main())
