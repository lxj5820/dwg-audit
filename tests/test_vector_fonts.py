# -*- coding: utf-8 -*-
"""分页矢量输出与原始字体保真回归（合成 DXF，不涉及真实图纸）。

用法:
    python tests/test_vector_fonts.py

检查：
  1. 分页图是矢量 SVG（几何与文字均为 <path>，不是位图 <image>）；
  2. 文字样式声明的 TTF / SHX / SHX+bigfont 按原字体渲染：
       - TTF 保持原字体文件；
       - SHX 用真实笔画字体（stroke path），不再统一换成黑体；
       - SHX+bigfont 的中文由 bigfont 字形输出，且尺寸与文字高度匹配；
  3. 声明字体缺失时才回退，并在 pages.json.font_warnings 留痕；
  4. 标注度量 text_metrics 使用同一套字体解析，文字外框与页面字形一致；
  5. 报告缩放改为调整 .stage 布局尺寸重绘矢量（无 CSS scale 位图放大）。
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ezdxf  # noqa: E402
import text_fonts  # noqa: E402
import text_metrics  # noqa: E402

PY = sys.executable
RESULTS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, str(detail)[:500]))
    return bool(cond)


def _frame(doc, w=6000, h=4300):
    blk = doc.blocks.new("合成图框-字体回归")
    blk.add_lwpolyline([(0, 0), (w, 0), (w, h), (0, h)], close=True)
    doc.modelspace().add_blockref("合成图框-字体回归", (0, 0))


def _run_render(doc, workdir, extra_env=None):
    os.makedirs(workdir, exist_ok=True)
    dxf = os.path.join(workdir, "font_test.dxf")
    doc.saveas(dxf)
    out = os.path.join(workdir, "img")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["DWG_AUDIT_WORKERS"] = "1"
    if extra_env:
        env.update(extra_env)
    cp = subprocess.run(
        [PY, os.path.join(TOOLS, "render_pages.py"), dxf, out],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    pages = {}
    pj = os.path.join(out, "pages.json")
    if os.path.isfile(pj):
        pages = json.load(open(pj, encoding="utf-8"))
    svg = ""
    svg_path = os.path.join(out, "page1.svg")
    if os.path.isfile(svg_path):
        svg = open(svg_path, encoding="utf-8").read()
    return cp, pages, svg, out


def _style_info(pages, name):
    for it in pages.get("fonts") or []:
        if it.get("style") == name:
            return it
    return None


def _svg_paths(svg):
    """返回 [(class_name, path_bbox)]，bbox 为 viewBox 坐标轴对齐范围。"""
    from test_annotation_render_glyph import _parse_path_points
    styles = " ".join(re.findall(r"<style>(.*?)</style>", svg, re.S))
    stroke_cls = set()
    fill_cls = set()
    for cls, body in re.findall(r"\.(C[0-9A-Fa-f]+)\s*\{([^}]*)\}", styles):
        if re.search(r"fill:\s*none", body):
            stroke_cls.add(cls)
        elif re.search(r"stroke:\s*none", body):
            fill_cls.add(cls)
    out = []
    for m in re.finditer(r'<path\b([^>]*)/>', svg):
        tag = m.group(1)
        dm = re.search(r'd="([^"]*)"', tag)
        cm = re.search(r'class="([^"]*)"', tag)
        if not dm or not cm:
            continue
        pts = _parse_path_points(dm.group(1))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else None
        out.append({"cls": cm.group(1), "bbox": bbox,
                    "stroke": cm.group(1) in stroke_cls,
                    "fill": cm.group(1) in fill_cls})
    return out


def _font_dirs():
    return text_fonts.collect_font_dirs()


def test_vector_and_original_fonts():
    d = tempfile.mkdtemp(prefix="dwg-audit-vector-fonts-")
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    _frame(doc)
    doc.styles.add("S_TXT", font="txt.shx")
    sgb = doc.styles.add("S_GB", font="gbenor.shx")
    sgb.dxf.bigfont = "gbcbig.shx"
    doc.styles.add("S_TTF", font="simfang.ttf")
    smiss = doc.styles.add("S_MISS", font="不存在的字体XYZ.shx")
    smiss.dxf.bigfont = "不存在的bigfont.shx"
    msp = doc.modelspace()
    msp.add_text("ABC123", height=120, dxfattribs={"style": "S_TXT", "insert": (500, 3500)})
    msp.add_text("中文ABC123", height=120, dxfattribs={"style": "S_GB", "insert": (500, 2500)})
    msp.add_text("中文ABC123", height=120, dxfattribs={"style": "S_TTF", "insert": (500, 1500)})
    msp.add_text("缺失字体", height=120, dxfattribs={"style": "S_MISS", "insert": (500, 500)})

    cp, pages, svg, out = _run_render(doc, d)
    check(cp.returncode == 0, "合成图纸 render_pages.py 成功", cp.stdout[-300:] + cp.stderr[-300:])
    if cp.returncode != 0:
        return
    check(bool(svg), "生成 page1.svg")
    check("<image" not in svg and "data:image" not in svg, "分页 SVG 不包含位图/内嵌图片")
    check(svg.count("<path") >= 4, "分页 SVG 使用矢量 <path> 输出", "paths=%d" % svg.count("<path"))
    check("<text" not in svg, "文字已转为矢量轮廓路径（不依赖浏览器字体）")

    dirs = _font_dirs()
    has_txt = bool(text_fonts.find_font_file("txt.shx", dirs, "shx"))
    has_gb = bool(text_fonts.find_font_file("gbenor.shx", dirs, "shx")
                  and text_fonts.find_font_file("gbcbig.shx", dirs, "shx"))
    has_ttf = bool(text_fonts.find_font_file("simfang.ttf", dirs, "ttf"))

    i_txt = _style_info(pages, "S_TXT") or {}
    if has_txt:
        check(i_txt.get("kind") == "shx" and i_txt.get("resolved", "").lower() == "txt.shx"
              and not i_txt.get("fallback"),
              "声明的 SHX 字体使用真实 txt.shx（非黑体替换）", json.dumps(i_txt, ensure_ascii=False))
    else:
        check(i_txt.get("fallback") is True and i_txt.get("warnings"),
              "本机无 txt.shx 时明确记录回退（跳过真实字体断言）", json.dumps(i_txt, ensure_ascii=False))

    i_gb = _style_info(pages, "S_GB") or {}
    if has_gb:
        check(i_gb.get("kind") == "shx+bigfont"
              and i_gb.get("resolved", "").lower() == "gbenor.shx"
              and i_gb.get("resolved_bigfont", "").lower() == "gbcbig.shx"
              and not i_gb.get("fallback"),
              "SHX + bigfont 使用原主字体与大字体（非黑体）", json.dumps(i_gb, ensure_ascii=False))
    else:
        check(i_gb.get("fallback") is True and i_gb.get("warnings"),
              "本机无 gbenor/gbcbig 时明确记录回退（跳过真实字体断言）", json.dumps(i_gb, ensure_ascii=False))

    i_ttf = _style_info(pages, "S_TTF") or {}
    if has_ttf:
        check(i_ttf.get("kind") == "ttf" and i_ttf.get("resolved", "").lower() == "simfang.ttf"
              and not i_ttf.get("fallback"),
              "TTF 样式保留原字体 simfang.ttf", json.dumps(i_ttf, ensure_ascii=False))
    else:
        check(i_ttf.get("fallback") is True, "本机无 simfang.ttf 时记录回退")

    i_miss = _style_info(pages, "S_MISS") or {}
    check(i_miss.get("fallback") is True and i_miss.get("warnings"),
          "缺失字体明确回退并记录原因", json.dumps(i_miss, ensure_ascii=False))
    check(bool(pages.get("font_warnings")),
          "pages.json 输出 font_warnings 供人工核对", str(pages.get("font_warnings")))


def test_bigfont_glyph_geometry_and_box():
    """实际字形：混合字体输出真实中文笔画、尺寸与文字高度一致，标注外框同源。"""
    dirs = _font_dirs()
    if not (text_fonts.find_font_file("gbenor.shx", dirs, "shx")
            and text_fonts.find_font_file("gbcbig.shx", dirs, "shx")):
        check(True, "本机没有 gbenor.shx+gbcbig.shx，跳过 bigfont 字形几何检查（已由缺失回退用例覆盖）")
        return
    d = tempfile.mkdtemp(prefix="dwg-audit-bigfont-")
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    _frame(doc)
    s = doc.styles.add("S_GB", font="gbenor.shx")
    s.dxf.bigfont = "gbcbig.shx"
    txt = doc.modelspace().add_text("中文ABC123", height=100,
                                    dxfattribs={"style": "S_GB", "insert": (1000, 2000)})
    bb, lines = text_metrics.render_glyph_layout(doc, txt.copy())
    check(bb is not None and len(lines) == 1, "text_metrics 可计算混合字体实际字形外框", str(bb))
    if bb:
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        check(0.70 * 100 <= h <= 1.40 * 100,
              "混合字体文字外框高度与字高 100 匹配", "h=%.1f w=%.1f" % (h, w))
        check(w > 200, "混合字体中文未丢失（宽度包含中文字形）", "w=%.1f" % w)

    cp, pages, svg, out = _run_render(doc, d)
    check(cp.returncode == 0, "bigfont 样本 render_pages.py 成功", cp.stdout[-300:] + cp.stderr[-300:])
    if cp.returncode != 0:
        return
    paths = _svg_paths(svg)
    strokes = [p for p in paths if p["stroke"]]
    fills = [p for p in paths if p["fill"]]
    # 8 个字符（中文×2 + 拉丁/数字×6）应有 8 个独立笔画轮廓 + 图框折线
    check(len(strokes) >= 8, "SHX+bigfont 文字输出为独立笔画路径", "strokes=%d fills=%d" % (len(strokes), len(fills)))
    check(not fills, "SHX 混合字体不使用 TTF 填充轮廓", "fills=%d" % len(fills))
    nonempty = [p for p in strokes if p["bbox"]
                and (p["bbox"][2] - p["bbox"][0] > 1) and (p["bbox"][3] - p["bbox"][1] > 1)]
    check(len(nonempty) >= 8, "中文/拉丁字形均有非零轮廓（无缺字空框）", "nonempty=%d" % len(nonempty))
    # 页面实际上没有嵌入图片
    check("<image" not in svg, "bigfont 页面 SVG 为纯矢量")


def test_ttf_uses_filled_original_font():
    dirs = _font_dirs()
    if not text_fonts.find_font_file("simfang.ttf", dirs, "ttf"):
        check(True, "本机没有 simfang.ttf，跳过 TTF 原字体轮廓检查")
        return
    d = tempfile.mkdtemp(prefix="dwg-audit-ttf-")
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    _frame(doc)
    doc.styles.add("S_TTF", font="simfang.ttf")
    doc.modelspace().add_text("中文ABC123", height=100,
                              dxfattribs={"style": "S_TTF", "insert": (1000, 2000)})
    cp, pages, svg, out = _run_render(doc, d)
    check(cp.returncode == 0, "TTF 样本 render_pages.py 成功", cp.stdout[-300:] + cp.stderr[-300:])
    if cp.returncode != 0:
        return
    paths = _svg_paths(svg)
    fills = [p for p in paths if p["fill"]]
    check(bool(fills), "TTF 样式输出填充轮廓路径（原 TTF 字形）", "fills=%d strokes=%d" % (
        len(fills), len([p for p in paths if p["stroke"]])))
    info = _style_info(pages, "S_TTF") or {}
    check(info.get("resolved", "").lower() == "simfang.ttf" and not info.get("fallback"),
          "TTF 样式解析为原文件 simfang.ttf", json.dumps(info, ensure_ascii=False))


def test_no_extension_ttf_names_not_shx():
    """无扩展名的系统 TTF（SimSun/Microsoft YaHei 等）不得被当成 SHX 回退黑体。"""
    dirs = _font_dirs()
    cases = [("SimSun", "simsun.ttc"), ("Microsoft YaHei", "msyh.ttc"),
             ("KaiTi_GB2312", "simkai.ttf"), ("NSimSun", "simsun.ttc")]
    doc = ezdxf.new("R2010")
    expected_ok = True
    for i, (name, target) in enumerate(cases):
        if not text_fonts.find_font_file(target, dirs, "ttf"):
            check(True, "本机没有 %s，跳过无扩展名 TTF 用例 %s" % (target, name))
            expected_ok = False
            continue
        st = doc.styles.add("T%d" % i, font=name)
        info = text_fonts.resolve_style(doc, st.dxf.name)
        check(info.get("kind") == "ttf" and info.get("resolved", "").lower() == target
              and not info.get("fallback"),
              "无扩展名样式「%s」解析为原 TTF %s" % (name, target),
              json.dumps(info, ensure_ascii=False))
    if expected_ok or text_fonts.find_font_file("txt.shx", dirs, "shx"):
        if text_fonts.find_font_file("txt.shx", dirs, "shx"):
            doc.styles.add("S_TXT_REAL", font="txt.shx")
            info = text_fonts.resolve_style(doc, "S_TXT_REAL")
            check(info.get("kind") == "shx" and info.get("resolved", "").lower() == "txt.shx"
                  and not info.get("fallback"),
                  "真实 SHX 样式 txt.shx 仍走 SHX 路径", json.dumps(info, ensure_ascii=False))


def test_report_zoom_is_vector_relayout():
    """报告页面：内联 SVG 矢量；缩放通过布局尺寸而不是 CSS scale 放大位图。"""
    html = open(os.path.join(TOOLS, "build_html.py"), encoding="utf-8").read()
    check("stage.style.width=(bw*s)" in html,
          "缩放时调整 .stage 布局宽度，让浏览器按矢量重新栅格化")
    check("+'px,0) scale('" not in html,
          "缩放不再使用 CSS transform scale()（避免整层位图放大发糊）")
    check("will-change:transform" not in html,
          "不再为缩放层强制 will-change:transform 位图缓存")


def main():
    tests = [test_vector_and_original_fonts,
             test_bigfont_glyph_geometry_and_box,
             test_ttf_uses_filled_original_font,
             test_no_extension_ttf_names_not_shx,
             test_report_zoom_is_vector_relayout]
    for fn in tests:
        try:
            fn()
        except Exception as ex:
            check(False, "%s 异常" % fn.__name__, repr(ex))
    ok = sum(1 for r in RESULTS if r[0])
    for passed, msg, detail in RESULTS:
        print("  [%s] %s%s" % ("PASS" if passed else "FAIL", msg,
                               (" :: " + detail) if (detail and not passed) else ""))
    print("\n分页矢量与原始字体回归：%d/%d 通过" % (ok, len(RESULTS)))
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
