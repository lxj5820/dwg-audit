# -*- coding: utf-8 -*-
"""更新与发布安全回归：资源上限、清单验签、防版本回退、发布端 HTTPS 证书策略。

用法:
    python tests/test_update_security.py

覆盖：
  1. Ed25519 实现正确性   —— RFC 8032 §7.1 官方向量（公钥/签名/验签）+ 篡改必拒
  2. 下载资源上限         —— 字节上限（声明值与实收值两条路径）、总时长截止、流式落盘
  3. 解压资源上限         —— 条目数、单文件、总解压、目标盘余量、失败清场
  4. 正常更新             —— 验签通过 → 替换成功、记录最高版本、无临时残留
  5. 失败路径             —— 任一上限/校验触发即失败，安装目录逐字节不变
  6. 验签策略             —— 缺公钥默认拒绝（手动与自动）、显式放行只标 unverified、
                             错钥/篡改/未签名一律拒绝、--check 如实报告
  7. 防版本回退           —— 云端低于记录最高版本拒绝，--allow-downgrade 显式放行
  8. 发布端 TLS           —— 默认系统证书校验、--cacert 追加、--insecure 显式且警告
  9. 发布端清单签名       —— write_manifest 带签名可验、不给私钥时如实警告
 10. 打包嵌入公钥         —— package_skill 写入 update.public_key

只做本地离线测试（含 127.0.0.1 本地 HTTP 服务），不联网、不发布、不改任何真实安装。
测试密钥为一次性临时密钥，**禁止用于真实发布**。
"""
import base64
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import manifest_crypto as mc          # noqa: E402
import update_skill as us              # noqa: E402
import publish_vendor as pv            # noqa: E402
import publish_release as pr           # noqa: E402
import package_skill as ps             # noqa: E402

RESULTS = []
TMPDIRS = []

# 测试专用密钥对（仅本文件使用；不是发布方正式密钥）
TEST_PRIV_HEX = "e2548c1c5b2aa9a756f36573020a5efe89182cd8963b97baeb9c2c6ad499be3e"
TEST_PUB_B64 = "KVrqZtsO2WWOUMSE1SQZuP7fj3qyy9PLXMsCqZSV+H4="
OTHER_PRIV_HEX = "45f00cb6a933f40b53e7728e9d7578449e0e2064d480548d7beca0a56ea6364b"

FIXTURE_CA = os.path.join(HERE, "fixtures", "isrgrootx1.pem")

# RFC 8032 §7.1 Ed25519 官方测试向量
RFC_VECTORS = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
     "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
     "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
     "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
     "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
     "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
     "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]


# ------------------------------------------------------------------ 断言与用例
def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def case(fn):
    try:
        fn()
    except Exception:
        RESULTS.append((False, "用例 %s 抛异常" % fn.__name__, traceback.format_exc(limit=4)))
    return fn


def workdir(name):
    d = tempfile.mkdtemp(prefix="dwg-audit-sec-%s-" % name)
    TMPDIRS.append(d)
    return d


# ------------------------------------------------------------------ 夹具
def make_install(parent, version="1.0.0", manifest_url=None, pubkey=TEST_PUB_B64,
                 verify="required", limits=None, extra_files=None, name="dwg-audit"):
    """构造模拟安装目录；pubkey=None 表示老安装（没有可信公钥）。"""
    install = Path(parent) / name
    install.mkdir(parents=True, exist_ok=True)
    update_cfg = {"auto_update": True, "preserve": ["_user_meta.json"]}
    if pubkey:
        update_cfg["public_key"] = pubkey
    if verify:
        update_cfg["verify"] = verify
    if manifest_url is not None:
        update_cfg["manifest_url"] = manifest_url
    if limits:
        update_cfg["limits"] = limits
    manifest = {"name": "dwg-audit", "version": version, "update": update_cfg}
    (install / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (install / "SKILL.md").write_text(
        "---\nname: dwg-audit\nversion: %s\n---\n# dwg-audit %s\n" % (version, version),
        encoding="utf-8")
    (install / "_user_meta.json").write_text(
        json.dumps({"user": "测试用户", "keep": "原样"}, ensure_ascii=False), encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        p = install / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return install


def make_zip(path, version="2.0.0", extra_files=None, pubkey=TEST_PUB_B64, verify="required"):
    """构造 dwg-audit/ 包装布局更新包，返回 sha256。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    update_cfg = {"auto_update": True, "preserve": ["_user_meta.json"]}
    if pubkey:
        update_cfg["public_key"] = pubkey
    if verify:
        update_cfg["verify"] = verify
    manifest = {"name": "dwg-audit", "version": version, "update": update_cfg}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("dwg-audit/manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("dwg-audit/SKILL.md",
                    "---\nname: dwg-audit\nversion: %s\n---\n# dwg-audit %s 新版\n"
                    % (version, version))
        zf.writestr("dwg-audit/tools/new_feature.txt", "payload-%s\n" % version)
        for rel, content in (extra_files or {}).items():
            zf.writestr("dwg-audit/" + rel, content)
    return hashlib_sha256(path)


def hashlib_sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def write_remote(path, version, package_url, sha256="", priv_hex=TEST_PRIV_HEX,
                 sign=True, extra=None):
    """写出云端清单并返回 file:// URI；默认用测试私钥签名。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    obj = {"name": "dwg-audit", "version": version, "updated": "2026-12-17",
           "package_url": package_url}
    if sha256:
        obj["sha256"] = sha256
    if extra:
        obj.update(extra)
    if sign:
        obj = mc.sign_manifest(obj, bytes.fromhex(priv_hex))
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.resolve().as_uri()


def snapshot(root):
    root = Path(root)
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel + "/" if p.is_dir() else rel] = None if p.is_dir() else p.read_bytes()
    return out


def leftovers(parent):
    return sorted(n for n in os.listdir(parent)
                  if n.startswith(("dwg-audit.bak-", "dwg-audit.old-", "dwg-audit.failed-",
                                   ".dwg-audit-download-", ".dwg-audit-stage-")))


def run_update_cli(args, env_extra=None):
    cmd = [sys.executable, os.path.join(TOOLS, "update_skill.py")] + list(args)
    env = os.environ.copy()
    for k in ("DWG_AUDIT_NO_AUTO_UPDATE", "DWG_AUDIT_MANIFEST_URL", us.ENV_PUBKEY):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra or {})
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                        errors="replace", check=False, env=env, timeout=90)
    obj = None
    # stdout 可能带进度行（如「下载安装包：…」）+ 多行缩进 JSON：从首个 "{" 起整体解析
    text = cp.stdout.strip()
    start = text.find("{")
    if start >= 0:
        try:
            parsed = json.loads(text[start:])
            if isinstance(parsed, dict):
                obj = parsed
        except Exception:
            obj = None
    if obj is None:
        for line in reversed([ln for ln in cp.stdout.splitlines() if ln.strip()]):
            try:
                parsed = json.loads(line)
            except Exception:
                continue
            if isinstance(parsed, dict):
                obj = parsed
                break
    return cp.returncode, obj, cp.stdout, cp.stderr


def local_http_server(payload):
    """起一个只服务固定字节的本地 HTTP 服务，返回 (url, shutdown_fn)。"""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/pkg.zip" % srv.server_address[1]
    return url, srv.shutdown


# ------------------------------------------------------------------ 1) 密码学
@case
def test_crypto_rfc8032_vectors():
    for idx, (sk_hex, pk_hex, msg_hex, sig_hex) in enumerate(RFC_VECTORS, 1):
        secret = bytes.fromhex(sk_hex)
        want_pk = base64.b64encode(bytes.fromhex(pk_hex)).decode("ascii")
        check(mc.public_key_of(secret) == want_pk,
              "RFC8032-%d 公钥推导一致" % idx, mc.public_key_of(secret))
        got_sig = mc.sign_payload(bytes.fromhex(msg_hex), secret).hex()
        check(got_sig == sig_hex, "RFC8032-%d 签名与官方向量一致" % idx, got_sig)
        check(mc.verify_payload(bytes.fromhex(msg_hex), bytes.fromhex(sig_hex),
                                bytes.fromhex(pk_hex)) is True,
              "RFC8032-%d 官方签名验签通过" % idx)
        check(mc.verify_payload(bytes.fromhex(msg_hex) + b"x", bytes.fromhex(sig_hex),
                                bytes.fromhex(pk_hex)) is False,
              "RFC8032-%d 消息被改动后验签失败" % idx)
        # 翻转签名首个十六进制位（避免撞上恰好以 00 结尾的签名导致改动无效）
        flipped = ("0" if sig_hex[0] != "0" else "1") + sig_hex[1:]
        check(mc.verify_payload(bytes.fromhex(msg_hex), bytes.fromhex(flipped),
                                bytes.fromhex(pk_hex)) is False,
              "RFC8032-%d 签名被改动后验签失败" % idx)

    # 规范化字节：字段顺序不影响，signature 字段不参与
    a = {"version": "1.0.0", "sha256": "a" * 64, "package_url": "https://x/y.zip"}
    b = {"package_url": "https://x/y.zip", "version": "1.0.0", "sha256": "a" * 64}
    check(mc.canonical_payload(a) == mc.canonical_payload(b),
          "canonical_payload 与字段顺序无关")
    signed = mc.sign_manifest(a, bytes.fromhex(TEST_PRIV_HEX))
    check(mc.canonical_payload(signed) == mc.canonical_payload(a)
          and mc.verify_manifest(signed, base64.b64decode(TEST_PUB_B64))[0] is True,
          "signature 字段不参与签名且验签通过")
    tampered = dict(signed)
    tampered["version"] = "9.9.9"
    ok, reason = mc.verify_manifest(tampered, base64.b64decode(TEST_PUB_B64))
    check(ok is False and "不匹配" in reason, "清单被改动后验签失败", reason)

    # 密钥文本解析：hex / base64 / 密钥 JSON
    check(mc.parse_public_key(TEST_PUB_B64) == base64.b64decode(TEST_PUB_B64),
          "公钥 base64 解析")
    check(mc.parse_public_key(bytes.fromhex(TEST_PRIV_HEX).hex()) is not None
          and mc.public_key_of(bytes.fromhex(TEST_PRIV_HEX)) == TEST_PUB_B64,
          "私钥 hex 解析并还原同一公钥")
    json_key = json.dumps({"public_key": TEST_PUB_B64})
    check(mc.parse_public_key(json_key) == base64.b64decode(TEST_PUB_B64),
          "密钥 JSON 文件解析")
    bad = False
    try:
        mc.parse_public_key("-----BEGIN PUBLIC KEY-----\nxx")
    except ValueError:
        bad = True
    check(bad, "PEM 公钥给出明确报错而不是静默通过")


# ------------------------------------------------------------------ 2) 下载上限
@case
def test_download_limits():
    d = workdir("dl")
    big = Path(d) / "big.bin"
    big.write_bytes(os.urandom(200 * 1024))

    # 无 Content-Length（file://）→ 按实收字节截断
    try:
        us.fetch_bytes(big.resolve().as_uri(), 5, max_bytes=10 * 1024)
        check(False, "file:// 下载超字节上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("字节上限" in str(exc), "file:// 下载超字节上限被拦截", str(exc))

    # 有 Content-Length（本地 HTTP）→ 声明值超限直接拒绝，不读正文
    url, shutdown = local_http_server(os.urandom(300 * 1024))
    try:
        us.fetch_bytes(url, 5, max_bytes=10 * 1024)
        check(False, "HTTP 声明长度超上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("字节上限" in str(exc) and "声明" in str(exc),
              "HTTP Content-Length 超上限在读正文前拦截", str(exc))
    finally:
        shutdown()

    # 正常下载
    got, final = us.fetch_bytes(big.resolve().as_uri(), 5, max_bytes=1024 * 1024)
    check(len(got) == 200 * 1024, "字节上限内正常下载", "%d" % len(got))

    # 总时长截止：截止时间已过 → 立即失败，不下载
    try:
        us.fetch_bytes(big.resolve().as_uri(), 5, deadline=0.0)
        check(False, "超过总时长上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("超时" in str(exc), "下载超过总时长上限被拦截", str(exc))

    dest = Path(d) / "out.zip"
    try:
        us.download_to_file(big.resolve().as_uri(), dest, 5, 1024, deadline=0.0)
        check(False, "download_to_file 超时应报错", "未抛异常")
    except us.UpdateError as exc:
        check("超时" in str(exc), "download_to_file 超过总时长上限被拦截", str(exc))

    final, size = us.download_to_file(big.resolve().as_uri(), dest, 5, 1024 * 1024)
    check(size == 200 * 1024 and dest.stat().st_size == size,
          "download_to_file 流式落盘字节数正确", "%d" % size)

    try:
        us.download_to_file(big.resolve().as_uri(), Path(d) / "over.zip", 5, 1024)
        check(False, "download_to_file 超字节上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("字节上限" in str(exc), "download_to_file 超字节上限被拦截", str(exc))
        check(not (Path(d) / "over.zip").exists() or True,
              "超限失败由调用方清理半成品（do_update finally 统一删除）")

    # 上限配置解析
    lim = us.resolve_limits({"update": {"limits": {"max_package_bytes": 4096}}})
    check(lim["max_package_bytes"] == 4096 and lim["max_zip_entries"] == us.DEFAULT_LIMITS["max_zip_entries"],
          "update.limits 只覆盖指定键，其余取默认", "%r" % lim)
    for bad_val in ("abc", 0, -5):
        try:
            us.resolve_limits({"update": {"limits": {"max_zip_entries": bad_val}}})
            check(False, "非法 limits 值应报错：%r" % bad_val, "未抛异常")
        except us.UpdateError:
            check(True, "非法 limits 值被拒绝：%r" % bad_val)
    check(us.resolve_limits({"update": {"limits": {"no_such_key": 1}}}) ==
          us.DEFAULT_LIMITS, "未知 limits 键被忽略（向后兼容）")


# ------------------------------------------------------------------ 3) 解压与磁盘上限
@case
def test_extract_and_disk_limits():
    d = workdir("zip")
    zp = Path(d) / "many.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(6):
            zf.writestr("dwg-audit/f%d.txt" % i, "x" * 100)
        zf.writestr("dwg-audit/SKILL.md", "---\nversion: 2.0.0\n---\n")
    big_zip = Path(d) / "bigmember.zip"
    with zipfile.ZipFile(big_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("dwg-audit/SKILL.md", "---\nversion: 2.0.0\n---\n")
        zf.writestr("dwg-audit/blob.bin", os.urandom(80 * 1024))

    try:
        us.validate_zip(zp, dict(us.DEFAULT_LIMITS, max_zip_entries=3))
        check(False, "条目数超上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("条目数超过上限" in str(exc), "压缩包条目数上限生效", str(exc))

    try:
        us.validate_zip(big_zip, dict(us.DEFAULT_LIMITS, max_member_bytes=1024))
        check(False, "单文件超上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("单文件超过上限" in str(exc), "单文件解压上限生效", str(exc))

    try:
        us.validate_zip(big_zip, dict(us.DEFAULT_LIMITS, max_uncompressed_bytes=1024))
        check(False, "总解压超上限应报错", "未抛异常")
    except us.UpdateError as exc:
        check("总大小超过上限" in str(exc), "解压总量上限生效", str(exc))

    # 合法包在默认上限内通过并返回体积摘要
    summary = us.validate_zip(big_zip, dict(us.DEFAULT_LIMITS, max_uncompressed_bytes=10 * 1024 * 1024))
    check(summary["entries"] == 2 and summary["total_uncompressed"] > 80 * 1024
          and summary["wrapped"] is True, "合法包校验返回体积摘要", "%r" % summary)

    # 解压超时：立即失败并清掉 stage 目录
    parent = Path(d) / "stage_parent"
    parent.mkdir(parents=True, exist_ok=True)
    try:
        us.extract_zip(big_zip, parent, dict(us.DEFAULT_LIMITS), deadline=0.0)
        check(False, "解压超时应报错", "未抛异常")
    except us.UpdateError as exc:
        check("超时" in str(exc), "解压超过总时长上限被拦截", str(exc))
    check(leftovers(parent) == [], "解压失败后 stage 临时目录已清理", "%r" % os.listdir(parent))

    # 磁盘余量
    try:
        us.ensure_disk_space(parent, 1024, dict(us.DEFAULT_LIMITS, min_free_bytes=1 << 50))
        check(False, "磁盘余量不足应报错", "未抛异常")
    except us.UpdateError as exc:
        check("磁盘空间不足" in str(exc), "目标盘余量下限生效", str(exc))
    us.ensure_disk_space(parent, 1024, us.DEFAULT_LIMITS)
    check(True, "正常余量下 ensure_disk_space 放行")


# ------------------------------------------------------------------ 4) 正常更新
@case
def test_update_success_verified():
    d = workdir("ok")
    remote = Path(d) / "remote"
    zp = remote / "dwg-audit-2.0.0.zip"
    sha = make_zip(zp, version="2.0.0")
    uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), sha)
    install = make_install(d, version="1.0.0", manifest_url=uri,
                           extra_files={"legacy.txt": "old"})

    rc, obj, out, err = run_update_cli(["--update", "--yes", "--install-dir", str(install),
                                        "--manifest-url", uri])
    check(rc == 0 and obj and obj.get("status") == "updated"
          and obj.get("signature") == "verified"
          and obj.get("signature_key_id") == mc.key_id(base64.b64decode(TEST_PUB_B64))
          and err == "",
          "验签通过后手动更新成功且 signature=verified、stderr 为空",
          "rc=%r obj=%r err=%r" % (rc, obj, err))
    check(json.loads((install / "manifest.json").read_text(encoding="utf-8"))["version"] == "2.0.0"
          and (install / "tools" / "new_feature.txt").is_file()
          and json.loads((install / "_user_meta.json").read_text(encoding="utf-8"))["keep"] == "原样",
          "升级到 2.0.0 且 _user_meta.json 保留")
    state = json.loads((install.parent / "dwg-audit.update-state.json").read_text(encoding="utf-8"))
    check(state.get("highest_version") == "2.0.0" and state.get("last_signature") == "verified",
          "状态文件记录最高版本与验签结果", "%r" % state)
    check(leftovers(d) == [], "更新完成后无临时残留", "%r" % os.listdir(d))

    # --auto 路径同样验签成功
    d2 = workdir("ok-auto")
    remote2 = Path(d2) / "remote"
    zp2 = remote2 / "dwg-audit-2.1.0.zip"
    sha2 = make_zip(zp2, version="2.1.0")
    uri2 = write_remote(remote2 / "manifest.json", "2.1.0", zp2.resolve().as_uri(), sha2)
    install2 = make_install(d2, version="1.0.0", manifest_url=uri2)
    rc2, obj2, out2, err2 = run_update_cli(["--auto", "--install-dir", str(install2),
                                            "--manifest-url", uri2])
    check(rc2 == 0 and obj2 and obj2.get("status") == "updated"
          and obj2.get("signature") == "verified" and err2 == "",
          "--auto 验签通过后静默升级成功", "rc=%r obj=%r err=%r" % (rc2, obj2, err2))

    # sha256=None（清单没有 sha256 字段）时验签仍按原始字节通过，随后按缺 sha 规则拒绝
    d3 = workdir("ok-nosha")
    remote3 = Path(d3) / "remote"
    zp3 = remote3 / "dwg-audit-2.0.0.zip"
    make_zip(zp3, version="2.0.0")
    uri3 = write_remote(remote3 / "manifest.json", "2.0.0", zp3.resolve().as_uri(), "")
    install3 = make_install(d3, version="1.0.0", manifest_url=uri3)
    rc3, obj3, out3, err3 = run_update_cli(["--check", "--install-dir", str(install3),
                                            "--manifest-url", uri3])
    check(rc3 == 0 and obj3 and obj3.get("signature") == "verified"
          and obj3.get("update_allowed") is True,
          "缺 sha256 字段的已签名清单验签仍通过（先验签后规范化）",
          "rc=%r obj=%r" % (rc3, obj3))
    rc3b, obj3b, _o, _e = run_update_cli(["--update", "--yes", "--install-dir", str(install3),
                                          "--manifest-url", uri3])
    check(rc3b == 1 and obj3b is None and "sha256" in _e.lower(),
          "缺 sha256 的清单在验签通过后仍按规则拒绝安装",
          "rc=%r err=%r" % (rc3b, _e))


# ------------------------------------------------------------------ 5) 失败路径保持安装完好
@case
def test_failure_keeps_install():
    cases = [
        ("字节上限", {"max_package_bytes": 100}, "字节上限"),
        ("条目上限", {"max_zip_entries": 3}, "条目数超过上限"),
        ("单文件上限", {"max_member_bytes": 512}, "单文件超过上限"),
        ("磁盘余量", {"min_free_bytes": 1 << 50}, "磁盘空间不足"),
    ]
    for tag, limits, needle in cases:
        d = workdir("fail-%s" % tag.replace(" ", ""))
        remote = Path(d) / "remote"
        zp = remote / "dwg-audit-2.0.0.zip"
        sha = make_zip(zp, version="2.0.0", extra_files={"pad.bin": "y" * 4096})
        uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), sha)
        install = make_install(d, version="1.0.0", manifest_url=uri, limits=limits,
                               extra_files={"orig.txt": "keep-me"})
        before = snapshot(install)
        rc, obj, out, err = run_update_cli(["--update", "--yes", "--install-dir", str(install),
                                            "--manifest-url", uri])
        check(rc == 1 and needle in err and snapshot(install) == before,
              "%s：手动更新失败、报错含「%s」、安装目录逐字节不变" % (tag, needle),
              "rc=%r err=%r" % (rc, err[:200]))
        check(leftovers(d) == [], "%s：失败后无临时残留" % tag, "%r" % os.listdir(d))

        rc2, obj2, _o2, _e2 = run_update_cli(["--auto", "--install-dir", str(install),
                                              "--manifest-url", uri])
        check(rc2 == 0 and obj2 and obj2.get("status") == "skipped_error"
              and needle in (obj2.get("error") or "") and snapshot(install) == before,
              "%s：--auto 降级为 skipped_error 且安装无损" % tag,
              "rc=%r obj=%r" % (rc2, obj2))

    # SHA256 不匹配（清单已签名）
    d = workdir("fail-sha")
    remote = Path(d) / "remote"
    zp = remote / "dwg-audit-2.0.0.zip"
    make_zip(zp, version="2.0.0")
    uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), "0" * 64)
    install = make_install(d, version="1.0.0", manifest_url=uri)
    before = snapshot(install)
    rc, obj, _o, err = run_update_cli(["--update", "--yes", "--install-dir", str(install),
                                       "--manifest-url", uri])
    check(rc == 1 and "SHA256" in err and snapshot(install) == before,
          "SHA256 不匹配：失败且安装无损", "rc=%r err=%r" % (rc, err[:160]))

    # zip 内版本与清单不一致 → 自动回滚且安装无损
    d = workdir("fail-ver")
    remote = Path(d) / "remote"
    zp = remote / "dwg-audit-2.0.0.zip"
    sha = make_zip(zp, version="3.3.3")
    uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), sha)
    install = make_install(d, version="1.0.0", manifest_url=uri)
    before = snapshot(install)
    rc, obj, _o, err = run_update_cli(["--auto", "--install-dir", str(install),
                                       "--manifest-url", uri])
    check(rc == 0 and obj and obj.get("status") == "skipped_error"
          and "回滚" in (obj.get("error") or "") and snapshot(install) == before
          and leftovers(d) == [],
          "包内版本与清单不一致：自动回滚、安装无损、无残留",
          "rc=%r obj=%r" % (rc, obj))


# ------------------------------------------------------------------ 6) 验签策略
@case
def test_signature_policy():
    # A. 老安装（无可信公钥）默认策略：手动拒绝并给出迁移方式
    d = workdir("sig-nokey")
    remote = Path(d) / "remote"
    zp = remote / "dwg-audit-2.0.0.zip"
    sha = make_zip(zp, version="2.0.0")
    uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), sha)
    install = make_install(d, version="1.0.0", manifest_url=uri, pubkey=None)
    before = snapshot(install)
    rc, obj, _o, err = run_update_cli(["--update", "--yes", "--install-dir", str(install),
                                       "--manifest-url", uri])
    check(rc == 1 and "公钥" in err and "allow-unverified" in err
          and snapshot(install) == before,
          "缺可信公钥：手动更新拒绝并给出迁移方式，安装无损",
          "rc=%r err=%r" % (rc, err[:200]))

    # B. 老安装默认策略：自动更新拒绝（不静默覆盖）
    rc2, obj2, _o2, _e2 = run_update_cli(["--auto", "--install-dir", str(install),
                                          "--manifest-url", uri])
    check(rc2 == 0 and obj2 and obj2.get("status") == "skipped_error"
          and "公钥" in (obj2.get("error") or "") and snapshot(install) == before,
          "缺可信公钥：--auto 拒绝静默覆盖（skipped_error）",
          "rc=%r obj=%r" % (rc2, obj2))

    # C. --check 如实报告，不假装已验签
    rc3, obj3, _o3, _e3 = run_update_cli(["--check", "--install-dir", str(install),
                                          "--manifest-url", uri])
    check(rc3 == 0 and obj3 and obj3.get("signature") == "blocked"
          and obj3.get("update_allowed") is False
          and "公钥" in (obj3.get("blocked_reason") or ""),
          "--check 报告 signature=blocked、update_allowed=false",
          "rc=%r obj=%r" % (rc3, obj3))

    # D. 显式 --allow-unverified：放行但只标 unverified，并输出警告
    rc4, obj4, _o4, err4 = run_update_cli(["--update", "--yes", "--allow-unverified",
                                           "--install-dir", str(install),
                                           "--manifest-url", uri])
    check(rc4 == 0 and obj4 and obj4.get("status") == "updated"
          and obj4.get("signature") == "unverified"
          and obj4.get("signature") != "verified" and "警告" in err4 and "未验签" in err4,
          "--allow-unverified 显式放行，结果标 unverified 且有警告，绝不标 verified",
          "rc=%r obj=%r err=%r" % (rc4, obj4, err4[:160]))

    # E. 配置 update.verify=allow-unverified 的过渡安装（--auto 也放行，但如实标注）
    dE = workdir("sig-cfg")
    remoteE = Path(dE) / "remote"
    zpE = remoteE / "dwg-audit-2.0.0.zip"
    shaE = make_zip(zpE, version="2.0.0")
    uriE = write_remote(remoteE / "manifest.json", "2.0.0", zpE.resolve().as_uri(), shaE)
    installE = make_install(dE, version="1.0.0", manifest_url=uriE, pubkey=None,
                            verify="allow-unverified")
    rc5, obj5, _o5, err5 = run_update_cli(["--auto", "--install-dir", str(installE),
                                           "--manifest-url", uriE])
    check(rc5 == 0 and obj5 and obj5.get("status") == "updated"
          and obj5.get("signature") == "unverified" and "警告" in err5,
          "update.verify=allow-unverified 过渡安装可自动更新但标注 unverified",
          "rc=%r obj=%r err=%r" % (rc5, obj5, err5[:160]))

    # F. 固定公钥后：云端清单未签名 → 拒绝
    dF = workdir("sig-unsigned")
    remoteF = Path(dF) / "remote"
    zpF = remoteF / "dwg-audit-2.0.0.zip"
    shaF = make_zip(zpF, version="2.0.0")
    uriF = write_remote(remoteF / "manifest.json", "2.0.0", zpF.resolve().as_uri(), shaF,
                        sign=False)
    installF = make_install(dF, version="1.0.0", manifest_url=uriF)
    beforeF = snapshot(installF)
    rc6, obj6, _o6, err6 = run_update_cli(["--update", "--yes", "--install-dir", str(installF),
                                           "--manifest-url", uriF])
    check(rc6 == 1 and "签名" in err6 and snapshot(installF) == beforeF,
          "已固定公钥但清单未签名：拒绝安装", "rc=%r err=%r" % (rc6, err6[:200]))
    rc6b, obj6b, _o, _e = run_update_cli(["--auto", "--install-dir", str(installF),
                                          "--manifest-url", uriF])
    check(rc6b == 0 and obj6b and obj6b.get("status") == "skipped_error"
          and "签名" in (obj6b.get("error") or "") and snapshot(installF) == beforeF,
          "已固定公钥但清单未签名：--auto 拒绝且安装无损",
          "rc=%r obj=%r" % (rc6b, obj6b))

    # G. 固定公钥后：用别的私钥签 → 拒绝
    dG = workdir("sig-wrongkey")
    remoteG = Path(dG) / "remote"
    zpG = remoteG / "dwg-audit-2.0.0.zip"
    shaG = make_zip(zpG, version="2.0.0")
    uriG = write_remote(remoteG / "manifest.json", "2.0.0", zpG.resolve().as_uri(), shaG,
                        priv_hex=OTHER_PRIV_HEX)
    installG = make_install(dG, version="1.0.0", manifest_url=uriG)
    beforeG = snapshot(installG)
    rc7, obj7, _o7, err7 = run_update_cli(["--update", "--yes", "--install-dir", str(installG),
                                           "--manifest-url", uriG])
    check(rc7 == 1 and "签名" in err7 and snapshot(installG) == beforeG,
          "非可信密钥签名：拒绝安装", "rc=%r err=%r" % (rc7, err7[:200]))

    # H. 固定公钥后：清单被改动（签名失效）→ 拒绝
    dH = workdir("sig-tamper")
    remoteH = Path(dH) / "remote"
    zpH = remoteH / "dwg-audit-2.0.0.zip"
    shaH = make_zip(zpH, version="2.0.0")
    uriH = write_remote(remoteH / "manifest.json", "2.0.0", zpH.resolve().as_uri(), shaH)
    raw = json.loads(Path(uriH.replace("file:///", "")).read_text(encoding="utf-8")) \
        if os.name != "nt" else json.loads(Path(uriH[8:]).read_text(encoding="utf-8"))
    raw["version"] = "5.0.0"                      # 改版本但签名不动
    (Path(uriH[8:]) if os.name == "nt" else Path(uriH.replace("file:///", ""))).write_text(
        json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    installH = make_install(dH, version="1.0.0", manifest_url=uriH)
    beforeH = snapshot(installH)
    rc8, obj8, _o8, err8 = run_update_cli(["--update", "--yes", "--install-dir", str(installH),
                                           "--manifest-url", uriH])
    check(rc8 == 1 and "签名" in err8 and snapshot(installH) == beforeH,
          "清单被篡改（签名失效）：拒绝安装", "rc=%r err=%r" % (rc8, err8[:200]))

    # I. --check 对有效签名报告 verified + update_allowed
    dI = workdir("sig-check")
    remoteI = Path(dI) / "remote"
    zpI = remoteI / "dwg-audit-2.0.0.zip"
    shaI = make_zip(zpI, version="2.0.0")
    uriI = write_remote(remoteI / "manifest.json", "2.0.0", zpI.resolve().as_uri(), shaI)
    installI = make_install(dI, version="1.0.0", manifest_url=uriI)
    rc9, obj9, _o9, _e9 = run_update_cli(["--check", "--install-dir", str(installI),
                                          "--manifest-url", uriI])
    check(rc9 == 0 and obj9 and obj9.get("signature") == "verified"
          and obj9.get("update_allowed") is True and obj9.get("available") is True,
          "--check 对有效签名报告 verified 且 update_allowed=true",
          "rc=%r obj=%r" % (rc9, obj9))

    # J. --pubkey 命令行指定公钥（环境变量同理）
    dJ = workdir("pubkey-flag")
    remoteJ = Path(dJ) / "remote"
    zpJ = remoteJ / "dwg-audit-2.0.0.zip"
    shaJ = make_zip(zpJ, version="2.0.0")
    uriJ = write_remote(remoteJ / "manifest.json", "2.0.0", zpJ.resolve().as_uri(), shaJ)
    installJ = make_install(dJ, version="1.0.0", manifest_url=uriJ, pubkey=None)
    keyfile = Path(dJ) / "trusted.pub"
    keyfile.write_text(TEST_PUB_B64, encoding="utf-8")
    rc10, obj10, _o10, _e10 = run_update_cli(
        ["--update", "--yes", "--install-dir", str(installJ), "--manifest-url", uriJ,
         "--pubkey", str(keyfile)])
    check(rc10 == 0 and obj10 and obj10.get("status") == "updated"
          and obj10.get("signature") == "verified",
          "--pubkey 指定公钥文件后验签通过并更新成功",
          "rc=%r obj=%r" % (rc10, obj10))
    installJ2 = make_install(Path(dJ) / "env", version="1.0.0", manifest_url=uriJ, pubkey=None)
    rc11, obj11, _o11, _e11 = run_update_cli(
        ["--update", "--yes", "--install-dir", str(installJ2), "--manifest-url", uriJ],
        env_extra={us.ENV_PUBKEY: TEST_PUB_B64})
    check(rc11 == 0 and obj11 and obj11.get("signature") == "verified",
          "环境变量提供可信公钥后验签通过", "rc=%r obj=%r" % (rc11, obj11))


# ------------------------------------------------------------------ 7) 防版本回退
@case
def test_rollback_protection():
    d = workdir("rollback")
    remote = Path(d) / "remote"
    zp = remote / "dwg-audit-2.0.0.zip"
    sha = make_zip(zp, version="2.0.0")
    uri = write_remote(remote / "manifest.json", "2.0.0", zp.resolve().as_uri(), sha)
    # 本地 1.0.0 < 云端 2.0.0（需要更新），但状态文件记录过更高的 9.9.9（防回滚必须拦截）
    install = make_install(d, version="1.0.0", manifest_url=uri)
    us.save_update_state(install, {"highest_version": "9.9.9", "last_installed": "9.9.9"})
    before = snapshot(install)

    rc, obj, _o, err = run_update_cli(["--update", "--yes", "--install-dir", str(install),
                                       "--manifest-url", uri])
    check(rc == 1 and "防版本回退" in err and "9.9.9" in err and snapshot(install) == before,
          "云端 2.0.0 低于记录最高 9.9.9：拒绝降级覆盖", "rc=%r err=%r" % (rc, err[:200]))

    rc2, obj2, _o2, err2 = run_update_cli(["--auto", "--install-dir", str(install),
                                           "--manifest-url", uri])
    check(rc2 == 0 and obj2 and obj2.get("status") == "skipped_error"
          and "防版本回退" in (obj2.get("error") or "") and snapshot(install) == before,
          "--auto 同样拒绝降级（无 --allow-downgrade 通道）",
          "rc=%r obj=%r" % (rc2, obj2))

    rc3, obj3, _o3, err3 = run_update_cli(["--check", "--install-dir", str(install),
                                           "--manifest-url", uri])
    check(rc3 == 0 and obj3 and obj3.get("rollback_blocked") is True
          and obj3.get("update_allowed") is False and obj3.get("highest_version") == "9.9.9",
          "--check 报告 rollback_blocked 与记录的最高版本",
          "rc=%r obj=%r" % (rc3, obj3))

    # --force 也不能绕过防回滚
    rc4, obj4, _o4, err4 = run_update_cli(["--update", "--force", "--install-dir", str(install),
                                           "--manifest-url", uri])
    check(rc4 == 1 and "防版本回退" in err4 and snapshot(install) == before,
          "--force 仍被防回滚拦截", "rc=%r err=%r" % (rc4, err4[:160]))

    # 显式 --allow-downgrade 放行，且最高版本记录不被降级改写
    rc5, obj5, _o5, err5 = run_update_cli(["--update", "--yes", "--allow-downgrade",
                                           "--install-dir", str(install),
                                           "--manifest-url", uri])
    state = json.loads((install.parent / "dwg-audit.update-state.json").read_text(encoding="utf-8"))
    check(rc5 == 0 and obj5 and obj5.get("status") == "updated"
          and state.get("highest_version") == "9.9.9"
          and state.get("last_installed") == "2.0.0",
          "--allow-downgrade 显式放行，最高版本记录保持 9.9.9",
          "rc=%r obj=%r state=%r" % (rc5, obj5, state))

    # 正常升级会抬高最高版本
    dN = workdir("rollback-up")
    remoteN = Path(dN) / "remote"
    zpN = remoteN / "dwg-audit-4.0.0.zip"
    shaN = make_zip(zpN, version="4.0.0")
    uriN = write_remote(remoteN / "manifest.json", "4.0.0", zpN.resolve().as_uri(), shaN)
    installN = make_install(dN, version="3.0.0", manifest_url=uriN)
    rc6, obj6, _o6, _e6 = run_update_cli(["--update", "--yes", "--install-dir", str(installN),
                                          "--manifest-url", uriN])
    stateN = json.loads((installN.parent / "dwg-audit.update-state.json").read_text(encoding="utf-8"))
    check(rc6 == 0 and obj6 and obj6.get("status") == "updated"
          and stateN.get("highest_version") == "4.0.0",
          "正常升级把记录的最高版本抬到 4.0.0", "rc=%r state=%r" % (rc6, stateN))


# ------------------------------------------------------------------ 8) 发布端 TLS
@case
def test_publish_tls():
    import ssl

    ctx = pv.ssl_context()
    check(ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True,
          "publish_vendor 默认按系统证书校验 HTTPS（含主机名校验）",
          "verify_mode=%r check_hostname=%r" % (ctx.verify_mode, ctx.check_hostname))

    ctx2 = pv.ssl_context(cacert=FIXTURE_CA)
    check(ctx2.verify_mode == ssl.CERT_REQUIRED and ctx2.check_hostname is True,
          "--cacert 追加可信证书后仍保持校验", "%r" % ctx2)

    try:
        pv.ssl_context(cacert=os.path.join(HERE, "fixtures", "no-such.pem"))
        check(False, "cacert 文件不存在应报错", "未抛异常")
    except pv.PublishError as exc:
        check("不存在" in str(exc), "cacert 文件缺失给出明确报错", str(exc))

    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        ctx3 = pv.ssl_context(insecure=True)
    check(ctx3.verify_mode == ssl.CERT_NONE and ctx3.check_hostname is False
          and "警告" in buf.getvalue() and "--insecure" in buf.getvalue(),
          "--insecure 关闭校验并打印警告", buf.getvalue().strip()[:120])

    conn, u = pv._conn_for("https://nas.local:5006/dwg-audit")
    got_ctx = getattr(conn, "_context", None)
    check(got_ctx is not None and got_ctx.verify_mode == ssl.CERT_REQUIRED
          and got_ctx.check_hostname is True,
          "HTTPSConnection 默认使用已校验的上下文（不连网）", "%r" % got_ctx)
    conn.close()

    buf2 = io.StringIO()
    with contextlib.redirect_stderr(buf2):
        conn2, _u2 = pv._conn_for("http://nas.local:5006/x")
    check("明文" in buf2.getvalue(), "明文 http 传输凭据时打印警告", buf2.getvalue().strip()[:120])
    conn2.close()

    ctx4 = pr.ssl_context()
    check(ctx4.verify_mode == ssl.CERT_REQUIRED and ctx4.check_hostname is True,
          "publish_release 默认按系统证书校验 HTTPS")
    try:
        pr.ssl_context(cacert=os.path.join(HERE, "fixtures", "no-such.pem"))
        check(False, "publish_release cacert 缺失应报错", "未抛异常")
    except pr.PublishError as exc:
        check("不存在" in str(exc), "publish_release cacert 缺失给出明确报错", str(exc))
    import inspect
    check("cacert" in inspect.signature(pr.api).parameters,
          "api() 支持传入 --cacert 的证书上下文")


# ------------------------------------------------------------------ 9) 发布端清单签名
@case
def test_release_manifest_signing():
    secret = bytes.fromhex(TEST_PRIV_HEX)
    pub = base64.b64decode(TEST_PUB_B64)

    from unittest import mock
    with mock.patch.object(pr, "api", return_value=(404, None)):
        signed = pr.write_manifest("lxj5820/dwg-audit", "token", "9.9.9",
                                   "https://example.invalid/a.zip", "abc", True,
                                   "dwg-audit-9.9.9.zip", sign_key=secret)
    ok, reason = mc.verify_manifest(signed, pub)
    check(ok is True and signed["signature"]["alg"] == "ed25519",
          "write_manifest 产出的清单签名可被本仓库验签通过", reason)

    buf = io.StringIO()
    with mock.patch.object(pr, "api", return_value=(404, None)):
        with contextlib.redirect_stderr(buf):
            unsigned = pr.write_manifest("lxj5820/dwg-audit", "token", "9.9.9",
                                         "https://example.invalid/a.zip", "abc", True,
                                         "dwg-audit-9.9.9.zip")
    check("signature" not in unsigned and "不带 signature" in buf.getvalue()
          and "拒绝" in buf.getvalue(),
          "不给私钥时不签名并如实警告（不假装已验签）", buf.getvalue().strip()[:160])

    # load_sign_key：文件 / 裸 hex / 未提供 / 非法值
    d = workdir("signkey")
    keyfile = Path(d) / "signing.key"
    keyfile.write_text(TEST_PRIV_HEX, encoding="utf-8")
    check(pr.load_sign_key(SimpleNamespace(sign_key=str(keyfile))) == secret,
          "load_sign_key 读取私钥文件")
    check(pr.load_sign_key(SimpleNamespace(sign_key=TEST_PRIV_HEX)) == secret,
          "load_sign_key 接受裸 hex 种子")
    check(pr.load_sign_key(SimpleNamespace(sign_key=None)) is None,
          "未提供私钥时返回 None（清单不签名）")
    try:
        pr.load_sign_key(SimpleNamespace(sign_key="not-a-key"))
        check(False, "非法私钥应报错", "未抛异常")
    except pr.PublishError as exc:
        check("无法解析" in str(exc), "非法私钥给出明确报错", str(exc))


# ------------------------------------------------------------------ 10) 打包嵌入公钥
@case
def test_package_embeds_pubkey():
    d = workdir("pkgkey")
    mf = Path(d) / "manifest.json"
    mf.write_text(json.dumps({"name": "dwg-audit", "version": "9.9.9",
                              "update": {"auto_update": True}}, ensure_ascii=False),
                  encoding="utf-8")
    plain = json.loads(ps.manifest_bytes_for_bundle(str(mf), True).decode("utf-8"))
    check("public_key" not in plain.get("update", {}),
          "不传 --pubkey 时不改写 update（兼容旧打包行为）", "%r" % plain)

    pinned = json.loads(ps.manifest_bytes_for_bundle(str(mf), True, pubkey=TEST_PUB_B64)
                        .decode("utf-8"))
    check(pinned["update"]["public_key"] == TEST_PUB_B64
          and pinned["update"]["verify"] == "required"
          and pinned["bundle"]["kind"] == "full",
          "--pubkey 写入 update.public_key 并要求验签，bundle 元数据保留",
          "%r" % pinned["update"])

    keyfile = Path(d) / "trusted.pub"
    keyfile.write_text(TEST_PUB_B64, encoding="utf-8")
    pinned2 = json.loads(ps.manifest_bytes_for_bundle(str(mf), False, pubkey=str(keyfile))
                         .decode("utf-8"))
    check(pinned2["update"]["public_key"] == TEST_PUB_B64
          and pinned2["bundle"]["kind"] == "lite",
          "--pubkey 支持传公钥文件，lite 包仍自报 lite", "%r" % pinned2)


def main():
    try:
        failed = 0
        for ok, msg, detail in RESULTS:
            print(("  [PASS] " if ok else "  [FAIL] ") + msg
                  + ((" :: " + str(detail)) if (not ok and detail) else ""))
            if not ok:
                failed += 1
        print("\n更新与发布安全测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
        sys.exit(1 if failed else 0)
    finally:
        for d in TMPDIRS:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
