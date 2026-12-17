#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 dwg-audit 发到 GitHub Releases，并回写 release/manifest.json 供技能端自动更新。

用法:
    python tools/publish_release.py --zip dist/dwg-audit-2.3.12.zip
    python tools/publish_release.py --zip dist/dwg-audit-2.3.12.zip --dry-run
    python tools/publish_release.py --zip dist/dwg-audit-2.3.12.zip --repo lxj5820/dwg-audit
    python tools/publish_release.py --manifest-only           # 只刷新清单，不碰 Release

凭据查找顺序（都不落盘、不进日志）:
    1. --token-file <路径>
    2. 环境变量 GITHUB_TOKEN / GH_TOKEN
    3. ~/.workbuddy/github_token_dwg-audit.txt（一行纯 token）

需要的权限: fine-grained PAT，Repository access 只选本仓库，Permissions → Contents: Read and write。
全流程只用标准库，不引入第三方依赖。

做的事:
    · 从 SKILL.md 读版本号 → tag 默认 v{version}
    · 建 Release（已存在则复用，不覆盖）
    · 上传 zip 附件（同名附件已存在时默认跳过，--force 先删后传）
    · 算 zip 的 sha256 → 回写 release/manifest.json（package_url / sha256 / changelog_url）
    · 提供 --sign-key / 环境变量 DWG_AUDIT_SIGN_KEY 时给清单加 Ed25519 签名（signature 字段），
      同时应把 update.public_key 一并打进技能包，客户端才能固定公钥自动验签
    · HTTPS 默认按系统证书校验；--cacert 可追加指定的可信证书（自签内网源）
    · 打印技能端 update.manifest_url 应该填的地址
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    import manifest_crypto as mc
except ImportError:                       # 作为模块被别处导入时兜底
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import manifest_crypto as mc

DEFAULT_REPO = "lxj5820/dwg-audit"
MANIFEST_PATH = "release/manifest.json"
DEFAULT_TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".workbuddy",
                                  "github_token_dwg-audit.txt")
UA = "dwg-audit-publish/1.0"
SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PublishError(Exception):
    pass


# ---------------------------------------------------------------- 凭据
def load_token(args):
    if args.token_file:
        path = os.path.expanduser(args.token_file)
        if not os.path.isfile(path):
            raise PublishError("token 文件不存在：%s" % path)
        tok = open(path, encoding="utf-8").read().strip()
        if tok:
            return tok, path
        raise PublishError("token 文件是空的：%s" % path)
    for env in ("GITHUB_TOKEN", "GH_TOKEN"):
        tok = (os.environ.get(env) or "").strip()
        if tok:
            return tok, "环境变量 %s" % env
    if os.path.isfile(DEFAULT_TOKEN_FILE):
        tok = open(DEFAULT_TOKEN_FILE, encoding="utf-8").read().strip()
        if tok:
            return tok, DEFAULT_TOKEN_FILE
    raise PublishError(
        "找不到 token。三选一：\n"
        "  1) --token-file <路径>\n"
        "  2) 设环境变量 GITHUB_TOKEN\n"
        "  3) 把 token 单独一行写进 %s\n"
        "（token 只在本进程内存里用，不打印、不写日志）" % DEFAULT_TOKEN_FILE)


def load_sign_key(args):
    """清单签名私钥：--sign-key <文件或裸 hex> / 环境变量 DWG_AUDIT_SIGN_KEY；不给就不签名。"""
    value = (getattr(args, "sign_key", None) or os.environ.get("DWG_AUDIT_SIGN_KEY") or "").strip()
    if not value:
        return None
    path = os.path.expanduser(value)
    text = value
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    try:
        return mc.parse_private_key(text)
    except ValueError as exc:
        raise PublishError("签名私钥无法解析（--sign-key / DWG_AUDIT_SIGN_KEY）：%s" % exc) from exc


# ---------------------------------------------------------------- HTTP
def ssl_context(cacert=None):
    """默认按系统证书校验 HTTPS（含主机名校验）；--cacert 追加指定可信证书。"""
    import ssl

    ctx = ssl.create_default_context()
    if cacert:
        path = os.path.expanduser(cacert)
        if not os.path.isfile(path):
            raise PublishError("--cacert 文件不存在：%s" % path)
        try:
            ctx.load_verify_locations(path)
        except (OSError, ssl.SSLError, ValueError) as exc:
            raise PublishError("--cacert 无法加载证书 %s：%s" % (path, exc)) from exc
    return ctx


def api(url, token, method="GET", data=None, content_type="application/json", cacert=None):
    body = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", UA)
    if body is not None:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=120, context=ssl_context(cacert)) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
            msg = payload.get("message") or raw
        except Exception:
            msg = raw[:300]
        return exc.code, {"_error": msg}


def need(cond, msg):
    if not cond:
        raise PublishError(msg)


# ---------------------------------------------------------------- 版本与摘要
def local_version():
    path = os.path.join(SKILL_ROOT, "SKILL.md")
    m = re.search(r"^version:\s*(\S+)", open(path, encoding="utf-8").read(), re.M)
    need(m, "SKILL.md 里没找到 version")
    return m.group(1)


def changelog_excerpt(version, limit=1200):
    path = os.path.join(SKILL_ROOT, "CHANGELOG.md")
    if not os.path.isfile(path):
        return ""
    txt = open(path, encoding="utf-8").read()
    m = re.search(r"^## %s — .*?$(.*?)(?=^## |\Z)" % re.escape(version), txt, re.M | re.S)
    return (m.group(1).strip()[:limit] if m else "")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 512), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_from_zip_name(name):
    """从 zip 文件名判定包类型（lite 包后缀 -lite / -lite-wrapped）。"""
    base = os.path.basename(str(name or ""))
    return "lite" if re.search(r"-lite(?:-wrapped)?\.zip$", base, re.I) else "full"


# ---------------------------------------------------------------- 主流程
def ensure_release(repo, token, tag, version, body, dry, cacert=None):
    url = "https://api.github.com/repos/%s/releases" % repo
    status, rel = api(url + "/tags/" + urllib.parse.quote(tag, safe=""), token, cacert=cacert)
    if status == 200 and isinstance(rel, dict) and rel.get("id"):
        print("  Release %s 已存在（id=%s），复用不覆盖" % (tag, rel["id"]))
        return rel
    if dry:
        print("  [dry-run] 将创建 Release %s（name=v%s）" % (tag, version))
        return {"id": 0, "upload_url": "", "html_url": ""}
    payload = {"tag_name": tag, "name": "v%s" % version, "body": body,
               "draft": False, "prerelease": False}
    status, rel = api(url, token, "POST", payload, cacert=cacert)
    if status == 422:
        raise PublishError("创建 Release 失败：tag %s 可能已被占用或权限不足（%s）"
                           % (tag, rel.get("_error")))
    need(status in (200, 201) and isinstance(rel, dict) and rel.get("id"),
         "创建 Release 失败 HTTP %s：%s" % (status, rel.get("_error")))
    print("  Release 已创建：%s" % rel.get("html_url"))
    return rel


def upload_asset(repo, token, rel, zip_path, dry, force, cacert=None):
    name = os.path.basename(zip_path)
    size = os.path.getsize(zip_path)
    assets = (rel.get("assets") or [])
    same = next((a for a in assets if a.get("name") == name), None)
    if same:
        if not force:
            print("  附件 %s 已存在（%s bytes），跳过上传（要覆盖加 --force）"
                  % (name, same.get("size")))
            return same
        need(not dry, "dry-run 下不执行删除")
        st, _ = api("https://api.github.com/repos/%s/releases/assets/%s"
                    % (repo, same["id"]), token, "DELETE", cacert=cacert)
        need(st in (200, 204), "删除旧附件失败 HTTP %s" % st)
        print("  旧附件已删除，准备重传")
    if dry:
        print("  [dry-run] 将上传 %s（%.1f MB）" % (name, size / 1048576.0))
        return {"name": name, "size": size,
                "browser_download_url": "https://github.com/%s/releases/download/x/%s" % (repo, name)}
    up = "https://uploads.github.com/repos/%s/releases/%s/assets?name=%s" % (
        repo, rel["id"], urllib.parse.quote(name))
    payload = open(zip_path, "rb").read()
    status, asset = api(up, token, "POST", payload, "application/zip", cacert=cacert)
    need(status in (200, 201), "上传附件失败 HTTP %s：%s" % (status, asset.get("_error")))
    print("  附件已上传：%s（%.1f MB）" % (asset.get("name"), (asset.get("size") or 0) / 1048576.0))
    return asset


def write_manifest(repo, token, version, package_url, zip_sha, dry, zip_name="",
                   sign_key=None, cacert=None):
    changelog_url = "https://raw.githubusercontent.com/%s/main/CHANGELOG.md" % repo
    manifest = {
        "name": "dwg-audit",
        "version": version,
        "updated": __import__("datetime").date.today().isoformat(),
        "package_url": package_url,
        "sha256": zip_sha,
        "changelog_url": changelog_url,
        # 供 lite 安装识别「云端已有完整包」：同版本也会触发自动替换
        "bundle": {"kind": bundle_from_zip_name(zip_name)},
    }
    if sign_key:
        manifest = mc.sign_manifest(manifest, sign_key)
        print("  清单已签名（alg=%s，key_id=%s）"
              % (manifest["signature"]["alg"], manifest["signature"]["key_id"]))
    else:
        print("[warn] 未提供签名私钥（--sign-key / DWG_AUDIT_SIGN_KEY）：清单不带 signature，"
              "严格策略（update.verify=required）的客户端会拒绝这次更新", file=sys.stderr)
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    api_url = "https://api.github.com/repos/%s/contents/%s" % (repo, MANIFEST_PATH)
    status, cur = api(api_url, token, cacert=cacert)
    sha = cur.get("sha") if (status == 200 and isinstance(cur, dict)) else None
    if dry:
        print("  [dry-run] 将写入 %s（%s）" % (MANIFEST_PATH, "更新" if sha else "新建"))
        return manifest
    payload = {"message": "release: manifest %s" % version,
               "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
               "branch": "main"}
    if sha:
        payload["sha"] = sha
    status, res = api(api_url, token, "PUT", payload, cacert=cacert)
    need(status in (200, 201), "写 manifest 失败 HTTP %s：%s" % (status, res.get("_error")))
    print("  清单已写入仓库：%s" % MANIFEST_PATH)
    return manifest


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="发版到 GitHub Releases 并回写 manifest")
    ap.add_argument("--zip", help="要发布的 zip 路径")
    ap.add_argument("--asset", action="append", default=[], metavar="FILE",
                    help="额外上传的资产，可重复（如 vendor 二进制）；配合 --tag 发独立资产 Release")
    ap.add_argument("--skip-manifest", action="store_true",
                    help="只传资产、不回写 manifest（发 vendor 资产 Release 时用）")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--tag", help="默认 v{SKILL.md 的 version}")
    ap.add_argument("--token-file")
    ap.add_argument("--manifest-only", action="store_true", help="只刷新清单")
    ap.add_argument("--force", action="store_true", help="同名附件存在时先删后传")
    ap.add_argument("--sign-key", metavar="FILE",
                    help="清单签名私钥（文件或裸 hex；默认读环境变量 DWG_AUDIT_SIGN_KEY）。"
                         "不提供则清单不带 signature，严格策略的客户端会拒绝这次更新")
    ap.add_argument("--cacert", metavar="PEM", default=os.environ.get("DWG_AUDIT_PUBLISH_CACERT"),
                    help="HTTPS 追加的可信证书 PEM（默认读环境变量 DWG_AUDIT_PUBLISH_CACERT）；"
                         "不传则只用系统证书校验")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    version = local_version()
    tag = args.tag or ("v%s" % version)
    repo = args.repo.strip("/")
    sign_key = load_sign_key(args)
    print("仓库 %s ｜ 版本 %s ｜ tag %s%s" % (repo, version, tag, "（dry-run）" if args.dry_run else ""))

    token, src = (None, "dry-run")
    if not args.dry_run:
        token, src = load_token(args)
        print("凭据来源：%s" % src)

    package_url = "https://github.com/%s/releases/download/%s/%s" % (
        repo, tag, os.path.basename(args.zip or "dwg-audit-%s.zip" % version))
    zip_sha = ""

    if args.skip_manifest:
        # 只发资产（如 vendor 二进制）：不碰 manifest，不进版本比对
        need(args.asset, "--skip-manifest 需要至少一个 --asset")
        for a in args.asset:
            need(os.path.isfile(a), "资产不存在：%s" % a)
        body = "## vendor 资产（%s）\n\n发布二进制供 `tools/fetch_vendor.py` 按需下载；" \
               "技能端安装包不依赖本 Release。" % tag
        rel = ensure_release(repo, token, tag, tag, body, args.dry_run, cacert=args.cacert)
        for a in args.asset:
            up = upload_asset(repo, token, rel, a, args.dry_run, args.force, cacert=args.cacert)
            print("  → %s" % ((up or {}).get("browser_download_url") or a))
        print("\n完成（未改 manifest）。把上面的下载地址写进 vendor/vendor.json 的 urls 即可。")
        return 0

    if not args.manifest_only:
        need(args.zip, "缺少 --zip（或用 --manifest-only 只刷新清单）")
        need(os.path.isfile(args.zip), "zip 不存在：%s" % args.zip)
        zip_sha = sha256_of(args.zip)
        print("zip sha256：%s" % zip_sha if not args.dry_run else "zip sha256：%s" % zip_sha)
        # 裸根包的 zip 名可能与 tag 不同，package_url 一律用实际文件名
        package_url = "https://github.com/%s/releases/download/%s/%s" % (
            repo, tag, os.path.basename(args.zip))
        rel = ensure_release(repo, token, tag, version,
                             "## dwg-audit v%s\n\n%s" % (version,
                                                          changelog_excerpt(version)),
                             args.dry_run, cacert=args.cacert)
        asset = upload_asset(repo, token, rel, args.zip, args.dry_run, args.force,
                             cacert=args.cacert)
        package_url = (asset or {}).get("browser_download_url") or package_url
    else:
        need(args.zip or zip_sha, "manifest-only 也要 --zip 以便算 sha256")
        zip_sha = sha256_of(args.zip)

    manifest = write_manifest(repo, token, version, package_url, zip_sha, args.dry_run,
                              os.path.basename(args.zip or ""),
                              sign_key=sign_key, cacert=args.cacert)

    raw_manifest = "https://raw.githubusercontent.com/%s/main/%s" % (repo, MANIFEST_PATH)
    print("\n完成。技能端应把 manifest.json 的 update.manifest_url 设为：")
    print("  " + raw_manifest)
    print("（国内网络取不到 raw 时，可换 jsDelivr：")
    print("  https://cdn.jsdelivr.net/gh/%s@main/%s ）" % (repo, MANIFEST_PATH))
    if manifest.get("sha256"):
        print("清单内 sha256：%s" % manifest["sha256"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PublishError as exc:
        sys.stderr.write("\n[失败] %s\n" % exc)
        raise SystemExit(1)
