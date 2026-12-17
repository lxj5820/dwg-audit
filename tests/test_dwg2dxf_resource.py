# -*- coding: utf-8 -*-
"""大图资源控制回归：引擎按需定位 + 流式处理等价性 + 渲染并发内存封顶。

用法:
    python tests/test_dwg2dxf_resource.py

覆盖:
  1. --engine oda / 未知引擎绝不触发 find_cadcraft（它未命中会联网自动下载）；
  2. strip_ole / _strip_acis / iter_frames / _normalize_unicode 的流式实现
     与旧版整文件算法逐字节一致（旧算法参考实现内嵌于本测试，锁定语义）；
  3. render_pages._workers 的显式覆盖与可用内存封顶；
  4. 编码错乱图纸（ezdxf 读出代理字符）不再让分页写 pages.json 崩溃。

全部离线、合成数据，不涉及真实图纸、不联网。
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
RENDER_PY = os.path.join(TOOLS, "render_pages.py")
PY = sys.executable
sys.path.insert(0, TOOLS)

import dwg2dxf          # noqa: E402
import ole as ole_mod   # noqa: E402
import render_pages     # noqa: E402

RESULTS = []
TMPDIRS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def tmpdir(tag):
    d = tempfile.mkdtemp(prefix="dwg-audit-res-%s-" % tag)
    TMPDIRS.append(d)
    return d


# ── 旧版（整文件）参考实现：锁定流式改造的输出一致性 ──────────────

def ref_strip_ole(data):
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    lines = data.split(eol)
    kept, removed, dropped = [], {}, 0
    i, n = 0, len(lines)
    while i + 1 < n:
        if lines[i].strip() == b"0" and lines[i + 1].strip() in dwg2dxf.DROP_TYPES:
            typ = lines[i + 1].strip().decode()
            start = i
            i += 2
            while i + 1 < n and lines[i].strip() != b"0":
                i += 2
            removed[typ] = removed.get(typ, 0) + 1
            dropped += sum(len(x) + len(eol) for x in lines[start:i])
            continue
        kept.append(lines[i])
        kept.append(lines[i + 1])
        i += 2
    if i < n:
        kept.append(lines[i])
    return eol.join(kept), removed, dropped


def ref_strip_acis(data):
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    lines = data.split(eol)
    kept, i, n, rm = [], 0, len(lines), 0
    while i + 1 < n:
        if lines[i].strip() == b"0" and lines[i + 1].strip() in dwg2dxf.ACIS_TYPES:
            rm += 1
            i += 2
            while i + 1 < n and lines[i].strip() != b"0":
                i += 2
            continue
        kept.append(lines[i])
        kept.append(lines[i + 1])
        i += 2
    if i < n:
        kept.append(lines[i])
    return eol.join(kept), rm


def ref_iter_frames(path):
    with open(path, "rb") as fh:
        head = fh.read(65536)
        fh.seek(0)
        data = fh.read()
    eol = b"\r\n" if b"\r\n" in head else b"\n"
    lines = data.split(eol)
    i, n = 0, len(lines)
    while i + 1 < n:
        if lines[i].strip() == b"0" and lines[i + 1].strip() in ole_mod.OLE_TYPES:
            typ = lines[i + 1].strip().decode()
            i += 2
            hexs, box, handle = [], {}, None
            while i + 1 < n and lines[i].strip() != b"0":
                code = lines[i].strip()
                val = lines[i + 1].strip()
                if code == b"310":
                    hexs.append(val)
                elif code == b"5":
                    handle = val.decode("ascii", "replace")
                elif code in (b"10", b"20", b"11", b"21", b"70", b"71", b"72", b"73", b"90"):
                    box[code.decode()] = val.decode("ascii", "replace")
                i += 2
            blob = b""
            if hexs:
                try:
                    blob = bytes.fromhex(b"".join(hexs).decode("ascii"))
                except ValueError as exc:
                    yield handle, typ, box, b"", "310 分块非十六进制：%s" % exc
                    continue
            yield handle, typ, box, blob, None
            continue
        i += 2


def ref_normalize(path):
    """整文件参考实现：与流式 _normalize_unicode 同一决策（锁定语义）。

    分派规则与 tools/dwg2dxf.py 一致：以 $ACADVER 分新老版本，
    新版本（AC1021+）按 UTF-8 归一，老版本按 GBK/codepage 归一。
    """
    data = open(path, "rb").read()
    orig = data
    data, n_acis = ref_strip_acis(data)
    m = dwg2dxf._ACADVER_RE.search(data)
    is_new = bool(m) and m.group(1) >= b"AC1021"
    saw_u = b"\\U+" in data or b"\\u+" in data
    try:
        data.decode("utf-8")
        u8_ok = True
    except UnicodeDecodeError:
        u8_ok = False
    has_hi = any(b >= 0x80 for b in data)
    mode = esc = tc = None
    if saw_u:
        if is_new:
            mode, esc = b"ANSI_65001", "utf-8"
            tc = None if u8_ok else "to_utf8"
        else:
            mode, esc = b"ANSI_936", "gbk"
            tc = "to_gbk" if (u8_ok and has_hi) else None
    elif is_new and not u8_ok and has_hi:
        mode, tc = b"ANSI_65001", "to_utf8"
    elif u8_ok and has_hi:
        mode = b"ANSI_65001" if is_new else b"ANSI_936"
        tc = None if is_new else "to_gbk"
    if mode is None and not n_acis:
        return
    if tc:
        # 逐 \n 切块（\n 不会出现在 UTF-8/GBK 多字节字符内部），重组后与原字节等长对应
        fn = dwg2dxf._TC_FUNCS[tc]
        data = b"\n".join(fn(p) for p in data.split(b"\n"))
    if esc:
        data = dwg2dxf._UNICODE_ESC.sub(dwg2dxf._esc_decoder(esc), data)
    if mode:
        data = dwg2dxf._CODEPAGE_RE.sub(lambda mm: mm.group(1) + mode, data, count=1)
    if data != orig:
        with open(path, "wb") as fh:
            fh.write(data)


# ── 合成样例 ────────────────────────────────────────────────

def build_dxf(eol=b"\r\n", ole=True, acis=True, odd_tail=False,
              utf8_cn=None, gbk_cn=None, uplus=None, bad_hex=False, end_eol=True,
              acadver=b"AC1027"):
    """组码对结构的合成 DXF 字节（与真实结构同构，纯 ASCII/GBK/UTF-8 可控）。

    acadver：真实文件头 $ACADVER（默认 AC1027=R2013；AC1015=R2000 等）。
    uplus/utf8_cn/gbk_cn 可组合给出（同一值行混排转义与原始中文）。
    """
    p = []

    def tag(code, val):
        p.append(code)
        p.append(val)

    tag(b"0", b"SECTION"); tag(b"2", b"HEADER")
    tag(b"9", b"$ACADVER"); tag(b"1", acadver)
    tag(b"9", b"$DWGCODEPAGE"); tag(b"3", b"ANSI_1252")
    tag(b"0", b"ENDSEC")
    tag(b"0", b"SECTION"); tag(b"2", b"ENTITIES")
    tag(b"0", b"TEXT"); tag(b"8", b"0")
    tag(b"10", b"100"); tag(b"20", b"200"); tag(b"40", b"250")
    if uplus is not None or utf8_cn is not None or gbk_cn is not None:
        val = b""
        if uplus is not None:
            val += uplus             # 字面 \U+ 转义
        if utf8_cn is not None:
            val += utf8_cn           # UTF-8 中文字节
        if gbk_cn is not None:
            val += gbk_cn            # GBK 中文字节（对 UTF-8 解码非法）
        tag(b"1", val)
    else:
        tag(b"1", b"plain text")
    if ole:
        tag(b"0", b"OLE2FRAME"); tag(b"8", b"OLE")
        tag(b"10", b"1000"); tag(b"20", b"2000")
        tag(b"11", b"3000"); tag(b"21", b"4000"); tag(b"90", b"16")
        payload = bytes(range(16)).hex()
        if bad_hex:
            tag(b"310", b"zz-not-hex")
        else:
            tag(b"310", payload[:8].encode()); tag(b"310", payload[8:].encode())
        tag(b"0", b"LINE"); tag(b"8", b"0"); tag(b"10", b"1"); tag(b"20", b"2")
    if acis:
        tag(b"0", b"REGION"); tag(b"8", b"3D"); tag(b"10", b"0")
        tag(b"1", b"ACIS SAT \xfe\xfd non-ascii payload")
        tag(b"0", b"LWPOLYLINE"); tag(b"8", b"0"); tag(b"10", b"3"); tag(b"20", b"4")
    if ole:
        tag(b"0", b"OLEFRAME"); tag(b"10", b"0"); tag(b"20", b"0")   # 无 310 的 OLEFRAME
        tag(b"0", b"CIRCLE"); tag(b"10", b"5"); tag(b"20", b"5"); tag(b"40", b"2")
        tag(b"0", b"OLE2FRAME"); tag(b"8", b"OLE")                    # 连续第二条 OLE2FRAME
        tag(b"10", b"7"); tag(b"20", b"8"); tag(b"11", b"9"); tag(b"21", b"10")
        tag(b"310", b"00ff")
        tag(b"0", b"LINE"); tag(b"10", b"11"); tag(b"20", b"12")
    tag(b"0", b"ENDSEC"); tag(b"0", b"EOF")
    data = eol.join(p) + (eol if end_eol else b"")
    if odd_tail:
        data += b"999"   # 孤立尾行：无行尾
    return data


# ── 1. 引擎按需定位 ──────────────────────────────────────────

def test_engine_lazy():
    orig = {k: getattr(dwg2dxf, k) for k in
            ("find_cadcraft", "find_oda", "_with_cadcraft", "_with_oda")}
    calls = []

    def bomb_cc():
        calls.append("find_cadcraft")
        raise AssertionError("find_cadcraft 不应被调用（会触发联网下载）")

    def none_cc():
        calls.append("find_cadcraft")
        return None

    def ok_cc():
        calls.append("find_cadcraft")
        return r"C:\fake\cadcraft-cli.exe"

    def none_oda():
        calls.append("find_oda")
        return None

    def ok_oda():
        calls.append("find_oda")
        return r"C:\fake\ODAFileConverter.exe"

    def no_output(*a, **k):
        calls.append("convert-call")
        return []

    try:
        # 1) --engine oda：find_cadcraft 绝不触发；ODA 缺失时报原有的「没有任何可用」
        dwg2dxf.find_cadcraft = bomb_cc
        dwg2dxf.find_oda = none_oda
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("oda1"), engine="oda")
            check(False, "--engine oda + ODA 缺失应 SystemExit")
        except SystemExit as ex:
            check("没有任何可用的 DWG 转换器" in str(ex),
                  "--engine oda + ODA 缺失报「没有任何可用的 DWG 转换器」", str(ex)[:120])
        check(calls == ["find_oda"], "--engine oda 只定位 ODA，不碰 find_cadcraft", calls)

        # 2) --engine oda + ODA 可用：走 ODA 转换，仍不碰 find_cadcraft
        calls.clear()
        dwg2dxf.find_oda = ok_oda
        dwg2dxf._with_oda = lambda *a, **k: (calls.append("with-oda") or [])
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("oda2"), engine="oda")
            check(False, "--engine oda 未产出 DXF 应 SystemExit")
        except SystemExit as ex:
            check("转换失败" in str(ex) and "oda: 未产出 DXF" in str(ex),
                  "--engine oda 未产出 DXF 报「转换失败 + oda: 未产出 DXF」", str(ex)[:160])
        check("find_cadcraft" not in calls and "with-oda" in calls,
              "--engine oda 成功定位并调用 ODA，未调用 find_cadcraft", calls)

        # 3) --engine cadcraft 缺失：报原文，且不为此去定位 ODA
        calls.clear()
        dwg2dxf.find_cadcraft = none_cc
        dwg2dxf.find_oda = none_oda     # 若被调用会记进 calls
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("cc1"), engine="cadcraft")
            check(False, "--engine cadcraft 缺失应 SystemExit")
        except SystemExit as ex:
            check("没找到 cadcraft-cli" in str(ex),
                  "--engine cadcraft 缺失报「没找到 cadcraft-cli」", str(ex)[:120])
        check(calls == ["find_cadcraft"], "--engine cadcraft 缺失时未定位 ODA", calls)

        # 4) 未知引擎：报原文，且两个定位函数都不触发
        calls.clear()
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("bad"), engine="typo")
            check(False, "未知引擎应 SystemExit")
        except SystemExit as ex:
            check("未知引擎：typo" in str(ex), "未知引擎报原文", str(ex)[:120])
        check(calls == [], "未知引擎不触发任何定位（不下载）", calls)

        # 5) auto 双缺失：报「没有任何可用」，两个都定位过（auto 需要回退链）
        calls.clear()
        dwg2dxf.find_cadcraft = none_cc
        dwg2dxf.find_oda = none_oda
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("auto1"), engine="auto")
            check(False, "auto 双缺失应 SystemExit")
        except SystemExit as ex:
            check("没有任何可用的 DWG 转换器" in str(ex),
                  "auto 双缺失报「没有任何可用的 DWG 转换器」", str(ex)[:160])
        check(calls == ["find_cadcraft", "find_oda"],
              "auto 双缺失时两个引擎各定位一次", calls)

        # 6) auto cadcraft 失败后回退 ODA（原回退语义保持）
        calls.clear()
        dwg2dxf.find_cadcraft = ok_cc
        dwg2dxf.find_oda = none_oda
        dwg2dxf._with_cadcraft = no_output
        try:
            dwg2dxf.convert("fake.dwg", tmpdir("auto2"), engine="auto")
            check(False, "auto 全失败应 SystemExit")
        except SystemExit as ex:
            check("转换失败" in str(ex) and "cadcraft: 未产出 DXF" in str(ex),
                  "auto cadcraft 失败报「转换失败 + cadcraft: 未产出 DXF」", str(ex)[:200])
        check("find_cadcraft" in calls and "find_oda" in calls,
              "auto 回退链在 cadcraft 失败后仍会定位 ODA", calls)
    finally:
        for k, v in orig.items():
            setattr(dwg2dxf, k, v)


# ── 2. 流式处理与旧版逐字节一致 ───────────────────────────────

def test_strip_equivalence():
    for eol, tag in ((b"\r\n", "CRLF"), (b"\n", "LF")):
        for odd in (False, True):
            for ole in (True, False):
                data = build_dxf(eol=eol, ole=ole, acis=True, odd_tail=odd)
                ref_bytes, ref_rm, ref_drop = ref_strip_ole(data)
                got_bytes, got_rm, got_drop = dwg2dxf.strip_ole(data)
                name = "strip_ole 等价 %s ole=%s 尾行=%s" % (tag, ole, odd)
                check(got_bytes == ref_bytes, name + "（字节）",
                      "len %d vs %d" % (len(got_bytes), len(ref_bytes)))
                check(got_rm == ref_rm, name + "（条数）", "%r vs %r" % (got_rm, ref_rm))
                if not odd:   # 无行尾的孤立行不参与 dropped 字节统计差异
                    check(got_drop == ref_drop, name + "（丢弃字节）",
                          "%r vs %r" % (got_drop, ref_drop))
                got_acis, got_n = dwg2dxf._strip_acis(data)
                ref_acis, ref_n = ref_strip_acis(data)
                check(got_acis == ref_acis and got_n == ref_n,
                      "strip_acis 等价 %s 尾行=%s" % (tag, odd),
                      "rm %r vs %r" % (got_n, ref_n))

    # bad hex：iter_frames 的错误路径也要与旧版一致
    d = tmpdir("badhex")
    path = os.path.join(d, "bad.dxf")
    open(path, "wb").write(build_dxf(ole=True, bad_hex=True, acis=False))
    got = list(ole_mod.iter_frames(path))
    ref = list(ref_iter_frames(path))
    check(got == ref, "iter_frames bad-hex 错误路径等价", "%r vs %r" % (got, ref))


def test_iter_frames_and_extract():
    for eol, tag in ((b"\r\n", "CRLF"), (b"\n", "LF")):
        for odd in (False, True):
            d = tmpdir("frames")
            path = os.path.join(d, "t.dxf")
            open(path, "wb").write(build_dxf(eol=eol, odd_tail=odd, ole=True, acis=True))
            got = list(ole_mod.iter_frames(path))
            ref = list(ref_iter_frames(path))
            check(got == ref, "iter_frames 等价 %s 尾行=%s" % (tag, odd),
                  "%d vs %d 条" % (len(got), len(ref)))
            if not odd:
                check(len(got) == 3, "样例含 3 条 OLE 实体", len(got))
                check(got[0][3] == bytes(range(16)), "310 分块拼接出原始载荷",
                      got[0][3])
    # extract 端到端（走流式 iter_frames）：manifest 落盘、条数正确
    d = tmpdir("extract")
    path = os.path.join(d, "t.dxf")
    open(path, "wb").write(build_dxf(ole=True, acis=True))
    out = os.path.join(d, "out")
    os.makedirs(out)
    with contextlib.redirect_stdout(io.StringIO()):
        m = ole_mod.extract(path, out)
    check(m["count"] == 3 and len(m["frames"]) == 3,
          "ole.extract 流式扫描出 3 条记录", m.get("count"))
    check(os.path.isfile(os.path.join(out, "ole", "manifest.json")),
          "ole.extract 写出 manifest.json")


def test_lighten_equivalence():
    for keep_raw in (False, True):
        d = tmpdir("lighten")
        path = os.path.join(d, "drawing.dxf")
        data = build_dxf(ole=True, acis=True)
        open(path, "wb").write(data)
        with contextlib.redirect_stdout(io.StringIO()):
            dwg2dxf._lighten(path, keep_raw=keep_raw, keep_ole=False, extract_ole=False)
        ref_bytes, _, _ = ref_strip_ole(data)
        got = open(path, "rb").read()
        check(got == ref_bytes, "_lighten 流式剥离等价 keep_raw=%s" % keep_raw,
              "len %d vs %d" % (len(got), len(ref_bytes)))
        if keep_raw:
            raw = open(os.path.join(d, "raw", "drawing.dxf"), "rb").read()
            check(raw == data, "keep_raw=True 原件进 raw/ 且逐字节一致")
        check(not os.path.exists(path + ".strip.tmp"), "无 .strip.tmp 残留")
    # 无 OLE 的文件：快速路径不动原文件
    d = tmpdir("lighten2")
    path = os.path.join(d, "drawing.dxf")
    data = build_dxf(ole=False, acis=True)
    open(path, "wb").write(data)
    with contextlib.redirect_stdout(io.StringIO()):
        dwg2dxf._lighten(path, keep_raw=True, keep_ole=False, extract_ole=False)
    check(open(path, "rb").read() == data, "无 OLE 字样的文件原样不动")


def test_normalize_equivalence():
    cases = {
        "无改动(ASCII)": dict(utf8_cn=None, gbk_cn=None, uplus=None),
        "UTF8中文+1252": dict(utf8_cn="中文测试".encode("utf-8")),
        "GBK字节(AC1027转码)": dict(gbk_cn="\u4e2d\u6587".encode("gbk")),
        "U+转义": dict(uplus=b"\\U+4E2D\\U+6587"),
        "小写u+转义": dict(uplus=b"\\u4e2d\\u6587"),
        "ACIS+UTF8中文": dict(acis=True, utf8_cn="图框文字".encode("utf-8")),
        "ACIS仅": dict(utf8_cn=None, gbk_cn=None, uplus=None, ole=False),
        # 按真实 $ACADVER 分派的新老版本矩阵（返修①）
        "R2000 U+转义": dict(uplus=b"\\U+4E2D\\U+6587", acadver=b"AC1015"),
        "R2000 转义+UTF8混排": dict(uplus=b"\\U+4E2D",
                                     utf8_cn="文混排测试".encode("utf-8"), acadver=b"AC1015"),
        "R2000 转义+GBK混排": dict(uplus=b"\\U+4E2D",
                                    gbk_cn="文混排测试".encode("gbk"), acadver=b"AC1015"),
        "R2000 UTF8中文": dict(utf8_cn="中文测试".encode("utf-8"), acadver=b"AC1015"),
        "R2000 GBK中文(不动)": dict(gbk_cn="中文测试".encode("gbk"), acadver=b"AC1015"),
        "R2013 转义+UTF8混排": dict(uplus=b"\\U+4E2D",
                                     utf8_cn="文混排测试".encode("utf-8"), acadver=b"AC1027"),
        "R2013 转义+GBK混排": dict(uplus=b"\\U+4E2D",
                                    gbk_cn="文混排测试".encode("gbk"), acadver=b"AC1027"),
        "R2013 GBK字节(转码)": dict(gbk_cn="中文测试".encode("gbk"), acadver=b"AC1027"),
        "R2013 小写转义": dict(uplus=b"\\u4e2d\\u6587", acadver=b"AC1027"),
    }
    for name, kw in cases.items():
        d = tmpdir("norm")
        a = os.path.join(d, "ref.dxf")
        b = os.path.join(d, "got.dxf")
        data = build_dxf(**kw)
        open(a, "wb").write(data)
        open(b, "wb").write(data)
        with contextlib.redirect_stdout(io.StringIO()):
            ref_normalize(a)
            dwg2dxf._normalize_unicode(b)
        ra, rb = open(a, "rb").read(), open(b, "rb").read()
        check(ra == rb, "normalize 等价：" + name,
              "len %d vs %d" % (len(ra), len(rb)))
        check(not os.path.exists(b + ".norm.tmp"), "normalize 无临时文件残留：" + name)
    # 语义抽查：按真实 $ACADVER 分派的结果确实生效
    d = tmpdir("norm2")

    def run_norm(kw, name):
        p = os.path.join(d, name + ".dxf")
        open(p, "wb").write(build_dxf(**kw))
        with contextlib.redirect_stdout(io.StringIO()):
            dwg2dxf._normalize_unicode(p)
        return open(p, "rb").read()

    # AC1027（R2013，按 UTF-8 读回）：转义 → UTF-8 字节 + ANSI_65001
    out = run_norm(dict(uplus=b"\\U+4E2D\\U+6587"), "esc13")
    check("中文".encode("utf-8") in out and b"ANSI_65001" in out,
          "\\U+ 分支（AC1027）：UTF-8 中文 + codepage ANSI_65001")
    check(b"\\U+" not in out, "\\U+ 转义已全部解码（AC1027）")
    # AC1015（R2000，按 codepage 读回）：转义 → GBK 字节 + ANSI_936（老行为保持）
    out1 = run_norm(dict(uplus=b"\\U+4E2D\\U+6587", acadver=b"AC1015"), "esc15")
    check("中文".encode("gbk") in out1 and b"ANSI_936" in out1,
          "\\U+ 分支（AC1015）：GBK 中文 + codepage ANSI_936")
    check(b"\\U+" not in out1, "\\U+ 转义已全部解码（AC1015）")
    # UTF-8 分支：AC1027 纯 codepage 归一、字节不动
    out2 = run_norm(dict(utf8_cn="中文测试".encode("utf-8")), "utf8_13")
    check(b"ANSI_65001" in out2, "UTF-8 分支（AC1027）：codepage 改 ANSI_65001")
    check("中文测试".encode("utf-8") in out2, "UTF-8 中文字节保持不变（AC1027）")
    # UTF-8 分支：AC1015 转码 GBK + ANSI_936（老版本唯一能正确读回的形态）
    out3 = run_norm(dict(utf8_cn="中文测试".encode("utf-8"), acadver=b"AC1015"), "utf8_15")
    check("中文测试".encode("gbk") in out3 and b"ANSI_936" in out3,
          "UTF-8 中文（AC1015）→ GBK 字节 + codepage ANSI_936")
    check(b"ANSI_65001" not in out3, "AC1015 不落 ANSI_65001（会读回 cp1252 乱码）")


# ── 3. 渲染并发内存封顶 ──────────────────────────────────────

def test_workers():
    old_env = os.environ.pop("DWG_AUDIT_WORKERS", None)
    old_avail = render_pages._avail_mem_mb
    try:
        os.environ["DWG_AUDIT_WORKERS"] = "2"
        check(render_pages._workers() == 2, "DWG_AUDIT_WORKERS=2 → 2 进程")
        check(render_pages._workers(r"C:\nonexistent\big.dxf") == 2,
              "显式指定时不受内存封顶影响")
        os.environ["DWG_AUDIT_WORKERS"] = "9"
        check(render_pages._workers() == 4, "DWG_AUDIT_WORKERS=9 → 上限 4")
        del os.environ["DWG_AUDIT_WORKERS"]

        big = os.path.join(tmpdir("w"), "big.dxf")
        open(big, "wb").write(b"0" * (20 * 1048576))   # 20MB 假图纸

        render_pages._avail_mem_mb = lambda: 400        # 内存紧张
        n = render_pages._workers(big)
        check(n == 1, "可用 400MB + 20MB 图纸 → 串行", n)

        render_pages._avail_mem_mb = lambda: 1500       # 900MB 预算 ÷ 384MB → 2
        n = render_pages._workers(big)
        expect = max(1, min(4, os.cpu_count() or 1, 2))
        check(n == expect, "可用 1.5GB + 20MB 图纸 → 2 进程（单核机器 1）", n)

        render_pages._avail_mem_mb = lambda: 30000      # 充足 → 回到 min(4, CPU)
        n = render_pages._workers(big)
        check(n == min(4, os.cpu_count() or 1), "内存充足 → min(4, CPU)", n)

        render_pages._avail_mem_mb = lambda: None        # 查询失败 → 不封顶
        n = render_pages._workers(big)
        check(n == min(4, os.cpu_count() or 1), "内存查询失败 → 维持 min(4, CPU)", n)
    finally:
        render_pages._avail_mem_mb = old_avail
        if old_env is None:
            os.environ.pop("DWG_AUDIT_WORKERS", None)
        else:
            os.environ["DWG_AUDIT_WORKERS"] = old_env


# ── 4. 代理字符图纸不再崩分页 ────────────────────────────────

def test_surrogate_render():
    import ezdxf
    d = tmpdir("surr")
    path = os.path.join(d, "bad.dxf")
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("合成图框-2026")
    blk.add_lwpolyline([(0, 0), (6000, 0), (6000, 4300), (0, 4300)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("合成图框-2026", (0, 0))
    msp.add_text("分页锚点目标", height=80).set_placement((1200, 2200))
    doc.saveas(path)
    raw = open(path, "rb").read()
    cn_pairs = [("合成图框-2026", None), ("分页锚点目标", None)]
    replaced = 0
    for text, _ in cn_pairs:
        u = text.encode("utf-8")
        g = text.encode("gbk")
        replaced += raw.count(u)
        raw = raw.replace(u, g)
    check(replaced >= 3, "样例已注入 GBK 字节（块名×2+文字×1）", replaced)
    open(path, "wb").write(raw)

    out = os.path.join(d, "out")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env.pop("DWG_AUDIT_WORKERS", None)
    cp = subprocess.run([PY, RENDER_PY, path, out], capture_output=True,
                        text=True, encoding="utf-8", errors="replace", env=env,
                        timeout=120)
    pj = os.path.join(out, "pages.json")
    check(cp.returncode == 0, "编码错乱图纸分页不崩溃（rc=0）",
          (cp.stdout + cp.stderr)[-400:])
    if os.path.isfile(pj):
        try:
            data = json.load(open(pj, encoding="utf-8"))
            check(isinstance(data.get("pages"), list) and len(data["pages"]) >= 1,
                  "pages.json 可解析且至少 1 页", len(data.get("pages") or []))
            anchor = data.get("anchor") or ""
            anchor.encode("utf-8")   # strict：含代理字符会抛
            check(True, "anchor 可安全写出 UTF-8")
        except (ValueError, UnicodeEncodeError) as exc:
            check(False, "pages.json 解析/编码", str(exc))
    else:
        check(False, "pages.json 已生成")


def main():
    test_engine_lazy()
    test_strip_equivalence()
    test_iter_frames_and_extract()
    test_lighten_equivalence()
    test_normalize_equivalence()
    test_workers()
    test_surrogate_render()

    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg
              + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n大图资源控制测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
