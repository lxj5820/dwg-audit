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
import sys
import glob
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

DROP_TYPES = (b"OLE2FRAME", b"OLEFRAME")

# ── 中文转义规范化 ──────────────────────────────────────────
# cadcraft 等引擎会把中文写成 \U+XXXX 字面，ezdxf 读入不会自动解码，
# 导致渲染满屏 \U+、信息栏配对失效、视图识别为 0。在转换出口一次性规范化：
# 解码 \U+XXXX → GBK 中文，codepage 归一到 ANSI_936（ezdxf 按 GBK 读）。
# 注意不能用 ezdxf.saveas()：它会把 codepage 强制回 ANSI_1252，中文又变回转义。
_UNICODE_ESC = re.compile(rb"\\U\+([0-9A-Fa-f]{4})")
_CODEPAGE_RE = re.compile(rb"(\$DWGCODEPAGE\r?\n\s*3\r?\n)[^\r\n]+")
ACIS_TYPES = (b"REGION", b"BODY", b"3DSOLID")


def _strip_acis(data):
    """剥离 ACIS 三维实体（REGION/BODY/3DSOLID）。审图只看 2D，
    且其 SAT 数据可能含非 ASCII，ezdxf 加载时 crypt.decode 会 UnicodeEncodeError。
    按组码对步进删除整条记录，其余与源文件逐字节一致。"""
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    lines = data.split(eol)
    kept, i, n, rm = [], 0, len(lines), 0
    while i + 1 < n:
        if lines[i].strip() == b"0" and lines[i + 1].strip() in ACIS_TYPES:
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


def _normalize_unicode(dxf_path):
    """规范化 DXF：剥离 ACIS 三维实体 + 统一中文编码。

    两类编码情况：
    1. \\U+XXXX 转义（如示例楼盘C）→ 解码为 GBK，codepage ANSI_936；
    2. UTF-8 中文但 codepage 声明 ANSI_1252（如示例楼盘B）→ codepage 改 ANSI_65001。
    注意不能用 ezdxf.saveas()（强制 codepage 回 ANSI_1252），必须文本级重写。
    """
    try:
        data = open(dxf_path, "rb").read()
    except OSError:
        return
    orig = data
    data, n_acis = _strip_acis(data)
    if n_acis:
        print("      剥离 ACIS 三维实体 ×%d（REGION/BODY/3DSOLID，SAT 含非 ASCII 会崩 ezdxf）" % n_acis)

    if b"\\U+" in data or b"\\u+" in data:
        def _sub(m):
            try:
                return chr(int(m.group(1), 16)).encode("gbk")
            except (ValueError, UnicodeEncodeError):
                return m.group(0)
        data = _UNICODE_ESC.sub(_sub, data)
        data = _CODEPAGE_RE.sub(lambda m: m.group(1) + b"ANSI_936", data, count=1)
        print("      规范化：\\U+ 转义 → GBK 中文（codepage ANSI_936）")
    else:
        try:
            has_cn = any("一" <= c <= "鿿" for c in data.decode("utf-8"))
        except UnicodeDecodeError:
            has_cn = False
        if has_cn:
            new = _CODEPAGE_RE.sub(lambda m: m.group(1) + b"ANSI_65001", data, count=1)
            if new != data:
                data = new
                print("      规范化：UTF-8 中文 → codepage ANSI_65001")

    if data != orig:
        with open(dxf_path, "wb") as fh:
            fh.write(data)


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
    """
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    lines = data.split(eol)
    kept, removed, dropped = [], {}, 0
    i, n = 0, len(lines)

    while i + 1 < n:
        if lines[i].strip() == b"0" and lines[i + 1].strip() in DROP_TYPES:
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

    data = open(dxf_path, "rb").read()
    new_data, removed, _ = strip_ole(data)
    if not removed:
        return dxf_path
    if keep_raw:
        raw_dir = os.path.join(os.path.dirname(dxf_path), "raw")
        os.makedirs(raw_dir, exist_ok=True)
        raw_path = os.path.join(raw_dir, os.path.basename(dxf_path))
        if os.path.exists(raw_path):
            os.remove(raw_path)          # 重跑时覆盖，Windows 上 move 不覆盖已存在文件
        shutil.move(dxf_path, raw_path)
    with open(dxf_path, "wb") as fh:
        fh.write(new_data)
    print("      剥离 %s ×%d：%.1fMB → %.1fMB"
          % ("+".join(removed), sum(removed.values()),
             len(data) / 1048576, len(new_data) / 1048576))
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
    cc, oda = find_cadcraft(), find_oda()

    if engine == "cadcraft" and not cc:
        raise SystemExit("指定 --engine cadcraft，但没找到 cadcraft-cli。\n"
                         "设 CADCRAFT_CLI，或解压便携版到 <CADViewer>/bin/cadcraft/。")
    chain = {"cadcraft": [("cadcraft", cc)], "oda": [("oda", oda)],
             "auto": [("cadcraft", cc), ("oda", oda)]}.get(engine)
    if chain is None:
        raise SystemExit("未知引擎：%s（可选 auto / cadcraft / oda）" % engine)
    if not any(ok for _, ok in chain):
        raise SystemExit(
            "没有任何可用的 DWG 转换器。\n"
            "  cadcraft：解压便携版到 <CADViewer>/bin/cadcraft/，或设 CADCRAFT_CLI\n"
            "  ODA：放到 %s，或设 ODA_CONVERTER\n"
            "  下载：https://www.opendesign.com/guestfiles/oda_file_converter"
            % os.path.join(SKILL_ROOT, "vendor", "odacvt"))

    made, errors = [], []
    for name, ok in chain:
        if not ok:
            continue
        try:
            made = (_with_cadcraft(cc, src, outdir, version) if name == "cadcraft"
                    else _with_oda(src, outdir, version))
        except SystemExit as ex:
            errors.append("%s: %s" % (name, ex))
            made = []
        if made:
            # 天正/浩辰图纸：cadcraft 丢自定义对象，auto 模式下改用 ODA 重转
            if name == "cadcraft" and engine == "auto" and oda:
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
