# -*- coding: utf-8 -*-
"""图框分页 → 每页矢量 SVG（暗夜彩 / 蓝图 / 白底彩 三套物理文件）。

用法:
    python render_pages.py <dxf> <输出目录>
    python render_pages.py <dxf> <输出目录> --force 客户姓名
    python render_pages.py <dxf> <输出目录> --frames "x0,y0,x1,y1;..."

输出：<输出目录>/pageN.svg|_night.svg|_blue.svg + pages.json

并行：包围盒与逐页出图分给子进程做，默认 min(4, CPU 数) 且按可用内存封顶；
      主进程不加载图纸。DWG_AUDIT_WORKERS=1 退回串行；进程池起不来时自动改串行，
      产物不变。
"""
import sys
import os
import re
import json
import shutil

import ezdxf
from ezdxf import bbox as ezbbox
from ezdxf.math import BoundingBox2d
from ezdxf.addons import Importer
from ezdxf.addons.drawing import RenderContext, Frontend
from ezdxf.addons.drawing.svg import SVGBackend
from ezdxf.addons.drawing.layout import Page, Settings, Units
from ezdxf.addons.drawing.config import Configuration, ColorPolicy, BackgroundPolicy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from paginate import paginate, _txt, prepare_blank_dimensions  # noqa: E402
from themes import restyle, fix_size  # noqa: E402

WHITE_CFG = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.COLOR)
NIGHT_CFG = Configuration(background_policy=BackgroundPolicy.BLACK, color_policy=ColorPolicy.COLOR)

_PARALLEL_MIN_BYTES = 2 * 1024 * 1024    # 比这小的图起进程池反而不划算，默认直接串行


# 字体解析统一放在 text_fonts.py：按原样式字体/大字体渲染，audit 的文字字形外框与最终 SVG 共用。
import text_fonts  # noqa: E402


def parse_args(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    src, outdir = argv[1], argv[2]
    force, manual, i = None, None, 3
    while i < len(argv):
        if argv[i] == "--force":
            force = argv[i + 1]
            i += 2
        elif argv[i] == "--frames":
            manual = [tuple(float(v) for v in p.split(","))
                      for p in argv[i + 1].split(";") if p.strip()]
            i += 2
        else:
            force = argv[i]
            i += 1
    return src, outdir, force, manual


def _avail_mem_mb():
    """当前可用物理内存（MB），查询失败返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return stat.ullAvailPhys // (1024 * 1024)
    except Exception:
        return None
    return None


def _workers(src_path=None):
    """进程数：DWG_AUDIT_WORKERS 显式指定时以它为准；否则 min(4, CPU) 并按可用内存封顶。

    每个子进程各自加载一份图纸并持有到出图结束。实测 17.3MB DXF：串行树峰值
    436MB、4 并发 1326MB，边际约 17×文件大小/进程。低内存机器或超大图纸若仍开
    4 个进程，进程池会因内存不足整批崩溃再退回串行（更慢，还可能把机器拖垮），
    所以按「可用内存 60% ÷ 单进程预估 max(384MB, 17×文件大小)」自动降并发。
    显式设置 DWG_AUDIT_WORKERS 时尊重用户选择（文档口径不变）。
    """
    try:
        n = int(os.environ.get("DWG_AUDIT_WORKERS", ""))
    except ValueError:
        n = 0
    if n >= 1:
        return max(1, min(4, n))
    try:
        n = os.cpu_count() or 1
    except Exception:
        n = 1
    n = max(1, min(4, n))
    if src_path:
        try:
            size_mb = os.path.getsize(src_path) / 1048576.0
        except OSError:
            size_mb = 0.0
        avail = _avail_mem_mb()
        if avail:
            per_worker = max(384.0, size_mb * 17.0)
            budget = max(1, int(avail * 0.6 // per_worker))
            n = max(1, min(n, budget))
    return n


class _Runner:
    """把任务分给常驻进程池，结果按提交顺序返回；进程池崩了整批退回串行，产物不变。"""

    def __init__(self, workers):
        self.workers = workers
        self.pool = None

    def map(self, fn, jobs):
        jobs = list(jobs)
        if self.workers > 1 and len(jobs) > 1:
            if self.pool is None:
                try:
                    from concurrent.futures import ProcessPoolExecutor
                    self.pool = ProcessPoolExecutor(max_workers=min(self.workers, len(jobs)))
                except Exception as exc:
                    print("      进程池起不来（%s），改串行" % type(exc).__name__)
            if self.pool is not None:
                try:
                    return list(self.pool.map(fn, jobs))
                except Exception as exc:
                    self.close()
                    if type(exc).__name__ != "BrokenProcessPool":
                        raise           # 任务自己抛的错：串行跑也是同一个错，原样抛出
                    print("      子进程崩溃（多半是内存不够），改串行重跑")
        return [fn(j) for j in jobs]

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=True)
            self.pool = None


class _Ref:
    """实体的替身：只带 modelspace 里的序号和图层名，paginate 按图层聚页框只用到这两样。"""

    def __init__(self, pos, layer):
        self.pos = pos
        self.dxf = {"layer": layer}


# ---- 以下三个函数在子进程里跑；图纸按进程只加载一次，包围盒和出图两个阶段共用 ----
_DOCS = {}
_BBOX_CACHE = None


def _doc(path):
    if path not in _DOCS:
        doc = ezdxf.readfile(path)
        prepare_blank_dimensions(doc)
        _DOCS[path] = doc
    return _DOCS[path]


def _guess_entity_count(path):
    """不解析整图，扫一遍 DXF 文本粗估实体数（ENTITIES 段里组码 0 的个数，只多不少）。

    只用来切任务块，所以宁可估多；最后一块任务固定「到末尾」，估少了也不会丢实体。
    二进制 DXF / 读不了返回 0，由调用方改成整图一块。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(40)
        if b"Binary DXF" in head or b"\x00" in head:
            return 0
        n, inside = 0, False
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            it = iter(fh)
            for code in it:
                code = code.strip()
                val = next(it, "").strip()
                if code == "2" and val == "ENTITIES":
                    inside = True
                elif inside and code == "0":
                    if val == "ENDSEC":
                        break
                    n += 1
        return n
    except Exception:
        return 0


def _entity_boxes(job):
    """job = (路径, 起始序号, 结束序号或 None)，按 modelspace 位置切片；结束为 None 表示到末尾。

    每个实体一条记录：(图层, (x0,y0,z0,x1,y1,z1) 或 None, 插入点或 None, 块名或 None, (文字,x,y) 或 None)。
    包围盒缓存按进程常驻：同名同变换的块在一个进程里只展开一次。
    """
    global _BBOX_CACHE
    path, start, stop = job
    if _BBOX_CACHE is None:
        _BBOX_CACHE = ezbbox.Cache()
    rows = []
    for ent in list(_doc(path).modelspace())[start:stop]:
        box = ins = name = text = None
        try:
            b = ezbbox.extents([ent], cache=_BBOX_CACHE)
        except Exception:
            b = None
        if b is not None and b.has_data:
            box = (b.extmin.x, b.extmin.y, b.extmin.z, b.extmax.x, b.extmax.y, b.extmax.z)
        else:
            p = getattr(ent.dxf, "insert", None)
            if p is not None:
                ins = (p.x, p.y)
        kind = ent.dxftype()
        if kind == "INSERT":
            name = ent.dxf.name
        elif kind == "TEXT" or kind == "MTEXT":
            t = _txt(ent)
            if t and len(t) <= 40:
                try:
                    text = (t, ent.dxf.insert.x, ent.dxf.insert.y)
                except Exception:
                    text = None
        rows.append((ent.dxf.get("layer", ""), box, ins, name, text))
    return rows


def _render_page(job):
    """出一页的三套 SVG。job = (路径, 输出目录, 页码, [实体序号], 页框)。

    返回 (页码, 重建 MTEXT 数, 实体数, {套名: KB})。
    """
    global _BBOX_CACHE
    _BBOX_CACHE = None          # 包围盒缓存到这一步就没用了，先放掉再渲染，省内存
    src_path, outdir, idx, pos, (x0, y0, x1, y1) = job
    doc = _doc(src_path)
    ents = list(doc.modelspace())
    sel = [ents[p] for p in pos]

    sub = ezdxf.new(dxfversion=doc.dxfversion)
    imp = Importer(doc, sub)
    for ent in sel:
        imp.import_entity(ent)
    imp.finalize()

    # 字体策略：不把样式字体统一换成黑体。TTF/TTC 用原字体文件；SHX 用真实笔画
    # 字形（含 bigfont 中文大字体），由 text_fonts 解析并在 Frontend 中注入共用文本引擎。
    # 只有声明字体确实不存在时才回退，并在 pages.json 的 font_warnings 里记录。

    # MTEXT 内联颜色码 \C0 是 ByBlock，矢量后端会解析成 fill:none，
    # 整段文字画出来是透明的（典型受害项：图框「设计信息」多行文本）。
    # 去掉 \C0 让它继承实体颜色，其余颜色码（\C4、\C39…）保留。
    # 带内联字体/颜色码的 MTEXT（典型：图框「设计信息」）在 importer 复制后
    # 矢量后端会整段不渲染，画出来是空白。用 plain_text 重建一份即可正常出图。
    def _rebuild_mtext(container):
        n = 0
        for o in list(container.query("MTEXT")):
            txt = o.plain_text()
            style = o.dxf.get("style", "Standard")
            if not sub.styles.has_entry(style):
                style = "Standard"
            attrs = {
                "char_height": o.dxf.get("char_height", 2.5),
                "insert": o.dxf.insert,
                "color": o.dxf.get("color", 256),
                "layer": o.dxf.layer,
                "style": style,
            }
            for k in ("rotation", "attachment_point", "width", "line_spacing_factor"):
                v = o.dxf.get(k, None)
                if v not in (None, 0):
                    attrs[k] = v
            try:
                container.delete_entity(o)
                container.add_mtext(txt, dxfattribs=attrs)
                n += 1
            except Exception:
                pass
        return n

    rebuilt = sum(_rebuild_mtext(b) for b in sub.blocks)

    made = {}
    page_fonts = []
    for key, cfg, bg, fn in (
        ("day", WHITE_CFG, "#ffffff", "page%d.svg" % idx),
        ("night", NIGHT_CFG, "#0b0e13", "page%d_night.svg" % idx),
    ):
        ctx, font_infos = text_fonts.build_render_context(sub, base_dir=src_path)
        if not page_fonts:
            page_fonts = font_infos
        be = SVGBackend()
        frontend = Frontend(ctx, be, config=cfg)
        frontend.pipeline.text_engine = text_fonts.renderer()
        frontend.draw_layout(sub.modelspace(), finalize=True)
        be.set_background(bg)
        svg = be.get_string(
            Page(max(x1 - x0, 1), max(y1 - y0, 1), Units.px),
            settings=Settings(output_layers=False),
            render_box=BoundingBox2d([(x0, y0), (x1, y1)]),
        )
        svg = restyle(svg, key, bg)
        svg = fix_size(svg)
        with open(os.path.join(outdir, fn), "w", encoding="utf-8") as fh:
            fh.write(svg)
        made[key] = fn

    # 蓝图由暗夜彩改写得出，省一次渲染
    with open(os.path.join(outdir, made["night"]), encoding="utf-8") as fh:
        night_svg = fh.read()
    blue_fn = "page%d_blue.svg" % idx
    with open(os.path.join(outdir, blue_fn), "w", encoding="utf-8") as fh:
        fh.write(restyle(night_svg, "blue", "#0b0e13"))
    made["blue"] = blue_fn

    kb = lambda f: os.path.getsize(os.path.join(outdir, f)) // 1024
    return idx, rebuilt, len(sel), {k: kb(f) for k, f in made.items()}, page_fonts


def _json_text(s):
    """写出 JSON 前的字符串保底清洗。

    图纸字节与声明编码不符时（如 GBK 字节 + R2007+ 版本），ezdxf 会按
    surrogateescape 读出代理字符；直接 json.dump 会 UnicodeEncodeError
    让整册分页崩掉。替换为 U+FFFD，分页照常完成。
    """
    if isinstance(s, str):
        return s.encode("utf-8", "replace").decode("utf-8")
    return s


def main():
    src_path, outdir, force_anchor, manual = parse_args(sys.argv)
    os.makedirs(outdir, exist_ok=True)

    workers = _workers(src_path)
    try:
        small = os.path.getsize(src_path) < _PARALLEL_MIN_BYTES
    except OSError:
        small = True
    if small and "DWG_AUDIT_WORKERS" not in os.environ:
        workers = 1
    runner = _Runner(workers)
    try:
        _run(src_path, outdir, force_anchor, manual, runner)
    finally:
        runner.close()


def _run(src_path, outdir, force_anchor, manual, runner):
    # 1) 各实体的包围盒。按 modelspace 的位置编号，后面选实体全靠序号，主进程不加载图纸。
    #    任务块按文本粗估的实体数切，子进程一启动就干活，不用先等谁来数一遍。
    est = _guess_entity_count(src_path) if runner.workers > 1 else 0
    step = max(300, -(-est // (runner.workers * 3))) if est else 0
    jobs = [(src_path, i, min(i + step, est)) for i in range(0, est, step)] if step else []
    jobs.append((src_path, est, None))       # 最后一块从估点起到末尾：估少了也不会丢实体
    records = [row for rows in runner.map(_entity_boxes, jobs) for row in rows]

    boxes, inserts, texts = [], [], {}
    for p, (layer, box, ins, name, text) in enumerate(records):
        if text is not None:
            texts.setdefault(text[0], []).append((text[1], text[2]))
        if box is None:
            if name is not None:
                inserts.append((name, None))
            if ins is None:
                # 没包围盒也没插入点的实体进不了任何一页，跳过
                continue
            # 带 \f字体 与 \W宽度因子 的 MTEXT 常算不出包围盒（典型：图框「设计信息」），
            # 若直接跳过就会整段消失。改用插入点做零尺寸兜底，保证能进页。
            b = BoundingBox2d([(ins[0], ins[1]), (ins[0], ins[1])])
        else:
            if name is not None:
                inserts.append((name, (box[0], box[1], box[3], box[4])))
            b = ezbbox.BoundingBox([(box[0], box[1], box[2]), (box[3], box[4], box[5])])
        boxes.append((_Ref(p, layer), b))
        if text is not None:
            texts.setdefault(text[0], []).append((text[1], text[2]))

    if not boxes:
        msg = ("未检测到有效图元：模型空间为空，或全部实体都无法计算包围盒，"
               "无法识别图框与分页。请确认图纸导出是否正常（空图/仅含 OLE 对象）。")
        print(msg)
        pj = os.path.join(outdir, "pages.json")
        with open(pj, "w", encoding="utf-8") as fh:
            json.dump({"anchor": "empty", "pages": [], "note": msg},
                      fh, ensure_ascii=False, indent=1)
        print("→ %s（0 页）" % pj)
        return

    if manual:
        frames, anchor_txt = manual, "manual"
        print("手工指定 %d 个页框" % len(frames))
    else:
        frames, anchor_txt, anchors = paginate(None, boxes, force=force_anchor, inserts=inserts, texts=texts)
        anchor_txt = _json_text(anchor_txt)   # 代理字符保底，避免 pages.json 写崩
        print("分页锚点：%s（%d 处）→ %d 页" % (anchor_txt, len(anchors), len(frames)))

    # 实体归页：与 audit 一致——中心距离最近的页框；重叠页框不再把同一实体画进多页。
    def _page_of(b):
        cx, cy = (b.extmin.x + b.extmax.x) / 2, (b.extmin.y + b.extmax.y) / 2
        best, best_d = None, None
        for idx, (x0, y0, x1, y1) in enumerate(frames, 1):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                d = (cx - (x0 + x1) / 2) ** 2 + (cy - (y0 + y1) / 2) ** 2
                if best_d is None or d < best_d:
                    best, best_d = idx, d
        if best is not None:
            return best
        # 中心点在框外：取重叠面积最大的页框，避免丢实体
        best, best_ov = None, 0.0
        for idx, (x0, y0, x1, y1) in enumerate(frames, 1):
            w = min(b.extmax.x, x1) - max(b.extmin.x, x0)
            h = min(b.extmax.y, y1) - max(b.extmin.y, y0)
            ov = w * h if w > 0 and h > 0 else 0.0
            if ov > best_ov:
                best, best_ov = idx, ov
        return best

    ent_page = {ref.pos: _page_of(b) for ref, b in boxes}

    # 2) 逐页出图，各页互不依赖，并行画。
    jobs = [(src_path, outdir, idx,
             [ref.pos for ref, _ in boxes if ent_page.get(ref.pos) == idx],
             (x0, y0, x1, y1))
            for idx, (x0, y0, x1, y1) in enumerate(frames, 1)]
    pages = []
    fonts_seen = {}
    font_warnings = []
    for idx, rebuilt, n_sel, kb, page_fonts in runner.map(_render_page, jobs):
        if rebuilt:
            print("      重建 MTEXT %d 处（避免内联格式导致整段不渲染）" % rebuilt)
        for fi in page_fonts or []:
            key = json.dumps(fi, ensure_ascii=False, sort_keys=True)
            fonts_seen[key] = fi
            for w in fi.get("warnings") or []:
                if w not in font_warnings:
                    font_warnings.append(w)
        pages.append({
            "index": idx,
            "img": "page%d.svg" % idx,
            "variants": {"night": "page%d_night.svg" % idx, "blue": "page%d_blue.svg" % idx, "day": "page%d.svg" % idx},
            "bbox": [round(v) for v in jobs[idx - 1][4]],
            "title": "",
            "entities": n_sel,
        })
        print("  第%d页：实体 %d，day %dKB / night %dKB / blue %dKB"
              % (idx, n_sel, kb["day"], kb["night"], kb["blue"]))

    # 手工指定页框时，先备份原 pages.json：
    # 传错一帧就会把整册页码与内容错位，且事后很难发现（曾因此把第3页认成
    # 「下墙板俯视图」，标题与图完全对不上）。
    pj = os.path.join(outdir, "pages.json")
    if manual and os.path.exists(pj):
        shutil.copyfile(pj, pj + ".bak")
        print("      已备份原分页到 pages.json.bak（--frames 会覆盖它）")

    fonts_list = [fonts_seen[k] for k in sorted(fonts_seen)]
    payload = {"anchor": anchor_txt, "pages": pages}
    if fonts_list:
        payload["fonts"] = fonts_list
    if font_warnings:
        payload["font_warnings"] = font_warnings
        for w in font_warnings:
            print("  [字体提示] %s" % w)
    with open(pj, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    print("→ %s" % pj)


if __name__ == "__main__":
    main()
