# -*- coding: utf-8 -*-
"""报告内标注框缩放定位交叉检查（合成 DXF，不涉及真实图纸）。

用法:
    python tests/test_report_marker_scale.py

目的：独立于标注定位测试文件，确认最终单文件报告里的问题框：
  1. marks.json 的模型坐标按 pages.json 页框正确换算到 SVG viewBox；
  2. 单文件报告内联的 <g class="dwg-mk"> 矩形与 img/marked/page1.svg 中矩形一致；
  3. 标注层与底图在同一个 <svg class="dwg"> 内，报告缩放只改 .stage 的布局
     尺寸 width/height 与平移（不再用 CSS scale() 放大整层位图），因此 1.3 / 2.5 / 8
     倍缩放下标注框与目标点相对位置保持不变，且矢量底图按目标尺寸重新栅格化。
"""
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
TOOLS = os.path.join(ROOT, "tools")
RUN_ALL = os.path.join(ROOT, "workflow", "run_all.py")
REPORT_PY = os.path.join(ROOT, "workflow", "report.py")
PY = sys.executable
RESULTS = []
TMPDIRS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def make_dxf(path):
    import ezdxf
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("合成图框-2026")
    blk.add_lwpolyline([(0, 0), (6000, 0), (6000, 4300), (0, 4300)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("合成图框-2026", (0, 0))
    msp.add_text("定位核验目标", height=80).set_placement((1200, 2200))
    doc.saveas(path)
    return path


def parse_rect(attr):
    vals = {}
    for k in ("x", "y", "width", "height"):
        m = re.search(r'\b%s="(-?[\d.]+)"' % k, attr)
        if not m:
            return None
        vals[k] = float(m.group(1))
    return (vals["x"], vals["y"], vals["x"] + vals["width"], vals["y"] + vals["height"])


def first_outer_rect(fragment):
    # 外框：fill="none" 且带 stroke-dasharray
    for m in re.finditer(r"<rect\b[^>]*/>", fragment):
        tag = m.group(0)
        if 'fill="none"' in tag and "stroke-dasharray" in tag:
            return parse_rect(tag)
    return None


def iou(a, b):
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    sa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    sb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / (sa + sb - inter) if (sa + sb - inter) > 0 else 0.0


def zoom_rect(r, s, tx=0.0, ty=0.0):
    return (tx + s * r[0], ty + s * r[1], tx + s * r[2], ty + s * r[3])


def main():
    d = tempfile.mkdtemp(prefix="dwg-audit-report-scale-")
    TMPDIRS.append(d)
    try:
        dxf = make_dxf(os.path.join(d, "scale.dxf"))
        work = os.path.join(d, "work")
        cp = subprocess.run([PY, RUN_ALL, dxf, work, "--review-rule-only"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        check(cp.returncode == 0, "合成图纸 run_all 完成", cp.stdout[-300:] + cp.stderr[-300:])
        if cp.returncode != 0:
            return finish()

        rep = {
            "meta": {"file": "scale.dxf", "pages": 1, "format": "AC1024",
                     "date": "2026-12-17", "source": "合成测试依据"},
            "score": 88, "verdict": "合格", "action": "进拆单", "line": "标注框交叉检查",
            "scores": [
                {"name": "A 图框与页面", "get": 24, "max": 25, "note": ""},
                {"name": "B 视图完整性", "get": 33, "max": 35, "note": ""},
                {"name": "C 图框信息栏", "get": 14, "max": 15, "note": ""},
                {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
                {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
            ],
            "redlines": [],
            "issues": [{"sev": "一般", "clause": "E2", "where": "第1页",
                        "problem": "定位核验目标「定位核验目标」标注需复核",
                        "fix": "示例修正"}],
        }
        with open(os.path.join(work, "report.json"), "w", encoding="utf-8") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=1)
        cp2 = subprocess.run([PY, REPORT_PY, work],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        check(cp2.returncode == 0, "report.py 生成单文件报告成功", cp2.stdout[-300:] + cp2.stderr[-300:])
        if cp2.returncode != 0:
            return finish()

        html = open(os.path.join(work, "report.html"), encoding="utf-8").read()
        pages = json.load(open(os.path.join(work, "img", "pages.json"), encoding="utf-8"))["pages"]
        marks = json.load(open(os.path.join(work, "marks.json"), encoding="utf-8"))
        page = pages[0]
        x0, y0, x1, y1 = page["bbox"]
        mark = marks["1"][0]
        mx0, my0, mx1, my1 = [float(v) for v in mark["bbox"]]

        # 1) 报告内联 svg 与标注叠加层
        m_svg = re.search(r'<svg class="dwg"[^>]*viewBox="0 0 ([\d.]+) ([\d.]+)"', html)
        check(m_svg is not None, "单文件报告存在内联矢量底图 svg.dwg")
        if not m_svg:
            return finish()
        W, H = float(m_svg.group(1)), float(m_svg.group(2))
        m_mk = re.search(r'<g class="dwg-mk">(.*?)</g>', html, re.S)
        check(m_mk is not None, "单文件报告含 <g class=\"dwg-mk\"> 标注叠加层")
        if not m_mk:
            return finish()
        overlay_frag = m_mk.group(1)
        overlay_rect = first_outer_rect(overlay_frag)
        check(overlay_rect is not None, "报告标注层含外框矩形", overlay_frag[:300])
        if not overlay_rect:
            return finish()

        # 2) 独立按 markup_issues 公式从模型坐标计算预期外框
        sx, sy = W / (x1 - x0), H / (y1 - y0)
        u = W / 1000.0
        pad = 3 * u
        bx0 = (mx0 - x0) * sx
        by0 = (y1 - my1) * sy
        bw = max((mx1 - mx0) * sx, 8 * u)
        bh = max((my1 - my0) * sy, 6 * u)
        exp = (bx0 - pad, by0 - pad, bx0 - pad + bw + 2 * pad, by0 - pad + bh + 2 * pad)
        max_err = max(abs(a - b) for a, b in zip(overlay_rect, exp))
        check(max_err <= 0.2,
              "报告叠加框坐标符合页框→viewBox 换算（误差≤0.2）",
              "actual=%r exp=%r err=%.3f" % (overlay_rect, exp, max_err))

        # 3) 与 img/marked/page1.svg 中矩形逐坐标对照
        marked_path = os.path.join(work, "img", "marked", "page1.svg")
        if not os.path.isfile(marked_path):
            cands = []
            md = os.path.join(work, "img", "marked")
            if os.path.isdir(md):
                cands = [f for f in os.listdir(md) if f.endswith(".svg")]
            marked_path = os.path.join(md, cands[0]) if cands else marked_path
        check(os.path.isfile(marked_path), "存在标注图 img/marked/page1.svg")
        if os.path.isfile(marked_path):
            marked = open(marked_path, encoding="utf-8").read()
            marked_rect = first_outer_rect(marked)
            check(marked_rect is not None and
                  max(abs(a - b) for a, b in zip(overlay_rect, marked_rect)) <= 0.05,
                  "单文件报告叠加框与标注图矩形一致",
                  "report=%r marked=%r" % (overlay_rect, marked_rect))

        # 4) 叠加层与底图在同一 svg 内（缩放 JS 只改 .stage）
        svg_start = html.rfind('<svg class="dwg"', 0, m_mk.start())
        svg_end = html.find("</svg>", m_mk.end())
        check(svg_start >= 0 and svg_end >= 0 and '<g class="dwg-mk">' in html[svg_start:svg_end],
              "标注叠加层位于内联底图 svg 内部，随同一图层变换")
        check("stage.style.transform='translate3d('+tx.toFixed(2)+'px,'+ty.toFixed(2)+'px,0)'" in html
              and "stage.style.width=(bw*s).toFixed(2)+'px'" in html
              and "+'px,0) scale('" not in html,
              "报告缩放用 .stage 布局尺寸重绘矢量（不再 CSS scale 放大位图）")
        check("will-change:transform" not in html,
              "页面样式不再为缩放层强制 GPU 位图缓存")
        css_mk = re.search(r'\.stage \.dwg-mk\{([^}]*)\}', html)
        check(css_mk is not None and "transform" not in css_mk.group(1),
              "CSS 未给 .dwg-mk 单独设置偏移/缩放变换",
              css_mk.group(1) if css_mk else "rule missing")

        # 5) 缩放不变量：不同倍数/平移下标注框与由模型坐标直接换算的框完全重合
        for s in (1.0, 1.3, 2.5, 8.0):
            tx, ty = 17.5, -6.25
            z_overlay = zoom_rect(overlay_rect, s, tx, ty)
            z_exp = zoom_rect(exp, s, tx, ty)
            val = iou(z_overlay, z_exp)
            center_err = max(abs((z_overlay[0] + z_overlay[2]) / 2 - (z_exp[0] + z_exp[2]) / 2),
                             abs((z_overlay[1] + z_overlay[3]) / 2 - (z_exp[1] + z_exp[3]) / 2))
            # SVG 坐标按 0.1 取整，放大后允许 ≤0.15*s 的像素级取整误差
            check(val >= 0.9999 and center_err <= 0.15 * s,
                  "缩放 %.1f 倍后标注框定位不变（IoU=%.4f）" % (s, val),
                  "overlay=%r exp=%r center_err=%.4f" % (z_overlay, z_exp, center_err))
    finally:
        pass
    return finish()


def finish():
    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n报告标注框缩放交叉检查：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
