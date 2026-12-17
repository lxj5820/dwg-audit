# -*- coding: utf-8 -*-
"""中文读回回归：按真实 $ACADVER 分派编码后，四个 DXF 版本的中文都能被 ezdxf 正确读回。

用法:
    python tests/test_dwg2dxf_normalize_readback.py

覆盖（每版本 R2000/R2007/R2010/R2013，真实文件头 AC1015/AC1021/AC1024/AC1027）：
  1. 真实文件头核实：ezdxf 生成文件的 $ACADVER/$DWGCODEPAGE 实际字节；
  2. 纯 \\U+ 转义 → _normalize_unicode → ezdxf.readfile 读回中文逐字正确；
  3. 转义 + 已有中文混排（新版本混 UTF-8；老版本混 UTF-8 / GBK 两种）→ 读回全对；
  4. 已有中文（无转义）：新版本原生 UTF-8、老版本 UTF-8 注入转码、
     老版本 GBK+ANSI_936 合法文件保持逐字节不动且读回正确；
  5. R2010 注入 GBK 字节（新版乱码输入）→ 转码 UTF-8 后读回全对；
  6. 纯 ASCII 无 ACIS/OLE → 规范化不落盘（逐字节一致、无 .norm.tmp）。

全部离线合成（ezdxf 生成骨架），不联网、不碰真实图纸。
"""
import contextlib
import io
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
PY = sys.executable
sys.path.insert(0, TOOLS)

import ezdxf          # noqa: E402
import dwg2dxf        # noqa: E402

RESULTS = []
TMPDIRS = []

CN1 = "转换测试甲"
CN2 = "信息栏乙段落"
# (ezdxf 版本名, 真实 $ACADVER 期望值, 是否 R2007+)
VERSIONS = [
    ("R2000", b"AC1015", False),
    ("R2007", b"AC1021", True),
    ("R2010", b"AC1024", True),
    ("R2013", b"AC1027", True),
]


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def tmpdir(tag):
    d = tempfile.mkdtemp(prefix="dwg-audit-nread-%s-" % tag)
    TMPDIRS.append(d)
    return d


def build(fmt, texts, tag):
    """ezdxf 生成真实骨架：HEADER($ACADVER/$DWGCODEPAGE) + ENTITIES 两个 TEXT。"""
    doc = ezdxf.new(fmt)
    msp = doc.modelspace()
    for i, t in enumerate(texts):
        msp.add_text(t, height=10).set_placement((i * 100.0, 0.0))
    path = os.path.join(tmpdir(tag), "t.dxf")
    doc.saveas(path)
    return path


def header_of(path):
    raw = open(path, "rb").read()
    ver = re.search(rb"\$ACADVER\r?\n\s*1\r?\n\s*(\S+)", raw)
    cp = re.search(rb"\$DWGCODEPAGE\r?\n\s*3\r?\n\s*(\S+)", raw)
    return (ver.group(1) if ver else None), (cp.group(1) if cp else None), raw


def native_bytes(raw, text):
    """该文件里 text 的原生字节形态（新版本 UTF-8；老版本是 ezdxf 写出的小写 \\U+ 转义）。"""
    for cand in (text.encode("utf-8"),
                 "".join("\\U+%04x" % ord(c) for c in text).encode()):
        if cand in raw:
            return cand
    return None


def esc_bytes(text):
    return "".join("\\U+%04X" % ord(c) for c in text).encode()


def normalize(path):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dwg2dxf._normalize_unicode(path)
    return buf.getvalue()


def read_texts(path):
    doc = ezdxf.readfile(path)
    return [e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT"]


def norm_ok(path):
    return not os.path.exists(path + ".norm.tmp")


# ── 1. 真实文件头核实 ─────────────────────────────────────────

def test_real_headers():
    for fmt, expect, is_new in VERSIONS:
        path = build(fmt, [CN1, CN2], "hdr")
        ver, cp, raw = header_of(path)
        check(ver == expect, "真实文件头 %s 的 $ACADVER=%s（期望 %s）"
              % (fmt, ver.decode() if ver else None, expect.decode()))
        check(cp == b"ANSI_1252", "真实文件头 %s 的 $DWGCODEPAGE=%s（ezdxf 原生）"
              % (fmt, cp.decode() if cp else None))
        native = "utf-8" if CN1.encode("utf-8") in raw else (
            "\\U+小写转义" if native_bytes(raw, CN1) and b"\\U+" in raw else "?")
        if is_new:
            check(native == "utf-8", "%s（新版）原生中文= UTF-8 字节" % fmt, native)
        else:
            check(native != "utf-8", "%s（老版）原生中文= \\U+ 转义（ezdxf dxfreplace）" % fmt,
                  native)


# ── 2. 纯转义 → 读回 ─────────────────────────────────────────

def test_escapes_readback():
    for fmt, expect, is_new in VERSIONS:
        path = build(fmt, [CN1, CN2], "esc")
        _, _, raw = header_of(path)
        for t in (CN1, CN2):
            nb = native_bytes(raw, t)
            raw = raw.replace(nb, esc_bytes(t), 1)
        open(path, "wb").write(raw)
        normalize(path)
        out_ver, out_cp, out = header_of(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 纯 \\U+ 转义规范化后 ezdxf 读回逐字正确" % fmt,
              repr(got))
        check(out_ver == expect, "%s 规范化后 $ACADVER 不被改动（%s）"
              % (fmt, out_ver.decode() if out_ver else None))
        if is_new:
            check(CN1.encode("utf-8") in out and out_cp == b"ANSI_65001",
                  "%s 转义解为 UTF-8 字节 + codepage ANSI_65001" % fmt,
                  out_cp.decode() if out_cp else None)
        else:
            check(CN1.encode("gbk") in out and out_cp == b"ANSI_936",
                  "%s 转义解为 GBK 字节 + codepage ANSI_936" % fmt,
                  out_cp.decode() if out_cp else None)
        check(b"\\U+" not in out and norm_ok(path), "%s 无残留转义字面与临时文件" % fmt)


# ── 3. 转义 + 已有中文混排 → 读回 ──────────────────────────────

def test_mixed_readback():
    for fmt, expect, is_new in VERSIONS:
        # A：T1 转义 + T2 保留原生已有中文（新版本原生即 UTF-8）
        path = build(fmt, [CN1, CN2], "mixA")
        _, _, raw = header_of(path)
        raw = raw.replace(native_bytes(raw, CN1), esc_bytes(CN1), 1)
        open(path, "wb").write(raw)
        normalize(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 混排A（转义+原生中文）读回全对" % fmt, repr(got))

        if is_new:
            continue
        # B：T1 转义 + T2 注入 UTF-8 原始中文（老版本非常规输入）
        path = build(fmt, [CN1, CN2], "mixB")
        _, _, raw = header_of(path)
        raw = raw.replace(native_bytes(raw, CN1), esc_bytes(CN1), 1)
        raw = raw.replace(native_bytes(raw, CN2), CN2.encode("utf-8"), 1)
        open(path, "wb").write(raw)
        normalize(path)
        _, cp, out = header_of(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 混排B（转义+UTF-8 中文）转码后读回全对" % fmt, repr(got))
        check(cp == b"ANSI_936" and CN2.encode("gbk") in out,
              "%s 混排B 统一为 GBK 字节 + ANSI_936" % fmt)

        # C：T1 转义 + T2 注入 GBK 原始中文（老版本常规形态）
        path = build(fmt, [CN1, CN2], "mixC")
        _, _, raw = header_of(path)
        raw = raw.replace(native_bytes(raw, CN1), esc_bytes(CN1), 1)
        raw = raw.replace(native_bytes(raw, CN2), CN2.encode("gbk"), 1)
        open(path, "wb").write(raw)
        normalize(path)
        _, cp, out = header_of(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 混排C（转义+GBK 中文）读回全对" % fmt, repr(got))
        check(cp == b"ANSI_936", "%s 混排C codepage 归 ANSI_936" % fmt,
              cp.decode() if cp else None)


# ── 4. 已有中文（无转义）→ 读回 ───────────────────────────────

def test_raw_chinese_readback():
    for fmt, expect, is_new in VERSIONS:
        if is_new:
            # 新版本原生 UTF-8：只归一 codepage，读回本就正确
            path = build(fmt, [CN1, CN2], "rawN")
            normalize(path)
            _, cp, _ = header_of(path)
            got = read_texts(path)
            check(got == [CN1, CN2] and cp == b"ANSI_65001",
                  "%s 原生 UTF-8 中文读回正确 + codepage ANSI_65001" % fmt, repr(got))
            continue
        # 老版本 + UTF-8 中文注入 → 转码 GBK 才能读回
        path = build(fmt, [CN1, CN2], "rawU")
        _, _, raw = header_of(path)
        for t in (CN1, CN2):
            raw = raw.replace(native_bytes(raw, t), t.encode("utf-8"), 1)
        open(path, "wb").write(raw)
        normalize(path)
        _, cp, out = header_of(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s UTF-8 中文转码 GBK 后读回全对" % fmt, repr(got))
        check(cp == b"ANSI_936" and CN1.encode("gbk") in out,
              "%s UTF-8 中文 → GBK 字节 + ANSI_936" % fmt)
        # 老版本 + GBK 中文 + ANSI_936（合法老文件）→ 必须逐字节不动且读回正确
        path = build(fmt, [CN1, CN2], "rawG")
        _, _, raw = header_of(path)
        for t in (CN1, CN2):
            raw = raw.replace(native_bytes(raw, t), t.encode("gbk"), 1)
        raw = re.sub(rb"(\$DWGCODEPAGE\r?\n\s*3\r?\n)[^\r\n]+",
                     lambda m: m.group(1) + b"ANSI_936", raw, count=1)
        open(path, "wb").write(raw)
        before = open(path, "rb").read()
        normalize(path)
        after = open(path, "rb").read()
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 合法 GBK+ANSI_936 文件读回全对" % fmt, repr(got))
        check(before == after and norm_ok(path),
              "%s 合法 GBK+ANSI_936 文件规范化逐字节不动" % fmt)


# ── 5. 新版本注入 GBK（乱码输入）→ 转码读回 ────────────────────

def test_new_version_gbk_heal():
    for fmt, expect, is_new in VERSIONS:
        if not is_new:
            continue
        path = build(fmt, [CN1, CN2], "heal")
        _, _, raw = header_of(path)
        for t in (CN1, CN2):
            raw = raw.replace(t.encode("utf-8"), t.encode("gbk"), 1)
        open(path, "wb").write(raw)
        normalize(path)
        _, cp, out = header_of(path)
        got = read_texts(path)
        check(got == [CN1, CN2], "%s 注入 GBK 字节 → 转码 UTF-8 后读回全对" % fmt, repr(got))
        check(cp == b"ANSI_65001" and CN1.encode("utf-8") in out,
              "%s GBK → UTF-8 字节 + ANSI_65001" % fmt)


# ── 6. 纯 ASCII 无改动 ────────────────────────────────────────

def test_unchanged():
    for fmt, expect, is_new in VERSIONS:
        path = build(fmt, ["plain anchor text"], "same")
        before = open(path, "rb").read()
        normalize(path)
        after = open(path, "rb").read()
        check(before == after and norm_ok(path),
              "%s 纯 ASCII 无 ACIS/OLE：规范化不落盘（逐字节一致）" % fmt)


def main():
    test_real_headers()
    test_escapes_readback()
    test_mixed_readback()
    test_raw_chinese_readback()
    test_new_version_gbk_heal()
    test_unchanged()

    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg
              + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n中文读回测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
