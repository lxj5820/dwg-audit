# -*- coding: utf-8 -*-
"""dwg-audit 更新清单的签名与验签（Ed25519，纯标准库）。

算法与参考实现取自 RFC 8032 第 6 节的 Python illustration（含第 7.1 节测试向量），
不含任何第三方依赖，发布端与更新端共用同一份代码，保证两端字节口径一致。

签名对象：云端 manifest.json **去掉 signature 字段之后**的规范化 JSON 字节：

    json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

signature 字段结构（写进云端清单）：

    "signature": {
        "alg": "ed25519",
        "key_id": "<公钥 sha256 的前 16 位小写 hex>",
        "value": "<64 字节签名字节的标准 base64>"
    }

命令行（发布方使用；更新端只调用函数）：
    python tools/manifest_crypto.py --genkey <私钥文件>          # 生成密钥对（仅发布方执行）
    python tools/manifest_crypto.py --pubkey <私钥文件>          # 从密钥文件打印公钥 base64
    python tools/manifest_crypto.py --sign <manifest.json> --key <私钥文件> [--out <路径>]
    python tools/manifest_crypto.py --verify <manifest.json> --pubkey <公钥文本或文件>

密钥文件格式：JSON（{"private_key": <hex64>, "public_key": <base64>, "key_id": ...}），
也直接接受 64 位 hex 私钥 / 32 字节 base64 公钥的裸文本。

安全边界（如实说明）：
  · 这是 RFC 参考实现，不是恒定时间实现，也没有经过独立密码学审计。
    本场景是「本机校验发布方清单」，风险可接受；如发布方要求，可换成
    cryptography 等经过审计的库，接口保持不变。
  · 私钥只应由发布方在自己的机器上生成与保存，测试用的临时密钥不得用于发布。
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import sys
from typing import Any, Dict, Optional, Tuple

ALG = "ed25519"

# ---------------------------------------------------------------- Ed25519（RFC 8032 §6）
_p = 2**255 - 19
_q = 2**252 + 27742317777372353535851937790883648493
_d = (-121665 * pow(121666, _p - 2, _p)) % _p
_modp_sqrt_m1 = pow(2, (_p - 1) // 4, _p)
_g_y = (4 * pow(5, _p - 2, _p)) % _p


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _p:
        return None
    x2 = (y * y - 1) * pow(_d * y * y + 1, _p - 2, _p) % _p
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p != 0:
        x = x * _modp_sqrt_m1 % _p
    if (x * x - x2) % _p != 0:
        return None
    if (x & 1) != sign:
        x = _p - x
    return x


_g_x = _recover_x(_g_y, 0)
if _g_x is None:                                     # pragma: no cover - 常量自检
    raise RuntimeError("Ed25519 基点初始化失败")
_G = (_g_x, _g_y, 1, _g_x * _g_y % _p)


def _point_add(P, Q):
    A, B = (P[1] - P[0]) * (Q[1] - Q[0]) % _p, (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C, D = 2 * P[3] * Q[3] * _d % _p, 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _point_mul(s: int, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _point_add(Q, P)
        P = _point_add(P, P)
        s >>= 1
    return Q


def _point_equal(P, Q) -> bool:
    if (P[0] * Q[2] - Q[0] * P[2]) % _p != 0:
        return False
    if (P[1] * Q[2] - Q[1] * P[2]) % _p != 0:
        return False
    return True


def _point_compress(P) -> bytes:
    zinv = pow(P[2], _p - 2, _p)
    x = P[0] * zinv % _p
    y = P[1] * zinv % _p
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _point_decompress(s: bytes):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _p)


def _secret_expand(secret: bytes) -> Tuple[int, bytes]:
    if len(secret) != 32:
        raise ValueError("Ed25519 私钥必须是 32 字节")
    h = _sha512(secret)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


# ---------------------------------------------------------------- 对外接口
def generate_keypair() -> Tuple[str, str]:
    """生成一次性密钥对，返回 (私钥 hex64, 公钥 base64)。仅发布方/测试使用。"""
    import secrets

    secret = secrets.token_bytes(32)
    return secret.hex(), public_key_of(secret)


def public_key_of(secret: bytes) -> str:
    a, _prefix = _secret_expand(secret)
    return base64.b64encode(_point_compress(_point_mul(a, _G))).decode("ascii")


def key_id(pub: bytes) -> str:
    return hashlib.sha256(pub).hexdigest()[:16]


def sign_payload(payload: bytes, secret: bytes) -> bytes:
    """对原始字节签名，返回 64 字节签名。"""
    a, prefix = _secret_expand(secret)
    A = _point_compress(_point_mul(a, _G))
    r = int.from_bytes(_sha512(prefix + payload), "little") % _q
    Rs = _point_compress(_point_mul(r, _G))
    h = int.from_bytes(_sha512(Rs + A + payload), "little") % _q
    s = (r + h * a) % _q
    return Rs + int.to_bytes(s, 32, "little")


def verify_payload(payload: bytes, signature: bytes, pub: bytes) -> bool:
    if len(pub) != 32 or len(signature) != 64:
        return False
    A = _point_decompress(pub)
    if not A:
        return False
    Rs = signature[:32]
    R = _point_decompress(Rs)
    if not R:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _q:
        return False
    h = int.from_bytes(_sha512(Rs + pub + payload), "little") % _q
    return _point_equal(_point_mul(s, _G), _point_add(R, _point_mul(h, A)))


# ---------------------------------------------------------------- 清单层
def canonical_payload(manifest: Dict[str, Any]) -> bytes:
    """签名/验签的统一字节口径：去掉 signature 字段后的规范化 JSON。"""
    obj = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sign_manifest(manifest: Dict[str, Any], secret: bytes) -> Dict[str, Any]:
    pub = public_key_of(secret)
    pub_bytes = base64.b64decode(pub)
    sig = sign_payload(canonical_payload(manifest), secret)
    out = dict(manifest)
    out["signature"] = {
        "alg": ALG,
        "key_id": key_id(pub_bytes),
        "value": base64.b64encode(sig).decode("ascii"),
    }
    return out


def verify_manifest(manifest: Dict[str, Any], pub: bytes) -> Tuple[bool, str]:
    """返回 (是否通过, 原因)。不通过时原因用中文写清楚是哪一步失败。"""
    sig = manifest.get("signature")
    if not isinstance(sig, dict) or not sig.get("value"):
        return False, "清单缺少 signature 字段"
    alg = str(sig.get("alg") or "").strip().lower()
    if alg != ALG:
        return False, "不支持的签名算法：%r（只支持 %s）" % (alg, ALG)
    declared = str(sig.get("key_id") or "").strip().lower()
    actual = key_id(pub)
    if declared and declared != actual:
        return False, "签名 key_id=%s 与本地公钥 %s 不一致" % (declared, actual)
    try:
        raw_sig = base64.b64decode(str(sig["value"]), validate=True)
    except (binascii.Error, ValueError) as exc:
        return False, "签名不是合法 base64：%s" % exc
    if not verify_payload(canonical_payload(manifest), raw_sig, pub):
        return False, "签名与清单内容不匹配（清单被改动或签名来自其他密钥）"
    return True, "ok"


# ---------------------------------------------------------------- 密钥解析
def parse_public_key(text: str) -> bytes:
    """接受：密钥 JSON 文件内容 / 64 位 hex / 32 字节 base64。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("公钥为空")
    if raw.startswith("-----BEGIN"):
        raise ValueError("暂不支持 PEM 公钥，请使用 base64/hex 或密钥 JSON 文件")
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("公钥 JSON 解析失败：%s" % exc) from exc
        for field in ("public_key", "pubkey", "public"):
            if obj.get(field):
                return parse_public_key(str(obj[field]))
        raise ValueError("公钥 JSON 里没有 public_key 字段")
    try:
        data = base64.b64decode(raw, validate=True)
        if len(data) == 32:
            return data
    except (binascii.Error, ValueError):
        pass
    try:
        data = bytes.fromhex(raw)
    except ValueError as exc:
        raise ValueError("公钥既不是 32 字节 base64 也不是 64 位 hex") from exc
    if len(data) != 32:
        raise ValueError("公钥 hex 长度必须是 64 位（32 字节），实际 %d 字节" % len(data))
    return data


def parse_private_key(text: str) -> bytes:
    """接受：密钥 JSON 文件内容 / 64 位 hex 私钥 / 32 字节 base64。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("私钥为空")
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("私钥 JSON 解析失败：%s" % exc) from exc
        for field in ("private_key", "privkey", "secret"):
            if obj.get(field):
                return parse_private_key(str(obj[field]))
        raise ValueError("私钥 JSON 里没有 private_key 字段")
    try:
        data = base64.b64decode(raw, validate=True)
        if len(data) == 32:
            return data
    except (binascii.Error, ValueError):
        pass
    try:
        data = bytes.fromhex(raw)
    except ValueError as exc:
        raise ValueError("私钥既不是 32 字节 base64 也不是 64 位 hex") from exc
    if len(data) != 32:
        raise ValueError("私钥 hex 长度必须是 64 位（32 字节），实际 %d 字节" % len(data))
    return data


def load_key_file(path: str) -> str:
    with open(os.path.expanduser(path), encoding="utf-8") as fh:
        return fh.read().strip()


# ---------------------------------------------------------------- 命令行
def _cli(argv=None) -> int:
    ap = argparse.ArgumentParser(description="dwg-audit 更新清单签名工具（Ed25519）")
    ap.add_argument("--genkey", metavar="FILE", help="生成密钥对并写入 FILE（仅发布方使用）")
    ap.add_argument("--pubkey", metavar="FILE", help="从密钥文件打印公钥 base64")
    ap.add_argument("--sign", metavar="FILE", help="对清单 JSON 签名")
    ap.add_argument("--verify", metavar="FILE", help="校验清单 JSON 签名")
    ap.add_argument("--key", metavar="FILE", help="签名用私钥文件")
    ap.add_argument("--out", metavar="FILE", help="签名结果输出路径（默认覆盖 --sign 的文件）")
    args = ap.parse_args(argv)

    if args.genkey:
        priv_hex, pub_b64 = generate_keypair()
        payload = {
            "private_key": priv_hex,
            "public_key": pub_b64,
            "key_id": key_id(base64.b64decode(pub_b64)),
            "note": "dwg-audit 发布方签名私钥，禁止提交到仓库、禁止外发",
        }
        path = os.path.expanduser(args.genkey)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        print("公钥（写进客户端 manifest.json 的 update.public_key）：")
        print(pub_b64)
        print("私钥已写入：%s" % path)
        return 0

    if args.pubkey:
        secret = parse_private_key(load_key_file(args.pubkey))
        print(public_key_of(secret))
        return 0

    if args.sign:
        if not args.key:
            print("[x] --sign 需要 --key <私钥文件>", file=sys.stderr)
            return 2
        secret = parse_private_key(load_key_file(args.key))
        with open(args.sign, encoding="utf-8") as fh:
            manifest = json.load(fh)
        signed = sign_manifest(manifest, secret)
        out = args.out or args.sign
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(signed, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print("已签名：%s（key_id=%s）" % (out, signed["signature"]["key_id"]))
        return 0

    if args.verify:
        if not args.pubkey:
            print("[x] --verify 需要 --pubkey <公钥或密钥文件>", file=sys.stderr)
            return 2
        pub = parse_public_key(load_key_file(args.pubkey))
        with open(args.verify, encoding="utf-8") as fh:
            manifest = json.load(fh)
        ok, reason = verify_manifest(manifest, pub)
        print(("签名有效" if ok else "签名无效") + "：" + reason)
        return 0 if ok else 1

    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
