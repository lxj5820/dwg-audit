# -*- coding: utf-8 -*-
"""独立渲染字形标注回归（实际 SVG 路径为准，不依赖 audit 的文字宽度估算）。

流程：合成 DXF → render_pages.py 出真实矢量 SVG → audit/marks/markup_issues 出 marked SVG；
直接解析最终 SVG 的填充字形路径与标注框矩形，逐目标核对：
  - 字形覆盖比例（bbox 与采样点）
  - 框紧贴度（标注框面积 / 实际字形 bbox 面积）
  - 同页归属（错页）、多余框、空白页不误报
  - 编号圆标不压任何字形、不出画布
另含中英混排、纯英文数字、纯中文、旋转多行 MTEXT 行框场景。

用法:
    python tests/test_annotation_render_glyph.py
    python tests/test_annotation_render_glyph.py --tools-dir <旧版tools目录> --report-only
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
COV_MIN = 0.99
TIGHT_MAX = 2.5

RESULTS = []


def check(cond, msg, detail=""):
    RESULTS.append({"ok": bool(cond), "msg": msg, "detail": str(detail)[:500]})
    return bool(cond)


def _import_tools(tools_dir):
    tools_dir = os.path.abspath(tools_dir)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import ezdxf  # noqa: F401
    import audit
    import auto_marks
    return audit, auto_marks


# ---------------------------------------------------------------------------
# SVG 路径与几何解析（纯标准库，实际读取 render_pages 产物）
# ---------------------------------------------------------------------------
def _svg_viewbox(svg):
    m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"', svg[:1200])
    if not m:
        raise RuntimeError("SVG 缺少 viewBox")
    return float(m.group(1)), float(m.group(2))


def _svg_fill_classes(svg):
    styles = " ".join(re.findall(r"<style>(.*?)</style>", svg, re.S))
    out = set()
    for cls, body in re.findall(r"\.(C[0-9A-Fa-f]+)\s*\{([^}]*)\}", styles):
        if re.search(r"stroke:\s*none", body) and not re.search(r"fill:\s*none", body):
            out.add(cls)
    return out


def _attrs(tag):
    return dict(re.findall(r'([\w:-]+)="([^"]*)"', tag))


def _parse_path_points(d, steps=6):
    """解析 SVG path d，采样曲线得到轮廓点；用于字形 bbox 与覆盖比例。"""
    ts = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d)
    pts = []
    i = 0
    curx = cury = sx = sy = 0.0
    last_ctrl = None
    cmd = None
    n = len(ts)

    def num():
        nonlocal i
        v = float(ts[i])
        i += 1
        return v

    while i < n:
        if ts[i].isalpha():
            cmd = ts[i]
            i += 1
            if cmd in "Zz":
                curx, cury = sx, sy
                pts.append((curx, cury))
                last_ctrl = None
                continue
        if cmd is None:
            break
        C = cmd.upper()
        rel = cmd.islower()
        if C == "M":
            x, y = num(), num()
            if rel:
                x += curx; y += cury
            curx, cury = x, y
            sx, sy = x, y
            pts.append((x, y))
            cmd = "l" if rel else "L"
            last_ctrl = None
        elif C == "L":
            x, y = num(), num()
            if rel:
                x += curx; y += cury
            curx, cury = x, y
            pts.append((x, y))
            last_ctrl = None
        elif C == "H":
            x = num()
            curx = curx + x if rel else x
            pts.append((curx, cury))
            last_ctrl = None
        elif C == "V":
            y = num()
            cury = cury + y if rel else y
            pts.append((curx, cury))
            last_ctrl = None
        elif C == "Q":
            x1, y1, x, y = num(), num(), num(), num()
            if rel:
                x1 += curx; y1 += cury; x += curx; y += cury
            x0, y0 = curx, cury
            for k in range(1, steps + 1):
                t = k / float(steps); mt = 1.0 - t
                pts.append((mt * mt * x0 + 2 * mt * t * x1 + t * t * x,
                            mt * mt * y0 + 2 * mt * t * y1 + t * t * y))
            curx, cury = x, y
            last_ctrl = ("Q", x1, y1)
        elif C == "T":
            x, y = num(), num()
            if rel:
                x += curx; y += cury
            if last_ctrl and last_ctrl[0] == "Q":
                x1, y1 = 2 * curx - last_ctrl[1], 2 * cury - last_ctrl[2]
            else:
                x1, y1 = curx, cury
            x0, y0 = curx, cury
            for k in range(1, steps + 1):
                t = k / float(steps); mt = 1.0 - t
                pts.append((mt * mt * x0 + 2 * mt * t * x1 + t * t * x,
                            mt * mt * y0 + 2 * mt * t * y1 + t * t * y))
            curx, cury = x, y
            last_ctrl = ("Q", x1, y1)
        elif C == "C":
            x1, y1, x2, y2, x, y = num(), num(), num(), num(), num(), num()
            if rel:
                x1 += curx; y1 += cury; x2 += curx; y2 += cury; x += curx; y += cury
            x0, y0 = curx, cury
            for k in range(1, steps + 1):
                t = k / float(steps); mt = 1.0 - t
                pts.append((mt**3*x0 + 3*mt*mt*t*x1 + 3*mt*t*t*x2 + t**3*x,
                            mt**3*y0 + 3*mt*mt*t*y1 + 3*mt*t*t*y2 + t**3*y))
            curx, cury = x, y
            last_ctrl = ("C", x2, y2)
        elif C == "S":
            x2, y2, x, y = num(), num(), num(), num()
            if rel:
                x2 += curx; y2 += cury; x += curx; y += cury
            if last_ctrl and last_ctrl[0] == "C":
                x1, y1 = 2 * curx - last_ctrl[1], 2 * cury - last_ctrl[2]
            else:
                x1, y1 = curx, cury
            x0, y0 = curx, cury
            for k in range(1, steps + 1):
                t = k / float(steps); mt = 1.0 - t
                pts.append((mt**3*x0 + 3*mt*mt*t*x1 + 3*mt*t*t*x2 + t**3*x,
                            mt**3*y0 + 3*mt*mt*t*y1 + 3*mt*t*t*y2 + t**3*y))
            curx, cury = x, y
            last_ctrl = ("C", x2, y2)
        elif C == "A":
            # 弧线仅作端点近似（当前 ezdxf 字形路径不会走到这里）
            num(); num(); num(); num(); num()
            x, y = num(), num()
            if rel:
                x += curx; y += cury
            curx, cury = x, y
            pts.append((curx, cury))
            last_ctrl = None
        else:
            break
    return pts


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


def _parse_fill_paths(svg):
    classes = _svg_fill_classes(svg)
    out = []
    for m in re.finditer(r"<path\b[^>]*>", svg):
        tag = m.group(0)
        at = _attrs(tag)
        cls = (at.get("class") or "").strip()
        d = at.get("d") or ""
        if not d or (classes and cls not in classes):
            continue
        pts = _parse_path_points(d)
        if not pts:
            continue
        out.append({"bbox": _bbox(pts), "points": pts})
    return out


def _parse_outline_rects(svg):
    out = []
    for m in re.finditer(r"<rect\b[^>]*>", svg):
        at = _attrs(m.group(0))
        if at.get("fill") != "none" or "stroke-dasharray" not in at:
            continue
        x, y = float(at["x"]), float(at["y"])
        w, h = float(at["width"]), float(at["height"])
        out.append([x, y, x + w, y + h])
    return out


def _parse_badges(svg):
    out = []
    for m in re.finditer(r"<circle\b[^>]*>", svg):
        at = _attrs(m.group(0))
        if "cx" not in at or "cy" not in at or "r" not in at:
            continue
        cx, cy, r = float(at["cx"]), float(at["cy"]), float(at["r"])
        out.append([cx - r, cy - r, cx + r, cy + r])
    return out


def _inter_area(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _center(b):
    return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)


def _model_to_svg(pt, page, W, H):
    x0, y0, x1, y1 = page
    return ((pt[0] - x0) * W / (x1 - x0), (y1 - pt[1]) * H / (y1 - y0))


# ---------------------------------------------------------------------------
# 合成场景
# ---------------------------------------------------------------------------
def _new_doc():
    import ezdxf
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    return doc


def _frame(doc, name, x, y, w, h):
    blk = doc.blocks.new(name)
    blk.add_lwpolyline([(0, 0), (w, 0), (w, h), (0, h)], close=True)
    return doc.modelspace().add_blockref(name, (x, y))


def _text(doc, s, x, y, h=60, **attrs):
    t = doc.modelspace().add_text(s, height=h, dxfattribs=attrs)
    t.set_placement((x, y))
    return t


def _issue(iid, quoted, where="第1页"):
    return {"sev": "一般", "clause": "六 / B4", "where": where,
            "problem": "问题 %s 的「%s」需核对" % (iid, quoted),
            "fix": "fx:%s 按标准修正" % iid}


def _make_scenarios():
    scenarios = []

    # 1. 同页重复文字、不同字号（旧版 6 个失败目标中的 2 个）
    doc = _new_doc(); _frame(doc, "合成图框-重复字号", 0, 0, 6000, 4300)
    _text(doc, "重复标注值", 1500, 2800, 60)
    _text(doc, "重复标注值", 3500, 1300, 90)
    scenarios.append({
        "id": "duplicate_heights", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C08", "重复标注值")],
        "targets": [
            {"issue": "C08", "page": 1, "near": (1650, 2830), "cat": "重复文字-小字"},
            {"issue": "C08", "page": 1, "near": (3750, 1340), "cat": "重复文字-大字"},
        ],
    })

    # 2. 多页不同图幅（2 个失败目标）
    doc = _new_doc()
    _frame(doc, "合成图框-第一页", 0, 0, 6000, 4300)
    _frame(doc, "合成图框-第二页", 7000, 0, 4200, 2970)
    _text(doc, "跨页定位标记", 2500, 2500, 60)
    _text(doc, "跨页定位标记", 8200, 1700, 42)
    scenarios.append({
        "id": "multipage_different_sizes", "doc": doc,
        "pages": [[0, 0, 6000, 4300], [7000, 0, 11200, 2970]],
        "issues": [_issue("C11", "跨页定位标记", "第1–2页")],
        "targets": [
            {"issue": "C11", "page": 1, "near": (2650, 2530), "cat": "多页A1页"},
            {"issue": "C11", "page": 2, "near": (8350, 1720), "cat": "多页A2页"},
        ],
    })

    # 3. 部分页缺失：第 2 页目标命中、第 1 页空白不误报（1 个失败目标）
    doc = _new_doc()
    _frame(doc, "合成图框-部分页一", 0, 0, 6000, 4300)
    _frame(doc, "合成图框-部分页二", 7000, 0, 6000, 4300)
    _text(doc, "仅第二页存在", 8500, 2200, 60)
    scenarios.append({
        "id": "multipage_partial_missing", "doc": doc,
        "pages": [[0, 0, 6000, 4300], [7000, 0, 13000, 4300]],
        "issues": [_issue("C12", "仅第二页存在", "第1–2页")],
        "targets": [
            {"issue": "C12", "page": 2, "near": (8650, 2230), "cat": "部分页缺失-存在页"},
        ],
        "expect_blank_pages": [1],
    })

    # 4. 嵌套块旋转 37° + 两层缩放（1 个失败目标）
    doc = _new_doc(); _frame(doc, "合成图框-嵌套块", 0, 0, 6000, 4300)
    inner = doc.blocks.new("合成内块")
    inner.add_text("嵌套旋转块文字", height=60, dxfattribs={"insert": (0, 0)})
    outer = doc.blocks.new("合成外块")
    ref = outer.add_blockref("合成内块", (100, 100))
    ref.dxf.xscale = 2.0; ref.dxf.yscale = 2.0
    ins = doc.modelspace().add_blockref("合成外块", (2200, 2100))
    ins.dxf.rotation = 37; ins.dxf.xscale = 1.3; ins.dxf.yscale = 1.3
    scenarios.append({
        "id": "nested_rotated_scaled_block", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C04", "嵌套旋转块文字")],
        "targets": [{"issue": "C04", "page": 1, "near": (2750, 2820),
                     "cat": "嵌套旋转缩放块"}],
    })

    # 5/6. 页边：插入点在框外与右下角页边文字
    doc = _new_doc(); _frame(doc, "合成图框-页边", 0, 0, 6000, 4300)
    doc.modelspace().add_mtext("页边单行标注", dxfattribs={
        "char_height": 60, "insert": (6002, 4000), "rotation": 0, "attachment_point": 3})
    scenarios.append({
        "id": "page_edge_anchor_outside", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C06", "页边单行标注")],
        "targets": [{"issue": "C06", "page": 1, "near": (5700, 3970), "cat": "页边锚点"}],
    })
    doc = _new_doc(); _frame(doc, "合成图框-右下角", 0, 0, 6000, 4300)
    t = _text(doc, "右下角页边文字", 5990, 30, 60); t.dxf.halign = 2
    scenarios.append({
        "id": "page_edge_inside", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("C07", "右下角页边文字")],
        "targets": [{"issue": "C07", "page": 1, "near": (5650, 65), "cat": "页边内侧"}],
    })

    # 7. 中英混排、纯英文数字、纯数字、普通中文
    doc = _new_doc(); _frame(doc, "合成图框-中西文", 0, 0, 6000, 4300)
    _text(doc, "铰链DTC厚门90°", 1000, 3000, 60)
    _text(doc, "ABC123XYZ-2026", 3500, 2200, 60)
    _text(doc, "20261217", 1000, 1200, 60)
    _text(doc, "正常中文说明", 3500, 3200, 60)
    scenarios.append({
        "id": "mixed_text_compare", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("M1", "铰链DTC厚门90°"), _issue("M2", "ABC123XYZ-2026"),
                   _issue("M3", "20261217"), _issue("M4", "正常中文说明")],
        "targets": [
            {"issue": "M1", "page": 1, "near": (1250, 3030), "cat": "中英混排"},
            {"issue": "M2", "page": 1, "near": (3800, 2230), "cat": "纯英文数字"},
            {"issue": "M3", "page": 1, "near": (1100, 1230), "cat": "纯数字"},
            {"issue": "M4", "page": 1, "near": (3750, 3230), "cat": "普通中文"},
        ],
    })

    # 8. 旋转 45° 多行 MTEXT：命中第二行，框只框该行实际字形、不罩整块
    doc = _new_doc(); _frame(doc, "合成图框-旋转多行", 0, 0, 6000, 4300)
    doc.modelspace().add_mtext("第一行柜体说明\n第二行铰链DTC厚门铰链\n第三行拉手说明", dxfattribs={
        "char_height": 60, "insert": (3000, 3000), "rotation": 45, "attachment_point": 1})
    scenarios.append({
        "id": "rotated_multiline_line", "doc": doc, "pages": [[0, 0, 6000, 4300]],
        "issues": [_issue("L1", "铰链DTC")],
        "multiline_only": True,
    })
    return scenarios


def _valid_report(issues):
    return {
        "meta": {"file": "渲染字形合成样本.dxf", "pages": 1, "format": "AC1024",
                 "entities": 10, "layers": 3, "texts": 5, "dims": 0,
                 "date": "2026-12-17", "source": "独立渲染字形回归合成样本"},
        "score": 100, "verdict": "合格", "action": "进拆单", "line": "渲染字形回归",
        "scores": [
            {"name": "A 图框与页面", "get": 25, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 35, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 15, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 20, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 5, "max": 5, "note": ""},
        ],
        "redlines": [], "manual": [], "issues": issues,
    }


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)


def _run_scenario(sc, audit, auto_marks, tools_dir, evidence_dir=None, label="run"):
    work = tempfile.mkdtemp(prefix="ann-glyph-%s-" % sc["id"])
    try:
        dxf_path = os.path.join(work, "drawing.dxf")
        sc["doc"].saveas(dxf_path)
        img_dir = os.path.join(work, "img")
        os.makedirs(img_dir, exist_ok=True)
        frames = ";".join(",".join(str(v) for v in pb) for pb in sc["pages"])
        render_py = os.path.join(tools_dir, "render_pages.py")
        cp = subprocess.run([sys.executable, render_py, dxf_path, img_dir, "--frames", frames],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            env=dict(os.environ, PYTHONUTF8="1", DWG_AUDIT_WORKERS="1"))
        if cp.returncode != 0:
            raise RuntimeError("%s render_pages 失败：%s" % (sc["id"], (cp.stdout + cp.stderr)[-400:]))
        pj = json.load(open(os.path.join(img_dir, "pages.json"), encoding="utf-8"))
        page_boxes = [list(map(float, p["bbox"])) for p in pj["pages"]]

        facts_path = os.path.join(work, "facts.json")
        with contextlib.redirect_stdout(io.StringIO()):
            facts = audit.analyze(sc["doc"], dxf_path, facts_path,
                                  pages_json=os.path.join(img_dir, "pages.json"),
                                  no_overrides=True)
        report = _valid_report(sc["issues"])
        with contextlib.redirect_stdout(io.StringIO()):
            marks, skipped = auto_marks.build(
                facts, report, total_pages=len(page_boxes),
                page_boxes={i + 1: pb for i, pb in enumerate(page_boxes)})
        _write_json(os.path.join(work, "marks.json"), marks)
        _write_json(os.path.join(work, "report.json"), report)
        pa = []
        for i, pb in enumerate(page_boxes, 1):
            pa.append({"idx": i, "title": "第%d页" % i,
                       "img": "img/page%d.svg" % i,
                       "variants": {"day": "img/page%d.svg" % i,
                                    "night": "img/page%d_night.svg" % i,
                                    "blue": "img/page%d_blue.svg" % i},
                       "bbox": pb})
        _write_json(os.path.join(work, "pages_analysis.json"), pa)
        cp = subprocess.run([sys.executable, os.path.join(tools_dir, "markup_issues.py"), work],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            env=dict(os.environ, PYTHONUTF8="1"))
        if cp.returncode != 0:
            raise RuntimeError("%s markup_issues 失败：%s" % (sc["id"], (cp.stdout + cp.stderr)[-400:]))

        rec = {"case": sc["id"], "pages": len(page_boxes), "targets": [],
               "extra_boxes": 0, "blank_pages_ok": True, "badge_ok": True, "notes": []}
        # 输出每页 base/marked SVG 路径与页面几何
        for pno, pb in enumerate(page_boxes, 1):
            base_path = os.path.join(img_dir, "page%d.svg" % pno)
            marked_path = os.path.join(img_dir, "marked", "page%d.svg" % pno)
            base = open(base_path, encoding="utf-8").read()
            marked = open(marked_path, encoding="utf-8").read()
            W, H = _svg_viewbox(marked)
            glyph_paths = _parse_fill_paths(base)
            rects = _parse_outline_rects(marked)
            badges = _parse_badges(marked)
            p_targets = [t for t in sc.get("targets", []) if t["page"] == pno]
            expected_boxes = 1 if sc.get("multiline_only") else len(p_targets)
            if len(rects) != expected_boxes:
                rec["extra_boxes"] += max(0, len(rects) - expected_boxes)
                rec["notes"].append("第%d页框数 %d != 期望 %d" % (pno, len(rects), expected_boxes))
            # 编号圆标：不出画布、不与本页任何字形外框相交（避免压字）
            for bb in badges:
                if bb[0] < -0.5 or bb[1] < -0.5 or bb[2] > W + 0.5 or bb[3] > H + 0.5:
                    rec["badge_ok"] = False
                    rec["notes"].append("第%d页编号越出画布：%r" % (pno, bb))
                for gp in glyph_paths:
                    if _inter_area(bb, gp["bbox"]) > 0.0:
                        rec["badge_ok"] = False
                        rec["notes"].append("第%d页编号压字：badge=%r glyph=%r"
                                            % (pno, bb, [round(v, 1) for v in gp["bbox"]]))
            if sc.get("expect_blank_pages") and pno in sc["expect_blank_pages"]:
                ok = (len(rects) == 0 and len(badges) == 0)
                rec["blank_pages_ok"] = rec["blank_pages_ok"] and ok
                check(ok, "%s 第%d页空白页无标注框/编号误报" % (sc["id"], pno),
                      "rects=%d badges=%d" % (len(rects), len(badges)))
            if sc.get("multiline_only"):
                if len(rects) != 1 or not glyph_paths:
                    rec["targets"].append({"cat": "旋转多行-行框", "ok": False,
                                           "reason": "框数或字形数为空"})
                    continue
                B = rects[0]
                # 找出被框完整覆盖的一行；其余行不应被该框覆盖
                covered = []
                for gi, gp in enumerate(glyph_paths):
                    pts = gp["points"]
                    cov_pts = sum(1 for x, y in pts
                                  if B[0] <= x <= B[2] and B[1] <= y <= B[3]) / max(len(pts), 1)
                    cov_area = _inter_area(B, gp["bbox"]) / max(_area(gp["bbox"]), 1e-9)
                    covered.append((cov_pts, cov_area, gi, gp))
                covered.sort(key=lambda x: -x[0])
                best = covered[0]
                others = covered[1:]
                tight = _area(B) / max(_area(best[3]["bbox"]), 1e-9)
                # 行框取实际字形路径的轴对齐外框（旋转 45° 时邻行 AABB 可能部分相交，
                # 这是最小轴对齐外框的几何必然；但不能把整块三行都完整罩住）。
                not_all_lines = all(c[0] < 0.99 for c in others)
                ok = (best[0] >= COV_MIN and best[1] >= COV_MIN
                      and 1.0 <= tight <= TIGHT_MAX and not_all_lines)
                rec["targets"].append({
                    "cat": "旋转多行-行框", "ok": ok, "glyph_paths": len(glyph_paths),
                    "coverage_pts": round(best[0], 4), "coverage_area": round(best[1], 4),
                    "tightness": round(tight, 3),
                    "other_line_coverage": [[round(c[0], 3), round(c[1], 3)] for c in others],
                    "not_all_lines": not_all_lines,
                })
                check(ok, "%s 旋转45°多行 MTEXT 仅框命中行且覆盖完整、框紧贴" % sc["id"],
                      rec["targets"][-1])
                continue

            if not p_targets:
                continue
            # 目标→实际字形路径：按 near 点就近匹配
            used_gp = set()
            for t in p_targets:
                nx, ny = _model_to_svg(t["near"], pb, W, H)
                best = None
                for gi, gp in enumerate(glyph_paths):
                    if gi in used_gp:
                        continue
                    b = gp["bbox"]
                    dx = max(b[0] - nx, 0.0, nx - b[2])
                    dy = max(b[1] - ny, 0.0, ny - b[3])
                    d = dx * dx + dy * dy
                    if best is None or d < best[0]:
                        best = (d, gi, gp)
                if best is None:
                    rec["targets"].append({"cat": t["cat"], "ok": False, "reason": "未找到字形路径"})
                    continue
                used_gp.add(best[1])
                gp = best[2]
                # 目标→同页框：按中心最近一对一匹配
                best_box = None
                used_rects = {r["_rect_idx"] for r in rec["targets"]
                              if r.get("page") == pno and r.get("_rect_idx") is not None}
                for ri, rb in enumerate(rects):
                    if ri in used_rects:
                        continue
                    gx, gy = _center(gp["bbox"]); rx, ry = _center(rb)
                    d = (gx - rx) ** 2 + (gy - ry) ** 2
                    if best_box is None or d < best_box[0]:
                        best_box = (d, ri, rb)
                if best_box is None:
                    rec["targets"].append({"cat": t["cat"], "ok": False, "reason": "缺框"})
                    continue
                B = best_box[2]
                gb = gp["bbox"]
                cov_area = _inter_area(B, gb) / max(_area(gb), 1e-9)
                pts = gp["points"]
                cov_pts = sum(1 for x, y in pts
                              if B[0] <= x <= B[2] and B[1] <= y <= B[3]) / max(len(pts), 1)
                tight = _area(B) / max(_area(gb), 1e-9)
                ok = cov_area >= COV_MIN and cov_pts >= COV_MIN and 1.0 <= tight <= TIGHT_MAX
                row = {"cat": t["cat"], "ok": ok, "page": pno,
                       "coverage_area": round(cov_area, 4),
                       "coverage_pts": round(cov_pts, 4),
                       "tightness": round(tight, 3),
                       "box": [round(v, 1) for v in B],
                       "glyph_bbox": [round(v, 1) for v in gb],
                       "_rect_idx": best_box[1]}
                rec["targets"].append(row)
                check(ok, "%s %s：字形覆盖与框紧贴" % (sc["id"], t["cat"]),
                      {k: row[k] for k in ("coverage_area", "coverage_pts", "tightness")})
            # 框数应等于目标数；没有多余框
            if len(rects) > len(p_targets):
                rec["extra_boxes"] += len(rects) - len(p_targets)
        check(rec["extra_boxes"] == 0, "%s 无多余框" % sc["id"], rec["extra_boxes"])
        check(rec["badge_ok"], "%s 编号圆标不压字且不出画布" % sc["id"], rec["notes"][:4])
        if evidence_dir:
            os.makedirs(evidence_dir, exist_ok=True)
            shutil.copyfile(os.path.join(img_dir, "marked", "page1.svg"),
                            os.path.join(evidence_dir, "%s_%s_p1_marked.svg" % (label, sc["id"])))
            _write_json(os.path.join(evidence_dir, "%s_%s_result.json" % (label, sc["id"])), rec)
        return rec
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_suite(tools_dir=DEFAULT_TOOLS, report_only=False, evidence_dir=None, label="run"):
    audit, auto_marks = _import_tools(tools_dir)
    scenarios = _make_scenarios()
    results = []
    for sc in scenarios:
        try:
            results.append(_run_scenario(sc, audit, auto_marks, tools_dir, evidence_dir, label))
        except Exception as ex:
            RESULTS.append({"ok": False, "msg": "%s 抛异常" % sc["id"], "detail": repr(ex)})
            results.append({"case": sc["id"], "targets": [], "error": repr(ex)})
    targets = [t for r in results for t in r.get("targets", [])]
    passed = sum(1 for t in targets if t.get("ok"))
    summary = {
        "label": label, "tools_dir": os.path.abspath(tools_dir),
        "targets": len(targets), "passed": passed,
        "failed": len(targets) - passed,
        "checks": len(RESULTS), "checks_failed": sum(1 for r in RESULTS if not r["ok"]),
        "target_detail": targets,
    }
    print("%s 渲染字形目标 %d：通过 %d，失败 %d；检查 %d/%d"
          % (label, len(targets), passed, len(targets) - passed,
             len(RESULTS) - summary["checks_failed"], len(RESULTS)))
    for r in RESULTS:
        if not r["ok"]:
            print("  [FAIL] %s :: %s" % (r["msg"], r["detail"]))
    failed = summary["checks_failed"] > 0 or summary["failed"] > 0
    return summary, (0 if report_only or not failed else 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description="独立渲染字形标注回归")
    ap.add_argument("--tools-dir", default=DEFAULT_TOOLS)
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--evidence-dir")
    ap.add_argument("--label", default="run")
    ap.add_argument("--out-json")
    args = ap.parse_args(argv)
    out, rc = run_suite(args.tools_dir, args.report_only, args.evidence_dir, args.label)
    if args.out_json:
        _write_json(args.out_json, out)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
