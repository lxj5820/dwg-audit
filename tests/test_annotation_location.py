# -*- coding: utf-8 -*-
"""问题标注框定位回归与前后对照。

用法:
    python tests/test_annotation_location.py
    python tests/test_annotation_location.py --report-only --tools-dir <旧版tools目录> --out-json <结果.json>
    python tests/test_annotation_location.py --label fixed --evidence-dir <证据目录> --save-samples <样本目录>

样本全部为合成 DXF（不含任何真实图纸数据），每个目标文字的参考坐标由 ezdxf
对原始实体/虚拟块展开实体独立求外框，不读取被测 auto_marks 的结果。
测试覆盖：普通横排、90°/270° 旋转、45° 斜向 MTEXT、嵌套旋转缩放块、
页边锚点、同页重复文字、同一行两个问题、手写 marks 锚点、多页不同图幅、
部分页缺失提示、多行 MTEXT 结构检查，以及单文件/普通 HTML 两条出图路径验证。
"""
import argparse
import contextlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_TOOLS = os.path.join(ROOT, "tools")
PAD = 28
HIT_IOU = 0.60
OVERLAP_IOU = 0.10
EVIDENCE_CASES = {
    "rot90_text", "rot45_mtext", "nested_rotated_scaled_block",
    "manual_same_row_anchor", "rotated_multiline_structure",
    "multipage_different_sizes", "multipage_partial_missing",
}


def _import_tools(tools_dir):
    tools_dir = os.path.abspath(tools_dir)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import ezdxf  # noqa: F401
    import audit
    import auto_marks
    return audit, auto_marks


def _new_doc():
    import ezdxf
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    return doc


def _add_frame(doc, name, x, y, w, h):
    blk = doc.blocks.new(name)
    blk.add_lwpolyline([(0, 0), (w, 0), (w, h), (0, h)], close=True)
    return doc.modelspace().add_blockref(name, (x, y))


def _add_text(msp, text, x, y, h=60, **attrs):
    t = msp.add_text(text, height=h, dxfattribs=attrs)
    t.set_placement((x, y))
    return t


def _entity_box(e):
    from ezdxf import bbox as ezbbox
    b = ezbbox.extents([e])
    return [round(float(b.extmin.x), 2), round(float(b.extmin.y), 2),
            round(float(b.extmax.x), 2), round(float(b.extmax.y), 2)]


def _flatten_insert(ins):
    for v in ins.virtual_entities():
        if v.dxftype() == "INSERT":
            yield from _flatten_insert(v)
        elif v.dxftype() in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
            yield v


def _leaf_boxes(ins, needle):
    out = []
    for v in _flatten_insert(ins):
        txt = v.plain_text() if v.dxftype() == "MTEXT" else (v.dxf.get("text", "") or "")
        if needle in txt:
            out.append(_entity_box(v))
    return out


# ---------------------------------------------------------------------------
# 独立参照：走实际 ezdxf 绘图 Frontend + 文本引擎生成字形轮廓路径，取路径外框。
# 不复用 audit/text_metrics 的算法，也不再用 ezdxf bbox 估算文字宽度；旧实现
# 会因同源估算把中文框算窄，这里是能直接捕捉该缺陷的参照。
# ---------------------------------------------------------------------------
_REF_FONT_MAP = {
    "simsun": "simsun.ttc", "宋体": "simsun.ttc", "simsun.ttc": "simsun.ttc",
    "simfang.ttf": "simfang.ttf", "仿宋": "simfang.ttf", "fangsong_gb2312": "simfang.ttf",
    "changfangsong": "simfang.ttf", "长仿宋体": "simfang.ttf",
    "simhei.ttf": "simhei.ttf", "黑体": "simhei.ttf",
    "microsoft yahei": "msyh.ttc", "微软雅黑": "msyh.ttc",
    "simkai.ttf": "simkai.ttf", "楷体": "simkai.ttf",
}


def _ref_pick_font(font):
    f = (font or "").strip()
    key = f.lower()
    if key in _REF_FONT_MAP:
        return _REF_FONT_MAP[key]
    if not key or key.endswith(".shx"):
        return "simhei.ttf"
    winfonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    if os.path.isfile(os.path.join(winfonts, f)):
        return f
    return "simhei.ttf"


def _render_glyph_entries(doc):
    """用实际绘图 Frontend 渲染 doc，返回每个文字实体的真实字形路径外框。"""
    import copy
    from ezdxf.addons.drawing import RenderContext, Frontend
    from ezdxf.addons.drawing.backend import BackendInterface
    from ezdxf.addons.drawing.config import Configuration, ColorPolicy, BackgroundPolicy

    class _Rec(BackendInterface):
        def __init__(self):
            self.cur, self.items = None, []

        def configure(self, config):
            pass

        def enter_entity(self, entity, properties):
            txt = None
            try:
                if entity.dxftype() == "MTEXT":
                    txt = entity.plain_text()
                elif entity.dxftype() in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
                    txt = entity.dxf.get("text", "")
            except Exception:
                txt = None
            self.cur = {"type": entity.dxftype(), "text": txt, "boxes": []}

        def exit_entity(self, entity):
            if (self.cur and self.cur["type"] in ("TEXT", "MTEXT", "ATTRIB")
                    and self.cur["boxes"]):
                xs, ys = [], []
                for b in self.cur["boxes"]:
                    xs += [b[0], b[2]]
                    ys += [b[1], b[3]]
                self.cur["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
                self.items.append(self.cur)
            self.cur = None

        def set_background(self, color):
            pass

        def draw_point(self, *a, **k):
            pass

        def draw_line(self, *a, **k):
            pass

        def draw_solid_lines(self, *a, **k):
            pass

        def draw_path(self, *a, **k):
            pass

        def draw_filled_paths(self, paths, properties):
            if self.cur is None:
                return
            xs, ys = [], []
            for p in paths:
                ext = p.extents()
                if ext:
                    xs += [ext[0].x, ext[1].x]
                    ys += [ext[0].y, ext[1].y]
            if xs and ys:
                self.cur["boxes"].append([min(xs), min(ys), max(xs), max(ys)])

        def draw_filled_polygon(self, *a, **k):
            pass

        def draw_image(self, *a, **k):
            pass

        def clear(self):
            pass

        def finalize(self):
            pass

    saved = []
    for st in doc.styles:
        saved.append((st, st.dxf.get("font", ""), st.dxf.get("bigfont", ""),
                      st.dxf.hasattr("bigfont")))
        st.dxf.font = _ref_pick_font(st.dxf.get("font", ""))
        if st.dxf.hasattr("bigfont"):
            st.dxf.bigfont = ""
    try:
        be = _Rec()
        cfg = Configuration(background_policy=BackgroundPolicy.WHITE,
                            color_policy=ColorPolicy.COLOR)
        Frontend(RenderContext(doc), be, config=cfg).draw_layout(doc.modelspace(), finalize=True)
        return be.items
    finally:
        for st, font, big, has_big in saved:
            st.dxf.font = font
            if has_big:
                st.dxf.bigfont = big
            elif st.dxf.hasattr("bigfont"):
                st.dxf.discard("bigfont")


def _rendered_box(doc, needle, near=None):
    """找 doc 中 needle 对应文字的实际渲染字形外框；near 仅用于重复文字就近匹配。"""
    entries = _render_glyph_entries(doc)
    n = re.sub(r"\s+", "", needle or "")
    cands = [e for e in entries
             if n and n in re.sub(r"\s+", "", e.get("text") or "")]
    if not cands:
        raise RuntimeError("渲染参照中找不到文字：%r" % needle)
    if near is not None:
        cx, cy = (near[0] + near[2]) / 2.0, (near[1] + near[3]) / 2.0
        cands.sort(key=lambda e: (
            ((e["bbox"][0] + e["bbox"][2]) / 2.0 - cx) ** 2
            + ((e["bbox"][1] + e["bbox"][3]) / 2.0 - cy) ** 2))
    return [round(float(v), 2) for v in cands[0]["bbox"]]


def _issue(cid, quoted=None, anchor=None, where="第1页", clause="六 / B4"):
    fix = "fx:%s 按标准修正" % cid
    if anchor is not None:
        problem = "问题 %s 需核对锚点" % cid
        it = {"sev": "一般", "clause": clause, "where": where,
              "problem": problem, "fix": fix, "anchor": anchor}
    else:
        problem = "问题 %s 的「%s」需核对" % (cid, quoted)
        it = {"sev": "一般", "clause": clause, "where": where,
              "problem": problem, "fix": fix}
    return it


def _make_scenarios():
    """返回 (scenarios, structural_targets)。每个 scenario 自带独立参考框。"""
    scenarios = []

    # 1. 普通横排居中文字
    doc = _new_doc()
    _add_frame(doc, "合成图框-横排", 0, 0, 6000, 4300)
    t = _add_text(doc.modelspace(), "正常居中说明", 3000, 3000, 60, halign=1, valign=2)
    scenarios.append({
        "id": "normal_centered", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C01", quoted="正常居中说明")],
        "manual": {},
        "expected": [{"issue_id": "C01", "page": 1,
                      "raw": _rendered_box(doc, "正常居中说明", _entity_box(t)),
                      "category": "横排"}],
    })

    # 2. 90° 竖排文字
    doc = _new_doc()
    _add_frame(doc, "合成图框-竖排90", 0, 0, 6000, 4300)
    t = _add_text(doc.modelspace(), "竖排铰链DTC厚门", 3000, 2300, 60, rotation=90)
    scenarios.append({
        "id": "rot90_text", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C02", quoted="竖排铰链DTC厚门")],
        "manual": {},
        "expected": [{"issue_id": "C02", "page": 1,
                      "raw": _rendered_box(doc, "竖排铰链DTC厚门", _entity_box(t)),
                      "category": "旋转90"}],
    })

    # 3. 270° 反向竖排文字
    doc = _new_doc()
    _add_frame(doc, "合成图框-竖排270", 0, 0, 6000, 4300)
    t = _add_text(doc.modelspace(), "反向竖排审核说明", 3200, 2000, 60, rotation=270)
    scenarios.append({
        "id": "rot270_text", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C03", quoted="反向竖排审核说明")],
        "manual": {},
        "expected": [{"issue_id": "C03", "page": 1,
                      "raw": _rendered_box(doc, "反向竖排审核说明", _entity_box(t)),
                      "category": "旋转270"}],
    })

    # 4. 嵌套块：外层旋转 37° + 缩放，内层再缩放 2 倍
    doc = _new_doc()
    _add_frame(doc, "合成图框-嵌套块", 0, 0, 6000, 4300)
    inner = doc.blocks.new("合成内块")
    inner.add_text("嵌套旋转块文字", height=60, dxfattribs={"insert": (0, 0)})
    outer = doc.blocks.new("合成外块")
    ref = outer.add_blockref("合成内块", (100, 100))
    ref.dxf.xscale = 2.0
    ref.dxf.yscale = 2.0
    ins = doc.modelspace().add_blockref("合成外块", (2200, 2100))
    ins.dxf.rotation = 37
    ins.dxf.xscale = 1.3
    ins.dxf.yscale = 1.3
    boxes = _leaf_boxes(ins, "嵌套旋转块文字")
    ref_box = _rendered_box(doc, "嵌套旋转块文字", boxes[0] if boxes else None)
    scenarios.append({
        "id": "nested_rotated_scaled_block", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C04", quoted="嵌套旋转块文字")],
        "manual": {},
        "expected": [{"issue_id": "C04", "page": 1, "raw": ref_box, "category": "嵌套旋转缩放块"}],
    })

    # 5. 45° 单行 MTEXT
    doc = _new_doc()
    _add_frame(doc, "合成图框-斜向MTEXT", 0, 0, 6000, 4300)
    mt = doc.modelspace().add_mtext("斜向单行标注", dxfattribs={
        "char_height": 60, "insert": (3000, 2200), "rotation": 45, "attachment_point": 1})
    scenarios.append({
        "id": "rot45_mtext", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C05", quoted="斜向单行标注")],
        "manual": {},
        "expected": [{"issue_id": "C05", "page": 1,
                      "raw": _rendered_box(doc, "斜向单行标注", _entity_box(mt)),
                      "category": "旋转45MTEXT"}],
    })

    # 6. 页边：MTEXT 右上对齐，插入点略在页框外 2mm，文字主体在页内
    doc = _new_doc()
    _add_frame(doc, "合成图框-页边", 0, 0, 6000, 4300)
    mt = doc.modelspace().add_mtext("页边单行标注", dxfattribs={
        "char_height": 60, "insert": (6002, 4000), "rotation": 0, "attachment_point": 3})
    scenarios.append({
        "id": "page_edge_anchor_outside", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C06", quoted="页边单行标注")],
        "manual": {},
        "expected": [{"issue_id": "C06", "page": 1,
                      "raw": _rendered_box(doc, "页边单行标注", _entity_box(mt)),
                      "category": "页边锚点"}],
    })

    # 7. 页边内侧右下角横排文字
    doc = _new_doc()
    _add_frame(doc, "合成图框-右下角", 0, 0, 6000, 4300)
    t = _add_text(doc.modelspace(), "右下角页边文字", 5990, 30, 60)
    t.dxf.halign = 2
    scenarios.append({
        "id": "page_edge_inside", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C07", quoted="右下角页边文字")],
        "manual": {},
        "expected": [{"issue_id": "C07", "page": 1,
                      "raw": _rendered_box(doc, "右下角页边文字", _entity_box(t)),
                      "category": "页边内侧"}],
    })

    # 8. 同页重复文字、不同字号（两处都应标注）
    doc = _new_doc()
    _add_frame(doc, "合成图框-重复字号", 0, 0, 6000, 4300)
    t1 = _add_text(doc.modelspace(), "重复标注值", 1500, 2800, 60)
    t2 = _add_text(doc.modelspace(), "重复标注值", 3500, 1300, 90)
    scenarios.append({
        "id": "duplicate_heights", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C08", quoted="重复标注值")],
        "manual": {},
        "expected": [
            {"issue_id": "C08", "page": 1,
             "raw": _rendered_box(doc, "重复标注值", _entity_box(t1)), "category": "重复文字-小字"},
            {"issue_id": "C08", "page": 1,
             "raw": _rendered_box(doc, "重复标注值", _entity_box(t2)), "category": "重复文字-大字"},
        ],
    })

    # 9. 同一行上两个不同问题（不能被同行去重误删）
    doc = _new_doc()
    _add_frame(doc, "合成图框-同行两问题", 0, 0, 6000, 4300)
    t1 = _add_text(doc.modelspace(), "左侧问题目标", 1000, 2800, 60)
    t2 = _add_text(doc.modelspace(), "右侧问题目标", 3500, 2800, 60)
    scenarios.append({
        "id": "same_row_two_issues", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C09A", quoted="左侧问题目标"),
                   _issue("C09B", quoted="右侧问题目标")],
        "manual": {},
        "expected": [
            {"issue_id": "C09A", "page": 1,
             "raw": _rendered_box(doc, "左侧问题目标", _entity_box(t1)), "category": "同行问题-左"},
            {"issue_id": "C09B", "page": 1,
             "raw": _rendered_box(doc, "右侧问题目标", _entity_box(t2)), "category": "同行问题-右"},
        ],
    })

    # 10. 手写 marks.json 锚点：同行两个独立目标，间隙 120（字高 60，约 2 字高；
    #     并集仍小于单个框宽 3 倍，因此旧实现会误并成一个长框，新实现按间隙拆开）
    doc = _new_doc()
    _add_frame(doc, "合成图框-手写锚点", 0, 0, 6000, 4300)
    t1 = _add_text(doc.modelspace(), "手动目标A", 1500, 2800, 60)
    ref_b1 = _rendered_box(doc, "手动目标A", _entity_box(t1))
    t2 = _add_text(doc.modelspace(), "手动目标A", ref_b1[2] + 120, 2800, 60)
    b1 = _rendered_box(doc, "手动目标A", _entity_box(t1))
    b2 = _rendered_box(doc, "手动目标A", _entity_box(t2))
    scenarios.append({
        "id": "manual_same_row_anchor", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "pad": 10,
        "issues": [],
        "manual": {"1": [{"no": "M1-1", "anchor": "手动目标A", "pad": 10,
                          "sev": "一般", "title": "手动锚点", "desc": "fx:C10 手工锚点"}]},
        "expected": [
            {"issue_id": "C10", "page": 1, "raw": b1, "category": "手写同行-左"},
            {"issue_id": "C10", "page": 1, "raw": b2, "category": "手写同行-右"},
        ],
    })

    # 11. 多页、不同图幅；同一问题跨两页
    doc = _new_doc()
    _add_frame(doc, "合成图框-第一页", 0, 0, 6000, 4300)
    _add_frame(doc, "合成图框-第二页", 7000, 0, 4200, 2970)
    t1 = _add_text(doc.modelspace(), "跨页定位标记", 2500, 2500, 60)
    t2 = _add_text(doc.modelspace(), "跨页定位标记", 8200, 1700, 42)
    scenarios.append({
        "id": "multipage_different_sizes", "doc": doc,
        "pages": [[0, 0, 6000, 4300], [7000, 0, 11200, 2970]],
        "issues": [_issue("C11", quoted="跨页定位标记", where="第1–2页")],
        "manual": {},
        "expected": [
            {"issue_id": "C11", "page": 1,
             "raw": _rendered_box(doc, "跨页定位标记", _entity_box(t1)), "category": "多页A1页"},
            {"issue_id": "C11", "page": 2,
             "raw": _rendered_box(doc, "跨页定位标记", _entity_box(t2)), "category": "多页A2页"},
        ],
    })

    # 12. 多页问题中只有一页存在锚点：已定位页照常标注，缺页必须提示人工定位
    doc = _new_doc()
    _add_frame(doc, "合成图框-部分页一", 0, 0, 6000, 4300)
    _add_frame(doc, "合成图框-部分页二", 7000, 0, 6000, 4300)
    t2 = _add_text(doc.modelspace(), "仅第二页存在", 8500, 2200, 60)
    scenarios.append({
        "id": "multipage_partial_missing", "doc": doc,
        "pages": [[0, 0, 6000, 4300], [7000, 0, 13000, 4300]],
        "issues": [_issue("C12", quoted="仅第二页存在", where="第1–2页")],
        "manual": {},
        "expected": [
            {"issue_id": "C12", "page": 2,
             "raw": _rendered_box(doc, "仅第二页存在", _entity_box(t2)),
             "category": "部分页缺失-存在页"},
        ],
    })

    # 13. 旋转多行 MTEXT 结构检查（不按单行 IoU 计入目标数，避免用近似行框自证）
    doc = _new_doc()
    _add_frame(doc, "合成图框-旋转多行", 0, 0, 6000, 4300)
    mt = doc.modelspace().add_mtext("第一行柜体说明\n第二行铰链DTC厚门铰链\n第三行拉手说明", dxfattribs={
        "char_height": 60, "insert": (3000, 3000), "rotation": 45, "attachment_point": 1})
    scenarios.append({
        "id": "rotated_multiline_structure", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C13", quoted="铰链DTC")],
        "manual": {},
        "expected": [],
        "structure_needle": "第二行铰链DTC",
        "structure_whole_box": _rendered_box(doc, "第一行柜体说明", _entity_box(mt)),
        "structure_rotation": 45.0,
    })
    return scenarios


# ---------------------------------------------------------------------------
# 独立度量：由最终 marked SVG 的外框反算世界坐标
# ---------------------------------------------------------------------------
def _iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def _clip_box(b, page):
    out = [max(b[0], page[0]), max(b[1], page[1]), min(b[2], page[2]), min(b[3], page[3])]
    if out[2] <= out[0] or out[3] <= out[1]:
        return None
    return out


def _expected_padded_box(raw, page, pad=PAD):
    b = [raw[0] - pad * 0.35, raw[1] - pad * 0.15,
         raw[2] + pad * 0.35, raw[3] + pad * 0.15]
    return _clip_box(b, page)


def _outline_rects(svg_text):
    return re.findall(
        r'<rect x="([-\d.]+)" y="([-\d.]+)" width="([-\d.]+)" height="([-\d.]+)" '
        r'fill="none" stroke="[^"]+"', svg_text)


def _recover_world_boxes(svg_path, page):
    with open(svg_path, encoding="utf-8") as fh:
        s = fh.read()
    m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"', s[:800])
    if not m:
        return []
    W, H = float(m.group(1)), float(m.group(2))
    x0, y0, x1, y1 = page
    sx, sy = W / (x1 - x0), H / (y1 - y0)
    u = W / 1000.0
    pad = 3.0 * u
    out = []
    for rx, ry, rw, rh in _outline_rects(s):
        rx, ry, rw, rh = float(rx), float(ry), float(rw), float(rh)
        wx0 = x0 + (rx + pad) / sx
        wx1 = x0 + (rx + rw - pad) / sx
        wy1 = y1 - (ry + pad) / sy
        wy0 = y1 - (ry + rh - pad) / sy
        out.append([round(wx0, 2), round(wy0, 2), round(wx1, 2), round(wy1, 2)])
    return out


def _issue_id_from_marked(m):
    blob = (m.get("desc") or "") + " " + (m.get("title") or "")
    hit = re.search(r"fx:([A-Za-z0-9_]+)", blob)
    return hit.group(1) if hit else ""


def _write_stub_svg(path, page):
    w, h = page[2] - page[0], page[3] - page[1]
    vh = round(1000000 * h / max(w, 1e-9))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="%d" '
                 'viewBox="0 0 1000000 %d"><rect x="0" y="0" width="1000000" height="%d" '
                 'fill="#ffffff"/></svg>' % (max(vh // 1000, 1), vh, vh))


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)


def _valid_report(issues):
    meta = {"file": "定位合成样本.dxf", "format": "AC1024", "size": "0.1 MB",
            "entities": 10, "layers": 3, "texts": 5, "dims": 0, "pages": 1,
            "date": "2026-12-17", "source": "定位回归合成样本"}
    scores = [{"name": "A 图框与页面", "get": 25, "max": 25, "note": ""},
              {"name": "B 视图完整性", "get": 35, "max": 35, "note": ""},
              {"name": "C 图框信息栏", "get": 15, "max": 15, "note": ""},
              {"name": "D 标注规范", "get": 20, "max": 20, "note": ""},
              {"name": "E 输出与技术规范", "get": 5, "max": 5, "note": ""}]
    return {"meta": meta, "score": 100, "verdict": "合格", "action": "进拆单",
            "line": "定位回归合成样本", "scores": scores, "redlines": [],
            "issues": issues, "manual": []}


def _run_case(sc, audit, auto_marks, tools_dir, evidence_dir=None, label="run"):
    work = tempfile.mkdtemp(prefix="dwg-annloc-%s-" % sc["id"])
    try:
        dxf_path = os.path.join(work, "drawing.dxf")
        sc["doc"].saveas(dxf_path)
        img_dir = os.path.join(work, "img")
        os.makedirs(img_dir, exist_ok=True)
        pages = sc["pages"]
        pages_meta = []
        for i, pb in enumerate(pages, 1):
            for fn in ("page%d.svg" % i, "page%d_night.svg" % i, "page%d_blue.svg" % i):
                _write_stub_svg(os.path.join(img_dir, fn), pb)
            pages_meta.append({
                "index": i, "title": "第%d页" % i, "bbox": pb, "img": "page%d.svg" % i,
                "variants": {"day": "page%d.svg" % i, "night": "page%d_night.svg" % i,
                             "blue": "page%d_blue.svg" % i}})
        _write_json(os.path.join(img_dir, "pages.json"), {"anchor": "合成样本", "pages": pages_meta})
        facts_path = os.path.join(work, "facts.json")
        with contextlib.redirect_stdout(io.StringIO()):
            facts = audit.analyze(sc["doc"], dxf_path, facts_path,
                                  pages_json=os.path.join(img_dir, "pages.json"), no_overrides=True)
        page_map = {i: list(pb) for i, pb in enumerate(pages, 1)}
        report = _valid_report(sc["issues"])
        with contextlib.redirect_stdout(io.StringIO()):
            marks, skipped = auto_marks.build(facts, report, total_pages=len(pages), page_boxes=page_map)
        for pg, items in (sc.get("manual") or {}).items():
            marks.setdefault(str(pg), []).extend(items)
        _write_json(os.path.join(work, "marks.json"), marks)
        _write_json(os.path.join(work, "report.json"), report)
        pa = []
        for i, pb in enumerate(pages, 1):
            pa.append({"idx": i, "title": "第%d页" % i, "img": "img/page%d.svg" % i,
                       "variants": {"day": "img/page%d.svg" % i, "night": "img/page%d_night.svg" % i,
                                    "blue": "img/page%d_blue.svg" % i}, "bbox": pb})
        _write_json(os.path.join(work, "pages_analysis.json"), pa)

        markup_py = os.path.join(tools_dir, "markup_issues.py")
        cp = subprocess.run([sys.executable, markup_py, work], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", check=False)
        if cp.returncode != 0:
            raise RuntimeError("markup_issues 失败 rc=%s\n%s\n%s" % (cp.returncode, cp.stdout, cp.stderr))
        pa_out = json.load(open(os.path.join(work, "pages_analysis.json"), encoding="utf-8"))
        actual = {}   # issue_id -> [(page, box)]
        for pg in pa_out:
            pno = pg["idx"]
            svg_rel = (pg.get("marked_variants") or {}).get("day")
            if not svg_rel:
                continue
            svg_path = svg_rel if os.path.isabs(svg_rel) else os.path.join(work, svg_rel)
            boxes = _recover_world_boxes(svg_path, pages[pno - 1])
            mi = pg.get("marked_issues") or []
            if len(boxes) != len(mi):
                raise RuntimeError("%s 第%d页 SVG 框数 %d != marked_issues %d"
                                   % (sc["id"], pno, len(boxes), len(mi)))
            for meta_item, b in zip(mi, boxes):
                iid = _issue_id_from_marked(meta_item)
                actual.setdefault(iid, []).append((pno, b))
            if evidence_dir and sc["id"] in EVIDENCE_CASES:
                os.makedirs(evidence_dir, exist_ok=True)
                shutil.copyfile(svg_path, os.path.join(
                    evidence_dir, "%s_%s_marked_page%d.svg" % (label, sc["id"], pno)))

        # 逐目标度量（每个 issue 内一对一贪心匹配，IoU 高者先匹配）
        case_pad = sc.get("pad", PAD)
        targets_out = []
        by_issue = {}
        for t in sc["expected"]:
            by_issue.setdefault(t["issue_id"], []).append(t)
        used_actual = set()
        for iid, ts in by_issue.items():
            acts = actual.get(iid, [])
            pairs = []
            for ti, t in enumerate(ts):
                exp_box = _expected_padded_box(t["raw"], pages[t["page"] - 1], case_pad)
                for ai, (apg, abox) in enumerate(acts):
                    if apg == t["page"]:
                        pairs.append((_iou(exp_box, abox), ti, ai))
            pairs.sort(reverse=True)
            matched = {}
            used_local = set()
            for iou, ti, ai in pairs:
                if iou < HIT_IOU:
                    continue
                if ti in matched or ai in used_local:
                    continue
                matched[ti] = (ai, iou)
                used_local.add(ai)
                used_actual.add((iid, ai))
            for ti, t in enumerate(ts):
                exp_box = _expected_padded_box(t["raw"], pages[t["page"] - 1], case_pad)
                same = [(ai, abox, _iou(exp_box, abox)) for ai, (apg, abox) in enumerate(acts)
                        if apg == t["page"]]
                best_ai, best_box, best_iou = (max(same, key=lambda x: x[2]) if same else (None, None, 0.0))
                status = "hit"
                if ti in matched:
                    ai, iou = matched[ti]
                    best_iou = iou
                    best_box = acts[ai][1]
                elif best_iou >= OVERLAP_IOU:
                    status = "deviation"
                elif len(ts) == 1 and acts and all(apg != t["page"] for apg, _ in acts):
                    status = "wrong_page"
                else:
                    status = "unlocated"
                ecx = (exp_box[0] + exp_box[2]) / 2.0
                ecy = (exp_box[1] + exp_box[3]) / 2.0
                dx = round((best_box[0] + best_box[2]) / 2.0 - ecx, 1) if best_box else None
                dy = round((best_box[1] + best_box[3]) / 2.0 - ecy, 1) if best_box else None
                targets_out.append({
                    "case": sc["id"], "issue_id": iid, "category": t["category"],
                    "expected_page": t["page"], "status": status,
                    "iou": round(best_iou, 3), "center_dx": dx, "center_dy": dy,
                    "expected_box": [round(v, 1) for v in exp_box],
                    "actual_box": [round(v, 1) for v in best_box] if best_box else None,
                    "actual_page": next((apg for ai, (apg, _) in enumerate(acts)
                                         if best_box is not None and acts[ai][1] == best_box), None),
                })
        extra_boxes = 0
        if sc["expected"]:
            for iid, acts in actual.items():
                ts = by_issue.get(iid, [])
                for ai, (apg, abox) in enumerate(acts):
                    if (iid, ai) in used_actual:
                        continue
                    best = 0.0
                    for t in ts:
                        if t["page"] == apg:
                            best = max(best, _iou(_expected_padded_box(
                                t["raw"], pages[apg - 1], case_pad), abox))
                    if best < OVERLAP_IOU:
                        extra_boxes += 1

        structure = []
        if sc.get("structure_needle"):
            tfact = next((t for t in facts.get("texts", []) if sc["structure_needle"] in (t.get("t") or "")), None)
            lines = (tfact or {}).get("mt_lines") or []
            structure.append(("旋转多行 MTEXT 拆出行数=3", len(lines) == 3, "lines=%d" % len(lines)))
            wb = sc["structure_whole_box"]
            tol = 2.0
            inside = bool(lines) and all(
                ln["bbox"][0] >= wb[0] - tol and ln["bbox"][1] >= wb[1] - tol
                and ln["bbox"][2] <= wb[2] + tol and ln["bbox"][3] <= wb[3] + tol for ln in lines)
            structure.append(("各旋转行框均位于整块 MTEXT 外框内", inside,
                              "whole=%r lines=%r" % (wb, [x.get("bbox") for x in lines])))
            # 独立几何不变量：各行中心在文字「向下换行」方向的投影应单调且大致等距。
            # 旧实现把 45° 旋转块的轴对齐外框当水平/垂直文本硬切，行中心投影间距严重不均。
            # 旋转角来自合成样本的已知输入，不读取 facts.rotation，避免被测字段自证。
            rot = math.radians(float(sc.get("structure_rotation") or 0.0))
            down_x, down_y = math.sin(rot), -math.cos(rot)
            proj = []
            for ln in lines:
                b = ln.get("bbox") or [0, 0, 0, 0]
                cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
                proj.append(cx * down_x + cy * down_y)
            gaps = [proj[i + 1] - proj[i] for i in range(len(proj) - 1)]
            evenly = False
            if len(gaps) >= 2:
                avg = sum(gaps) / len(gaps)
                evenly = all(0.5 * avg <= g <= 1.5 * avg for g in gaps)
            structure.append(("旋转多行各行中心沿换行方向单调且等距", evenly,
                              "gaps=%r" % ([round(g, 1) for g in gaps],)))
            marks_c13 = [m for m in (marks.get("1") or []) if "fx:C13" in (m.get("desc") or "")]
            okmark = len(marks_c13) == 1
            if okmark:
                mb = marks_c13[0]["bbox"]
                area_ratio = ((mb[2] - mb[0]) * (mb[3] - mb[1])) / max(
                    (wb[2] - wb[0]) * (wb[3] - wb[1]), 1.0)
                okmark = 0.05 <= area_ratio <= 0.9 and (
                    mb[0] >= wb[0] - 80 and mb[2] <= wb[2] + 80
                    and mb[1] >= wb[1] - 80 and mb[3] <= wb[3] + 80)
            else:
                area_ratio = 0.0
            structure.append(("旋转多行命中行生成单行小框而非整块大框", okmark,
                              "marks=%r area_ratio=%.2f" % (marks_c13, area_ratio)))

        # 缺页提示检查
        note = ""
        if sc["id"] == "multipage_partial_missing":
            hit_notes = [r for _, r in skipped if "第1页" in r and ("人工定位" in r or "未找到" in r)]
            note = hit_notes[0] if hit_notes else ""
            structure.append(("缺页在第 skipped 中明确提示人工定位", bool(note), "skipped=%r" % (skipped,)))

        integration = []
        if sc["id"] == "normal_centered":
            build_py = os.path.join(tools_dir, "build_html.py")
            single_html = os.path.join(work, "report_single.html")
            normal_html = os.path.join(work, "report_normal.html")
            cp1 = subprocess.run([sys.executable, build_py, work, os.path.join(work, "report.json"),
                                  single_html, "--single"], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", check=False)
            cp2 = subprocess.run([sys.executable, build_py, work, os.path.join(work, "report.json"),
                                  normal_html], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", check=False)
            s1 = open(single_html, encoding="utf-8").read() if os.path.isfile(single_html) else ""
            s2 = open(normal_html, encoding="utf-8").read() if os.path.isfile(normal_html) else ""
            integration.append(("单文件 HTML 内联标注层成功",
                                cp1.returncode == 0 and 'class="dwg-mk"' in s1 and 'fill="none"' in s1,
                                "rc=%s" % cp1.returncode))
            integration.append(("普通 HTML 采用标注变体图片路径",
                                cp2.returncode == 0 and "marked" in s2 and "data-night-marked" in s2,
                                "rc=%s" % cp2.returncode))

        return {
            "case": sc["id"], "targets": targets_out, "extra_boxes": extra_boxes,
            "skipped": [{"issue_index": i, "reason": r} for i, r in skipped],
            "structure": [{"name": n, "ok": bool(ok), "detail": d} for n, ok, d in structure],
            "integration": [{"name": n, "ok": bool(ok), "detail": d} for n, ok, d in integration],
            "pages": pages, "marks": marks,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_suite(tools_dir=DEFAULT_TOOLS, report_only=False, evidence_dir=None,
              save_samples=None, label="run", out_json=None, keep_samples=False):
    tools_dir = os.path.abspath(tools_dir)
    audit, auto_marks = _import_tools(tools_dir)
    scenarios = _make_scenarios()
    results = []
    for sc in scenarios:
        if save_samples or keep_samples:
            sd = save_samples or evidence_dir
            os.makedirs(sd, exist_ok=True)
            sc["doc"].saveas(os.path.join(sd, "%s.dxf" % sc["id"]))
            _write_json(os.path.join(sd, "%s_truth.json" % sc["id"]), {
                "pages": sc["pages"], "expected": sc["expected"],
                "issues": sc["issues"],
            })
        results.append(_run_case(sc, audit, auto_marks, tools_dir, evidence_dir, label))
    targets = [t for r in results for t in r["targets"]]
    summary = {
        "targets": len(targets),
        "hits": sum(1 for t in targets if t["status"] == "hit"),
        "deviation": sum(1 for t in targets if t["status"] == "deviation"),
        "wrong_page": sum(1 for t in targets if t["status"] == "wrong_page"),
        "unlocated": sum(1 for t in targets if t["status"] == "unlocated"),
        "hit_rate": round(sum(1 for t in targets if t["status"] == "hit") / max(len(targets), 1) * 100, 1),
        "extra_boxes": sum(r["extra_boxes"] for r in results),
        "structure_failed": sum(1 for r in results for c in r["structure"] if not c["ok"]),
        "integration_failed": sum(1 for r in results for c in r["integration"] if not c["ok"]),
    }
    out = {"tools_dir": tools_dir, "label": label, "summary": summary, "cases": results}
    if out_json:
        _write_json(out_json, out)
    if evidence_dir:
        _write_json(os.path.join(evidence_dir, "%s_results.json" % label), out)
    print("%s 目标 %d：命中 %d，偏差 %d，错页 %d，无法定位 %d，命中率 %.1f%%；"
          "多余框 %d，结构失败 %d，集成失败 %d"
          % (label, summary["targets"], summary["hits"], summary["deviation"],
             summary["wrong_page"], summary["unlocated"], summary["hit_rate"],
             summary["extra_boxes"], summary["structure_failed"], summary["integration_failed"]))
    for r in results:
        for t in r["targets"]:
            print("  [%-8s] %-24s %-16s page=%s IoU=%.2f dx=%s dy=%s"
                  % (t["status"], t["case"], t["category"], t["expected_page"],
                     t["iou"], t["center_dx"], t["center_dy"]))
        for c in r["structure"] + r["integration"]:
            if not c["ok"]:
                print("  [FAIL] %s: %s" % (c["name"], c["detail"]))
    failed = (summary["deviation"] or summary["wrong_page"] or summary["unlocated"]
              or summary["extra_boxes"] or summary["structure_failed"] or summary["integration_failed"])
    return out, (0 if report_only or not failed else 1)


def test_annotation_location():
    """pytest 入口：全部合成目标必须命中且结构/集成检查通过。"""
    _out, rc = run_suite()
    assert rc == 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="问题标注框定位回归与前后对照")
    ap.add_argument("--tools-dir", default=DEFAULT_TOOLS, help="被测 tools 目录（可指向旧版快照）")
    ap.add_argument("--report-only", action="store_true", help="只输出指标，不因失败返回非 0")
    ap.add_argument("--out-json", help="完整结果 JSON 输出路径")
    ap.add_argument("--evidence-dir", help="保存对照结果与示例 SVG 的目录")
    ap.add_argument("--save-samples", help="保存合成 DXF 与独立参考坐标 JSON 的目录")
    ap.add_argument("--label", default="run", help="本次运行标签（baseline/fixed）")
    args = ap.parse_args(argv)
    _out, rc = run_suite(tools_dir=args.tools_dir, report_only=args.report_only,
                         evidence_dir=args.evidence_dir, save_samples=args.save_samples,
                         label=args.label, out_json=args.out_json)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
