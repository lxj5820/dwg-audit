# -*- coding: utf-8 -*-
"""DWG → DXF（cadcraft 优先，ODA 回退），转换后剥离 OLE 负载。

用法:
    python dwg2dxf.py <dwg文件或目录> <输出目录> [版本,默认ACAD2018] [--engine auto|cadcraft|oda]

引擎选择:
    cadcraft —— 开源（MIT OR Apache-2.0），跨平台；装了 CADViewer 框架时默认使用
    oda      —— ODA File Converter 便携版（闭源，vendor/odacvt）
    auto     —— 有 cadcraft 用 cadcraft，否则回退 ODA；失败也自动回退

转换后处理:
    DXF 里的 OLE2FRAME（嵌入的 Excel/图片）会带几十 MB 二进制进文件，而审图只读几何与文字。
    默认剥离，原件另存 raw/<stem>.dxf 备查。实测 43MB → 3MB 以内。
"""
import os
import re
import io
import sys
import glob
import codecs
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

DROP_TYPES = (b"OLE2FRAME", b"OLEFRAME")

# ── 中文转义规范化 ──────────────────────────────────────────
# cadcraft 等引擎会把中文写成 \U+XXXX 字面，ezdxf 读入不会自动解码，
# 导致渲染满屏 \U+、信息栏配对失效、视图识别为 0。在转换出口一次性规范化。
# 编码分派以真实文件头 $ACADVER 为准（实测 ezdxf 1.4.5 读回规则）：
#   AC1021+（R2007 起）一律按 UTF-8 读回、无视 $DWGCODEPAGE：
#     \U+ 解成 UTF-8 字节；原始字节非 UTF-8 的按 GBK 转码；codepage → ANSI_65001。
#   老版本按 $DWGCODEPAGE 读回（ANSI_936→gbk；ANSI_65001 会落回 cp1252）：
#     \U+ 解成 GBK 字节；混排的 UTF-8 中文转码成 GBK；codepage → ANSI_936。
#   老版本原始字节本身非 UTF-8（已是 GBK 合法形态）则原样保留。
# 注意不能用 ezdxf.saveas()：它会把 codepage 强制回 ANSI_1252，中文又变回转义。
_UNICODE_ESC = re.compile(rb"\\U\+([0-9A-Fa-f]{4})", re.IGNORECASE)
_ACADVER_RE = re.compile(rb"\$ACADVER[ \t]*\r?\n[ \t]*1[ \t]*\r?\n[ \t]*(AC\d{4})")
_CODEPAGE_RE = re.compile(rb"(\$DWGCODEPAGE\r?\n\s*3\r?\n)[^\r\n]+")
ACIS_TYPES = (b"REGION", b"BODY", b"3DSOLID")


def _iter_raw_pairs(fh):
    """按「码行/值行」成对读取二进制行（保留原始行尾字节）。

    末尾孤立行以 (行, None) 产出。流式处理整文件，内存只与单行长度有关，
    不再随图纸体积增长（旧版整文件 read()+split()，38.5MB 样例峰值 216MB）。
    """
    while True:
        code = fh.readline()
        if not code:
            return
        val = fh.readline()
        yield code, (val or None)


def _drop_records(pairs, types, stats):
    """按对步进，整条丢弃 (0, 类型∈types) 记录，产出保留的原始行。

    删除记录时保持步进 2，直到下一条以码行 0 开头的记录——与旧版
    split(eol) 实现语义一致；行尾原样保留，纯 CRLF/LF 文件逐字节一致。
    stats["removed"] 记各类型条数；stats["dropped"] 记丢弃字节数。
    """
    dropping = False
    for code, val in pairs:
        if val is None:
            yield code, None        # 末尾孤立行：原样保留（旧版 if i < n 分支）
            continue
        is_start = code.strip() == b"0"
        if dropping:
            if is_start:
                dropping = False    # 下一条记录开头：交回常规判定
            else:
                stats["dropped"] += len(code) + len(val)
                continue
        if is_start and val.strip() in types:
            typ = val.strip().decode()
            stats["removed"][typ] = stats["removed"].get(typ, 0) + 1
            stats["dropped"] += len(code) + len(val)
            dropping = True
            continue
        yield code, val


def _file_has_any(path, needles, chunk=1 << 20):
    """分块扫描文件是否出现任一标记（不整文件读入）。OSError 原样抛出。"""
    overlap = max(len(n) for n in needles) - 1
    prev = b""
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(chunk)
            if not buf:
                return False
            hay = prev + buf
            if any(n in hay for n in needles):
                return True
            prev = hay[-overlap:] if overlap else b""


def _strip_acis(data):
    """剥离 ACIS 三维实体（REGION/BODY/3DSOLID）。审图只看 2D，
    且其 SAT 数据可能含非 ASCII，ezdxf 加载时 crypt.decode 会 UnicodeEncodeError。
    按组码对步进删除整条记录，其余与源文件逐字节一致。
    （内存版接口；_normalize_unicode 对大图走文件级流式路径。）"""
    stats = {"removed": {}, "dropped": 0}
    out = io.BytesIO()
    for code, val in _drop_records(_iter_raw_pairs(io.BytesIO(data)), ACIS_TYPES, stats):
        out.write(code)
        if val is not None:
            out.write(val)
    return out.getvalue(), sum(stats["removed"].values())


def _esc_decoder(enc):
    """返回 \\U+XXXX 转义的替换函数：解码为 enc 编码字节（无法编码则原样保留）。"""
    def _decode(m):
        try:
            return chr(int(m.group(1), 16)).encode(enc)
        except (ValueError, UnicodeEncodeError):
            return m.group(0)
    return _decode


def _tc_to_gbk(ln):
    """UTF-8 字节 → GBK（老版本按 codepage 读回需要）；非 UTF-8/转不动则原样保留。

    按行调用安全：UTF-8 多字节与 GBK 双字节都不可能跨 \\n/\\r 分界。
    """
    try:
        return ln.decode("utf-8").encode("gbk")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return ln


def _tc_to_utf8(ln):
    """非 UTF-8 字节按 GBK 转成 UTF-8（AC1021+ 只按 UTF-8 读回）；已是 UTF-8 则原样保留。"""
    try:
        ln.decode("utf-8")
        return ln
    except UnicodeDecodeError:
        pass
    try:
        return ln.decode("gbk").encode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return ln


_TC_FUNCS = {"to_gbk": _tc_to_gbk, "to_utf8": _tc_to_utf8}


def _read_acadver(path, limit=1 << 20):
    """读真实文件头 $ACADVER（HEADER 节恒在 ASCII DXF 开头），未找到返回 None。"""
    try:
        with open(path, "rb") as fh:
            buf = fh.read(limit)
    except OSError:
        return None
    m = _ACADVER_RE.search(buf)
    return m.group(1) if m else None


def _scan_normalize(path):
    """规范化第一遍：只读扫描。

    返回 (ACIS 条数, 有无 \\U+/\\u+ 转义, 整体是否严格 UTF-8, 有无非 ASCII 字节)。
    UTF-8 判定覆盖「ACIS 剥离后」的全部内容（转义字面本身是 ASCII，不影响判定），
    增量解码逐行推进，内存 O(单行)。
    """
    stats = {"removed": {}, "dropped": 0}
    saw_u = False
    u8_ok = True
    has_hi = False
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    with open(path, "rb") as fh:
        for code, val in _drop_records(_iter_raw_pairs(fh), ACIS_TYPES, stats):
            for chunk in ((code,) if val is None else (code, val)):
                if not saw_u and (b"\\U+" in chunk or b"\\u+" in chunk):
                    saw_u = True        # 有转义走转义分支，判定仍需继续（编码分派要用）
                if not has_hi and any(b >= 0x80 for b in chunk):
                    has_hi = True
                if u8_ok:
                    try:
                        decoder.decode(chunk)
                    except UnicodeDecodeError:
                        u8_ok = False
    if u8_ok:
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            u8_ok = False
    return sum(stats["removed"].values()), saw_u, u8_ok, has_hi


def _rewrite_normalize(path, mode, esc_enc=None, tc=None):
    """规范化第二遍：流式重写（ACIS 剥离 + 转码 + \\U+ 解码 + codepage 归一）。

    esc_enc: \\U+ 解码目标编码（None = 本文件无转义）。
    tc: None | "to_gbk"（UTF-8 → GBK，老版本）| "to_utf8"（非 UTF-8 按 GBK → UTF-8，
    AC1021+）。转码先于 \\U+ 解码执行，互不干扰（转义字面是 ASCII，转码对它恒等）。
    返回 (是否有改动, codepage 是否实际改写)；无改动时不落盘（临时文件即弃）。
    codepage 标签最多跨 3 行，匹配前先攒小窗口，其余行即时写盘。
    """
    stats = {"removed": {}, "dropped": 0}
    esc_sub = None
    if esc_enc:
        dec = _esc_decoder(esc_enc)
        esc_sub = lambda ln: _UNICODE_ESC.sub(dec, ln)
    tc_fn = _TC_FUNCS.get(tc) if tc else None
    tmp = path + ".norm.tmp"
    changed = applied = False
    win = []
    try:
        with open(path, "rb") as fin, open(tmp, "wb") as fout:
            for code, val in _drop_records(_iter_raw_pairs(fin), ACIS_TYPES, stats):
                for ln in ((code,) if val is None else (code, val)):
                    if tc_fn:
                        new = tc_fn(ln)
                        if new != ln:
                            changed = True
                        ln = new
                    if esc_sub is not None and b"\\" in ln:
                        new = esc_sub(ln)
                        if new != ln:
                            changed = True
                        ln = new
                    if mode is None or applied:
                        fout.write(ln)
                        continue
                    win.append(ln)
                    joined = b"".join(win)
                    if _CODEPAGE_RE.search(joined):
                        fout.write(_CODEPAGE_RE.sub(
                            lambda m: m.group(1) + mode, joined, count=1))
                        applied = changed = True
                        win.clear()
                    elif b"$DWGCODEPAGE" not in joined:
                        for w in win:
                            fout.write(w)
                        win.clear()
                    elif len(win) >= 8:
                        # 攒了 8 行还没匹配上：标签不可能跨这么长，旧行放行
                        fout.write(win.pop(0))
            for w in win:
                fout.write(w)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if stats["removed"]:
        changed = True
    if not changed:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False, False
    if applied and mode == b"ANSI_65001" and esc_sub is None and tc_fn is None:
        print("      规范化：UTF-8 中文 → codepage ANSI_65001")
    os.replace(tmp, path)
    return True, applied


def _normalize_unicode(dxf_path):
    """规范化 DXF：剥离 ACIS 三维实体 + 中文编码归一（流式两遍，内存 O(单行)）。

    编码分派以真实文件头 $ACADVER 为准（实测 ezdxf 读回规则）：
    1. AC1021+（R2007 起）一律按 UTF-8 读回、无视 $DWGCODEPAGE：
       \\U+ → UTF-8 字节；原始字节非 UTF-8 → 按 GBK 转码；codepage → ANSI_65001；
    2. 老版本按 $DWGCODEPAGE 读回（ANSI_936→gbk，ANSI_65001 会落回 cp1252）：
       \\U+ → GBK 字节；混排 UTF-8 中文 → 转码 GBK；codepage → ANSI_936；
       原始字节本身非 UTF-8（已是 GBK 合法形态）原样保留。
    注意不能用 ezdxf.saveas()（强制 codepage 回 ANSI_1252），必须文本级重写。

    第一遍只读扫描定分支；确有改动才第二遍流式重写（无改动不碰原文件）。
    """
    try:
        n_acis, saw_u, u8_ok, has_hi = _scan_normalize(dxf_path)
    except OSError:
        return
    ver = _read_acadver(dxf_path)
    is_new = ver is not None and ver >= b"AC1021"
    if n_acis:
        print("      剥离 ACIS 三维实体 ×%d（REGION/BODY/3DSOLID，SAT 含非 ASCII 会崩 ezdxf）" % n_acis)
    mode = esc_enc = tc = None
    if saw_u:
        if is_new:
            mode, esc_enc = b"ANSI_65001", "utf-8"
            tc = None if u8_ok else "to_utf8"
            print("      规范化：\\U+ 转义 → UTF-8 中文（R2007+ 按 UTF-8 读回，codepage ANSI_65001）")
        else:
            mode, esc_enc = b"ANSI_936", "gbk"
            tc = "to_gbk" if (u8_ok and has_hi) else None
            print("      规范化：\\U+ 转义 → GBK 中文（codepage ANSI_936）")
        if tc == "to_utf8":
            print("      规范化：原始字节非 UTF-8 → 按 GBK 转码为 UTF-8")
        elif tc == "to_gbk":
            print("      规范化：混排 UTF-8 中文 → 转码为 GBK")
    elif is_new and not u8_ok and has_hi:
        mode, tc = b"ANSI_65001", "to_utf8"
        print("      规范化：GBK 中文 → UTF-8 字节（R2007+ 按 UTF-8 读回，codepage ANSI_65001）")
    elif u8_ok and has_hi:
        if is_new:
            mode = b"ANSI_65001"     # 纯 codepage 归一，提示由重写段打印
        else:
            mode, tc = b"ANSI_936", "to_gbk"
            print("      规范化：UTF-8 中文 → GBK 字节（老版本按 codepage 读回，codepage ANSI_936）")
    if not n_acis and mode is None:
        return
    _rewrite_normalize(dxf_path, mode, esc_enc, tc)


# ── 引擎定位 ────────────────────────────────────────────────

def _walk_exe(root, pred, max_depth=4):
    hits = []
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath[len(root):].count(os.sep) > max_depth:
            dirnames[:] = []
            continue
        for fn in filenames:
            if pred(fn):
                hits.append(os.path.join(dirpath, fn))
    return hits


def find_cadcraft():
    env = os.environ.get("CADCRAFT_CLI")
    if env and os.path.isfile(env):
        return env
    # 内置优先：完整包自带转换器，装完即跑，不依赖外部检出
    roots = [os.path.join(SKILL_ROOT, "vendor", "cadcraft")]
    if os.environ.get("CADVIEWER_HOME"):
        roots.append(os.path.join(os.environ["CADVIEWER_HOME"], "bin"))
    # cad-drawing 技能会把解析到的 CADViewer 检出写在这里（内置缺失时才回退）
    pointer = os.path.join(os.path.expanduser("~"), ".workbuddy", "cache", "cad-drawing", "project.txt")
    if os.path.isfile(pointer):
        try:
            p = open(pointer, encoding="utf-8").read().strip()
            if p:
                roots.append(os.path.join(p, "bin"))
        except OSError:
            pass
    for r in roots:
        if os.path.isdir(r):
            hits = _walk_exe(r, lambda f: f.lower().startswith("cadcraft-cli") and f.lower().endswith(".exe"))
            if hits:
                return sorted(hits)[0]
    for name in ("cadcraft-cli.exe", "cadcraft-cli"):
        p = shutil.which(name)
        if p:
            return p
    # 本地没有：按 vendor/vendor.json 从云端拉一次（完整包已内置二进制，这里只用于缺文件时补装）
    return _autofetch_cadcraft()


def _autofetch_cadcraft():
    """vendor 里缺 cadcraft 时按需下载。失败不抛，交给上层回退 ODA。

    与 `tools/fetch_vendor.py` 配套：清单在 `vendor/vendor.json`，二进制默认缓存到
    `~/.workbuddy/cache/dwg-audit/vendor`。设 DWG_AUDIT_NO_AUTOFETCH=1 可关闭自动下载。
    """
    if os.environ.get("DWG_AUDIT_NO_AUTOFETCH") == "1":
        return None
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import fetch_vendor
        got = fetch_vendor.ensure(only="cadcraft/cadcraft-cli.exe")
        path = got.get("cadcraft/cadcraft-cli.exe")
        if path and os.path.isfile(path):
            sys.stderr.write("[vendor] cadcraft 已就位：%s\n" % path)
            return path
    except Exception as exc:                      # 网络/清单/磁盘问题都不该让转换崩掉
        sys.stderr.write("[vendor] 自动下载 cadcraft 失败：%s\n" % exc)
        sys.stderr.write("[vendor] 可手动补：python tools/fetch_vendor.py --offline-copy <文件>\n")
    return None


def find_oda():
    env = os.environ.get("ODA_CONVERTER")
    if env and os.path.isfile(env):
        return env
    for p in (
        os.path.join(SKILL_ROOT, "vendor", "odacvt", "ODAFileConverter.exe"),
        os.path.join(SKILL_ROOT, "vendor", "ODAFileConverter.exe"),
        r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
    ):
        if os.path.isfile(p):
            return p
    return None


# ── 转换 ────────────────────────────────────────────────────

def _with_cadcraft(cli, src, outdir, version):
    os.makedirs(outdir, exist_ok=True)
    if os.path.isdir(src):
        targets = [(f, os.path.join(outdir, os.path.splitext(os.path.basename(f))[0] + ".dxf"))
                   for f in sorted(glob.glob(os.path.join(src, "*.dwg")))]
    else:
        targets = [(src, os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ".dxf"))]

    made = []
    for dwg, dxf in targets:
        proc = subprocess.run([cli, "convert", dwg, dxf],
                              capture_output=True, text=True, timeout=600)
        if os.path.isfile(dxf) and os.path.getsize(dxf) > 0:
            made.append(dxf)
        else:
            print("cadcraft 转换失败：%s\n%s" % (dwg, (proc.stderr or proc.stdout)[-500:]),
                  file=sys.stderr)
    return made


def _with_oda(src, outdir, version):
    oda = find_oda()
    if not oda:
        raise SystemExit(
            "ODA 未找到。\n"
            "  内置副本应位于 %s（需整目录保留 platforms/ 与 imageformats/）\n"
            "  也可改用 --engine cadcraft，或设 ODA_CONVERTER 指向外部安装"
            % os.path.join(SKILL_ROOT, "vendor", "odacvt", "ODAFileConverter.exe"))
    os.makedirs(outdir, exist_ok=True)
    if os.path.isdir(src):
        indir, pattern = src, "*.dwg"
    else:
        indir, pattern = os.path.dirname(src), os.path.basename(src)

    cmd = [oda, indir, outdir, version, "DXF", "0", "1", pattern]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    made = sorted(glob.glob(os.path.join(outdir, "*.dxf")))
    if not made:
        raise SystemExit("ODA 转换失败，未生成 DXF。\n命令：%s\nstdout：%s\nstderr：%s"
                         % (" ".join(cmd), proc.stdout[-600:], proc.stderr[-600:]))
    return made


# ── OLE 负载剥离 ────────────────────────────────────────────

def strip_ole(data):
    """按 DXF 组码对剥离 OLE 实体。返回 (新字节, {类型: 个数}, 删除字节数)。

    DXF 是「码行/值行」严格交替，因此按步进 2 遍历；
    删除整条记录时也必须保持步进 2，否则会切在值行上把文件写坏。
    按 bytes 操作、不解码字符集，除被删记录外与源文件逐字节一致。
    （内存版接口；_lighten 对大图走文件级流式路径，核心同为 _drop_records。）
    """
    stats = {"removed": {}, "dropped": 0}
    out = io.BytesIO()
    for code, val in _drop_records(_iter_raw_pairs(io.BytesIO(data)), DROP_TYPES, stats):
        out.write(code)
        if val is not None:
            out.write(val)
    return out.getvalue(), stats["removed"], stats["dropped"]


def _lighten(dxf_path, keep_raw=True, keep_ole=False, extract_ole=True):
    """剥离 OLE 负载。剥离前先把嵌入对象抽成独立资源（ole/），内容不丢。

    顺序很关键：**先抽取，再剥离**。反过来的话 OLE2FRAME 已经没了，
    报告里那块永远空白 —— v1.3.1 就是这个行为。
    """
    outdir = os.path.dirname(os.path.abspath(dxf_path))
    if extract_ole:
        try:
            import ole as ole_mod
            m = ole_mod.extract(dxf_path, outdir)
            if m["count"]:
                print("      抽取 OLE %d 个：成功 %d、失败 %d → ole/"
                      % (m["count"], m["ok"], m["failed"]))
                for f in m["frames"]:
                    if not f["ok"]:
                        print("        #%d %s %s" % (f["no"], f["handle"], f["reason"]))
        except Exception as exc:
            print("      OLE 抽取跳过（不影响剥离）：%s" % exc)

    if keep_ole:
        print("      按 --keep-ole 保留 OLE 负载，不剥离")
        return dxf_path

    # 流式剥离：不整文件读入（旧版 data+split 行列表+join，内存≈ 文件 4 倍）
    if not _file_has_any(dxf_path, DROP_TYPES):
        return dxf_path              # 没有 OLE 字样，原文件不动
    in_size = os.path.getsize(dxf_path)
    tmp = dxf_path + ".strip.tmp"
    stats = {"removed": {}, "dropped": 0}
    try:
        with open(dxf_path, "rb") as fin, open(tmp, "wb") as fout:
            for code, val in _drop_records(_iter_raw_pairs(fin), DROP_TYPES, stats):
                fout.write(code)
                if val is not None:
                    fout.write(val)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    removed = stats["removed"]
    if not removed:
        os.remove(tmp)
        return dxf_path
    out_size = os.path.getsize(tmp)
    if keep_raw:
        raw_dir = os.path.join(os.path.dirname(dxf_path), "raw")
        os.makedirs(raw_dir, exist_ok=True)
        raw_path = os.path.join(raw_dir, os.path.basename(dxf_path))
        if os.path.exists(raw_path):
            os.remove(raw_path)          # 重跑时覆盖，Windows 上 move 不覆盖已存在文件
        shutil.move(dxf_path, raw_path)
    os.replace(tmp, dxf_path)
    print("      剥离 %s ×%d：%.1fMB → %.1fMB"
          % ("+".join(removed), sum(removed.values()),
             in_size / 1048576, out_size / 1048576))
    return dxf_path


# cadcraft 会静默丢弃天正/浩辰的自定义对象（墙、门窗）。名字痕迹通常还在，
# 据此在 auto 模式下改走 ODA —— 宁可慢，也不能让审图少墙少门。
UDO_MARKERS = (b"_TCH_", b"$TCH", b"$TwtSys$", b"IAEC_", b"AEC_WALL", b"AEC_OPENING")


def _has_udo_markers(path, limit=32 * 1024 * 1024):
    try:
        with open(path, "rb") as fh:
            return any(m in fh.read(limit) for m in UDO_MARKERS)
    except OSError:
        return False


# ── 入口 ────────────────────────────────────────────────────

def convert(src, outdir, version="ACAD2018", engine="auto", keep_raw=True, keep_ole=False):
    src, outdir = os.path.abspath(src), os.path.abspath(outdir)
    if engine not in ("auto", "cadcraft", "oda"):
        raise SystemExit("未知引擎：%s（可选 auto / cadcraft / oda）" % engine)

    # 引擎按需定位：find_cadcraft 未命中会联网自动下载，--engine oda 时绝不能触发；
    # find_oda 无下载逻辑，但也只在真正要用到时才查找。
    cc = find_cadcraft() if engine in ("auto", "cadcraft") else None
    if engine == "cadcraft" and not cc:
        raise SystemExit("指定 --engine cadcraft，但没找到 cadcraft-cli。\n"
                         "设 CADCRAFT_CLI，或解压便携版到 <CADViewer>/bin/cadcraft/。")
    _oda = ["unset"]

    def get_oda():
        if _oda[0] == "unset":
            _oda[0] = find_oda()
        return _oda[0]

    if engine == "cadcraft":
        chain = [("cadcraft", lambda: cc)]
    elif engine == "oda":
        chain = [("oda", get_oda)]
    else:  # auto：cadcraft 优先，ODA 只在 cadcraft 缺失或失败时才定位
        chain = [("cadcraft", lambda: cc), ("oda", get_oda)]

    made, errors, any_engine = [], [], False
    for name, resolve in chain:
        if not resolve():
            continue
        any_engine = True
        try:
            made = (_with_cadcraft(cc, src, outdir, version) if name == "cadcraft"
                    else _with_oda(src, outdir, version))
        except SystemExit as ex:
            errors.append("%s: %s" % (name, ex))
            made = []
        if made:
            # 天正/浩辰图纸：cadcraft 丢自定义对象，auto 模式下改用 ODA 重转
            if name == "cadcraft" and engine == "auto" and get_oda():
                hit = [p for p in made if _has_udo_markers(p)]
                if hit:
                    print("[引擎] 检出天正/自定义对象痕迹 → 改用 ODA 重转（避免墙、门窗丢失）")
                    for p in made:
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    made = _with_oda(src, outdir, version)
                    print("[引擎] ODA → %d 个 DXF" % len(made))
                    break
            print("[引擎] %s → %d 个 DXF" % (name, len(made)))
            break
        errors.append("%s: 未产出 DXF" % name)

    if not made:
        if not any_engine:
            raise SystemExit(
                "没有任何可用的 DWG 转换器。\n"
                "  cadcraft：解压便携版到 <CADViewer>/bin/cadcraft/，或设 CADCRAFT_CLI\n"
                "  ODA：放到 %s，或设 ODA_CONVERTER\n"
                "  下载：https://www.opendesign.com/guestfiles/oda_file_converter"
                % os.path.join(SKILL_ROOT, "vendor", "odacvt"))
        raise SystemExit("转换失败：\n" + "\n".join(errors))

    for p in made:
        _lighten(p, keep_raw=keep_raw, keep_ole=keep_ole)
        _normalize_unicode(p)
    return made


def main():
    args = list(sys.argv[1:])
    engine, keep_ole, lighten_only = "auto", False, False
    if "--engine" in args:
        i = args.index("--engine")
        engine = args[i + 1]
        del args[i:i + 2]
    if "--keep-ole" in args:
        args.remove("--keep-ole")
        keep_ole = True
    if "--lighten-only" in args:
        args.remove("--lighten-only")
        lighten_only = True
    if len(args) < 2:
        raise SystemExit(__doc__)
    src, outdir = args[0], args[1]

    # DXF 输入：同样走「先抽 OLE、再剥离」，落到 <outdir>/drawing.dxf
    if lighten_only or src.lower().endswith(".dxf"):
        os.makedirs(outdir, exist_ok=True)
        dst = os.path.join(outdir, "drawing.dxf")
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copyfile(src, dst)
        _lighten(dst, keep_raw=True, keep_ole=keep_ole)
        _normalize_unicode(dst)
        print(dst)
        return

    ver = args[2] if len(args) > 2 else "ACAD2018"
    for m in convert(src, outdir, ver, engine, keep_ole=keep_ole):
        print(m)


if __name__ == "__main__":
    main()
