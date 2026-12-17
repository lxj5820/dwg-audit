# -*- coding: utf-8 -*-
"""OLE2FRAME / OLEFRAME 嵌入对象抽取。

CADViewer 侧的结论是「渲染引擎不认 OLE2FRAME，所以按 bbox 单独贴图」；
本模块负责把嵌入对象从 DXF 里取出来，落成可回贴的 PNG。

DXF 内的结构（实测 11/11 同构，样本 42.7MB 橱柜图）：

    OLE2FRAME
      10/20  角点 1 世界坐标  \
      11/21  角点 2 世界坐标  /  → 回贴矩形，不要自己算
      90     载荷字节数
      310 ×N 十六进制分块        → 拼接后 = ACAD 头（128B） + CFB 复合文档

CFB 内的可用流（按优先级）：

    CONTENTS        预览位图（DIB/BMP），PIL 可直接读 —— 实测主路径
    \\x03OlePres000  元文件预览（EMF/WMF），需 GDI+ 渲染
    \\x01Ole10Native 打包的原件（xlsx/jpg/png），按魔数截取

对外只有两个函数：

    extract(dxf, outdir)   抽取全部 OLE，写 <outdir>/ole/
    guess_kind(blob)       魔法数嗅探，供上层判定

设计原则：抽取失败不阻断流水线。任何单个 OLE 解不出来都只记一条
manifest 记录（`ok: false` + `reason`），原件仍落 .bin 供人工打开。
"""
import io
import json
import os
import hashlib
import struct

OLE_TYPES = (b"OLE2FRAME", b"OLEFRAME")
CFB_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")

# 预览流优先级：位图 > 元文件 > 打包原件
PREVIEW_STREAMS = ("CONTENTS", "\x03OlePres000", "\x03OlePres001", "\x01Ole10Native")

# 单张抽取上限，防止异常图纸把内存打爆（正常样本单张 1.5–3MB）
MAX_BLOB = 64 * 1024 * 1024


# ── 流式扫描 ────────────────────────────────────────────────

def iter_frames(path):
    """按组码对流式扫 DXF，逐条产出 OLE 实体（内存与文件大小无关）。

    DXF 是「码行/值行」严格交替，删除或截取都必须保持步进 2，
    否则会切在值行上把文件写坏（v1.3.1 的 strip_ole 已踩过这个坑）。
    旧版整文件 read()+split()：38.5MB 样例仅扫描峰值就有 128MB；
    现在逐行读，峰值只与单条 OLE 载荷同量级。
    """
    pending = None          # 下一条待判定的 (码行, 值行)：记录体扫描时的回推位
    with open(path, "rb") as fh:
        while True:
            if pending is not None:
                code, val = pending
                pending = None
            else:
                code = fh.readline()
                if not code:
                    return
                val = fh.readline()
                if not val:
                    return          # 末尾孤立行：与旧版一致，不作为记录处理
            if code.strip() != b"0" or val.strip() not in OLE_TYPES:
                continue
            typ = val.strip().decode()
            hexs, box, handle = [], {}, None
            while True:
                c2 = fh.readline()
                if not c2:
                    break           # EOF：记录结束
                v2 = fh.readline()
                if not v2:
                    break           # 孤立尾行：记录到此结束
                if c2.strip() == b"0":
                    pending = (c2, v2)   # 下一条记录开头，交回外层判定
                    break
                code2, val2 = c2.strip(), v2.strip()
                if code2 == b"310":
                    hexs.append(val2)
                elif code2 == b"5":
                    handle = val2.decode("ascii", "replace")
                elif code2 in (b"10", b"20", b"11", b"21", b"70", b"71", b"72", b"73", b"90"):
                    box[code2.decode()] = val2.decode("ascii", "replace")
            blob = b""
            if hexs:
                try:
                    blob = bytes.fromhex(b"".join(hexs).decode("ascii"))
                except ValueError as exc:
                    yield handle, typ, box, b"", "310 分块非十六进制：%s" % exc
                    continue
            yield handle, typ, box, blob, None


# ── CFB ────────────────────────────────────────────────────

def split_cfb(blob):
    """剥离 ACAD 包装头，返回 (cfb_bytes, header_len)。找不到魔数时返回 (None, 0)。"""
    pos = blob.find(CFB_MAGIC, 0, 4096)
    if pos < 0:
        return None, 0
    return blob[pos:], pos


def _open_cfb(cfb):
    try:
        import olefile
    except ImportError:
        raise RuntimeError("缺 olefile：pip install olefile")
    return olefile.OleFileIO(io.BytesIO(cfb))


def pick_stream(ole):
    """按优先级挑一个可用的预览流，返回 (name, bytes) 或 (None, None)。"""
    names = ["/".join(e) for e in ole.listdir(streams=True)]
    for cand in PREVIEW_STREAMS:
        if cand in names:
            return cand, ole.openstream(cand).read()
    return None, None


# ── 魔数嗅探与解码 ──────────────────────────────────────────

def guess_kind(data):
    if not data:
        return "empty"
    if data[:2] == b"BM":
        return "bmp"
    if data[:8] == bytes.fromhex("89504E470D0A1A0A"):
        return "png"
    if data[:2] == b"\xff\xd8":
        return "jpg"
    if data[:4] == b"PK\x03\x04":
        return "zip"          # xlsx/docx
    if data[:8] == CFB_MAGIC:
        return "cfb"          # 嵌套 OLE（Excel 97-2003）
    if len(data) >= 44 and data[:4] == b"\x01\x00\x00\x00" and b" EMF" in data[:64]:
        return "emf"
    if data[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00"):
        return "wmf"
    return "unknown"


def _strip_ole10native_header(data):
    """剥离 Ole10Native 4 字节小端长度头（当 header == len(data) - 4 时）。"""
    if len(data) >= 8:
        size = struct.unpack_from("<I", data, 0)[0]
        if size == len(data) - 4:
            return data[4:]
    return data


def _dib_at(data, pos):
    """检查 data[pos:] 是否为合法 DIB（BITMAPINFOHEADER/V4/V5）。"""
    if pos < 0 or pos + 40 > len(data):
        return False
    hdr_size, w, h, planes, bpp = struct.unpack_from("<IiiHH", data, pos)
    if hdr_size not in (40, 108, 124):
        return False
    if not (1 <= w <= 20000 and 1 <= abs(h) <= 20000):
        return False
    if planes != 1 or bpp not in (1, 4, 8, 16, 24, 32):
        return False
    return True


def _wrap_dib_as_bmp(dib):
    """为裸 DIB 补 14 字节 BMP 文件头，供 PIL 直接读取。"""
    hdr_size = struct.unpack_from("<I", dib, 0)[0]
    bpp = struct.unpack_from("<H", dib, 14)[0]
    clr_used = struct.unpack_from("<I", dib, 32)[0]
    palette = (clr_used if clr_used else (1 << bpp)) * 4 if bpp <= 8 else 0
    off = 14 + hdr_size + palette
    return b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, off) + dib


def _find_embedded(data):
    """在封装流内按最早出现位置扫描内嵌文件魔数（PNG/JPG/BMP/GIF/ZIP/CFB）。"""
    best_pos, best_kind = None, None
    magics = (
        (bytes.fromhex("89504E470D0A1A0A"), "png"),
        (b"\xff\xd8\xff", "jpg"),
        (b"BM", "bmp"),
        (b"GIF89a", "gif"),
        (b"GIF87a", "gif"),
        (b"PK\x03\x04", "zip"),
        (CFB_MAGIC, "cfb"),
    )
    for magic, name in magics:
        start = 0
        while True:
            pos = data.find(magic, start)
            if pos < 0 or (best_pos is not None and pos >= best_pos):
                break
            if name == "bmp":
                # 校验 BM 后 14 字节是否是合法 DIB 头，避免随机字节 "BM" 误命中
                if pos + 54 <= len(data) and _dib_at(data, pos + 14):
                    best_pos, best_kind = pos, "bmp"
                    break
                start = pos + 2
                continue
            best_pos, best_kind = pos, name
            break
    if best_pos is not None:
        return data[best_pos:], best_kind
    return None, None


def _unpack_ole10native(data):
    """解包 Ole10Native 封装流：剥 4 字节长度头 → 魔数嗅探 → 裸 DIB → 内嵌魔数扫描。"""
    stripped = _strip_ole10native_header(data)
    kind = guess_kind(stripped)
    if kind not in ("unknown", "empty"):
        return stripped, kind
    if _dib_at(stripped, 0):
        return _wrap_dib_as_bmp(stripped), "bmp"
    emb, ekind = _find_embedded(stripped)
    if emb is not None:
        return emb, ekind
    return data, guess_kind(data)


def _slice_payload(data):
    """从 Ole10Native 之类的封装里按头部/魔数截出真正的文件。解不出就原样返回。"""
    kind = guess_kind(data)
    if kind not in ("unknown", "empty"):
        return data, kind
    return _unpack_ole10native(data)


def to_png(data, out_png):
    """用 PIL 把预览流转成 PNG。返回 (w, h) 或抛异常。

    BMP/PNG/JPG 直接转；EMF/WMF 本机没有可靠纯 Python 光栅化器，
    交给上层走 L3 兜底（保留 bbox + .bin），不要在这里假装成功。
    """
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    img.load()
    w, h = img.size
    if img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGB")
    img.save(out_png, "PNG", optimize=True)
    return w, h


# ── 主流程 ──────────────────────────────────────────────────

def extract(dxf_path, outdir, keep_bin=True, dedupe=True):
    """抽取 DXF 里全部 OLE 嵌入对象。

    输出 <outdir>/ole/：
        NN_<handle>.png       预览图（回贴用）
        NN_<handle>.bin       CFB 原始载荷（人工打开用）
        manifest.json         逐条记录：bbox / 像素 / 比例误差 / sha1
    """
    ole_dir = os.path.join(outdir, "ole")
    os.makedirs(ole_dir, exist_ok=True)

    seen = {}     # sha1 -> png 文件名（同图重复嵌入只存一份）
    frames = []
    idx = 0

    for handle, typ, box, blob, err in iter_frames(dxf_path):
        idx += 1
        rec = {
            "no": idx, "handle": handle, "type": typ,
            "bbox": None, "px": None, "mm": None,
            "ratio_err_pct": None, "png": None, "bin": None,
            "stream": None, "kind": None, "sha1": None,
            "bytes": len(blob), "ok": False, "reason": err,
        }
        try:
            rec["bbox"] = [round(float(box["10"]), 3), round(float(box["20"]), 3),
                           round(float(box["11"]), 3), round(float(box["21"]), 3)]
        except (KeyError, ValueError):
            pass

        if not blob:
            frames.append(rec)
            continue
        if len(blob) > MAX_BLOB:
            rec["reason"] = "载荷 %.1fMB 超过 %dMB 上限，未抽取" % (len(blob) / 1048576, MAX_BLOB // 1048576)
            frames.append(rec)
            continue

        sha = hashlib.sha1(blob).hexdigest()[:12]
        rec["sha1"] = sha

        cfb, head_len = split_cfb(blob)
        if not cfb:
            rec["reason"] = "未找到 CFB 魔数（可能是纯 DIB 或非标准封装）"
            # 兜底：整块当图片试一次
            data, kind = _slice_payload(blob)
            rec["kind"] = kind
            png = os.path.join(ole_dir, "%02d_%s.png" % (idx, handle or "x"))
            try:
                w, h = to_png(data, png)
                rec.update(px=[w, h], png=os.path.basename(png), ok=True, reason=None)
            except Exception:
                pass
            frames.append(rec)
            continue

        if keep_bin:
            bin_name = "%02d_%s.bin" % (idx, handle or "x")
            with open(os.path.join(ole_dir, bin_name), "wb") as fh:
                fh.write(cfb)
            rec["bin"] = bin_name

        if dedupe and sha in seen:
            rec.update(png=seen[sha], ok=True, stream="(dedupe)", kind="bmp",
                       reason="与前面的嵌入对象内容相同，复用同一张图")
            frames.append(rec)
            continue

        try:
            ole = _open_cfb(cfb)
        except Exception as exc:
            rec["reason"] = "CFB 打开失败：%s" % exc
            frames.append(rec)
            continue

        try:
            stream, data = pick_stream(ole)
            if not stream:
                rec["reason"] = "CFB 内无可识别预览流"
                frames.append(rec)
                continue
            rec["stream"] = stream
            data, kind = _slice_payload(data)
            rec["kind"] = kind
            png_name = "%02d_%s.png" % (idx, handle or "x")
            png_path = os.path.join(ole_dir, png_name)
            try:
                w, h = to_png(data, png_path)
            except Exception as exc:
                rec["reason"] = "预览流 %s（%s）无法转 PNG：%s" % (stream, kind, exc)
                frames.append(rec)
                continue
            rec.update(px=[w, h], png=png_name, ok=True, reason=None)
            if dedupe:
                seen[sha] = png_name

            if rec["bbox"]:
                w_mm = abs(rec["bbox"][2] - rec["bbox"][0])
                h_mm = abs(rec["bbox"][3] - rec["bbox"][1])
                rec["mm"] = [round(w_mm, 1), round(h_mm, 1)]
                if h_mm and h > 0:
                    r_mm = w_mm / h_mm
                    r_px = w / h
                    rec["ratio_err_pct"] = round(abs(r_px - r_mm) / r_mm * 100, 2)
        finally:
            try:
                ole.close()
            except Exception:
                pass

        frames.append(rec)

    manifest = {
        "source": os.path.basename(dxf_path),
        "count": len(frames),
        "ok": sum(1 for f in frames if f["ok"]),
        "failed": sum(1 for f in frames if not f["ok"]),
        "frames": frames,
    }
    mpath = os.path.join(ole_dir, "manifest.json")
    # 幂等：本次没抽到 OLE（如输入是已剥离的 DXF），但目录里已有抽好的资产时，
    # 不覆盖 manifest —— 否则重跑会把之前抽好的嵌入对象清单清空。
    if not frames and os.path.isfile(mpath):
        try:
            old = json.load(open(mpath, encoding="utf-8"))
            if old.get("count"):
                print("OLE 本次 0 个，保留已有 manifest（%d 个，不覆盖）" % old["count"])
                return old
        except Exception:
            pass
    with open(mpath, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
    return manifest


def load_manifest(outdir_or_ole_dir):
    p = outdir_or_ole_dir
    if os.path.isdir(p) and not os.path.basename(p) == "ole":
        p = os.path.join(p, "ole")
    p = os.path.join(p, "manifest.json")
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def main():
    import sys
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    m = extract(sys.argv[1], sys.argv[2])
    print("OLE %d 个：成功 %d，失败 %d"
          % (m["count"], m["ok"], m["failed"]))
    for f in m["frames"]:
        print("  #%-2d %-6s %-12s %s%s"
              % (f["no"], f["handle"], f["stream"] or "-",
                 "%dx%d" % tuple(f["px"]) if f["px"] else "无图",
                 "" if f["ok"] else "  ← %s" % f["reason"]))


if __name__ == "__main__":
    main()
