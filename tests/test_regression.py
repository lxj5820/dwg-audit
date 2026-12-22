# -*- coding: utf-8 -*-
"""dwg-audit 合成回归测试：不依赖任何真实图纸，现场用 ezdxf 造轻量 DXF。

用法:
    python tests/test_regression.py

覆盖:
  1. 空模型空间          —— paginate 返回 0 页不崩；audit 在空图上不崩、不产假事实
  2. 单页无标注          —— paginate 单页兜底、audit 归页正确、view_dim_checks 为空
  3. 含叉号作废页        —— voids 认出覆盖过半页的叉并整页作废，audit 排除该页
  4. 右侧信息栏 + 三视图 —— 信息栏抽出右侧栏位；三视图总体尺寸一致时不出候选；
                            总高档写错时只出「提示」候选（level=提示、confirmed=false），
                            且「立面在下、俯视在上」的深度标注不会被当成同一尺寸比对
  5. report.json 校验    —— validate_report 正例通过、负例（停用红线/第0页/分数不一致）拦下

判定原则：任何一条失败都以非 0 退出码结束，便于挂到发布前的手工检查里。
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import ezdxf                                     # noqa: E402
from ezdxf.math import BoundingBox2d             # noqa: E402

import audit                                     # noqa: E402
import overrides                                 # noqa: E402
import validate_report                           # noqa: E402
import voids                                     # noqa: E402
from paginate import paginate                     # noqa: E402

FRAME = "回归图框-2026"
PAGE_W, PAGE_H = 6000, 4300
RESULTS = []
TMPDIRS = []


# --------------------------------------------------------------------------
# 断言与用例登记
# --------------------------------------------------------------------------
def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def case(fn):
    """把用例函数登记进 RESULTS；函数内抛异常算一条失败，不中断其余用例。"""
    try:
        fn()
    except Exception:
        RESULTS.append((False, "用例 %s 抛异常" % fn.__name__,
                        traceback.format_exc(limit=4)))
    return fn


def workdir(name):
    d = tempfile.mkdtemp(prefix="dwg-audit-regress-%s-" % name)
    TMPDIRS.append(d)
    return d


# --------------------------------------------------------------------------
# 造图工具
# --------------------------------------------------------------------------
def new_doc():
    """一张带标准图框块的空白图：图框块 6000×4300，块名含「图框」以便分页识别。"""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4                   # 毫米
    blk = doc.blocks.new(FRAME)
    blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
    return doc


def add_page(doc, x=0.0, y=0.0):
    return doc.modelspace().add_blockref(FRAME, (x, y))


def add_text(msp, text, x, y, h=50.0):
    t = msp.add_text(text, height=h)
    t.set_placement((x, y))
    return t


def add_dim(msp, p1, p2, base, angle, text="<>"):
    """画一条线性标注并立即渲染（渲染后才有 defpoint2/3 与 text_midpoint）。"""
    dim = msp.add_linear_dim(base=base, p1=p1, p2=p2, angle=angle, text=text)
    dim.render()
    return dim


def add_view(msp, x0, y0, w, h, depth=None):
    """画一个视图的总体尺寸：宽 w（水平）、高 h（垂直）；depth 给定时再画俯视的深度向。"""
    add_dim(msp, (x0, y0), (x0 + w, y0), (x0, y0 - 100), 0)          # 总宽
    add_dim(msp, (x0, y0), (x0, y0 + h), (x0, y0 + h / 2), 90)        # 总高
    if depth is not None:
        add_dim(msp, (x0, y0), (x0, y0 - depth), (x0, y0 - depth / 2), 90)


def write_pages(outdir, boxes, anchor="回归样本"):
    img = os.path.join(outdir, "img")
    os.makedirs(img, exist_ok=True)
    pages = []
    for i, b in enumerate(boxes, 1):
        pages.append({
            "index": i, "img": "page%d.svg" % i,
            "variants": {"night": "page%d_night.svg" % i,
                         "blue": "page%d_blue.svg" % i,
                         "day": "page%d.svg" % i},
            "bbox": [round(v, 1) for v in b],
            "title": "第%d页" % i,
        })
    path = os.path.join(img, "pages.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"anchor": anchor, "pages": pages}, fh, ensure_ascii=False, indent=1)
    return path


def analyze(doc, outdir):
    """跑 audit，吞掉它的控制台输出，回读 facts.json。"""
    out = os.path.join(outdir, "facts.json")
    with contextlib.redirect_stdout(io.StringIO()):
        audit.analyze(doc, os.path.join(outdir, "drawing.dxf"), out,
                      pages_json=os.path.join(outdir, "img", "pages.json"))
    with open(out, encoding="utf-8") as fh:
        return json.load(fh)


# --------------------------------------------------------------------------
# 用例 1：空模型空间
# --------------------------------------------------------------------------
@case
def test_empty_drawing():
    frames, anchor, anchors = paginate(None, [], inserts=[])
    check(frames == [] and anchors == [], "空图分页返回 0 页而不是报错",
          "frames=%r anchor=%r" % (frames, anchor))

    d = workdir("empty")
    doc = ezdxf.new("R2010")
    facts = analyze(doc, d)
    check(facts.get("text_count") == 0, "空图 facts.text_count 为 0",
          "text_count=%r" % facts.get("text_count"))
    check(facts.get("view_dim_checks") == [], "空图不产三视图候选")
    check(facts.get("dim_count") == 0, "空图 dim_count 为 0")

    # 空图上不存在"把偶然文字当成待判事实"的情况
    check(not (facts.get("small_text") or []), "空图没有字高事实")
    summary = os.path.join(d, "facts_summary.json")
    check(os.path.isfile(summary), "空图也写出 facts_summary.json")


# --------------------------------------------------------------------------
# 用例 2：单页无标注
# --------------------------------------------------------------------------
@case
def test_single_page_without_marks():
    d = workdir("single")
    doc = new_doc()
    msp = doc.modelspace()
    ins = add_page(doc)
    add_text(msp, "客户姓名", 5400, 3600)
    add_text(msp, "张三", 5650, 3600)
    add_text(msp, "18背板", 1200, 2000, h=40)      # 图内正文小字，用来验证字高事实

    bbox = (0, 0, PAGE_W, PAGE_H)
    boxes = [(ins, BoundingBox2d([(bbox[0], bbox[1]), (bbox[2], bbox[3])]))]
    # texts 必须给（render_pages 也总是传）：paginate 在 msp=None 且 texts=None 时会去调 msp.query
    frames, anchor, _ = paginate(None, boxes, inserts=[(FRAME, bbox)], texts={})
    check(len(frames) == 1, "单页图分页得到 1 页", "frames=%r anchor=%r" % (frames, anchor))

    write_pages(d, frames)
    facts = analyze(doc, d)
    check(facts.get("frame_insert_count") == 1, "facts 记录到 1 个图框插入",
          "frame_insert_count=%r" % facts.get("frame_insert_count"))
    in_frame = [t for t in (facts.get("texts") or []) if t.get("page", 0) >= 1]
    check(any(t["t"] == "18背板" for t in in_frame), "图内文字归到第 1 页（page>=1）")
    check((facts.get("small_text_body_count") or 0) >= 1,
          "字高 40 的正文小字被计入 small_text_body_count",
          "small_text_body_count=%r" % facts.get("small_text_body_count"))
    check(facts.get("view_dim_checks") == [], "没有标注的页不产三视图候选")


# --------------------------------------------------------------------------
# 用例 3：含叉号作废页
# --------------------------------------------------------------------------
@case
def test_void_page_with_cross():
    d = workdir("void")
    doc = new_doc()
    msp = doc.modelspace()
    p1 = add_page(doc, 0, 0)
    p2 = add_page(doc, PAGE_W + 1000, 0)
    # 第 1 页被打叉：两条对角线覆盖整页
    msp.add_line((100, 100), (PAGE_W - 100, PAGE_H - 100))
    msp.add_line((PAGE_W - 100, 100), (100, PAGE_H - 100))
    # 两页各写一个信息栏，用来验证作废页的事实被排除
    for x, name in ((5400, "客户姓名"), (5400 + PAGE_W + 1000, "客户姓名")):
        add_text(msp, name, x, 3600)
        add_text(msp, "张三", x + 250, 3600)
    add_view(msp, 1000, 1200, 605, 2395)          # 作废页上的标注：应整页跳过
    add_view(msp, 1000 + PAGE_W + 1000, 1200, 605, 2395)

    frames, _, _ = paginate(None, [(p1, BoundingBox2d([(0, 0), (PAGE_W, PAGE_H)])),
                                   (p2, BoundingBox2d([(0, 0), (PAGE_W, PAGE_H)]))],
                            inserts=[(FRAME, (0, 0, PAGE_W, PAGE_H)),
                                     (FRAME, (PAGE_W + 1000, 0,
                                              PAGE_W + 1000 + PAGE_W, PAGE_H))])
    check(len(frames) == 2, "两页图分页得到 2 页", "frames=%r" % (frames,))
    write_pages(d, frames)

    out = voids.run(doc, os.path.join(d, "drawing.dxf"), d)
    voids_path = os.path.join(d, "voids.json")
    check(os.path.isfile(voids_path), "voids.json 已写出")
    pages = out.get("pages") or {}

    def _void_of(pages, pno):
        for k in (pno, str(pno)):
            v = pages.get(k)
            if isinstance(v, dict):
                return v.get("void") is True
        return False

    check(bool(pages) and _void_of(pages, 1),
          "第 1 页被判定整页作废（覆盖率 >= 50%）",
          "pages=%r" % {k: v.get("void") for k, v in pages.items()})
    check(not _void_of(pages, 2), "第 2 页没有被误判作废")

    facts = analyze(doc, d)
    tb_pages = {r.get("page") for r in (facts.get("title_block") or [])}
    check(1 not in tb_pages, "作废页的信息栏不进入判据", "title_block 页=%r" % sorted(tb_pages))
    vdc_pages = [c["page"] for c in (facts.get("view_dim_checks") or [])]
    check(1 not in vdc_pages, "作废页不参与三视图核对", "view_dim_checks 页=%r" % vdc_pages)


# --------------------------------------------------------------------------
# 用例 4：右侧信息栏 + 三视图尺寸（含一处写错的总高）
# --------------------------------------------------------------------------
@case
def test_title_block_and_three_views():
    d = workdir("views")
    doc = new_doc()
    msp = doc.modelspace()
    p1 = add_page(doc, 0, 0)
    p2 = add_page(doc, PAGE_W + 1000, 0)

    # --- 第 1 页：合格的柜体，立面在上、俯视在下、结构在右
    for label, value, y in (("客户姓名", "张三", 4000), ("订单编号", "ZD-123456", 3850),
                            ("柜体", "琥珀柚 颗粒", 3700), ("柜门", "琥珀柚 颗粒", 3550),
                            ("铰链", "DTC", 3400), ("制图", "李四13800000000", 3250)):
        add_text(msp, label, 5400, y)
        add_text(msp, value, 5650, y)
    add_view(msp, 900, 1000, 605, 2395)                    # 立面：605 × 2395
    add_view(msp, 2305, 1000, 605, 2395)                   # 结构：605 × 2395
    add_dim(msp, (900, 700), (1505, 700), (900, 600), 0)   # 俯视：宽 605，与立面长对正
    add_dim(msp, (900, 700), (900, 310), (900, 505), 90)   # 俯视：深 390（不是高度！）

    # --- 第 2 页：结构图总高写错 2395 -> 2380，其余两视图仍为 2395
    ox = PAGE_W + 1000
    add_view(msp, 900 + ox, 1000, 605, 2395)               # 立面
    add_view(msp, 2305 + ox, 1000, 605, 2395)              # 剖面（与立面高平齐）
    add_dim(msp, (1605 + ox, 1000), (1605 + ox, 3380), (1605 + ox, 2190), 90)  # 写错的结构图

    frames, _, _ = paginate(None, [(p1, BoundingBox2d([(0, 0), (PAGE_W, PAGE_H)])),
                                   (p2, BoundingBox2d([(0, 0), (PAGE_W, PAGE_H)]))],
                            inserts=[(FRAME, (0, 0, PAGE_W, PAGE_H)),
                                     (FRAME, (ox, 0, ox + PAGE_W, PAGE_H))])
    check(len(frames) == 2, "两页三视图样本分页得到 2 页", "frames=%r" % (frames,))
    write_pages(d, frames)
    facts = analyze(doc, d)

    # --- 信息栏：右侧竖排栏位被抽出来
    tb = {(r.get("page"), r.get("field")): r.get("value") for r in (facts.get("title_block") or [])}
    check(tb.get((1, "客户姓名")) == "张三", "右侧信息栏抽出「客户姓名」",
          "title_block 键=%r" % sorted(tb))
    check(tb.get((1, "订单编号")) == "ZD-123456", "右侧信息栏抽出「订单编号」",
          "实际=%r" % tb.get((1, "订单编号")))
    check(any(k[0] == 1 and str(k[1]).startswith("柜体材料颜色") for k in tb),
          "右侧信息栏抽出「柜体材料颜色」", "title_block 键=%r" % sorted(tb))
    check((facts.get("order_no") or {}).get("ok") is True,
          "订单编号 ZD-123456 判为规范", "order_no=%r" % (facts.get("order_no"),))

    # --- 三视图：第 1 页总体尺寸一致，不得报冲突（旧版这里会假报「总深不一致」）
    vdc = {c["page"]: c for c in (facts.get("view_dim_checks") or [])}
    check(1 in vdc, "第 1 页参与三视图核对", "页=%r" % sorted(vdc))
    if 1 in vdc:
        c1 = vdc[1]
        check(c1.get("candidates") == [] and c1.get("ok") is True,
              "第 1 页三视图总体尺寸一致，不出候选",
              "candidates=%r" % (c1.get("candidates"),))
        widths = {k["axis"]: k["values"] for k in c1.get("checks") or []}
        check(widths.get("width") == {"v1": 605.0, "v2": 605.0}
              or sorted((widths.get("width") or {}).values()) == [605.0, 605.0],
              "俯视图与立面按长对正比对总宽 605",
              "width 比对=%r" % (widths.get("width"),))
        check(all(v != 390.0 for v in (widths.get("height") or {}).values()),
              "俯视图的深度 390 不被当成与 2395 比对的同向总体尺寸",
              "height 比对=%r" % (widths.get("height"),))
        for v in c1.get("views") or []:
            if v.get("overall_h", {}) and v["overall_h"].get("value") == 390.0:
                check(v["overall_h"].get("coverage", 0) >= 0.6,
                      "俯视图的 390 覆盖率达标才参与核对",
                      "coverage=%r" % v["overall_h"].get("coverage"))

    # --- 第 2 页：总高 2380 与两个 2395 不一致，只出「提示」候选
    check(2 in vdc, "第 2 页参与三视图核对", "页=%r" % sorted(vdc))
    if 2 in vdc:
        c2 = vdc[2]
        cands = c2.get("candidates") or []
        check(len(cands) >= 1, "写错的总高被检出为候选", "candidates=%r" % (cands,))
        check(c2.get("ok") is False, "有候选时页级 ok=False")
        if cands:
            cand = cands[0]
            check(cand.get("level") == "提示", "候选级别是「提示」，不是红线",
                  "level=%r" % cand.get("level"))
            check(cand.get("confirmed") is False, "候选明确标为未确认")
            check("高平齐" in (cand.get("rule") or ""), "候选规则为高平齐（总高不一致）",
                  "rule=%r" % cand.get("rule"))
            check(2380.0 in (cand.get("views") or {}).values(), "候选里带出 2380 这个错值",
                  "views=%r" % (cand.get("views"),))
            check(bool(cand.get("points")), "候选带尺寸坐标准确定位", "points=%r" % (cand.get("points"),))


# --------------------------------------------------------------------------
# 用例 5：report.json 校验器正负例
# --------------------------------------------------------------------------
def _report(score=88, verdict="合格", action="进拆单", redlines=None, issues=None):
    return {
        "meta": {"file": "回归样本.dxf", "pages": 2},
        "score": score, "verdict": verdict, "action": action,
        "scores": [
            {"name": "A 图框与页面", "get": 24, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 33, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 14, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": redlines or [],
        "issues": issues or [],
    }


@case
def test_validate_report():
    d = workdir("validate")
    os.makedirs(os.path.join(d, "img"), exist_ok=True)
    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (PAGE_W + 1000, 0, 2 * PAGE_W + 1000, PAGE_H)])

    ok_path = os.path.join(d, "report.json")
    with open(ok_path, "w", encoding="utf-8") as fh:
        json.dump(_report(), fh, ensure_ascii=False)
    errors, warnings = validate_report.validate(d)
    check(errors == [], "合格报告通过校验", "errors=%r" % (errors,))

    # 负例 1：停用红线 R8 + 引用第 0 页
    bad = _report()
    bad["redlines"] = [{"id": "R8", "where": "第1页", "evidence": "x"}]
    bad["issues"] = [{"sev": "一般", "clause": "E2", "where": "第0页", "problem": "p", "fix": "f"}]
    with open(ok_path, "w", encoding="utf-8") as fh:
        json.dump(bad, fh, ensure_ascii=False)
    errors, _ = validate_report.validate(d)
    check(any("R8" in e for e in errors), "停用红线 R8 被拦下", "errors=%r" % (errors,))
    check(any("第0页" in e or "原图区" in e for e in errors),
          "引用原图区（第 0 页）被拦下", "errors=%r" % (errors,))

    # 负例 2：分数与分项不一致 + 命中红线却写「合格」
    bad2 = _report(score=95, verdict="合格")
    bad2["scores"][0]["get"] = 10                     # 分项和变成 74 ≠ 95
    bad2["redlines"] = [{"id": "R13", "where": "第1页", "evidence": "缺订单编号"}]
    with open(ok_path, "w", encoding="utf-8") as fh:
        json.dump(bad2, fh, ensure_ascii=False)
    errors, _ = validate_report.validate(d)
    check(any("sum" in e or "不一致" in e for e in errors), "分项与总分不一致被拦下",
          "errors=%r" % (errors,))
    check(any("不合格" in e for e in errors), "命中红线却判「合格」被拦下",
          "errors=%r" % (errors,))

    # 正例（R6 不重复扣分）：命中 R6、B 组满分 35/35、总分 92、verdict=不合格、action=退回整改
    r6_ok = _report(score=92, verdict="不合格", action="退回整改",
                    redlines=[{"id": "R6", "pages": "第1页", "evidence": "主卧衣柜缺少剖面图"}])
    r6_ok["scores"] = [
        {"name": "A 图框与页面", "get": 24, "max": 25, "note": ""},
        {"name": "B 视图完整性", "get": 35, "max": 35, "note": "R6 已在红线体现，不重复扣分"},
        {"name": "C 图框信息栏", "get": 14, "max": 15, "note": ""},
        {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
        {"name": "E 输出与技术规范", "get": 4, "max": 5, "note": ""},
    ]
    with open(ok_path, "w", encoding="utf-8") as fh:
        json.dump(r6_ok, fh, ensure_ascii=False)
    errors, _ = validate_report.validate(d)
    check(errors == [], "命中 R6 且 B 组不重复扣分（总分 92、不合格/退回整改）通过校验",
          "errors=%r" % (errors,))

    # 负例（R6 高分误判合格）：同样命中 R6、总分 92，但误写 verdict=合格 → 被拦下
    r6_bad = dict(r6_ok, verdict="合格", action="进拆单")
    with open(ok_path, "w", encoding="utf-8") as fh:
        json.dump(r6_bad, fh, ensure_ascii=False)
    errors, _ = validate_report.validate(d)
    check(any("不合格" in e for e in errors), "命中 R6 总分 92 但误写「合格」被拦下",
          "errors=%r" % (errors,))


# --------------------------------------------------------------------------
# 用例 6：总体尺寸选择（覆盖率规则）的单元级回归
# --------------------------------------------------------------------------
@case
def test_pick_overall_prefers_coverage():
    ds = [
        {"value": 2395.0, "ori": "v", "span": (1100, 1200),
         "geom": (0, 1100, 10, 1200), "bbox": (0, 1100, 10, 1200), "text": (5, 1150)},
        {"value": 390.0, "ori": "v", "span": (1000, 1390),
         "geom": (0, 1000, 10, 1390), "bbox": (0, 1000, 10, 1390), "text": (5, 1195)},
    ]
    best = audit._pick_overall(ds, 1000, 1390)
    check(best and best["value"] == 390.0,
          "覆盖整幅的 390 优先于只覆盖一小段的 2395", "best=%r" % (best,))
    check(best and best["coverage"] >= 0.99, "总体尺寸覆盖率为 1.0",
          "coverage=%r" % (best or {}).get("coverage"))

    weak = [{"value": 800.0, "ori": "v", "span": (1000, 1400),
             "geom": (0, 1000, 10, 2400), "bbox": (0, 1000, 10, 2400), "text": (5, 1200)}]
    got = audit._pick_overall(weak, 1000, 2400)
    check(got and got.get("rejected"), "覆盖率不足 60% 的标注被明确拒绝并给出原因",
          "got=%r" % (got,))


# --------------------------------------------------------------------------
@case
def test_view_integrity_rules():
    """视图完整性（R6）2026-12-12 口径：门图≡立面图、必需视图矩阵、橱柜豁免。"""
    import page_analysis as pa

    # 1 门图归入立面图，不再作为独立视图类型
    v = pa.views_of(["门图", "俯视图", "右侧视图", "结构图", "a剖面图"])
    check("立面图" in v and "门图" not in v,
          "门图归入立面图，不单独作为视图类型", "views=%r" % (v,))
    f = pa.view_flags(v)
    check(f["elevation"] and f["top"] and f["side"] and f["structure"] and f["section"],
          "门图+俯视+右视+结构+剖面 → 必需视图全具备", "flags=%r" % (f,))

    # 2 左侧视图 / 右侧视图都计入侧视图；A立面图、A结构图等前缀写法同样识别
    for label in ("左侧视图", "右侧视图"):
        f2 = pa.view_flags(pa.views_of(["俯视图", "立面图", label, "结构图", "剖面图"]))
        check(f2["side"], "%s 计入侧视图" % label, "flags=%r" % (f2,))
    v3 = pa.views_of(["A立面图", "A结构图"])
    check("立面图" in v3 and "结构图" in v3,
          "带前缀图名（A立面图/A结构图）按图名归类", "views=%r" % (v3,))

    # 3 「剖面代侧视」已取消（负向夹具：只有剖面时必须判侧视缺失）
    f3 = pa.view_flags(pa.views_of(["俯视图", "立面图", "结构图", "剖面图"]))
    check(f3["section"] is True and f3["side"] is False,
          "只有剖面图时侧视仍判缺失（已取消剖面代侧视）", "flags=%r" % (f3,))

    # 4 必需视图矩阵
    req = pa.required_views("主卧衣柜", True)
    check(req == ["top", "elevation", "side", "structure", "section"],
          "带柜门的柜体要求 俯视+立面+侧视+结构+剖面", "req=%r" % (req,))
    req2 = pa.required_views("厨房地柜", True)
    check("structure" not in req2 and "section" in req2,
          "橱柜不要求结构图，剖面等其余仍要求", "req=%r" % (req2,))
    req3 = pa.required_views("客厅台面", False)
    check(req3 == ["top", "elevation", "side"],
          "无柜门的柜体只要求 俯视+立面+侧视", "req=%r" % (req3,))

    # 5 缺任一必需视图即判不完整（逐项负向夹具）
    need = pa.required_views("主卧衣柜", True)
    for drop, expect in (("section", "剖面图"), ("structure", "结构图"),
                         ("side", "侧视图"), ("elevation", "立面图"), ("top", "俯视图")):
        views = {"top": ["俯视图"], "elevation": ["立面图"], "side": ["左侧视图"],
                 "structure": ["结构图"], "section": ["剖面图"]}
        pool = [x for k, xs in views.items() if k != drop for x in xs]
        flags = pa.view_flags(pa.views_of(pool))
        miss = [pa.VIEW_CN[k] for k in need if not flags.get(k)]
        check(miss == [expect], "缺 %s 时判缺「%s」" % (drop, expect), "missing=%r" % (miss,))

    # 6 有门判定：门类证据 / 无门构件 / 无证据从严
    need_door, assumed = pa.cabinet_has_door("主卧衣柜", ["柜门：琥珀柚"])
    check(need_door and not assumed, "出现「柜门」即认定有柜门，不触发从严兜底",
          "has_door=%r assumed=%r" % (need_door, assumed))
    no_door, a2 = pa.cabinet_has_door("客厅台面", [])
    check(no_door is False and a2 is False, "台面类构件判定为无柜门",
          "has_door=%r assumed=%r" % (no_door, a2))
    d3, a3 = pa.cabinet_has_door("主卧衣柜", [])
    check(d3 is True and a3 is True, "柜名无门类证据时按有门从严，并标记需人工复核",
          "has_door=%r assumed=%r" % (d3, a3))

    # 7 橱柜按柜名识别
    check(pa.is_kitchen_cabinet("厨房地柜") and pa.is_kitchen_cabinet("橱柜A面"),
          "厨房/橱柜类柜名被识别为橱柜")
    check(not pa.is_kitchen_cabinet("主卧衣柜"), "衣柜不被误判为橱柜")


# --------------------------------------------------------------------------
@case
def test_design_info_counts_as_title_block():
    """设计信息（layer 0、is_frame=False 的正文 MTEXT）写在信息栏里，必须算填报内容。

    实测示例楼盘D ZD-100004 全部材料与五金都在设计信息正文，旧版把它当「图内工艺标注」
    剔除，导致 R15 found=False、R16 no_items 双假阳性。
    """
    info = ("柜体：凝脂白-多层\n柜门：凝脂白-颗粒\n门型：25骨骼门板外框-10边框\n"
            "铰链：DTC厚门铰链\n拉手：LS-00105-S明装黑镍")
    # 信息栏栏名（is_frame=True，图框层）划定区域
    tb, items = [], []
    for i, (fld, val) in enumerate((("客户姓名", "客户丁"), ("图纸名称", "橱柜A面图"),
                                    ("订单编号", "ZD-100004"))):
        y = 700000 - i * 2000
        tb.append({"page": 1, "field": fld, "value": val, "x": -880000, "y": y})
        items.append({"t": fld, "x": -880000, "y": y, "h": 2.0, "page": 1,
                      "is_frame": True, "layer": "W-图框"})
    # 设计信息正文：layer 0、非图框、字高 60（坐标须落在信息栏外包框内）
    items.append({"t": info, "x": -879000, "y": 697000, "h": 60.0, "page": 1,
                  "is_frame": False, "layer": "0"})
    # 图内工艺标注（无「栏名：值」结构）：应被剔除，不得当成五金
    items.append({"t": "上翻门（配气撑）", "x": -879500, "y": 696500, "h": 50.0, "page": 1,
                  "is_frame": False, "layer": "0"})

    ki = audit.find_key_info(items, tb, audit.load_hw_library())
    check(ki["柜体材料颜色"]["found"] is True,
          "设计信息里的「柜体：凝脂白-多层」被认作柜体材料颜色",
          "key_info=%r" % (ki.get("柜体材料颜色"),))
    hw = ki.get("五金") or {}
    check(hw.get("verdict") != "no_items",
          "设计信息里的五金项被采集，不再是 no_items", "verdict=%r" % (hw.get("verdict"),))
    raws = "|".join(str(i.get("raw")) for i in (hw.get("items") or []))
    check("DTC" in raws, "五金明细里带出「DTC厚门铰链」", "items=%r" % (hw.get("items"),))


# --------------------------------------------------------------------------
@case
def test_view_units_across_pages():
    """视图完整性：按图纸名称立单元、跨页汇总、四类异常识别（2026-12-12 口径）。"""
    import page_analysis as pa

    # 1 逐条视图命中：带页码与坐标，能判断是否落在页框外
    texts = [
        {"t": "俯视图", "page": 3, "x": 100, "y": 100, "h": 80},
        {"t": "A立面图", "page": 4, "x": 200, "y": 100, "h": 80},
        {"t": "A立面图", "page": 4, "x": 200, "y": 120, "h": 80},   # 同页同写法重复
        {"t": "B立面图", "page": 5, "x": 300, "y": 100, "h": 80},
        {"t": "左侧视图", "page": 6, "x": 5000, "y": 100, "h": 80},  # 页框外
    ]
    hits = pa.view_hits(texts, (0, 0, 1000, 1000))
    check(hits["立面图"][0]["page"] == 4 and len(hits["立面图"]) == 3,
          "立面图在跨页命中 3 处（第4页×2、第5页×1）",
          "hits=%r" % ({k: [r["page"] for r in v] for k, v in hits.items()},))
    check(hits["侧视图"][0].get("outside") is True,
          "左侧视图坐标落在页框外，被标记 outside", "rec=%r" % (hits["侧视图"][0],))
    check(hits["俯视图"][0]["page"] == 3, "俯视图记录页码 3")

    # 2 同一视图的不同写法要能区分（上柜俯视图 vs 俯视图 不算重复出图）
    variants = pa.view_hits([{"t": "俯视图", "page": 1, "x": 1, "y": 1, "h": 80},
                             {"t": "上柜俯视图", "page": 1, "x": 2, "y": 1, "h": 80}], None)
    texts_norm = [r["text"] for r in variants["俯视图"]]
    same = {t for t in texts_norm if texts_norm.count(t) > 1}
    check(same == set(), "同页「俯视图」+「上柜俯视图」不算重复标题（写法不同）",
          "texts=%r" % (texts_norm,))

    # 3 基名：A/B/C 面 + 视图后缀都剥掉 → 同一单元的基名应一致
    check(pa.name_base("橱柜A面图") == pa.name_base("橱柜B面图") == pa.name_base("橱柜平面图"),
          "A面图/B面图/平面图 的基名一致，属同一柜多面出图，不算命名不一致",
          "bases=%r" % ([pa.name_base(x) for x in ("橱柜A面图", "橱柜B面图", "橱柜平面图")],))
    check(pa.name_base("餐边柜") != pa.name_base("橱柜"),
          "柜名不同则基名不同，才判命名不一致")

    # 4 跨页合并：同一图纸名称的多页必须落入同一个分组键
    check(pa.cab_key("橱柜A面图") == pa.cab_key("橱柜B面图") == pa.cab_key("橱柜平面图"),
          "同一图纸名称的多面页归一为同一分组键（跨页合并的前提）",
          "keys=%r" % ([pa.cab_key(x) for x in ("橱柜A面图", "橱柜B面图", "橱柜平面图")],))
    check(pa.cab_key("鞋柜1") != pa.cab_key("鞋柜2"),
          "鞋柜1/鞋柜2 仍是两个单元，不被误并")


# --------------------------------------------------------------------------
@case
def test_mtext_line_boxes():
    """多行 MTEXT 要给行级外框：标注锚点命中某一行时按行框，不能整块罩住整栏。

    实测事故（示例楼盘D ZD-100004）：设计信息是 11 行 MTEXT，块高 1075 = 17.9 倍字高，
    锚点用了整块，画出来的框 981×83 罩住整列信息栏，编号却指向「90°厚门铰链」。
    """
    d = workdir("mtline")
    doc = new_doc()
    msp = doc.modelspace()
    p1 = add_page(doc, 0, 0)

    # 信息栏栏名（图框页，作为定位锚点的落点）
    for label, value, y in (("客户姓名", "客户丁", 4000), ("图纸名称", "橱柜A面图", 3850),
                            ("订单编号", "ZD-100004", 3700)):
        add_text(msp, label, 5400, y)
        add_text(msp, value, 5650, y)

    # 11 行设计信息 MTEXT，字高 60（与实图一致）
    info = "\n".join([
        "柜体：凝脂白-多层", "柜门：凝脂白-颗粒", "门型：25骨骼门板外框-10边框",
        "铰链：DTC厚门铰链", "拉手：LS-00105-S明装黑镍", "踢脚线：黑色PVC",
        "地柜配置：拉条", "不配伴侣，不配垫板", "25厚台面伴侣：不配",
        "18厚柜体同色台面垫板：不配", "石材：泛微工厂不下单"])
    msp.add_mtext(info, dxfattribs={"char_height": 60, "insert": (4900, 3600),
                                    "layer": "0", "attachment_point": 1})

    frames, _, _ = paginate(None, [(p1, BoundingBox2d([(0, 0), (PAGE_W, PAGE_H)]))],
                            inserts=[(FRAME, (0, 0, PAGE_W, PAGE_H))])
    write_pages(d, frames)
    facts = analyze(doc, d)

    t = next((x for x in facts["texts"] if "铰链：DTC厚门铰链" in (x.get("t") or "")), None)
    check(t is not None, "采集到 11 行设计信息 MTEXT")
    if not t:
        return
    h = t.get("h") or 0
    bh = (t["bbox"][3] - t["bbox"][1]) if t.get("bbox") else 0
    check(h > 0 and bh > h * 5, "该 MTEXT 的整块 bbox 确实远高于字高（事故条件成立）",
          "h=%r bbox高=%r" % (h, bh))

    lines = t.get("mt_lines") or []
    check(len(lines) == 11, "mt_lines 拆出 11 行", "lines=%r" % (len(lines),))
    if not lines:
        return
    lh = [ln["bbox"][3] - ln["bbox"][1] for ln in lines]
    check(max(lh) <= h * 1.8, "每行框高不超过 1.8 倍字高（不再整块）",
          "行高=%r 字高=%r" % ([round(v) for v in lh[:3]], h))
    hit = [ln for ln in lines if "铰链" in ln["t"]]
    check(bool(hit), "能定位到「铰链」那一行", "lines=%r" % ([ln["t"][:10] for ln in lines],))
    if hit:
        line_hit = hit[0]["bbox"][3] - hit[0]["bbox"][1]
        check(line_hit <= bh / 5.0,
              "铰链行框高度不足整块的 1/5（按行定位生效）",
              "行=%.0f 整块=%.0f" % (line_hit, bh))

    # 标注层：引号值命中该行 → 框应贴行，不应是整块
    import auto_marks
    rep = {"score": 60, "verdict": "合格", "issues": [
        {"sev": "提示", "clause": "六 / R16", "where": "第1页 · 设计信息",
         "problem": "铰链「DTC厚门铰链」未写角度，需补 90°/110°",
         "fix": "补铰链角度"}]}
    marks, _skipped = auto_marks.build(facts, rep, total_pages=1,
                                       page_boxes={1: [0, 0, PAGE_W, PAGE_H]})
    mlist = marks.get("1") or []
    check(bool(mlist), "生成了标注", "marks=%r" % (marks,))
    if mlist:
        mb = mlist[0]["bbox"]
        mh = mb[3] - mb[1]
        check(mh <= h * 2.0, "标注框按行定位，高度不超过 2 倍字高",
              "框高=%.0f 字高=%.0f via=%r" % (mh, h, mlist[0].get("via")))
        check((mb[2] - mb[0]) <= (t["bbox"][2] - t["bbox"][0]) * 0.95,
              "标注框宽度小于整块宽度（没有横跨整栏）",
              "框宽=%.0f 整块宽=%.0f" % (mb[2] - mb[0], t["bbox"][2] - t["bbox"][0]))


    # 旋转 90°（真实图纸的设计信息是竖排）：bbox 变成「宽 3 行 × 高 1 行」，行沿 x 堆叠
    rot = audit._mtext_line_boxes("甲\n乙\n丙", [0, 0, 300, 60], 60, 0, 3)
    check(len(rot) == 3, "旋转场景也拆出 3 行", "lines=%r" % (len(rot),))
    if len(rot) == 3:
        ws = [b["bbox"][2] - b["bbox"][0] for b in rot]
        check(all(abs(w - 100) <= 2 for w in ws),
              "90° 旋转时沿 x 轴切行（每行宽 = 块宽/行数 ≈ 100）", "宽=%r" % (ws,))
        check(abs(rot[0]["bbox"][1] - 0) <= 2 and abs(rot[0]["bbox"][3] - 60) <= 2,
              "旋转时每行在 y 向铺满块高", "box0=%r" % (rot[0]["bbox"],))


# --------------------------------------------------------------------------
@case
def test_update_cleanup():
    """更新后自动清理旧版本目录：只删 <安装名>.bak-* / .old-* / .failed-*，别的绝不碰。

    实测背景（2026-12-13）：每升一次版本会在 skills/ 下留一个 120MB 的 `.bak-*`
    （Windows 上 `.old-*` 有时因占用删不掉），还会被 WorkBuddy 当成另一个技能扫描到。
    """
    import update_skill as us
    from pathlib import Path

    d = workdir("updclean")
    skill = Path(os.path.join(d, "dwg-audit"))
    skill.mkdir()

    stale = ["dwg-audit.bak-2.3.10-20260101-000000",
             "dwg-audit.bak-2.3.11-20260102-000000",
             "dwg-audit.old-20260103-000000",
             "dwg-audit.failed-20260104-000000"]
    keepme = ["dwg-audit-other", "another-skill"]
    for name in stale:
        p = os.path.join(d, name)
        os.makedirs(p)
        # 陈旧目录塞点体积（约 0.4MB），否则 removed_mb 取整后是 0，度量断言没法验
        with open(os.path.join(p, "SKILL.md"), "wb") as fh:
            fh.write(b"x" * 400_000)
    for name in keepme:
        p = os.path.join(d, name)
        os.makedirs(p)
        with open(os.path.join(p, "SKILL.md"), "w", encoding="utf-8") as fh:
            fh.write("x")

    # keep=1 → 只留最新的 1 份，其余 3 个删掉
    res = us.cleanup_old_versions(skill, keep=1)
    check(len(res["removed"]) == 3, "keep=1 时删掉 3 个旧版本目录",
          "removed=%r kept=%r" % (res["removed"], res["kept"]))
    check(len(res["kept"]) == 1, "keep=1 时保留 1 个", "kept=%r" % (res["kept"],))
    check((res.get("removed_mb") or 0) > 0,
          "释放空间在删除前量到（不是删完再量成 0）",
          "removed_mb=%r" % (res.get("removed_mb"),))
    check(os.path.isdir(str(skill)), "安装目录本身绝不被删")
    for name in keepme:
        check(os.path.isdir(os.path.join(d, name)),
              "不误删同前缀但非备份的目录「%s」" % name)
    check(not res["failed"], "全部删除成功，无失败项", "failed=%r" % (res["failed"],))

    # keep=0 → 全清
    res2 = us.cleanup_old_versions(skill, keep=0)
    left = [n for n in os.listdir(d) if n.startswith(("dwg-audit.bak-", "dwg-audit.old-",
                                                     "dwg-audit.failed-"))]
    check(left == [], "keep=0 时全部清空，无残留", "left=%r" % (left,))
    check(res2["kept"] == [], "keep=0 时不保留任何旧目录")

    # 幂等：没有可清理的东西时不报错
    res3 = us.cleanup_old_versions(skill, keep=0)
    check(res3["removed"] == [] and res3["failed"] == [], "重复调用无副作用")


# --------------------------------------------------------------------------
# 用例 11：R2 联系方式白名单 / 黑名单 / 占位符 / 范围隔离边界
# --------------------------------------------------------------------------
@case
def test_r2_contact_boundaries():
    """R2 联系方式边界：制图栏白名单、设计师同人/异人、同号放行、多类型命中、占位符放行、范围隔离。"""
    d = workdir("r2")
    doc = new_doc()
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    add_page(doc, 0, 0)         # 第 1 页：整页打叉作废页
    add_page(doc, ox, 0)        # 第 2 页：正常页

    # 第 1 页：整页大叉 + 客户电话（应只进 contact_hits_void，不进 contact_hits）
    msp.add_line((100, 100), (PAGE_W - 100, PAGE_H - 100))
    msp.add_line((PAGE_W - 100, 100), (100, PAGE_H - 100))
    add_text(msp, "联系电话", 5200, 3600)
    add_text(msp, "13600000099", 5500, 3600)

    # 第 2 页：白名单 / 异人 / 同号 / 五类客户联系方式 / 占位符
    rows = [
        ("制图", "李四13800000001", 3600),
        ("设计师", "李四-13900000002", 3400),
        ("设计师", "王五13900000003", 3200),
        ("电话", "13800000001", 3000),
        ("联系电话", "13700000004", 2800),
        ("联系电话", "021-58881234", 2600),
        ("联系电话", "cust@example.com", 2400),
        ("联系电话", "vx:abc123", 2200),
        ("联系电话", "QQ:123456", 2000),
        ("联系电话", "000000000", 1800),     # 9 位全零占位符
        ("联系电话", "XXX", 1600),
        ("联系电话", "/", 1400),
    ]
    for label, val, y in rows:
        add_text(msp, label, ox + 5200, y)
        add_text(msp, val, ox + 5500, y)

    # 原图区（page == 0，图框外）客户电话：只进 contact_hits_original，不进 contact_hits
    add_text(msp, "联系电话", -3000, 2000)
    add_text(msp, "13500000088", -2700, 2000)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    with contextlib.redirect_stdout(io.StringIO()):
        voids.run(doc, os.path.join(d, "drawing.dxf"), d)
    facts = analyze(doc, d)

    hits = facts.get("contact_hits") or []
    hits_orig = facts.get("contact_hits_original") or []
    hits_void = facts.get("contact_hits_void") or []

    def _find(raw_exact):
        return next((c for c in hits if c.get("raw") == raw_exact), None)

    c_draw = _find("李四13800000001")
    check(c_draw is not None and c_draw.get("field_owner") == "ours_drawing"
          and c_draw.get("allowed") is True,
          "R2 制图栏「李四13800000001」归属 ours_drawing 且放行",
          "hit=%r" % (c_draw,))

    c_same_person = _find("李四-13900000002")
    check(c_same_person is not None and c_same_person.get("field_owner") == "ours_drawing"
          and c_same_person.get("allowed") is True,
          "R2 设计师栏与同页制图栏同人「李四-13900000002」放行",
          "hit=%r" % (c_same_person,))

    c_other_person = _find("王五13900000003")
    check(c_other_person is not None and c_other_person.get("field_owner") == "customer_side"
          and c_other_person.get("allowed") is False,
          "R2 设计师栏异人「王五13900000003」归属 customer_side 且不放行",
          "hit=%r" % (c_other_person,))

    c_same_phone = _find("13800000001")
    check(c_same_phone is not None and c_same_phone.get("field_owner") == "ours_drawing"
          and c_same_phone.get("allowed") is True,
          "R2 电话栏出现制图栏同号「13800000001」按我方放行",
          "hit=%r" % (c_same_phone,))

    for raw, kind in (("13700000004", "手机号"), ("021-58881234", "座机"),
                      ("cust@example.com", "邮箱"), ("vx:abc123", "微信号"),
                      ("QQ:123456", "QQ号")):
        c = _find(raw)
        check(c is not None and c.get("kind") == kind
              and c.get("in_frame") is True and c.get("allowed") is False,
              "R2 客户方%s「%s」在图框内命中且不放行" % (kind, raw),
              "hit=%r" % (c,))

    raws_in_hits = {c.get("raw") for c in hits}
    check(not ({"000000000", "XXX", "/"} & raws_in_hits),
          "R2 占位符（000000000 / XXX / /）不进入 contact_hits",
          "raws=%r" % (sorted(raws_in_hits),))

    orig_vals = {c.get("value") for c in hits_orig}
    hit_vals = {c.get("value") for c in hits}
    void_vals = {c.get("value") for c in hits_void}
    check("13500000088" in orig_vals and all(c.get("page") == 0 for c in hits_orig),
          "R2 原图区（page==0）客户电话进入 contact_hits_original",
          "orig=%r" % (hits_orig,))
    check("13500000088" not in hit_vals,
          "R2 原图区客户电话不进入 contact_hits", "hit_vals=%r" % (sorted(hit_vals),))
    check("13600000099" in void_vals and "13600000099" not in hit_vals,
          "R2 整页打叉作废页客户电话只进 contact_hits_void、不进 contact_hits",
          "void=%r hits=%r" % (hits_void, sorted(hit_vals)))
    c_normal = _find("13700000004")
    check(c_normal is not None and c_normal.get("page") == 2,
          "R2 同图未作废页（第 2 页）客户电话正常保留在 contact_hits",
          "hit=%r" % (c_normal,))


# --------------------------------------------------------------------------
# 用例 12：R9 图框块名判定边界（不含模板版本字段）
# --------------------------------------------------------------------------
@case
def test_r9_r14_template_and_frame():
    """R9 图框块名口径：只认「泛微图框-2026新」，彻底移除 version_markers / version / required_version 字段；旧图框/无图框命中 R9。"""
    expected_rule = "R9：只判断图框块名为「泛微图框-2026新」"
    deprecated_keys = ("version_markers", "version", "required_version")

    def _run(tag, block_name=None, marker=None):
        d = workdir("tpl-" + tag)
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        if block_name:
            blk = doc.blocks.new(block_name)
            blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
            if marker:
                t = blk.add_text(marker, height=20.0)
                t.set_placement((100, 100))
            doc.modelspace().add_blockref(block_name, (0, 0))
        write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
        facts = analyze(doc, d)
        with open(os.path.join(d, "facts_summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
        return facts.get("template") or {}, summary.get("template") or {}

    def _check_clean(tpl, sum_tpl, tag_desc):
        check(all(k not in tpl for k in deprecated_keys)
              and all(k not in sum_tpl for k in deprecated_keys)
              and tpl.get("rule") == expected_rule
              and sum_tpl == tpl,
              "R9 %s：facts.template 与 facts_summary.template 不含已移除模板版本字段且 rule 对齐" % tag_desc,
              "tpl=%r sum_tpl=%r" % (tpl, sum_tpl))

    t1, s1 = _run("ok", "泛微图框-2026新", "泛微-制图模板 2026.11.24更新")
    check(t1.get("frame_state") == "new" and t1.get("using_new_frame") is True
          and t1.get("verdict") == "ok",
          "R9 新图框「泛微图框-2026新」识别为 frame_state=new 且 verdict=ok", "tpl=%r" % (t1,))
    _check_clean(t1, s1, "新图框含版本字样")

    t2, s2 = _run("slash", "泛微图框-2026新", "泛微-制图模板 2026/12/01更新")
    check(t2.get("frame_state") == "new" and t2.get("using_new_frame") is True
          and t2.get("verdict") == "ok",
          "R9 新图框带斜杠日期字样仍仅按图框块名判 verdict=ok", "tpl=%r" % (t2,))
    _check_clean(t2, s2, "新图框含斜杠字样")

    t3, s3 = _run("oldver", "泛微图框-2026新", "泛微-制图模板 2026.8.17更新")
    check(t3.get("frame_state") == "new" and t3.get("using_new_frame") is True
          and t3.get("verdict") == "ok",
          "R9 新图框含旧日期字样仍仅按图框块名判 verdict=ok", "tpl=%r" % (t3,))
    _check_clean(t3, s3, "新图框含旧日期字样")

    t4, s4 = _run("nomark", "泛微图框-2026新", None)
    check(t4.get("frame_state") == "new" and t4.get("using_new_frame") is True
          and t4.get("verdict") == "ok",
          "R9 新图框无版本标记时 frame_state=new 且 verdict=ok", "tpl=%r" % (t4,))
    _check_clean(t4, s4, "新图框无版本标记")

    t5, s5 = _run("oldframe", "图框-泛微-赵诚1", None)
    check(t5.get("frame_state") == "old" and t5.get("using_new_frame") is False,
          "R9 旧图框块「图框-泛微-赵诚1」识别为 frame_state=old", "tpl=%r" % (t5,))
    check(t5.get("verdict") == "旧图框",
          "R9 旧图框判 verdict=旧图框", "tpl=%r" % (t5,))
    _check_clean(t5, s5, "旧图框")

    t6, s6 = _run("noframe", "普通构件块", None)
    check(t6.get("frame_state") == "none" and t6.get("using_new_frame") is False,
          "R9 无含「图框」块插入时识别为 frame_state=none", "tpl=%r" % (t6,))
    check(t6.get("verdict") == "无图框块",
          "R9 无图框块判 verdict=无图框块", "tpl=%r" % (t6,))
    _check_clean(t6, s6, "无图框块")


# --------------------------------------------------------------------------
# 用例 13：R13 订单编号逐页校验与新图框「订单号」端到端链路
# --------------------------------------------------------------------------
@case
def test_r13_order_no_per_page():
    """R13 订单编号：大小写合法、非法变体逐页精准定位、空信息栏兜底、新图框「订单号」端到端。"""
    # 1. 合法大小写 4 页全过
    tb_ok = [{"page": i, "field": "订单编号", "value": v}
             for i, v in enumerate(("ZD-100001", "zd-100001", "BJ-123456", "bj-000001"), 1)]
    r_ok = audit.check_order_no(tb_ok)
    check(r_ok.get("ok") is True, "R13 ZD-/zd-/BJ-/bj- 合法大小写全通过", "res=%r" % (r_ok,))
    check(r_ok.get("bad_pages") == [] and r_ok.get("good_pages") == [1, 2, 3, 4],
          "R13 合法 4 页 bad_pages=[] 且 good_pages=[1,2,3,4]", "res=%r" % (r_ok,))

    # 2. 混合第 1 页合法 + 9 种非法变体逐页定位
    mix_vals = [
        "ZD-100001",       # 1 合法
        "99999999",        # 2 纯数字
        "**-**",           # 3 占位符
        "",                # 4 空白
        "ZD-1000",         # 5 4位
        "ZD100001",        # 6 无连字符
        "BJ-1234567",      # 7 7位
        "ZD-100001-1",     # 8 带后缀
        "ZD 100001",       # 9 空格代连字符
        "ＺＤ-１００００１",  # 10 全角字母数字
    ]
    tb_mix = [{"page": i, "field": "订单编号", "value": v} for i, v in enumerate(mix_vals, 1)]
    r_mix = audit.check_order_no(tb_mix)
    pp = r_mix.get("per_page") or {}
    reason = r_mix.get("reason") or ""
    check(r_mix.get("ok") is False, "R13 混合非法订单号整体判不通过", "res=%r" % (r_mix,))
    check(r_mix.get("good_pages") == [1], "R13 仅第 1 页判为 good_pages",
          "good=%r" % (r_mix.get("good_pages"),))
    check(r_mix.get("bad_pages") == [2, 3, 4, 5, 6, 7, 8, 9, 10],
          "R13 bad_pages 精准定位第 2–10 页全部非法变体",
          "bad=%r" % (r_mix.get("bad_pages"),))
    check(all(pp.get(str(p), {}).get("ok") is False for p in (2, 3, 4)),
          "R13 纯数字 / 占位符 / 空白 均逐页判不通过",
          "pp=%r" % ({k: pp.get(k) for k in ("2", "3", "4")},))
    check(all(pp.get(str(p), {}).get("ok") is False for p in (5, 6, 7)),
          "R13 4位 / 无连字符 / 7位 均逐页判不通过",
          "pp=%r" % ({k: pp.get(k) for k in ("5", "6", "7")},))
    check(all(pp.get(str(p), {}).get("ok") is False for p in (8, 9, 10)),
          "R13 带后缀 / 空格代连字符 / 全角字母数字 均逐页判不通过",
          "pp=%r" % ({k: pp.get(k) for k in ("8", "9", "10")},))
    check("第4页未填" in reason and all(("第%d页" % p) in reason for p in (2, 3, 5, 6, 7, 8, 9, 10)),
          "R13 reason 带出所有错误页码与未填说明", "reason=%r" % (reason,))

    # 3. 空 title_block 兜底
    r_empty = audit.check_order_no([])
    check(r_empty.get("ok") is False, "R13 空信息栏判不通过", "res=%r" % (r_empty,))
    check(r_empty.get("reason") == "未采集到订单编号栏",
          "R13 空信息栏返回「未采集到订单编号栏」", "reason=%r" % (r_empty.get("reason"),))

    # 4. 新图框右侧信息栏「订单号」非空端到端链路
    d = workdir("r13-e2e")
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    blk = doc.blocks.new("泛微图框-2026新")
    blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("泛微图框-2026新", (0, 0))
    add_text(msp, "订单号", 5400, 3850)      # x >= PAGE_W * 0.78 (=4680)
    add_text(msp, "ZD-100001", 5650, 3850)
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts = analyze(doc, d)
    on = facts.get("order_no") or {}
    check(on.get("ok") is True, "R13 新图框右侧信息栏「订单号」端到端判通过", "order_no=%r" % (on,))
    check(on.get("good_pages") == [1], "R13 新图框右侧「订单号」good_pages==[1]",
          "order_no=%r" % (on,))


# --------------------------------------------------------------------------
# 用例 14：R15 柜体材料颜色 + R16 五金五态与兜底边界
# --------------------------------------------------------------------------
@case
def test_r15_r16_material_and_hardware():
    """R15 柜体材料颜色边界 + R16 五金五态（match/spec_only/external/hint/mismatch）与兜底。"""
    lib = audit.load_hw_library()
    check(lib.get("loaded") is True, "内置五金产品库加载成功", "lib=%r" % (lib.get("path"),))

    def _run_ki(panel_lines, hw_lib=lib, extra_items=None):
        tb = [
            {"page": 1, "field": "客户姓名", "value": "张三", "x": 5400, "y": 3800},
            {"page": 1, "field": "订单编号", "value": "ZD-100001", "x": 5400, "y": 3600},
        ]
        items = [
            {"t": "客户姓名", "x": 5400, "y": 3800, "h": 40.0, "page": 1,
             "is_frame": True, "layer": "W-图框"},
            {"t": "订单编号", "x": 5400, "y": 3600, "h": 40.0, "page": 1,
             "is_frame": True, "layer": "W-图框"},
        ]
        for idx, line in enumerate(panel_lines):
            items.append({"t": line, "x": 5400, "y": 3400 - idx * 120, "h": 40.0, "page": 1,
                          "is_frame": True, "layer": "W-图框"})
        if extra_items:
            items.extend(extra_items)
        return audit.find_key_info(items, tb, hw_lib)

    # --- R15 柜体材料颜色 ---
    ki_m1 = _run_ki(["柜体：凝脂白-多层"])
    check(ki_m1["柜体材料颜色"]["found"] is True,
          "R15 标准写法「柜体：凝脂白-多层」识别为 found=True",
          "res=%r" % (ki_m1["柜体材料颜色"],))

    ki_m2 = _run_ki(["柜体（橙）：新悦胡桃 多层"])
    check(ki_m2["柜体材料颜色"]["found"] is True,
          "R15 带括注写法「柜体（橙）：新悦胡桃 多层」识别为 found=True",
          "res=%r" % (ki_m2["柜体材料颜色"],))

    # 信息栏外包框外（图内正文）或原图区（page==0）出现「柜体：胡桃木」，信息栏无材料 → found=False
    ki_m3 = _run_ki([], extra_items=[
        {"t": "柜体：胡桃木", "x": 1000, "y": 1000, "h": 50.0, "page": 1,
         "is_frame": False, "layer": "0"},
        {"t": "柜体：胡桃木", "x": 5400, "y": 3400, "h": 50.0, "page": 0,
         "is_frame": True, "layer": "W-图框"},
    ])
    check(ki_m3["柜体材料颜色"]["found"] is False,
          "R15 仅图内正文或原图区出现「柜体：胡桃木」时信息栏判 found=False",
          "res=%r" % (ki_m3["柜体材料颜色"],))

    # --- R16 五金五态 ---
    # 1. match(brand) + 缺规格只提示不判红
    hw_brand = _run_ki(["铰链：百隆", "铰链：DTC厚门铰链"])["五金"]
    items_b = {it["raw"]: it for it in hw_brand.get("items") or []}
    check(hw_brand.get("verdict") == "ok"
          and items_b.get("铰链：百隆", {}).get("state") == "match"
          and items_b.get("铰链：百隆", {}).get("match_by") == "brand"
          and items_b.get("铰链：DTC厚门铰链", {}).get("state") == "match"
          and items_b.get("铰链：DTC厚门铰链", {}).get("match_by") == "brand",
          "R16 match(brand)：「铰链：百隆」「铰链：DTC厚门铰链」命中品牌且 verdict=ok",
          "hw=%r" % (hw_brand,))

    hw_nospec = _run_ki(["铰链：百隆"])["五金"]
    check(hw_nospec.get("verdict") == "ok"
          and hw_nospec.get("no_spec") == [] and hw_nospec.get("spec_tip") == "",
          "R16 v2.4.1 只核厂家/名称不再提示补规格：「铰链：百隆」verdict=ok 且 no_spec=[] / spec_tip=''",
          "hw=%r" % (hw_nospec,))

    # 2. match(product)
    hw_prod = _run_ki(["铰链：135°联动铰链"])["五金"]
    it_p = (hw_prod.get("items") or [{}])[0]
    check(hw_prod.get("verdict") == "ok" and it_p.get("state") == "match"
          and it_p.get("match_by") == "product",
          "R16 match(product)：「铰链：135°联动铰链」命中产品核心名",
          "item=%r" % (it_p,))

    # 3. match(partial)
    hw_part = _run_ki(["抽轨：托底轨道"])["五金"]
    it_pt = (hw_part.get("items") or [{}])[0]
    check(hw_part.get("verdict") == "ok" and it_pt.get("state") == "match"
          and it_pt.get("match_by") == "partial",
          "R16 match(partial)：「抽轨：托底轨道」字面覆盖率达标命中 partial",
          "item=%r" % (it_pt,))

    # 4. spec_only
    hw_spec = _run_ki(["铰链：155°全盖阻尼"])["五金"]
    it_s = (hw_spec.get("items") or [{}])[0]
    check(hw_spec.get("verdict") == "ok" and it_s.get("state") == "spec_only"
          and "铰链：155°全盖阻尼" in (hw_spec.get("spec_only") or []),
          "R16 spec_only：「铰链：155°全盖阻尼」入 spec_only 且 verdict=ok",
          "hw=%r" % (hw_spec,))

    # 5. external（完整写法 + 缩写）
    hw_ext = _run_ki(["碗篮：客户自备", "碗篮自备"])["五金"]
    ext_items = hw_ext.get("items") or []
    check(hw_ext.get("verdict") == "ok" and len(ext_items) == 2
          and all(it.get("state") == "external" and it.get("external") is True for it in ext_items),
          "R16 external：「碗篮：客户自备」与「碗篮自备」均判 external 且 verdict=ok",
          "items=%r" % (ext_items,))
    check({"碗篮：客户自备", "碗篮自备"}.issubset(set(hw_ext.get("external") or [])),
          "R16 external 两项均进入 external 汇总列表",
          "external=%r" % (hw_ext.get("external"),))

    # 6. hint（拉手 / 衣通 / 挂衣钩 三类 policy=hint 不判红）
    hint_lines = ["拉手：古铜圆球拉手", "衣通：香槟金防滑挂衣杆", "挂衣钩：黑色单钩"]
    hw_hint = _run_ki(hint_lines)["五金"]
    hint_items = hw_hint.get("items") or []
    check(hw_hint.get("verdict") == "ok" and len(hint_items) == 3
          and all(it.get("state") == "hint" for it in hint_items),
          "R16 hint：拉手/衣通/挂衣钩三类描述性写法均判 state=hint 且 verdict=ok",
          "items=%r" % (hint_items,))
    check(set(hint_lines).issubset(set(hw_hint.get("hints") or [])),
          "R16 hint 三项均进入 hints 汇总列表", "hints=%r" % (hw_hint.get("hints"),))

    # 7. mismatch(name)
    hw_mis = _run_ki(["铰链：某未知牌X型铰链"])["五金"]
    it_m = (hw_mis.get("items") or [{}])[0]
    check(hw_mis.get("verdict") == "name_mismatch" and it_m.get("state") == "mismatch"
          and it_m.get("match_by") == "name",
          "R16 mismatch(name)：「铰链：某未知牌X型铰链」判 name_mismatch",
          "item=%r verdict=%r" % (it_m, hw_mis.get("verdict")))

    # 8. mismatch(cross_brand)：希勒是拉篮/裤架品牌而非铰链品牌
    hw_cb = _run_ki(["铰链：希勒铰链"])["五金"]
    it_cb = (hw_cb.get("items") or [{}])[0]
    check(hw_cb.get("verdict") == "name_mismatch" and it_cb.get("state") == "mismatch"
          and it_cb.get("match_by") == "cross_brand" and it_cb.get("hit") == "希勒",
          "R16 mismatch(cross_brand)：「铰链：希勒铰链」判跨品类品牌不匹配",
          "item=%r verdict=%r" % (it_cb, hw_cb.get("verdict")))

    # 9. no_items 与独立栏名防误采
    hw_none = _run_ki(["抽轨类型", "门板拉手"])["五金"]
    check(hw_none.get("verdict") == "no_items" and (hw_none.get("items") or []) == [],
          "R16 无冒号栏名「抽轨类型」「门板拉手」防误采，判 no_items",
          "hw=%r" % (hw_none,))

    # 10. generic 兜底
    hw_gen = _run_ki(["五金：图特"])["五金"]
    check(hw_gen.get("verdict") == "need_confirm" and bool(hw_gen.get("generic")),
          "R16 generic 兜底：仅填「五金：图特」判 need_confirm 且 generic 非空",
          "hw=%r" % (hw_gen,))

    # 11. library.loaded == False 兜底
    no_lib = {"loaded": False, "path": "", "categories": {}}
    hw_nolib = _run_ki(["铰链：某未知牌X型铰链"], hw_lib=no_lib)["五金"]
    it_nl = (hw_nolib.get("items") or [{}])[0]
    check(hw_nolib.get("verdict") == "need_confirm",
          "R16 产品库未加载时兜底判 need_confirm（不判 name_mismatch）",
          "verdict=%r" % (hw_nolib.get("verdict"),))
    check(it_nl.get("state") == "no_lib",
          "R16 产品库未加载时五金项 state=no_lib", "item=%r" % (it_nl,))


# --------------------------------------------------------------------------
# 用例 15：v2.3.17 — R13 订单编号格式从严
# --------------------------------------------------------------------------
@case
def test_v2317_r13_order_no_strict():
    """v2.3.17 R13 从严：全角连字符/破折号/连字符带空格/空格代连字符一律判错并带实填值；小写与首尾空白容忍。"""
    bad_cases = [
        (2, "ZD\uff0d100001", "全角连字符"),
        (3, "ZD\u2014100001", "em-dash 破折号"),
        (4, "ZD - 100001", "连字符带空格"),
        (5, "ZD 100001", "空格代连字符"),
    ]
    tb_bad = [{"page": 1, "field": "订单编号", "value": "ZD-100001"}] + [
        {"page": p, "field": "订单编号", "value": val} for p, val, _ in bad_cases
    ]
    res = audit.check_order_no(tb_bad)
    pp = res.get("per_page") or {}
    reason = res.get("reason") or ""

    check(res.get("ok") is False,
          "v2.3.17 R13 含非标准连字符/空格变体时整体判不通过", "res=%r" % (res,))
    check(res.get("good_pages") == [1],
          "v2.3.17 R13 仅标准半角 ZD-100001 进入 good_pages",
          "good=%r" % (res.get("good_pages"),))
    check(res.get("bad_pages") == [2, 3, 4, 5],
          "v2.3.17 R13 全角连字符/em-dash/连字符带空格/空格代连字符全部进入 bad_pages",
          "bad=%r" % (res.get("bad_pages"),))
    for p, val, desc in bad_cases:
        check(pp.get(str(p), {}).get("ok") is False and val in reason,
              "v2.3.17 R13 %s「%s」判错且 reason 带出实填值" % (desc, val),
              "per_page=%r reason=%r" % (pp.get(str(p)), reason))

    # 合法格式：小写与首尾空白仍通过
    tb_ok = [
        {"page": 1, "field": "订单编号", "value": "zd-100001"},
        {"page": 2, "field": "订单编号", "value": "  ZD-100001  "},
        {"page": 3, "field": "订单编号", "value": "\tBJ-100002 "},
    ]
    res_ok = audit.check_order_no(tb_ok)
    check(res_ok.get("ok") is True and res_ok.get("good_pages") == [1, 2, 3]
          and res_ok.get("bad_pages") == [],
          "v2.3.17 R13 小写 zd-100001 与首尾空白容忍仍全部通过",
          "res=%r" % (res_ok,))


# --------------------------------------------------------------------------
# 用例 16：v2.3.17 — R13 新图框「订单号」空页检出与直调兼容
# --------------------------------------------------------------------------
@case
def test_v2317_r13_order_field_blank_and_direct():
    """v2.3.17 R13 新图框右侧信息栏「订单号」留空页进入 bad_pages；直调 check_order_no 支持 field='订单号'。"""
    # 1. 多页合成 DXF（右侧信息栏）：第 1 页填 ZD-100001，第 2 页放「订单号」栏名但留空
    d = workdir("v2317-r13-blank")
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    blk = doc.blocks.new("泛微图框-2026新")
    blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    msp.add_blockref("泛微图框-2026新", (0, 0))
    msp.add_blockref("泛微图框-2026新", (ox, 0))

    # 第 1 页右侧信息栏
    add_text(msp, "客户姓名", 5400, 4050)
    add_text(msp, "张三", 5650, 4050)
    add_text(msp, "订单号", 5400, 3850)
    add_text(msp, "ZD-100001", 5650, 3850)

    # 第 2 页右侧信息栏：保留「订单号」栏名但留空（右侧及下方 130 内无值）
    add_text(msp, "客户姓名", ox + 5400, 4050)
    add_text(msp, "张三", ox + 5650, 4050)
    add_text(msp, "订单号", ox + 5400, 3850)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    facts = analyze(doc, d)
    on = facts.get("order_no") or {}
    pp = on.get("per_page") or {}
    reason = on.get("reason") or ""

    check(on.get("ok") is False,
          "v2.3.17 R13 第 2 页「订单号」留空时整体判 ok=False", "order_no=%r" % (on,))
    check(on.get("good_pages") == [1],
          "v2.3.17 R13 仅第 1 页进入 good_pages==[1]", "order_no=%r" % (on,))
    check(2 in (on.get("bad_pages") or []) and on.get("bad_pages") == [2],
          "v2.3.17 R13 留空的第 2 页进入 bad_pages", "order_no=%r" % (on,))
    check("2" in pp and pp["2"].get("ok") is False and pp["2"].get("value") == "",
          "v2.3.17 R13 第 2 页写入 order_no.per_page 且标记为空/不通过",
          "per_page=%r" % (pp,))
    check("第2页未填" in reason,
          "v2.3.17 R13 reason 明确体现第 2 页未填", "reason=%r" % (reason,))

    # 2. 直接调用 check_order_no 传入 field == "订单号"（1 合法页 + 1 空白页）
    direct = audit.check_order_no([
        {"page": 1, "field": "订单号", "value": "ZD-100001"},
        {"page": 2, "field": "订单号", "value": ""},
    ])
    check(direct.get("ok") is False and direct.get("good_pages") == [1]
          and direct.get("bad_pages") == [2],
          "v2.3.17 R13 直调 check_order_no(field='订单号') 正确区分 good_pages=[1] / bad_pages=[2]",
          "direct=%r" % (direct,))
    check("2" in (direct.get("per_page") or {}) and "第2页未填" in (direct.get("reason") or ""),
          "v2.3.17 R13 直调 check_order_no(field='订单号') per_page 与 reason 体现第 2 页未填",
          "direct=%r" % (direct,))


# --------------------------------------------------------------------------
# 用例 17：v2.3.17 — R2 全零座机占位符过滤
# --------------------------------------------------------------------------
@case
def test_v2317_r2_zero_landline_placeholder():
    """v2.3.17 R2 全零座机占位符（10位/11位/带连字符）不进 contact_hits；真实座机照常命中。"""
    d = workdir("v2317-r2-zero")
    doc = new_doc()
    msp = doc.modelspace()
    add_page(doc, 0, 0)

    zeros = ["0000000000", "00000000000", "000-00000000"]
    rows = [("联系电话", z, 3600 - i * 200) for i, z in enumerate(zeros)]
    rows.append(("联系电话", "021-58881234", 2800))
    for label, val, y in rows:
        add_text(msp, label, 5200, y)
        add_text(msp, val, 5500, y)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts = analyze(doc, d)
    hits = facts.get("contact_hits") or []
    raws = {c.get("raw") for c in hits}
    vals = {c.get("value") for c in hits}

    for z in zeros:
        check(z not in raws and z not in vals,
              "v2.3.17 R2 全零占位符「%s」不进入 contact_hits" % z,
              "hits=%r" % (hits,))

    real = next((c for c in hits if c.get("raw") == "021-58881234"), None)
    check(real is not None and real.get("kind") == "座机"
          and real.get("in_frame") is True and real.get("allowed") is False,
          "v2.3.17 R2 真实座机「021-58881234」照常命中（kind=座机/in_frame=True/allowed=False）",
          "hit=%r" % (real,))


# --------------------------------------------------------------------------
# 用例 18：v2.3.17 — R5 / 视图归柜：同页多面图名归一与独立编号防误并
# --------------------------------------------------------------------------
@case
def test_v2317_r5_multiface_name_normalization():
    """v2.3.17 同页多面图名与同柜平面图归为同一基名与检查单元；鞋柜1/鞋柜2 等独立编号不误并。"""
    import page_analysis as pa

    # 1. 橱柜多面写法 ↔ 橱柜平面图
    kitchen_variants = [
        "橱柜A/B面",
        "橱柜A、B面",
        "橱柜A面+B面",
        "橱柜A/B面立面图",
        "橱柜A立面+B立面",
    ]
    ref_nb = pa.name_base("橱柜平面图")
    ref_ck = pa.cab_key("橱柜平面图")
    for name in kitchen_variants:
        nb = pa.name_base(name)
        ck = pa.cab_key(name)
        check(nb == ref_nb == "橱柜" and ck == ref_ck == "橱柜",
              "v2.3.17 「%s」与「橱柜平面图」归一为同一基名与检查单元" % name,
              "name_base=%r cab_key=%r" % (nb, ck))

    # 2. 衣帽间括注多面写法 ↔ 衣帽间平面图
    w_nb, w_ref_nb = pa.name_base("衣帽间C面（含D面）"), pa.name_base("衣帽间平面图")
    w_ck, w_ref_ck = pa.cab_key("衣帽间C面（含D面）"), pa.cab_key("衣帽间平面图")
    check(w_nb == w_ref_nb == "衣帽间" and w_ck == w_ref_ck == "衣帽间",
          "v2.3.17 「衣帽间C面（含D面）」与「衣帽间平面图」归一为同一基名与检查单元",
          "name_base=%r cab_key=%r" % (w_nb, w_ck))

    # 3. 负例：鞋柜1 与 鞋柜2（含视图/面号变体）不误并
    check(pa.cab_key("鞋柜1") != pa.cab_key("鞋柜2")
          and pa.name_base("鞋柜1") != pa.name_base("鞋柜2"),
          "v2.3.17 独立编号「鞋柜1」与「鞋柜2」不误并",
          "keys=(%r, %r)" % (pa.cab_key("鞋柜1"), pa.cab_key("鞋柜2")))
    check(pa.cab_key("鞋柜1立面图") == "鞋柜1" and pa.cab_key("鞋柜2门板图") == "鞋柜2"
          and pa.cab_key("鞋柜1A面") == "鞋柜1" and pa.cab_key("鞋柜2A面") == "鞋柜2",
          "v2.3.17 带视图/面号后缀的「鞋柜1立面图/A面」与「鞋柜2门板图/A面」保持拆分不误并",
          "keys=%r" % ([pa.cab_key(x) for x in ("鞋柜1立面图", "鞋柜2门板图", "鞋柜1A面", "鞋柜2A面")],))

    # 4. 跨柜组合名「鞋柜1/鞋柜2」在 4ccf721 下不与单柜（鞋柜/鞋柜1/鞋柜2）合并
    check(pa.name_base("鞋柜1/鞋柜2") == "鞋柜1/鞋柜2",
          "v2.3.17 跨柜名「鞋柜1/鞋柜2」name_base 保留原名不被剥成单柜",
          "name_base=%r" % (pa.name_base("鞋柜1/鞋柜2"),))
    check(pa.cab_key("鞋柜1/鞋柜2") not in {"鞋柜", "鞋柜1", "鞋柜2"},
          "v2.3.17 跨柜名「鞋柜1/鞋柜2」cab_key 不并入「鞋柜」「鞋柜1」或「鞋柜2」",
          "cab_key=%r" % (pa.cab_key("鞋柜1/鞋柜2"),))


# --------------------------------------------------------------------------
# 用例 19：v2.3.17 — R16 跨类品牌五金拦截优先于通用核心名匹配
# --------------------------------------------------------------------------
@case
def test_v2317_r16_cross_brand_before_product():
    """v2.3.17 R16 「铰链：希勒快装铰链」须优先按 cross_brand 拦截，不得被「快装铰链」放行。"""
    lib = audit.load_hw_library()

    def _hw(line):
        tb = [
            {"page": 1, "field": "客户姓名", "value": "张三", "x": 5400, "y": 3800},
            {"page": 1, "field": "订单编号", "value": "ZD-100001", "x": 5400, "y": 3600},
        ]
        items = [
            {"t": "客户姓名", "x": 5400, "y": 3800, "h": 40.0, "page": 1,
             "is_frame": True, "layer": "W-图框"},
            {"t": "订单编号", "x": 5400, "y": 3600, "h": 40.0, "page": 1,
             "is_frame": True, "layer": "W-图框"},
            {"t": line, "x": 5400, "y": 3400, "h": 40.0, "page": 1,
             "is_frame": True, "layer": "W-图框"},
        ]
        return audit.find_key_info(items, tb, lib)["五金"]

    hw = _hw("铰链：希勒快装铰链")
    it = (hw.get("items") or [{}])[0]
    check(hw.get("verdict") == "name_mismatch",
          "v2.3.17 R16 「铰链：希勒快装铰链」verdict=name_mismatch",
          "verdict=%r" % (hw.get("verdict"),))
    check(it.get("state") == "mismatch" and it.get("match_by") == "cross_brand"
          and it.get("hit") == "希勒",
          "v2.3.17 R16 「铰链：希勒快装铰链」判 state=mismatch / match_by=cross_brand / hit=希勒",
          "item=%r" % (it,))

    # 对照：不含跨类品牌的通用核心名「铰链：快装铰链」仍走 product 正常放行
    hw_plain = _hw("铰链：快装铰链")
    it_plain = (hw_plain.get("items") or [{}])[0]
    check(hw_plain.get("verdict") == "ok" and it_plain.get("state") == "match"
          and it_plain.get("match_by") == "product",
          "v2.3.17 R16 对照「铰链：快装铰链」无跨类品牌时仍命中 product 且 verdict=ok",
          "hw=%r" % (hw_plain,))


# --------------------------------------------------------------------------
# 用例 20：v2.3.17 — 页级 side_ok 对齐 SECTION_SUBSTITUTES_SIDE = False
# --------------------------------------------------------------------------
@case
def test_v2317_page_side_ok_respects_flag():
    """v2.3.17 实跑 page_analysis 输出 pages_analysis.json：仅剖面无侧视时 side_ok=False，含左侧视图时 side_ok=True。"""
    import page_analysis as pa

    check(pa.SECTION_SUBSTITUTES_SIDE is False,
          "v2.3.17 page_analysis.SECTION_SUBSTITUTES_SIDE 默认为 False",
          "value=%r" % (pa.SECTION_SUBSTITUTES_SIDE,))

    d = workdir("v2317-side-ok")
    doc = new_doc()
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    add_page(doc, 0, 0)
    add_page(doc, ox, 0)

    # 第 1 页：仅含俯视图、立面图、结构图、剖面图（无侧视图）
    add_text(msp, "图纸名称", 5400, 3850)
    add_text(msp, "主卧衣柜", 5650, 3850)
    add_text(msp, "柜门：示例白", 5400, 3600)
    for i, label in enumerate(("俯视图", "立面图", "结构图", "剖面图")):
        add_text(msp, label, 800 + i * 900, 2000, h=90.0)

    # 第 2 页：对照页，含俯视图、立面图、左侧视图、结构图、剖面图
    add_text(msp, "图纸名称", ox + 5400, 3850)
    add_text(msp, "次卧衣柜", ox + 5650, 3850)
    add_text(msp, "柜门：示例白", ox + 5400, 3600)
    for i, label in enumerate(("俯视图", "立面图", "左侧视图", "结构图", "剖面图")):
        add_text(msp, label, ox + 600 + i * 800, 2000, h=90.0)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    analyze(doc, d)

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d, "facts.json"), d, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    pa_path = os.path.join(d, "pages_analysis.json")
    check(os.path.isfile(pa_path), "v2.3.17 page_analysis 产出 pages_analysis.json")
    with open(pa_path, encoding="utf-8") as fh:
        pages_out = json.load(fh)
    by_idx = {p["idx"]: p for p in pages_out}

    p1 = by_idx.get(1) or {}
    check(p1.get("has_section") is True and p1.get("has_side") is False
          and p1.get("side_ok") is False and p1.get("side_source") == "",
          "v2.3.17 仅有剖面图无侧视图的页 pages_analysis.json 中 side_ok=False、side_source=''",
          "p1=%r" % ({k: p1.get(k) for k in ("views", "has_side", "has_section", "side_ok", "side_source")},))

    p2 = by_idx.get(2) or {}
    check(p2.get("has_side") is True and p2.get("side_ok") is True
          and p2.get("side_source") == "侧视图",
          "v2.3.17 含左侧视图的对照页 pages_analysis.json 中 side_ok=True、side_source='侧视图'",
          "p2=%r" % ({k: p2.get(k) for k in ("views", "has_side", "has_section", "side_ok", "side_source")},))

    cab_path = os.path.join(d, "cabinets.json")
    with open(cab_path, encoding="utf-8") as fh:
        cabs = (json.load(fh) or {}).get("cabinets") or []
    by_name = {c.get("name"): c for c in cabs}
    c1 = by_name.get("主卧衣柜") or {}
    c2 = by_name.get("次卧衣柜") or {}
    check(c1.get("side_ok") is False and c1.get("side_source") == ""
          and "侧视图" in (c1.get("missing") or []),
          "v2.3.17 cabinets.json 柜级同步：无侧视页 side_ok=False、side_source='' 且 missing 含侧视图",
          "c1=%r" % ({k: c1.get(k) for k in ("side_ok", "side_source", "missing")},))
    check(c2.get("side_ok") is True and c2.get("side_source") == "侧视图"
          and (c2.get("missing") or []) == [],
          "v2.3.17 cabinets.json 柜级对照：含左侧视图页 side_ok=True、side_source='侧视图' 且无缺失",
          "c2=%r" % ({k: c2.get(k) for k in ("side_ok", "side_source", "missing")},))


# --------------------------------------------------------------------------
# standards/overrides/ 全链路边界回归辅助函数（全虚构脱敏数据）
# --------------------------------------------------------------------------
def _ov_rule(rid="OVR-TEST-001", **kw):
    """构造一条符合 dwg-audit/override/1 schema 的合法虚构覆盖规则。"""
    base = {
        "schema": overrides.SCHEMA_VERSION,
        "id": rid,
        "title": "示例特批规则-%s" % rid,
        "scope": {"customer": ["客户甲"]},
        "rules": {"R10": {"extra_allowed_dim_layers": ["DIM-示例默认层"]}},
        "reason": "示例项目特批放宽测试说明",
        "approver": "审批人-测试",
        "effective_from": "2026-01-01",
        "expires_at": "2026-06-01",
        "enabled": True,
        "priority": 0,
    }
    base.update(kw)
    return base


def _write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    return path


def _analyze_ov(doc, outdir, overrides_dir=None, no_overrides=False,
                as_of="2026-03-15", file_label=None):
    """带覆盖参数跑 audit.analyze，返回 (facts, facts_summary)。"""
    out = os.path.join(outdir, "facts.json")
    with contextlib.redirect_stdout(io.StringIO()):
        audit.analyze(
            doc, os.path.join(outdir, "drawing.dxf"), out,
            pages_json=os.path.join(outdir, "img", "pages.json"),
            file_label=file_label,
            overrides_dir=overrides_dir,
            no_overrides=no_overrides,
            as_of=as_of,
        )
    with open(out, encoding="utf-8") as fh:
        facts = json.load(fh)
    with open(os.path.join(outdir, "facts_summary.json"), encoding="utf-8") as fh:
        summary = json.load(fh)
    return facts, summary


def _add_tb(msp, label, value, x, y, h=50.0, dx=250.0):
    """在 W-图框 层写入一对信息栏栏名与栏值，避免被计入图内正文小字。"""
    t1 = msp.add_text(label, height=h, dxfattribs={"layer": "W-图框"})
    t1.set_placement((x, y))
    if value is not None:
        t2 = msp.add_text(value, height=h, dxfattribs={"layer": "W-图框"})
        t2.set_placement((x + dx, y))


def _new_frame_doc(block_name="泛微图框-2026新", marker="泛微-制图模板 2026.11.24更新"):
    """造一张带指定图框块名与可选版本标记的空白 DXF。"""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    if "W-图框" not in doc.layers:
        doc.layers.add("W-图框")
    if block_name:
        blk = doc.blocks.new(block_name)
        blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
        if marker:
            t = blk.add_text(marker, height=20.0)
            t.set_placement((100, 100))
    return doc


# --------------------------------------------------------------------------
# 用例 21（OV-1）：治理字段与加载隔离
# --------------------------------------------------------------------------
@case
def test_ov_1_governance_and_loading():
    """OV-1 治理字段与单文件隔离：合法加载、下划线模板忽略、目录缺失静默、缺字段/未知键/损坏JSON/重名ID/超180天告警。"""
    d = workdir("ov1-gov")

    # 1. 目录不存在时静默走主标准，不报错
    missing_dir = os.path.join(d, "not-exists-overrides")
    cands_none, diags_none = overrides.load_overrides(
        overrides_dir=missing_dir, as_of="2026-03-15", warn_stdout=False
    )
    check(cands_none == [] and diags_none == [],
          "OV-1 覆盖目录不存在时静默返回空规则与空诊断",
          "cands=%r diags=%r" % (cands_none, diags_none))

    # 2. 混合目录：1 条合法规则 + 1 条 >180 天长 TTL 规则 + _example.json + 各类非法单文件 + duplicate_id 冲突对
    ov_dir = os.path.join(d, "overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 合法规则
    _write_json(os.path.join(ov_dir, "01_valid.json"),
                _ov_rule("OVR-VALID-01", scope={"customer": ["客户甲"]},
                         rules={"R10": {"extra_allowed_dim_layers": ["DIM-示例特批层"]}}))

    # 有效期 > 180 天（2026-01-01 ~ 2026-12-31 = 364 天）→ 记 long_ttl_warning 且仍可加载
    _write_json(os.path.join(ov_dir, "02_long_ttl.json"),
                _ov_rule("OVR-LONG-TTL", effective_from="2026-01-01", expires_at="2026-12-31",
                         scope={"project": ["示例楼盘A"]},
                         rules={"R10": {"extra_allowed_dim_layers": ["DIM-示例A"]}}))

    # `_` 开头模板文件（即使故意内容非法也必须完全忽略，不进规则也不出诊断）
    with open(os.path.join(ov_dir, "_example.json"), "w", encoding="utf-8") as fh:
        fh.write("{invalid json template")

    # 缺 expires_at
    no_exp = _ov_rule("OVR-NO-EXP")
    no_exp.pop("expires_at")
    _write_json(os.path.join(ov_dir, "10_no_exp.json"), no_exp)

    # 缺 approver
    no_app = _ov_rule("OVR-NO-APP")
    no_app.pop("approver")
    _write_json(os.path.join(ov_dir, "11_no_app.json"), no_app)

    # reason 少于 6 字
    _write_json(os.path.join(ov_dir, "12_short_reason.json"),
                _ov_rule("OVR-SHORT-REASON", reason="太短了"))

    # 空 scope
    _write_json(os.path.join(ov_dir, "13_empty_scope.json"),
                _ov_rule("OVR-EMPTY-SCOPE", scope={}))

    # 含未知键（rules 未知键、scope 未知维度、白名单规则未知参数）
    _write_json(os.path.join(ov_dir, "14_unknown_rule.json"),
                _ov_rule("OVR-UNK-RULE", rules={"R99": {"foo": 1}}))
    _write_json(os.path.join(ov_dir, "15_unknown_scope.json"),
                _ov_rule("OVR-UNK-SCOPE", scope={"unknown_dim": ["x"]}))
    _write_json(os.path.join(ov_dir, "16_unknown_param.json"),
                _ov_rule("OVR-UNK-PARAM", rules={"R9": {"allow_frame_blocks": ["图框-示例旧版"], "extra_key": 1}}))

    # 非法 schema、损坏 JSON、根节点非对象、字段类型错
    _write_json(os.path.join(ov_dir, "17_bad_schema.json"),
                _ov_rule("OVR-BAD-SCHEMA", schema="dwg-audit/override/999"))
    with open(os.path.join(ov_dir, "18_broken.json"), "w", encoding="utf-8") as fh:
        fh.write("{broken json")
    _write_json(os.path.join(ov_dir, "19_not_obj.json"), ["not", "an", "object"])
    _write_json(os.path.join(ov_dir, "20_bad_type.json"),
                _ov_rule("OVR-BAD-TYPE", priority=True))

    # duplicate_id 冲突对：两份文件同 id，应全部拒载
    _write_json(os.path.join(ov_dir, "21_dup_a.json"), _ov_rule("OVR-DUP-01"))
    _write_json(os.path.join(ov_dir, "22_dup_b.json"), _ov_rule("OVR-DUP-01"))

    cands, diags = overrides.load_overrides(
        overrides_dir=ov_dir, as_of="2026-03-15", warn_stdout=False
    )
    cand_ids = [c["id"] for c in cands]
    by_file = {dg["file"]: dg for dg in diags}

    check("OVR-VALID-01" in cand_ids and "OVR-LONG-TTL" in cand_ids and len(cand_ids) == 2,
          "OV-1 仅合法规则与长 TTL 合法规则进入 candidates，其余非法与重名文件全被隔离",
          "cand_ids=%r" % (cand_ids,))
    check("_example.json" not in by_file,
          "OV-1 下划线开头模板文件 _example.json 被自动忽略，不进诊断也不报错",
          "diag_files=%r" % (sorted(by_file),))

    expected_codes = [
        ("10_no_exp.json", "invalid", "invalid_expires_at", "缺 expires_at"),
        ("11_no_app.json", "invalid", "missing_field", "缺 approver"),
        ("12_short_reason.json", "invalid", "invalid_reason", "reason 少于 6 字"),
        ("13_empty_scope.json", "invalid", "invalid_scope", "空 scope"),
        ("14_unknown_rule.json", "invalid", "unknown_rule_key", "rules 含未知键"),
        ("15_unknown_scope.json", "invalid", "invalid_scope_key", "scope 含未知维度"),
        ("16_unknown_param.json", "invalid", "invalid_r9", "R9 含未知参数"),
        ("17_bad_schema.json", "invalid", "invalid_schema", "非法 schema"),
        ("18_broken.json", "invalid", "json_error", "损坏 JSON"),
        ("19_not_obj.json", "invalid", "not_object", "JSON 根节点非对象"),
        ("20_bad_type.json", "invalid", "invalid_priority", "priority 布尔类型错"),
    ]
    for fn, exp_status, exp_code, desc in expected_codes:
        dg = by_file.get(fn) or {}
        check(dg.get("status") == exp_status and dg.get("code") == exp_code,
              "OV-1 单文件拒载（%s）→ status=%s / code=%s" % (desc, exp_status, exp_code),
              "diag=%r" % (dg,))

    dup_a, dup_b = by_file.get("21_dup_a.json") or {}, by_file.get("22_dup_b.json") or {}
    check(dup_a.get("code") == "duplicate_id" and dup_b.get("code") == "duplicate_id"
          and "OVR-DUP-01" not in cand_ids,
          "OV-1 duplicate_id 冲突两文件全部拒载并记录 duplicate_id",
          "dup_a=%r dup_b=%r" % (dup_a, dup_b))

    ttl_dg = by_file.get("02_long_ttl.json") or {}
    check(ttl_dg.get("code") == "long_ttl_warning" and ttl_dg.get("level") == "warning"
          and (ttl_dg.get("ttl_days") or 0) > 180 and "OVR-LONG-TTL" in cand_ids,
          "OV-1 有效期 > 180 天记录 long_ttl_warning 告警且规则仍按策略加载",
          "diag=%r" % (ttl_dg,))

    # 3. 端到端不阻断主流程：同目录含上述全部非法文件，audit.analyze 仍正常执行且合法规则生效
    doc = _new_frame_doc()
    msp = doc.modelspace()
    msp.add_blockref("泛微图框-2026新", (0, 0))
    doc.layers.add("DIM-示例特批层")
    doc.layers.add("DIM-非标层")
    _add_tb(msp, "客户姓名", "客户甲", 5400, 3800)
    _add_tb(msp, "订单编号", "ZD-100001", 5400, 3600)
    d1 = msp.add_linear_dim(base=(900, 900), p1=(900, 1000), p2=(1500, 1000), angle=0,
                            dxfattribs={"layer": "DIM-示例特批层"})
    d1.render()
    d2 = msp.add_linear_dim(base=(2000, 900), p1=(2000, 1000), p2=(2600, 1000), angle=0,
                            dxfattribs={"layer": "DIM-非标层"})
    d2.render()
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")
    eff_layers = dict(facts.get("dim_layers_frame") or [])
    raw_layers = dict(facts.get("raw_dim_layers_frame") or [])
    check([o["id"] for o in (facts.get("active_overrides") or [])] == ["OVR-VALID-01"]
          and "DIM-示例特批层" not in eff_layers
          and eff_layers.get("DIM-非标层") == 1
          and raw_layers.get("DIM-示例特批层") == 1,
          "OV-1 非法单文件不阻断主流程，同目录合法规则 OVR-VALID-01 端到端正常生效",
          "active=%r eff=%r raw=%r" % (
              [o["id"] for o in (facts.get("active_overrides") or [])],
              eff_layers, raw_layers))


# --------------------------------------------------------------------------
# 用例 21b（OV-1b）：顶层未知键拒载与可选元字段类型校验（ceb5f66 回归）
# --------------------------------------------------------------------------
@case
def test_ov_1b_top_keys_and_optional_meta():
    """OV-1b 顶层未知键（含 enable 误拼）Fail-Closed 单文件拒载 + 可选元字段 ticket/$comment/$schema 类型校验。"""
    d = workdir("ov1b-top-keys")
    ov_dir = os.path.join(d, "overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 1. 同目录合法对照规则（命中 客户甲，R10 放行 DIM-合法特批层），用于验证非法单文件不阻断同目录其余合法规则
    _write_json(os.path.join(ov_dir, "01_valid_base.json"),
                _ov_rule("OVR-TOP-VALID", scope={"customer": ["客户甲"]},
                         rules={"R10": {"extra_allowed_dim_layers": ["DIM-合法特批层"]}}))

    # 2. 可选元字段合法正例：ticket / $comment / $schema 均为合法字符串 → 正常通过加载
    meta_str = _ov_rule("OVR-META-STR", scope={"project": ["示例楼盘A"]},
                        rules={"R10": {"extra_allowed_dim_layers": ["DIM-元字段A"]}})
    meta_str.update({
        "ticket": "T-1001",
        "$comment": "测试说明",
        "$schema": "./_schema.json",
    })
    _write_json(os.path.join(ov_dir, "02_meta_str.json"), meta_str)

    # 3. 可选元字段合法正例：ticket / $comment / $schema 均为 null → 正常通过加载
    meta_null = _ov_rule("OVR-META-NULL", scope={"customer": ["客户乙"]},
                         rules={"R10": {"extra_allowed_dim_layers": ["DIM-元字段B"]}})
    meta_null.update({
        "ticket": None,
        "$comment": None,
        "$schema": None,
    })
    _write_json(os.path.join(ov_dir, "03_meta_null.json"), meta_null)

    # 4. 顶层误拼 "enable": false（未写 enabled）→ 必须单文件拒载（unknown_top_key），绝不可静默按默认 enabled=true 生效
    typo_enable = _ov_rule("OVR-TYPO-ENABLE", scope={"customer": ["客户甲"]},
                           rules={"R10": {"extra_allowed_dim_layers": ["DIM-误拼禁用层"]}})
    typo_enable.pop("enabled", None)
    typo_enable["enable"] = False
    _write_json(os.path.join(ov_dir, "10_typo_enable.json"), typo_enable)

    # 5. 顶层任意未知键 "unknown_top_key": 1 → 单文件拒载（unknown_top_key）
    unk_top = _ov_rule("OVR-UNK-TOP", scope={"customer": ["客户甲"]},
                       rules={"R10": {"extra_allowed_dim_layers": ["DIM-未知键层"]}})
    unk_top["unknown_top_key"] = 1
    _write_json(os.path.join(ov_dir, "11_unknown_top.json"), unk_top)

    # 6. 可选元字段非字符串非法值：逐一覆盖 ticket / $comment / $schema
    bad_ticket = _ov_rule("OVR-BAD-TICKET", scope={"customer": ["客户甲"]})
    bad_ticket["ticket"] = 123
    _write_json(os.path.join(ov_dir, "12_bad_ticket.json"), bad_ticket)

    bad_comment = _ov_rule("OVR-BAD-COMMENT", scope={"customer": ["客户甲"]})
    bad_comment["$comment"] = ["x"]
    _write_json(os.path.join(ov_dir, "13_bad_comment.json"), bad_comment)

    bad_schema = _ov_rule("OVR-BAD-SCHEMA-OPT", scope={"customer": ["客户甲"]})
    bad_schema["$schema"] = True
    _write_json(os.path.join(ov_dir, "14_bad_schema.json"), bad_schema)

    cands, diags = overrides.load_overrides(
        overrides_dir=ov_dir, as_of="2026-03-15", warn_stdout=False
    )
    cand_ids = [c["id"] for c in cands]
    by_file = {dg["file"]: dg for dg in diags}

    check(set(cand_ids) == {"OVR-TOP-VALID", "OVR-META-STR", "OVR-META-NULL"} and len(cand_ids) == 3,
          "OV-1b 仅合法基线与合法可选元字段规则（字符串/null）进入 candidates，顶层未知键与非法元字段全拒载",
          "cand_ids=%r" % (cand_ids,))
    check("02_meta_str.json" not in by_file,
          "OV-1b 可选元字段 ticket/$comment/$schema 合法字符串正常通过加载且无错误诊断",
          "diag=%r" % (by_file.get("02_meta_str.json"),))
    check("03_meta_null.json" not in by_file,
          "OV-1b 可选元字段 ticket/$comment/$schema 为 null 正常通过加载且无错误诊断",
          "diag=%r" % (by_file.get("03_meta_null.json"),))

    invalid_cases = [
        ("10_typo_enable.json", "unknown_top_key", "enable", '顶层误拼 "enable": false'),
        ("11_unknown_top.json", "unknown_top_key", "unknown_top_key", '顶层任意未知键 "unknown_top_key": 1'),
        ("12_bad_ticket.json", "invalid_optional_field", "ticket", "可选元字段 ticket=123 非字符串"),
        ("13_bad_comment.json", "invalid_optional_field", "$comment", '可选元字段 $comment=["x"] 非字符串'),
        ("14_bad_schema.json", "invalid_optional_field", "$schema", "可选元字段 $schema=true 非字符串"),
    ]
    for fn, exp_code, key_hint, desc in invalid_cases:
        dg = by_file.get(fn) or {}
        check(dg.get("status") == "invalid" and dg.get("code") == exp_code
              and key_hint in (dg.get("message") or ""),
              "OV-1b 单文件拒载（%s）→ status=invalid / code=%s" % (desc, exp_code),
              "diag=%r" % (dg,))

    # 7. 端到端验证：误拼 "enable": false（配 DIM-误拼禁用层）不得静默生效，且同目录 OVR-TOP-VALID（DIM-合法特批层）不受阻断
    doc = _new_frame_doc()
    msp = doc.modelspace()
    msp.add_blockref("泛微图框-2026新", (0, 0))
    doc.layers.add("DIM-合法特批层")
    doc.layers.add("DIM-误拼禁用层")
    _add_tb(msp, "客户姓名", "客户甲", 5400, 3800)
    _add_tb(msp, "订单编号", "ZD-100001", 5400, 3600)
    d1 = msp.add_linear_dim(base=(900, 900), p1=(900, 1000), p2=(1500, 1000), angle=0,
                            dxfattribs={"layer": "DIM-合法特批层"})
    d1.render()
    d2 = msp.add_linear_dim(base=(2000, 900), p1=(2000, 1000), p2=(2600, 1000), angle=0,
                            dxfattribs={"layer": "DIM-误拼禁用层"})
    d2.render()
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")
    active_ids = [o["id"] for o in (facts.get("active_overrides") or [])]
    fact_diags_by_file = {dg.get("file"): dg for dg in (facts.get("override_diagnostics") or [])}
    eff_layers = dict(facts.get("dim_layers_frame") or [])
    raw_layers = dict(facts.get("raw_dim_layers_frame") or [])
    check(active_ids == ["OVR-TOP-VALID"]
          and "DIM-合法特批层" not in eff_layers
          and eff_layers.get("DIM-误拼禁用层") == 1
          and raw_layers.get("DIM-合法特批层") == 1
          and raw_layers.get("DIM-误拼禁用层") == 1,
          "OV-1b 端到端：误拼 enable=false 未静默生效（DIM-误拼禁用层仍留存），同目录合法规则 OVR-TOP-VALID 正常生效",
          "active=%r eff=%r raw=%r" % (active_ids, eff_layers, raw_layers))
    dg_typo = fact_diags_by_file.get("10_typo_enable.json") or {}
    check(dg_typo.get("status") == "invalid" and dg_typo.get("code") == "unknown_top_key",
          "OV-1b 端到端 facts.override_diagnostics 记录误拼 enable=false 的 unknown_top_key 拒载诊断",
          "diag=%r" % (dg_typo,))


# --------------------------------------------------------------------------
# 用例 22（OV-2）：不可突破黑名单与参数越界 + 运行时底线
# --------------------------------------------------------------------------
@case
def test_ov_2_blacklist_and_param_bounds():
    """OV-2 静态黑名单/参数越界拒载 + 运行时三条底线（无图框/空单号/无五金绝不放行）。"""
    d = workdir("ov2-bounds")
    ov_dir = os.path.join(d, "static_invalid")
    os.makedirs(ov_dir, exist_ok=True)

    # 1. 黑名单：R1/R2/R3/R4/R15、评分权重/verdict/三条铁律边界、规则内越权子键
    blacklist_cases = [
        ("bl_r1.json", {"R1": {"disable": True}}, "R1"),
        ("bl_r2.json", {"R2": {"allow_phone": True}}, "R2"),
        ("bl_r3.json", {"R3": {"skip": True}}, "R3"),
        ("bl_r4.json", {"R4": {"skip": True}}, "R4"),
        ("bl_r15.json", {"R15": {"skip": True}}, "R15"),
        ("bl_weights.json", {"score_weights": {"A": 50}}, "评分权重 score_weights"),
        ("bl_verdict.json", {"verdict": "合格"}, "verdict 闸门"),
        ("bl_page0.json", {"page_zero": True}, "铁律边界 page_zero"),
        ("bl_voids.json", {"void_pages": True}, "铁律边界 void_pages"),
        ("bl_iron.json", {"iron_rules": False}, "铁律边界 iron_rules"),
        ("bl_r9_none.json", {"R9": {"allow_none": True}}, "R9.allow_none 越权子键"),
        ("bl_r13_blank.json", {"R13": {"allow_blank": True}}, "R13.allow_blank 越权子键"),
        ("bl_r16_noitem.json", {"R16": {"allow_no_items": True}}, "R16.allow_no_items 越权子键"),
    ]
    for idx, (fn, rules_obj, _) in enumerate(blacklist_cases, 1):
        _write_json(os.path.join(ov_dir, fn), _ov_rule("OVR-BL-%02d" % idx, rules=rules_obj))

    # 2. 参数越界：R6.exempt_views、R13 regex（已停用 E1/R14 的平滑兼容由 v2.4.1 专项用例覆盖）
    bound_cases = [
        ("bd_r6_top_cn.json", _ov_rule("OVR-R6-TOP1", scope={"cabinet_keywords": ["主卧衣柜"]},
                                       rules={"R6": {"exempt_views": ["俯视图"]}}),
         "invalid_r6_exempt_views", "R6.exempt_views 禁止免除俯视图"),
        ("bd_r6_top_en.json", _ov_rule("OVR-R6-TOP2", scope={"cabinet_keywords": ["主卧衣柜"]},
                                       rules={"R6": {"exempt_views": ["top"]}}),
         "invalid_r6_exempt_views", "R6.exempt_views 禁止免除 top"),
        ("bd_r6_elev_cn.json", _ov_rule("OVR-R6-EL1", scope={"cabinet_keywords": ["主卧衣柜"]},
                                        rules={"R6": {"exempt_views": ["立面图"]}}),
         "invalid_r6_exempt_views", "R6.exempt_views 禁止免除立面图"),
        ("bd_r6_elev_en.json", _ov_rule("OVR-R6-EL2", scope={"cabinet_keywords": ["主卧衣柜"]},
                                        rules={"R6": {"exempt_views": ["elevation"]}}),
         "invalid_r6_exempt_views", "R6.exempt_views 禁止免除 elevation"),
        ("bd_r6_scope.json", _ov_rule("OVR-R6-SC", scope={"customer": ["客户甲"]},
                                      rules={"R6": {"exempt_views": ["剖面图"]}}),
         "invalid_r6_scope", "R6.exempt_views 缺柜/单号/项目窄 scope"),
        ("bd_r13_long.json", _ov_rule("OVR-R13-LONG", rules={"R13": {"extra_order_patterns": [
            {"regex": "^XM-" + "A" * 120 + "$", "label": "超长正则"}]}}),
         "invalid_r13_regex", "R13 超长正则 (>120)"),
        ("bd_r13_empty.json", _ov_rule("OVR-R13-EMPTY", rules={"R13": {"extra_order_patterns": [
            {"regex": ".*", "label": "匹配空串"}]}}),
         "invalid_r13_regex", "R13 匹配空串正则 .*"),
        ("bd_r13_redos.json", _ov_rule("OVR-R13-REDOS", rules={"R13": {"extra_order_patterns": [
            {"regex": "(a+)+$", "label": "嵌套量词"}]}}),
         "invalid_r13_regex", "R13 ReDoS 嵌套量词 (a+)+$"),
    ]
    for fn, obj, _, _ in bound_cases:
        _write_json(os.path.join(ov_dir, fn), obj)

    # 边界正例：R6.exempt_views（窄 scope + 合法视图）与 R13 合法扩展正则均应通过
    _write_json(os.path.join(ov_dir, "ok_r6_sect.json"),
                _ov_rule("OVR-OK-R6", scope={"cabinet_keywords": ["主卧衣柜"]},
                         rules={"R6": {"exempt_views": ["剖面图"]}}))
    _write_json(os.path.join(ov_dir, "ok_r13_pat.json"),
                _ov_rule("OVR-OK-R13", scope={"customer": ["客户甲"]},
                         rules={"R13": {"extra_order_patterns": [
                             {"regex": r"^XM-\d{6}$", "label": "示例项目号"}]}}))

    cands, diags = overrides.load_overrides(
        overrides_dir=ov_dir, as_of="2026-03-15", warn_stdout=False
    )
    by_file = {dg["file"]: dg for dg in diags}
    cand_ids = {c["id"] for c in cands}

    for fn, _, desc in blacklist_cases:
        dg = by_file.get(fn) or {}
        check(dg.get("status") == "invalid" and dg.get("code") == "forbidden_rule",
              "OV-2 黑名单静态拒载（%s）→ invalid / forbidden_rule" % desc,
              "diag=%r" % (dg,))

    for fn, _, exp_code, desc in bound_cases:
        dg = by_file.get(fn) or {}
        check(dg.get("status") == "invalid" and dg.get("code") == exp_code,
              "OV-2 参数越界静态拒载（%s）→ invalid / %s" % (desc, exp_code),
              "diag=%r" % (dg,))

    check(cand_ids == {"OVR-OK-R6", "OVR-OK-R13"},
          "OV-2 合法边界正例 R6.exempt_views(窄 scope) 与 R13 扩展正则通过，其余黑名单/越界全拦截",
          "cand_ids=%r" % (sorted(cand_ids),))

    # 3. 运行时底线（audit.analyze 端到端）
    rt_ov_dir = os.path.join(d, "rt_overrides")
    os.makedirs(rt_ov_dir, exist_ok=True)
    _write_json(os.path.join(rt_ov_dir, "rt_rule.json"), _ov_rule(
        "OVR-RT-01",
        scope={"customer": ["客户甲"]},
        rules={
            "R9": {"allow_frame_blocks": ["图框-示例旧版"]},
            "R13": {"extra_order_patterns": [{"regex": r"^XM-\d{6}$", "label": "示例项目号"}]},
            "R16": {
                "extra_brands": {"铰链": ["示例特批牌"]},
                "extra_products": {"铰链": ["示例专供隐藏合页"]},
                "hint_categories": ["抽轨"],
            },
        },
    ))

    # 3a. 无图框块（frame_state=="none"）即使配了 R9 覆盖也绝不放行
    d_noframe = os.path.join(d, "rt_noframe")
    os.makedirs(d_noframe, exist_ok=True)
    doc_nf = _new_frame_doc(block_name="普通构件块", marker=None)
    msp_nf = doc_nf.modelspace()
    msp_nf.add_blockref("普通构件块", (0, 0))
    add_text(msp_nf, "客户姓名", 5400, 3800)
    add_text(msp_nf, "客户甲", 5650, 3800)
    add_text(msp_nf, "订单编号", 5400, 3600)
    add_text(msp_nf, "XM-100001", 5650, 3600)
    write_pages(d_noframe, [(0, 0, PAGE_W, PAGE_H)])
    f_nf, _ = _analyze_ov(doc_nf, d_noframe, overrides_dir=rt_ov_dir, as_of="2026-03-15")
    tpl_nf = f_nf.get("template") or {}
    check(tpl_nf.get("frame_state") == "none" and tpl_nf.get("verdict") == "无图框块"
          and not tpl_nf.get("overridden"),
          "OV-2 运行时底线：配了 R9 覆盖时无图框块 (frame_state=none) 绝不放行",
          "template=%r" % (tpl_nf,))

    # 3b. 空白订单号绝不放宽 + 信息栏完全无五金 (no_items) 绝不放行
    d_blank = os.path.join(d, "rt_blank_nohw")
    os.makedirs(d_blank, exist_ok=True)
    doc_b = _new_frame_doc(block_name="泛微图框-2026新", marker="泛微-制图模板 2026.11.24更新")
    msp_b = doc_b.modelspace()
    ox = PAGE_W + 1000
    msp_b.add_blockref("泛微图框-2026新", (0, 0))
    msp_b.add_blockref("泛微图框-2026新", (ox, 0))
    # 第 1 页：XM-100001（由 R13 扩展正则放行）
    add_text(msp_b, "客户姓名", 5400, 3850)
    add_text(msp_b, "客户甲", 5650, 3850)
    add_text(msp_b, "订单编号", 5400, 3650)
    add_text(msp_b, "XM-100001", 5650, 3650)
    # 第 2 页：订单编号留空（绝不可被 R13 覆盖放宽）
    add_text(msp_b, "客户姓名", ox + 5400, 3850)
    add_text(msp_b, "客户甲", ox + 5650, 3850)
    add_text(msp_b, "订单编号", ox + 5400, 3650)
    write_pages(d_blank, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    f_b, _ = _analyze_ov(doc_b, d_blank, overrides_dir=rt_ov_dir, as_of="2026-03-15")
    on_b = f_b.get("order_no") or {}
    hw_b = (f_b.get("key_info") or {}).get("五金") or {}
    check(on_b.get("ok") is False and on_b.get("good_pages") == [1]
          and on_b.get("bad_pages") == [2],
          "OV-2 运行时底线：R13 扩展正则放行第 1 页 XM-100001，但第 2 页空白订单号绝不放宽",
          "order_no=%r" % (on_b,))
    check(hw_b.get("verdict") == "no_items" and not hw_b.get("overridden"),
          "OV-2 运行时底线：配了 R16 覆盖时信息栏完全无五金 (no_items) 绝不放行",
          "hw=%r" % (hw_b,))


# --------------------------------------------------------------------------
# 用例 23（OV-3）：有效期 Fail-Closed 与 CLI 确定性
# --------------------------------------------------------------------------
@case
def test_ov_3_ttl_fail_closed_and_cli():
    """OV-3 有效期三时点（生效前/有效期内/过期后 Fail-Closed + scope_matched_if_active）、enabled=false、--no-overrides、--overrides-dir CLI。"""
    d = workdir("ov3-ttl")
    ov_dir = os.path.join(d, "custom_overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 规则 1：2026-03-01 ~ 2026-03-31 生效（命中 客户甲，放行 DIM-特批层）
    _write_json(os.path.join(ov_dir, "r_match.json"), _ov_rule(
        "OVR-TTL-MATCH",
        scope={"customer": ["客户甲"]},
        rules={"R10": {"extra_allowed_dim_layers": ["DIM-特批层"]}},
        effective_from="2026-03-01",
        expires_at="2026-03-31",
    ))
    # 规则 2：同期但 scope 面向 客户乙（不命中 客户甲），用于对照 expired 时 scope_matched_if_active=False
    _write_json(os.path.join(ov_dir, "r_other.json"), _ov_rule(
        "OVR-TTL-OTHER",
        scope={"customer": ["客户乙"]},
        rules={"R10": {"extra_allowed_dim_layers": ["DIM-特批层"]}},
        effective_from="2026-03-01",
        expires_at="2026-03-31",
    ))
    # 规则 3：enabled=false（即使在有效期内且 scope 命中也跳过）
    _write_json(os.path.join(ov_dir, "r_disabled.json"), _ov_rule(
        "OVR-DISABLED",
        scope={"customer": ["客户甲"]},
        rules={"R10": {"extra_allowed_dim_layers": ["DIM-禁用层"]}},
        effective_from="2026-01-01",
        expires_at="2026-06-01",
        enabled=False,
    ))

    # 构造合成 DXF：客户甲 + 图框内标注落在 DIM-特批层（主标准留存，R10 特批放行）
    doc = _new_frame_doc()
    msp = doc.modelspace()
    msp.add_blockref("泛微图框-2026新", (0, 0))
    doc.layers.add("DIM-特批层")
    _add_tb(msp, "客户姓名", "客户甲", 5400, 3850)
    _add_tb(msp, "订单编号", "ZD-100001", 5400, 3650)
    d_ttl = msp.add_linear_dim(base=(900, 900), p1=(900, 1000), p2=(1500, 1000), angle=0,
                               dxfattribs={"layer": "DIM-特批层"})
    d_ttl.render()

    dxf_path = os.path.join(d, "drawing.dxf")
    doc.saveas(dxf_path)
    pages_json = write_pages(d, [(0, 0, PAGE_W, PAGE_H)])

    def _has_dim_layer(facts_obj, layer_name):
        return layer_name in dict(facts_obj.get("dim_layers_frame") or [])

    # 1. 函数参数验证三时点：生效前 / 有效期内 / 过期后
    f_before, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-02-28")
    diags_b = {dg["id"]: dg for dg in (f_before.get("override_diagnostics") or [])}
    check((f_before.get("active_overrides") or []) == []
          and _has_dim_layer(f_before, "DIM-特批层")
          and (diags_b.get("OVR-TTL-MATCH") or {}).get("status") == "not_yet_effective",
          "OV-3 生效前（2026-02-28）判 not_yet_effective 且不放行主标准",
          "active=%r diag=%r" % (f_before.get("active_overrides"), diags_b.get("OVR-TTL-MATCH")))
    check((diags_b.get("OVR-DISABLED") or {}).get("status") == "disabled",
          "OV-3 enabled=false 规则跳过并记录 status=disabled",
          "diag=%r" % (diags_b.get("OVR-DISABLED"),))

    f_active, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")
    check([o["id"] for o in (f_active.get("active_overrides") or [])] == ["OVR-TTL-MATCH"]
          and not _has_dim_layer(f_active, "DIM-特批层")
          and dict(f_active.get("raw_dim_layers_frame") or {}).get("DIM-特批层") == 1,
          "OV-3 有效期内（2026-03-15）仅 OVR-TTL-MATCH 生效，DIM-特批层放行且保留双轨原统计",
          "active=%r eff=%r raw=%r" % ([o["id"] for o in (f_active.get("active_overrides") or [])],
                                       f_active.get("dim_layers_frame"),
                                       f_active.get("raw_dim_layers_frame")))

    f_exp, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-04-01")
    diags_e = {dg["id"]: dg for dg in (f_exp.get("override_diagnostics") or [])}
    dg_m = diags_e.get("OVR-TTL-MATCH") or {}
    dg_o = diags_e.get("OVR-TTL-OTHER") or {}
    check((f_exp.get("active_overrides") or []) == []
          and _has_dim_layer(f_exp, "DIM-特批层"),
          "OV-3 过期后（2026-04-01）Fail-Closed 自动失效，恢复主标准",
          "active=%r eff=%r" % (f_exp.get("active_overrides"), f_exp.get("dim_layers_frame")))
    check(dg_m.get("status") == "expired" and dg_m.get("scope_matched_if_active") is True,
          "OV-3 过期规则 scope 命中当前图纸时记录 expired 且 scope_matched_if_active=True",
          "diag=%r" % (dg_m,))
    check(dg_o.get("status") == "expired" and dg_o.get("scope_matched_if_active") is False,
          "OV-3 过期规则 scope 不命中当前图纸时记录 expired 且 scope_matched_if_active=False",
          "diag=%r" % (dg_o,))

    # 2. no_overrides=True 强制忽略所有覆盖规则
    f_no, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, no_overrides=True, as_of="2026-03-15")
    check((f_no.get("active_overrides") or []) == []
          and (f_no.get("override_diagnostics") or []) == []
          and _has_dim_layer(f_no, "DIM-特批层"),
          "OV-3 no_overrides=True 强制忽略所有规则与诊断，走纯主标准",
          "active=%r diags=%r eff=%r" % (f_no.get("active_overrides"),
                                         f_no.get("override_diagnostics"),
                                         f_no.get("dim_layers_frame")))

    # 3. CLI 入口实跑（tools/audit.py --overrides-dir / --as-of 三时点 / --no-overrides）
    audit_py = os.path.join(ROOT, "tools", "audit.py")
    cli_before_out = os.path.join(d, "cli_before_facts.json")
    cp0 = subprocess.run(
        [sys.executable, audit_py, dxf_path, cli_before_out, pages_json,
         "--overrides-dir", ov_dir, "--as-of", "2026-02-28"],
        capture_output=True, text=True, check=False,
    )
    check(cp0.returncode == 0 and os.path.isfile(cli_before_out),
          "OV-3 CLI audit.py --as-of 2026-02-28（生效前）执行成功",
          "rc=%r stderr=%r" % (cp0.returncode, cp0.stderr[:300]))
    if cp0.returncode == 0 and os.path.isfile(cli_before_out):
        c0 = json.load(open(cli_before_out, encoding="utf-8"))
        d0 = {dg["id"]: dg for dg in (c0.get("override_diagnostics") or [])}
        check((c0.get("active_overrides") or []) == []
              and (d0.get("OVR-TTL-MATCH") or {}).get("status") == "not_yet_effective"
              and _has_dim_layer(c0, "DIM-特批层"),
              "OV-3 CLI --as-of 生效前判 not_yet_effective 且走主标准",
              "active=%r diag=%r" % (c0.get("active_overrides"), d0.get("OVR-TTL-MATCH")))

    cli_active_out = os.path.join(d, "cli_active_facts.json")
    cp1 = subprocess.run(
        [sys.executable, audit_py, dxf_path, cli_active_out, pages_json,
         "--overrides-dir", ov_dir, "--as-of", "2026-03-31"],
        capture_output=True, text=True, check=False,
    )
    check(cp1.returncode == 0 and os.path.isfile(cli_active_out),
          "OV-3 CLI audit.py --overrides-dir --as-of 2026-03-31（到期当日闭区间）执行成功",
          "rc=%r stderr=%r" % (cp1.returncode, cp1.stderr[:300]))
    if cp1.returncode == 0 and os.path.isfile(cli_active_out):
        c1 = json.load(open(cli_active_out, encoding="utf-8"))
        check([o["id"] for o in (c1.get("active_overrides") or [])] == ["OVR-TTL-MATCH"]
              and not _has_dim_layer(c1, "DIM-特批层"),
              "OV-3 CLI --overrides-dir + --as-of 到期当日仍确定性生效",
              "active=%r eff=%r" % ([o["id"] for o in (c1.get("active_overrides") or [])],
                                    c1.get("dim_layers_frame")))

    cli_exp_out = os.path.join(d, "cli_exp_facts.json")
    cp_exp = subprocess.run(
        [sys.executable, audit_py, dxf_path, cli_exp_out, pages_json,
         "--overrides-dir", ov_dir, "--as-of", "2026-04-01"],
        capture_output=True, text=True, check=False,
    )
    check(cp_exp.returncode == 0 and os.path.isfile(cli_exp_out),
          "OV-3 CLI audit.py --as-of 2026-04-01（过期后）执行成功",
          "rc=%r stderr=%r" % (cp_exp.returncode, cp_exp.stderr[:300]))
    if cp_exp.returncode == 0 and os.path.isfile(cli_exp_out):
        ce = json.load(open(cli_exp_out, encoding="utf-8"))
        de = {dg["id"]: dg for dg in (ce.get("override_diagnostics") or [])}
        check((ce.get("active_overrides") or []) == []
              and (de.get("OVR-TTL-MATCH") or {}).get("status") == "expired"
              and (de.get("OVR-TTL-MATCH") or {}).get("scope_matched_if_active") is True
              and _has_dim_layer(ce, "DIM-特批层"),
              "OV-3 CLI --as-of 过期后 Fail-Closed 失效并记录 scope_matched_if_active=True",
              "active=%r diag=%r" % (ce.get("active_overrides"), de.get("OVR-TTL-MATCH")))

    cli_no_out = os.path.join(d, "cli_no_ov_facts.json")
    cp2 = subprocess.run(
        [sys.executable, audit_py, dxf_path, cli_no_out, pages_json,
         "--overrides-dir", ov_dir, "--as-of", "2026-03-15", "--no-overrides"],
        capture_output=True, text=True, check=False,
    )
    check(cp2.returncode == 0 and os.path.isfile(cli_no_out),
          "OV-3 CLI audit.py --no-overrides 执行成功",
          "rc=%r stderr=%r" % (cp2.returncode, cp2.stderr[:300]))
    if cp2.returncode == 0 and os.path.isfile(cli_no_out):
        c2 = json.load(open(cli_no_out, encoding="utf-8"))
        check((c2.get("active_overrides") or []) == [] and _has_dim_layer(c2, "DIM-特批层"),
              "OV-3 CLI --no-overrides 强制屏蔽覆盖规则，走纯主标准",
              "active=%r eff=%r" % (c2.get("active_overrides"), c2.get("dim_layers_frame")))


# --------------------------------------------------------------------------
# 用例 24（OV-4）：5 维 Scope、隔离边界与优先级合并
# --------------------------------------------------------------------------
@case
def test_ov_4_scope_isolation_and_priority():
    """OV-4 5 维 Scope（跨维 AND/同维 OR）、原图区/作废页严格隔离、优先级排序与集合/标量合并 shadowed_by。"""
    # 1. 5 维 Scope 匹配（跨维 AND + 同维 OR）
    ctx = {
        "file_name": "示例楼盘A_客户甲_深化图.dxf",
        "order_nos": ["ZD-100001"],
        "customers": ["客户甲"],
        "projects": ["示例楼盘A"],
        "drawing_titles": ["主卧衣柜"],
    }
    ok_and, dims_and, w_and = overrides.match_scope(
        {"customer": ["客户甲"], "order_prefix": ["ZD-"]}, ctx
    )
    check(ok_and is True and set(dims_and) == {"customer", "order_prefix"} and w_and == 60,
          "OV-4 跨维 AND（customer+order_prefix 同时命中）通过且权重为 40+20=60",
          "ok=%r dims=%r w=%r" % (ok_and, dims_and, w_and))

    ok_and_fail, _, _ = overrides.match_scope(
        {"customer": ["客户甲"], "order_prefix": ["BJ-"]}, ctx
    )
    check(ok_and_fail is False,
          "OV-4 跨维 AND 缺任一维（order_prefix 不匹配）判不命中",
          "ok=%r" % (ok_and_fail,))

    ok_or, dims_or, w_or = overrides.match_scope(
        {"order_prefix": ["XM-", "zd-"]}, ctx
    )
    check(ok_or is True and dims_or == ["order_prefix"] and w_or == 20,
          "OV-4 同维 OR（order_prefix 任一前缀命中，大小写不敏感）通过",
          "ok=%r dims=%r w=%r" % (ok_or, dims_or, w_or))

    ok_5d, dims_5d, w_5d = overrides.match_scope({
        "order_no": ["zd-100001"],
        "customer": ["客户甲"],
        "project": ["示例楼盘A"],
        "order_prefix": ["ZD-"],
        "cabinet_keywords": ["衣柜"],
    }, ctx)
    check(ok_5d is True and len(dims_5d) == 5 and w_5d == 210,
          "OV-4 五维全命中权重和为 100+40+40+20+10=210",
          "ok=%r dims=%r w=%r" % (ok_5d, dims_5d, w_5d))

    # 2. 范围隔离底线（端到端：page==0 原图区与打叉作废页文字绝不触发 scope）
    d = workdir("ov4-iso")
    doc = _new_frame_doc()
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    msp.add_blockref("泛微图框-2026新", (0, 0))        # 第 1 页：打叉作废页
    msp.add_blockref("泛微图框-2026新", (ox, 0))       # 第 2 页：正常页

    # 第 1 页打叉（覆盖整页）+ 仅作废页独有的客户/楼盘/单号/柜名
    msp.add_line((100, 100), (PAGE_W - 100, PAGE_H - 100))
    msp.add_line((PAGE_W - 100, 100), (100, PAGE_H - 100))
    for label, val, y in (("客户姓名", "客户作废", 3900), ("项目地址", "示例作废楼盘", 3700),
                          ("订单编号", "ZD-900002", 3500), ("图纸名称", "作废柜", 3300)):
        add_text(msp, label, 5400, y)
        add_text(msp, val, 5650, y)

    # 原图区（page==0，图框外 x < 0）独有的客户/楼盘/单号/柜名
    for label, val, y in (("客户姓名", "客户原图", 3900), ("项目地址", "示例原图楼盘", 3700),
                          ("订单编号", "ZD-900001", 3500), ("图纸名称", "原图柜", 3300)):
        add_text(msp, label, -3000, y)
        add_text(msp, val, -2750, y)

    # 第 2 页（正常页）信息
    for label, val, y in (("客户姓名", "客户正常", 3900), ("项目地址", "示例正常楼盘", 3700),
                          ("订单编号", "ZD-100001", 3500), ("图纸名称", "主卧衣柜", 3300)):
        add_text(msp, label, ox + 5400, y)
        add_text(msp, val, ox + 5650, y)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    with contextlib.redirect_stdout(io.StringIO()):
        voids.run(doc, os.path.join(d, "drawing.dxf"), d)

    iso_ov_dir = os.path.join(d, "iso_overrides")
    os.makedirs(iso_ov_dir, exist_ok=True)
    # 针对原图区 / 作废页 4 类文字的规则（绝不可触发）
    for rid, sc in (
        ("OVR-ORIG-CUST", {"customer": ["客户原图"]}),
        ("OVR-ORIG-PROJ", {"project": ["示例原图楼盘"]}),
        ("OVR-ORIG-ORD", {"order_no": ["ZD-900001"]}),
        ("OVR-ORIG-CAB", {"cabinet_keywords": ["原图柜"]}),
        ("OVR-VOID-CUST", {"customer": ["客户作废"]}),
        ("OVR-VOID-PROJ", {"project": ["示例作废楼盘"]}),
        ("OVR-VOID-ORD", {"order_no": ["ZD-900002"]}),
        ("OVR-VOID-CAB", {"cabinet_keywords": ["作废柜"]}),
        ("OVR-LIVE-OK", {"customer": ["客户正常"]}),
    ):
        _write_json(os.path.join(iso_ov_dir, "%s.json" % rid),
                    _ov_rule(rid, scope=sc, rules={"R10": {"extra_allowed_dim_layers": ["DIM-隔离层"]}}))

    f_iso, _ = _analyze_ov(doc, d, overrides_dir=iso_ov_dir, as_of="2026-03-15",
                           file_label="正常测试图.dxf")
    active_iso = [o["id"] for o in (f_iso.get("active_overrides") or [])]
    check(active_iso == ["OVR-LIVE-OK"],
          "OV-4 原图区 (page==0) 与打叉作废页文字绝不触发 scope，仅正常页规则命中",
          "active_overrides=%r" % (active_iso,))

    # 3. 优先级排序与集合/标量合并语义（标量使用有效规则 R6.section_substitutes_side）
    prio_dir = os.path.join(d, "prio_overrides")
    os.makedirs(prio_dir, exist_ok=True)
    specs = [
        # 特异性最高：order_no (+100)
        _ov_rule("OVR-P-ORD", scope={"order_no": ["ZD-100001"]}, priority=0,
                 effective_from="2026-01-01",
                 rules={
                     "R6": {"section_substitutes_side": True},
                     "R9": {"allow_frame_blocks": ["图框-示例旧版A"]},
                     "R16": {"extra_brands": {"铰链": ["品牌甲"]}},
                     "R10": {"extra_allowed_dim_layers": ["DIM-示例A"]},
                 }),
        # 特异性次高：customer (+40)，priority=10 胜过同权重 priority=5
        _ov_rule("OVR-P-CUST-HI", scope={"customer": ["客户甲"]}, priority=10,
                 effective_from="2026-01-01",
                 rules={
                     "R6": {"section_substitutes_side": False},
                     "R9": {"allow_frame_blocks": ["图框-示例旧版B"]},
                     "R16": {"extra_brands": {"铰链": ["品牌乙"]}},
                     "R10": {"extra_allowed_dim_layers": ["DIM-示例B"]},
                 }),
        # 同权重 (+40)、同 priority=5、较新 effective_from 胜过较旧
        _ov_rule("OVR-P-PROJ-NEW", scope={"project": ["示例楼盘A"]}, priority=5,
                 effective_from="2026-02-15",
                 rules={"R6": {"section_substitutes_side": False}}),
        # 同权重 (+40)、同 priority=5、同 effective_from，id 字典序升序（A 在 B 前）
        _ov_rule("OVR-P-PROJ-OLD-A", scope={"project": ["示例楼盘A"]}, priority=5,
                 effective_from="2026-01-10",
                 rules={"R6": {"section_substitutes_side": True}}),
        _ov_rule("OVR-P-PROJ-OLD-B", scope={"project": ["示例楼盘A"]}, priority=5,
                 effective_from="2026-01-10",
                 rules={"R6": {"section_substitutes_side": False}}),
        # order_prefix (+20)
        _ov_rule("OVR-P-PREF", scope={"order_prefix": ["ZD-"]}, priority=99,
                 effective_from="2026-03-01",
                 rules={"R6": {"section_substitutes_side": True}}),
        # cabinet_keywords (+10)
        _ov_rule("OVR-P-CAB", scope={"cabinet_keywords": ["衣柜"]}, priority=999,
                 effective_from="2026-03-10",
                 rules={"R6": {"section_substitutes_side": False}}),
    ]
    for sp in specs:
        _write_json(os.path.join(prio_dir, "%s.json" % sp["id"]), sp)

    active_p, merged_p, _ = overrides.resolve_overrides(
        ctx, overrides_dir=prio_dir, as_of="2026-03-15", warn_stdout=False
    )
    got_order = [o["id"] for o in active_p]
    exp_order = [
        "OVR-P-ORD",
        "OVR-P-CUST-HI",
        "OVR-P-PROJ-NEW",
        "OVR-P-PROJ-OLD-A",
        "OVR-P-PROJ-OLD-B",
        "OVR-P-PREF",
        "OVR-P-CAB",
    ]
    check(got_order == exp_order,
          "OV-4 多规则严格按 特异性权重 > priority > effective_from > id 排序",
          "got=%r exp=%r" % (got_order, exp_order))

    # 集合类取并集并可溯源
    r9_merged = merged_p.get("R9.allow_frame_blocks") or []
    r16_merged = (merged_p.get("R16.extra_brands") or {}).get("铰链") or []
    r10_merged = merged_p.get("R10.extra_allowed_dim_layers") or []
    check({(x["value"], x["override_id"]) for x in r9_merged} == {
        ("图框-示例旧版A", "OVR-P-ORD"), ("图框-示例旧版B", "OVR-P-CUST-HI")
    }, "OV-4 集合类 R9.allow_frame_blocks 取并集且保留来源 override_id", "r9=%r" % (r9_merged,))
    check({(x["value"], x["override_id"]) for x in r16_merged} == {
        ("品牌甲", "OVR-P-ORD"), ("品牌乙", "OVR-P-CUST-HI")
    }, "OV-4 集合类 R16.extra_brands 取并集且保留来源 override_id", "r16=%r" % (r16_merged,))
    check({(x["value"], x["override_id"]) for x in r10_merged} == {
        ("DIM-示例A", "OVR-P-ORD"), ("DIM-示例B", "OVR-P-CUST-HI")
    }, "OV-4 集合类 R10.extra_allowed_dim_layers 取并集且保留来源 override_id", "r10=%r" % (r10_merged,))

    # 标量类高优胜出并记 shadowed_by（R6.section_substitutes_side）
    scalars = merged_p.get("scalars") or {}
    r6_sc = scalars.get("R6.section_substitutes_side") or {}
    by_id = {o["id"]: o for o in active_p}
    check(r6_sc.get("value") is True and r6_sc.get("override_id") == "OVR-P-ORD"
          and len(r6_sc.get("shadowed") or []) == 6,
          "OV-4 标量 R6.section_substitutes_side 高优胜出 (True / OVR-P-ORD) 且其余 6 条记入 shadowed",
          "r6_sc=%r" % (r6_sc,))
    check((by_id["OVR-P-CUST-HI"].get("shadowed_by") or {}).get("R6.section_substitutes_side") == "OVR-P-ORD"
          and (by_id["OVR-P-CAB"].get("shadowed_by") or {}).get("R6.section_substitutes_side") == "OVR-P-ORD"
          and not by_id["OVR-P-ORD"].get("shadowed_by"),
          "OV-4 标量 R6.section_substitutes_side 被遮蔽规则在 active_overrides[].shadowed_by 中准确溯源胜出者 ID",
          "cust_hi_shadowed=%r cab_shadowed=%r" % (
              by_id["OVR-P-CUST-HI"].get("shadowed_by"), by_id["OVR-P-CAB"].get("shadowed_by")))


# --------------------------------------------------------------------------
# 用例 25（OV-5）：audit.py 端到端双轨留痕
# --------------------------------------------------------------------------
@case
def test_ov_5_audit_dual_track_effects():
    """OV-5 audit.analyze 端到端双轨留痕：R9/R13/R16(品牌+产品+hint)/R10 及 facts_summary 同步（v2.4.1 口径）。"""
    d = workdir("ov5-audit")
    ov_dir = os.path.join(d, "overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 规则 1：覆盖 R9 + R13 + R16(三类) + R10
    _write_json(os.path.join(ov_dir, "ov_main.json"), _ov_rule(
        "OVR-E2E-MAIN",
        scope={"customer": ["示例户主甲"]},
        rules={
            "R9": {"allow_frame_blocks": ["图框-示例旧版"]},
            "R13": {"extra_order_patterns": [{"regex": r"^XM-\d{6}$", "label": "示例项目单号"}]},
            "R16": {
                "extra_brands": {"铰链": ["示例特批牌"]},
                "extra_products": {"铰链": ["示例专供隐藏合页"]},
                "hint_categories": ["抽轨"],
            },
            "R10": {"extra_allowed_dim_layers": ["DIM-特批层"]},
        },
    ))
    # 一条已过期但 scope 命中的有效规则，用于验证 facts_summary.override_diagnostics 同步
    _write_json(os.path.join(ov_dir, "ov_expired.json"), _ov_rule(
        "OVR-E2E-EXPIRED",
        scope={"customer": ["示例户主甲"]},
        rules={"R10": {"extra_allowed_dim_layers": ["DIM-过期层"]}},
        effective_from="2026-01-01",
        expires_at="2026-02-01",
    ))

    # 合成 DXF-A：旧图框无版本标记 + XM-100001 + 3 项非标五金 + 2 层标注 + 正文文字
    d_a = os.path.join(d, "case_a")
    os.makedirs(d_a, exist_ok=True)
    doc_a = _new_frame_doc(block_name="图框-示例旧版", marker=None)
    msp_a = doc_a.modelspace()
    msp_a.add_blockref("图框-示例旧版", (0, 0))
    doc_a.layers.add("DIM-特批层")
    doc_a.layers.add("DIM-非标层")

    # 右侧信息栏（放在 W-图框 层，字高 50 以便正确横向配对）
    for label, val, y in (
        ("客户姓名", "示例户主甲", 4000),
        ("订单编号", "XM-100001", 3850),
        ("柜体", "示例白-多层", 3700),
    ):
        _add_tb(msp_a, label, val, 5400, y, h=50.0)
    for idx, hw_line in enumerate((
        "铰链：示例特批牌阻尼铰链",
        "铰链：示例专供隐藏合页",
        "抽轨：某特批非标轨道",
    )):
        th = msp_a.add_text(hw_line, height=50.0, dxfattribs={"layer": "W-图框"})
        th.set_placement((5400, 3450 - idx * 140))

    # 两条图框内标注：一条在 DIM-特批层（放行），一条在 DIM-非标层（保留）
    dim1 = msp_a.add_linear_dim(base=(900, 900), p1=(900, 1000), p2=(1500, 1000), angle=0,
                                dxfattribs={"layer": "DIM-特批层"})
    dim1.render()
    dim2 = msp_a.add_linear_dim(base=(2000, 900), p1=(2000, 1000), p2=(2600, 1000), angle=0,
                                dxfattribs={"layer": "DIM-非标层"})
    dim2.render()

    # 正文文字（E1 已停用，仅保留历史诊断字段）
    add_text(msp_a, "字高52正文诊断", 1000, 2200, h=52.0)
    add_text(msp_a, "字高45正文诊断", 1000, 2000, h=45.0)

    write_pages(d_a, [(0, 0, PAGE_W, PAGE_H)])
    facts_a, sum_a = _analyze_ov(doc_a, d_a, overrides_dir=ov_dir, as_of="2026-03-15")

    # 1. R9 旧图框放行（v2.4.1 R14 已停用，不再依赖 R14 联动）
    tpl_a = facts_a.get("template") or {}
    check(tpl_a.get("frame_state") == "allowed" and tpl_a.get("raw_frame_state") == "old"
          and tpl_a.get("verdict") == "ok" and tpl_a.get("raw_verdict") == "旧图框"
          and tpl_a.get("overridden") is True,
          "OV-5 R9 旧图框放行：frame_state=allowed / raw_frame_state=old / verdict=ok（不再依赖 R14）",
          "template=%r" % (tpl_a,))

    # 2. R13 扩展单号正则
    on_a = facts_a.get("order_no") or {}
    pp1 = (on_a.get("per_page") or {}).get("1") or {}
    check(on_a.get("ok") is True and on_a.get("raw_ok") is False
          and on_a.get("raw_bad_pages") == [1] and on_a.get("bad_pages") == []
          and pp1.get("ok") is True and pp1.get("raw_ok") is False and pp1.get("overridden") is True,
          "OV-5 R13 扩展正则放行 XM-100001 并保留 raw_ok=False / raw_bad_pages=[1] / per_page 留痕",
          "order_no=%r" % (on_a,))

    # 3. R16 五金覆盖（extra_brands / extra_products / hint_categories）
    hw_a = (facts_a.get("key_info") or {}).get("五金") or {}
    hw_by_raw = {it["raw"]: it for it in (hw_a.get("items") or [])}
    it_br = hw_by_raw.get("铰链：示例特批牌阻尼铰链") or {}
    it_pr = hw_by_raw.get("铰链：示例专供隐藏合页") or {}
    it_ht = hw_by_raw.get("抽轨：某特批非标轨道") or {}
    check(hw_a.get("verdict") == "ok" and hw_a.get("raw_verdict") == "name_mismatch"
          and hw_a.get("overridden") is True,
          "OV-5 R16 整体五金 verdict=ok 且保留 raw_verdict=name_mismatch",
          "hw=%r" % ({k: hw_a.get(k) for k in ("verdict", "raw_verdict", "overridden", "override_ids")},))
    check(it_br.get("state") == "match" and it_br.get("match_by") == "override"
          and it_br.get("raw_state") == "mismatch",
          "OV-5 R16 extra_brands 生效（match_by=override 且保留 raw_state=mismatch）",
          "item=%r" % (it_br,))
    check(it_pr.get("state") == "match" and it_pr.get("match_by") == "override"
          and it_pr.get("raw_state") == "mismatch",
          "OV-5 R16 extra_products 生效（match_by=override 且保留 raw_state=mismatch）",
          "item=%r" % (it_pr,))
    check(it_ht.get("state") == "hint" and it_ht.get("raw_state") == "mismatch"
          and "抽轨：某特批非标轨道" in (hw_a.get("hints") or []),
          "OV-5 R16 hint_categories 生效（state=hint 且保留 raw_state=mismatch）",
          "item=%r hints=%r" % (it_ht, hw_a.get("hints")))

    # 4. R10 extra_allowed_dim_layers
    eff_layers = dict(facts_a.get("dim_layers_frame") or [])
    raw_layers = dict(facts_a.get("raw_dim_layers_frame") or [])
    check("DIM-特批层" not in eff_layers and eff_layers.get("DIM-非标层") == 1
          and raw_layers.get("DIM-特批层") == 1 and raw_layers.get("DIM-非标层") == 1,
          "OV-5 R10 extra_allowed_dim_layers 放行 DIM-特批层，保留 raw_dim_layers_frame 原统计",
          "eff=%r raw=%r" % (eff_layers, raw_layers))

    # 5. facts_summary.json 同步 active_overrides[] / override_diagnostics[] / 双轨块
    sum_active = sum_a.get("active_overrides") or []
    sum_diags = sum_a.get("override_diagnostics") or []
    eff_clauses = {e.get("clause") for o in sum_active for e in (o.get("applied_effects") or [])}
    check(len(sum_active) == 1 and {"R9", "R13", "R16", "R10"}.issubset(eff_clauses)
          and not ({"R14", "E1"} & eff_clauses),
          "OV-5 facts_summary.json 同步 active_overrides[] 且 applied_effects 覆盖 R9/R13/R16/R10（不含已停用 R14/E1）",
          "clauses=%r" % (sorted(eff_clauses),))
    check(any(dg.get("id") == "OVR-E2E-EXPIRED" and dg.get("status") == "expired" for dg in sum_diags),
          "OV-5 facts_summary.json 同步 override_diagnostics[]",
          "diags=%r" % (sum_diags,))
    check((sum_a.get("font") or {}).get("small_text_deprecated") is True
          and (sum_a.get("dimensions") or {}).get("overridden") is True
          and (sum_a.get("template") or {}).get("frame_state") == "allowed",
          "OV-5 facts_summary.json 同步 font(deprecated) / dimensions / template 双轨覆盖元数据",
          "font=%r dims=%r" % (sum_a.get("font"), sum_a.get("dimensions")))


# --------------------------------------------------------------------------
# 用例 26（OV-6）：page_analysis.py R6 柜级覆盖与回写幂等
# --------------------------------------------------------------------------
@case
def test_ov_6_page_analysis_r6_overrides():
    """OV-6 page_analysis R6 柜级覆盖：exempt_views / force_no_door_keywords / section_substitutes_side 隔离生效、双轨留痕、回写幂等。"""
    import page_analysis as pa

    d = workdir("ov6-r6")
    ov_dir = os.path.join(d, "overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 规则 A：仅针对「主卧衣柜」免除剖面图
    _write_json(os.path.join(ov_dir, "r6_wardrobe.json"), _ov_rule(
        "OVR-R6-WARDROBE",
        scope={"cabinet_keywords": ["主卧衣柜"]},
        rules={"R6": {"exempt_views": ["剖面图"]}},
    ))
    # 规则 B：仅针对「展示架」启用 force_no_door_keywords + section_substitutes_side=True
    _write_json(os.path.join(ov_dir, "r6_shelf.json"), _ov_rule(
        "OVR-R6-SHELF",
        scope={"cabinet_keywords": ["展示架"]},
        rules={"R6": {"force_no_door_keywords": ["展示架"], "section_substitutes_side": True}},
    ))

    # 构造 3 页 3 柜 DXF：第 1 页主卧衣柜（缺剖面）、第 2 页客厅展示架（仅俯视+立面+剖面）、第 3 页书房书柜（未命中，缺侧视）
    doc = _new_frame_doc()
    msp = doc.modelspace()
    step = PAGE_W + 1000
    boxes = [(i * step, 0, i * step + PAGE_W, PAGE_H) for i in range(3)]
    for i in range(3):
        msp.add_blockref("泛微图框-2026新", (i * step, 0))

    # 第 1 页：主卧衣柜（有柜门，缺剖面图）
    add_text(msp, "图纸名称", 5400, 3850)
    add_text(msp, "主卧衣柜", 5650, 3850)
    add_text(msp, "柜门：示例白", 5400, 3600)
    for j, v in enumerate(("俯视图", "立面图", "左侧视图", "结构图")):
        add_text(msp, v, 700 + j * 900, 2000, h=90.0)

    # 第 2 页：客厅展示架（无门类关键词但按默认从严原判有门，仅俯视+立面+剖面）
    ox1 = step
    add_text(msp, "图纸名称", ox1 + 5400, 3850)
    add_text(msp, "客厅展示架", ox1 + 5650, 3850)
    for j, v in enumerate(("俯视图", "立面图", "剖面图")):
        add_text(msp, v, ox1 + 700 + j * 1000, 2000, h=90.0)

    # 第 3 页：书房书柜（未命中任何 cabinet_keywords，有柜门且缺侧视图）
    ox2 = 2 * step
    add_text(msp, "图纸名称", ox2 + 5400, 3850)
    add_text(msp, "书房书柜", ox2 + 5650, 3850)
    add_text(msp, "柜门：示例胡桃", ox2 + 5400, 3600)
    for j, v in enumerate(("俯视图", "立面图", "结构图", "剖面图")):
        add_text(msp, v, ox2 + 700 + j * 900, 2000, h=90.0)

    write_pages(d, boxes)
    _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")

    def _run_pa():
        old_argv = sys.argv
        try:
            sys.argv = ["page_analysis.py", os.path.join(d, "facts.json"), d, "img"]
            with contextlib.redirect_stdout(io.StringIO()):
                pa.main()
        finally:
            sys.argv = old_argv

    _run_pa()

    cabs = {c["name"]: c for c in (json.load(open(os.path.join(d, "cabinets.json"), encoding="utf-8")).get("cabinets") or [])}
    units = {u["name"]: u for u in (json.load(open(os.path.join(d, "view-integrity.json"), encoding="utf-8")).get("units") or [])}
    pa_pages = {p["idx"]: p for p in json.load(open(os.path.join(d, "pages_analysis.json"), encoding="utf-8"))}

    # 柜 1：主卧衣柜（exempt_views=["剖面图"] 生效）
    c_w = cabs.get("主卧衣柜") or {}
    u_w = units.get("主卧衣柜") or {}
    check(c_w.get("complete") is True and (c_w.get("missing") or []) == []
          and "剖面图" not in (c_w.get("required") or [])
          and c_w.get("exempt_views") == ["剖面图"]
          and c_w.get("override_ids") == ["OVR-R6-WARDROBE"],
          "OV-6 主卧衣柜命中 exempt_views=['剖面图'] 后 complete=True 且 missing=[]",
          "c_w=%r" % ({k: c_w.get(k) for k in ("required", "missing", "complete", "exempt_views", "override_ids")},))
    check(c_w.get("raw_complete") is False and c_w.get("raw_missing") == ["剖面图"]
          and "剖面图" in (c_w.get("raw_required") or [])
          and u_w.get("raw_missing") == ["剖面图"] and u_w.get("overridden") is True,
          "OV-6 主卧衣柜在 cabinets.json 与 view-integrity.json 保留 raw_required / raw_missing / raw_complete 双轨",
          "c_w_raw=%r u_w_raw=%r" % (c_w.get("raw_missing"), u_w.get("raw_missing")))

    # 柜 2：客厅展示架（force_no_door_keywords + section_substitutes_side=True 同时生效）
    c_s = cabs.get("客厅展示架") or {}
    p2 = pa_pages.get(2) or {}
    check(c_s.get("has_door") is False and c_s.get("side_ok") is True
          and c_s.get("side_source") == "剖视图" and p2.get("side_ok") is True
          and c_s.get("complete") is True and (c_s.get("missing") or []) == [],
          "OV-6 客厅展示架命中 force_no_door_keywords + section_substitutes_side 后无门且剖面代侧视，complete=True",
          "c_s=%r p2_side=%r" % ({k: c_s.get(k) for k in ("has_door", "side_ok", "side_source", "missing", "complete")},
                                 p2.get("side_ok")))
    check(c_s.get("raw_complete") is False
          and {"侧视图", "结构图"}.issubset(set(c_s.get("raw_missing") or []))
          and c_s.get("override_ids") == ["OVR-R6-SHELF"],
          "OV-6 客厅展示架保留 raw_complete=False 与 raw_missing 双轨记录",
          "raw_missing=%r override_ids=%r" % (c_s.get("raw_missing"), c_s.get("override_ids")))

    # 柜 3：书房书柜（未命中任何规则，按主标准判缺侧视图）
    c_b = cabs.get("书房书柜") or {}
    p3 = pa_pages.get(3) or {}
    check(c_b.get("complete") is False and c_b.get("missing") == ["侧视图"]
          and c_b.get("side_ok") is False and p3.get("side_ok") is False
          and not c_b.get("override_ids") and not c_b.get("overridden"),
          "OV-6 未命中 cabinet_keywords 的书房书柜严格按主标准判缺侧视图、无覆盖痕迹",
          "c_b=%r" % ({k: c_b.get(k) for k in ("missing", "complete", "side_ok", "override_ids", "overridden")},))

    # 回写 facts.json & facts_summary.json 并验证连续两次执行幂等
    f1 = json.load(open(os.path.join(d, "facts.json"), encoding="utf-8"))
    s1 = json.load(open(os.path.join(d, "facts_summary.json"), encoding="utf-8"))
    eff_f1 = {o["id"]: o.get("applied_effects") or [] for o in (f1.get("active_overrides") or [])}
    eff_s1 = {o["id"]: o.get("applied_effects") or [] for o in (s1.get("active_overrides") or [])}
    check(len(eff_f1.get("OVR-R6-WARDROBE") or []) == 1
          and len(eff_f1.get("OVR-R6-SHELF") or []) == 2
          and eff_f1 == eff_s1,
          "OV-6 page_analysis 将 R6 applied_effects 同步回写至 facts.json 与 facts_summary.json",
          "eff_f1=%r" % (eff_f1,))

    _run_pa()
    f2 = json.load(open(os.path.join(d, "facts.json"), encoding="utf-8"))
    s2 = json.load(open(os.path.join(d, "facts_summary.json"), encoding="utf-8"))
    eff_f2 = {o["id"]: o.get("applied_effects") or [] for o in (f2.get("active_overrides") or [])}
    eff_s2 = {o["id"]: o.get("applied_effects") or [] for o in (s2.get("active_overrides") or [])}
    check(eff_f2 == eff_f1 and eff_s2 == eff_s1,
          "OV-6 连续两次执行 page_analysis 后 applied_effects 保持幂等、不重复堆叠",
          "first=%r second=%r" % (eff_f1, eff_f2))


# --------------------------------------------------------------------------
# 用例 27（OV-7）：validate_report.py policy_overrides 契约校验
# --------------------------------------------------------------------------
@case
def test_ov_7_validate_report_policy_overrides():
    """OV-7 validate_report 校验 policy_overrides[] 必填字段、与视觉 overrides[] 共存、遗漏告警与 --strict 升级阻断。"""
    d = workdir("ov7-val")
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    # 准备一张真实存在的占位依据图给视觉复核 overrides[]
    ev_img = os.path.join(d, "img", "page1.svg")
    with open(ev_img, "w", encoding="utf-8") as fh:
        fh.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"/>')

    # facts.json 声明 1 条已实际生效的覆盖规则 + 1 条未实际生效（applied_effects=[]）的规则
    _write_json(os.path.join(d, "facts.json"), {
        "active_overrides": [
            {
                "id": "OVR-VAL-001",
                "title": "示例特批",
                "applied_effects": [{"clause": "R10", "detail": "放行特批标注图层 DIM-特批层"}],
            },
            {
                "id": "OVR-VAL-UNUSED",
                "title": "命中但未改动任何结果",
                "applied_effects": [],
            },
        ],
    })

    valid_po = {
        "id": "OVR-VAL-001",
        "title": "示例特批",
        "clauses": ["R10"],
        "impact": "放行特批标注图层 DIM-特批层",
        "reason": "示例项目特批放宽测试说明",
        "approver": "审批人-测试",
        "expires_at": "2026-06-01",
    }
    report_path = os.path.join(d, "report.json")

    # 1. 合法 policy_overrides[] + 视觉复核 overrides[] 共存通过
    rep_ok = _report(
        score=88, verdict="合格", action="进拆单",
        issues=[{"sev": "一般", "clause": "E2", "where": "第1页", "problem": "p", "fix": "f",
                 "bbox": [100, 100, 200, 200]}],
    )
    rep_ok["policy_overrides"] = [valid_po]
    rep_ok["overrides"] = [{
        "clause": "E2",
        "from": "机检判打印样式配置待核",
        "to": "视觉复核确认为一般提示",
        "reason": "查看分页矢量图确认可读",
        "page": 1,
        "image": "img/page1.svg",
    }]
    _write_json(report_path, rep_ok)
    errs, warns = validate_report.validate(d, strict=True)
    check(errs == [] and warns == [],
          "OV-7 合法 policy_overrides[] 与视觉复核 overrides[] 共存，strict 校验零错误零告警",
          "errs=%r warns=%r" % (errs, warns))

    # 2. 缺少必填字段 / 非法日期均报错
    for bad_key, mut, desc in (
        ("id", lambda o: o.pop("id"), "缺 id"),
        ("clauses", lambda o: o.pop("clauses"), "缺 clauses"),
        ("impact", lambda o: o.pop("impact"), "缺 impact"),
        ("reason", lambda o: o.pop("reason"), "缺 reason"),
        ("approver", lambda o: o.pop("approver"), "缺 approver"),
        ("expires_at", lambda o: o.__setitem__("expires_at", "2026/06/01"), "expires_at 非 YYYY-MM-DD"),
    ):
        po_bad = dict(valid_po)
        mut(po_bad)
        rep_bad = _report()
        rep_bad["policy_overrides"] = [po_bad]
        _write_json(report_path, rep_bad)
        e_b, _ = validate_report.validate(d)
        check(any(bad_key in x for x in e_b),
              "OV-7 policy_overrides[] %s 被 validate_report 拦下" % desc,
              "errs=%r" % (e_b,))

    # 3. 遗漏 facts.json 中已生效的 OVR-VAL-001：普通模式 warning，strict 模式升级 error + CLI 非 0
    rep_miss = _report()
    rep_miss["policy_overrides"] = []
    _write_json(report_path, rep_miss)

    e_norm, w_norm = validate_report.validate(d, strict=False)
    check(e_norm == [] and any("OVR-VAL-001" in w for w in w_norm)
          and not any("OVR-VAL-UNUSED" in w for w in w_norm),
          "OV-7 遗漏已生效规则普通模式出 warning（未实际生效规则不误报）",
          "errs=%r warns=%r" % (e_norm, w_norm))

    e_strict, w_strict = validate_report.validate(d, strict=True)
    check(any("OVR-VAL-001" in e for e in e_strict) and not any("OVR-VAL-001" in w for w in w_strict),
          "OV-7 遗漏已生效规则在 strict=True 时升级为 error 阻断",
          "errs=%r warns=%r" % (e_strict, w_strict))

    val_py = os.path.join(ROOT, "tools", "validate_report.py")
    cp = subprocess.run(
        [sys.executable, val_py, d, "--strict"],
        capture_output=True, text=True, check=False,
    )
    check(cp.returncode != 0 and "OVR-VAL-001" in (cp.stdout + cp.stderr),
          "OV-7 CLI validate_report.py --strict 遗漏已生效规则返回非 0 退出码",
          "rc=%r out=%r" % (cp.returncode, (cp.stdout + cp.stderr)[:300]))


# --------------------------------------------------------------------------
# 用例 28（OV-8）：build_html.py 特批展示与过期提示条
# --------------------------------------------------------------------------
@case
def test_ov_8_build_html_policy_overrides_and_expired():
    """OV-8 build_html 单文件渲染：琥珀色特批徽标+独立表格+视觉复核独立小节+过期提示条正反对照。"""
    d = workdir("ov8-html")
    img_dir = os.path.join(d, "img")
    os.makedirs(img_dir, exist_ok=True)
    svg_stub = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<path d="M10 10 L90 90" stroke="#ffffff" stroke-width="1"/></svg>'
    )
    for fn in ("page1.svg", "page1_night.svg", "page1_blue.svg"):
        with open(os.path.join(img_dir, fn), "w", encoding="utf-8") as fh:
            fh.write(svg_stub)

    _write_json(os.path.join(d, "pages_analysis.json"), [{
        "idx": 1,
        "title": "主卧衣柜",
        "cabinet": "主卧衣柜",
        "cabinet_pages": [1],
        "cabinet_missing": [],
        "cabinet_has_door": True,
        "cabinet_kind": "cabinet",
        "views": ["俯视图", "立面图", "侧视图", "结构图", "剖视图"],
        "img": "img/page1.svg",
        "variants": {
            "day": "img/page1.svg",
            "night": "img/page1_night.svg",
            "blue": "img/page1_blue.svg",
        },
        "phones": [],
        "phones_allowed": [],
        "small_count": 0,
        "small_heights": [],
    }])

    rep = _report(
        score=88, verdict="合格", action="进拆单",
        issues=[{"sev": "一般", "clause": "E1", "where": "第1页",
                 "problem": "示例正文小字说明", "fix": "调大字高"}],
    )
    rep["meta"].update({"file": "示例楼盘A_客户甲.dxf", "pages": 1, "format": "AC1024",
                        "entities": 10, "layers": 3, "dims": 2, "date": "2026-03-15",
                        "source": "深化图纸输出标准（一～九）"})
    rep["line"] = "示例合格图纸，含 1 项特批口径覆盖与 1 项视觉复核差异"
    rep["redlines_hit"] = 0
    rep["policy_overrides"] = [{
        "id": "OVR-HTML-001",
        "title": "示例楼盘A字高特批",
        "clauses": ["E1", "R10"],
        "impact": "字高下限放宽至 50，放行 DIM-特批层",
        "reason": "示例项目历史模板过渡放宽",
        "approver": "审批人-测试",
        "expires_at": "2026-06-01",
    }]
    rep["overrides"] = [{
        "clause": "E1",
        "from": "机检判一般小字",
        "to": "复核确认清晰可读",
        "reason": "放大查看矢量图无辨识障碍",
        "page": 1,
        "image": "img/page1.svg",
    }]
    report_path = _write_json(os.path.join(d, "report.json"), rep)

    # 场景 1：facts.json 含 expired 且 scope_matched_if_active=True 的规则 + 一条 False 的对照规则
    _write_json(os.path.join(d, "facts.json"), {
        "scope": {"frame_pages": 1},
        "override_diagnostics": [
            {
                "id": "OVR-EXP-HIT",
                "title": "已过期命中规则",
                "approver": "审批人-甲",
                "expires_at": "2026-02-01",
                "status": "expired",
                "scope_matched_if_active": True,
            },
            {
                "id": "OVR-EXP-MISS",
                "title": "已过期未命中规则",
                "approver": "审批人-乙",
                "expires_at": "2026-02-01",
                "status": "expired",
                "scope_matched_if_active": False,
            },
        ],
    })

    build_py = os.path.join(ROOT, "tools", "build_html.py")
    html_hit = os.path.join(d, "report_hit.html")
    cp1 = subprocess.run(
        [sys.executable, build_py, d, report_path, html_hit, "--single"],
        capture_output=True, text=True, check=False,
    )
    check(cp1.returncode == 0 and os.path.isfile(html_hit),
          "OV-8 build_html --single 生成单文件 HTML 成功",
          "rc=%r err=%r" % (cp1.returncode, cp1.stderr[:300]))
    if cp1.returncode == 0 and os.path.isfile(html_hit):
        src1 = open(html_hit, encoding="utf-8").read()
        check('<span class="policy-badge">特批口径生效（1 项）</span>' in src1,
              "OV-8 HTML 渲染琥珀色特批口径生效徽标", "badge missing")
        check("局部口径覆盖（特批放宽）说明" in src1
              and '<div class="policy-wrap">' in src1
              and "OVR-HTML-001" in src1 and "E1、R10" in src1 and "审批人-测试" in src1,
              "OV-8 HTML 渲染独立「局部口径覆盖」表格并带出规则 ID/条款/审批人",
              "policy table check failed")
        check("机检 vs 复核差异" in src1 and '<div class="ovr-wrap">' in src1
              and "放大查看矢量图无辨识障碍" in src1,
              "OV-8 HTML 同时独立渲染「机检 vs 复核差异」视觉复核小节，互不混淆",
              "visual override section check failed")
        check('<div class="exp-banner">' in src1
              and "OVR-EXP-HIT" in src1 and "已过期命中规则" in src1
              and "OVR-EXP-MISS" not in src1,
              "OV-8 HTML 文末渲染过期提示条，且仅展示 scope_matched_if_active=True 的规则",
              "expired banner check failed")

    # 场景 2：对照 —— facts.json 仅有 scope_matched_if_active=False 的过期规则 → 不渲染过期提示条
    _write_json(os.path.join(d, "facts.json"), {
        "scope": {"frame_pages": 1},
        "override_diagnostics": [
            {
                "id": "OVR-EXP-MISS-ONLY",
                "title": "仅未命中过期规则",
                "approver": "审批人-乙",
                "expires_at": "2026-02-01",
                "status": "expired",
                "scope_matched_if_active": False,
            },
        ],
    })
    html_miss = os.path.join(d, "report_miss.html")
    cp2 = subprocess.run(
        [sys.executable, build_py, d, report_path, html_miss, "--single"],
        capture_output=True, text=True, check=False,
    )
    check(cp2.returncode == 0 and os.path.isfile(html_miss),
          "OV-8 对照场景 build_html --single 生成成功",
          "rc=%r err=%r" % (cp2.returncode, cp2.stderr[:300]))
    if cp2.returncode == 0 and os.path.isfile(html_miss):
        src2 = open(html_miss, encoding="utf-8").read()
        check('<div class="exp-banner">' not in src2 and "OVR-EXP-MISS-ONLY" not in src2,
              "OV-8 对照：仅存在 scope_matched_if_active=False 过期规则时不误渲染过期提示条",
              "exp-banner unexpectedly rendered")


# --------------------------------------------------------------------------
# 用例 29：v2.4.0 — lite & full 包打包守门
# --------------------------------------------------------------------------
@case
def test_package_skill_lite_and_full():
    """v2.4.0 打包守门：lite 包仅保留 vendor/vendor.json 并保留文档/模板/子目录 README，排除大二进制与噪声；full 包收录转换器目录。"""
    import package_skill

    # 1. 真实仓库 collect(with_vendor=False)
    lite_rels = {rel.replace("\\", "/") for _, rel in package_skill.collect(with_vendor=False)}
    must_keep = {
        "SKILL.md",
        "vendor/vendor.json",
        "docs/USER_GUIDE.md",
        "docs/FEEDBACK_TEMPLATE.md",
        "standards/overrides/_template.json",
    }
    check(must_keep.issubset(lite_rels),
          "PKG-1 lite 包包含 SKILL.md、vendor/vendor.json、用户指南、反馈模板与覆盖模板",
          "missing=%r" % sorted(must_keep - lite_rels))

    subdir_readmes = {
        "standards/README.md",
        "tools/README.md",
        "output/README.md",
        "samples/README.md",
    }
    check(subdir_readmes.issubset(lite_rels),
          "PKG-1 lite 包保留各子目录 README.md（standards/tools/output/samples）",
          "missing=%r" % sorted(subdir_readmes - lite_rels))

    lite_bad_vendor = sorted(
        r for r in lite_rels
        if r.startswith("vendor/cadcraft/") or r.startswith("vendor/odacvt/")
    )
    check(not lite_bad_vendor,
          "PKG-1 lite 包排除 vendor/cadcraft/* 与 vendor/odacvt/*",
          "unexpected=%r" % (lite_bad_vendor[:5],))

    lite_noise = sorted(
        r for r in lite_rels
        if r.startswith(".git/") or r.startswith("release/") or r in (".gitignore", "README.md")
    )
    check(not lite_noise,
          "PKG-1 lite 包排除 .git/*、release/*、.gitignore 与根目录 README.md",
          "unexpected=%r" % (lite_noise[:5],))

    lite_vendor_set = {r for r in lite_rels if r.startswith("vendor/")}
    check(lite_vendor_set == {"vendor/vendor.json"},
          "PKG-1 lite 包 vendor/ 目录下有且仅有 vendor/vendor.json",
          "vendor_set=%r" % (sorted(lite_vendor_set),))

    # 2. 真实仓库 collect(with_vendor=True)
    full_rels = {rel.replace("\\", "/") for _, rel in package_skill.collect(with_vendor=True)}
    full_noise = sorted(
        r for r in full_rels
        if r.startswith(".git/") or r.startswith("release/") or r in (".gitignore", "README.md")
    )
    check(not full_noise,
          "PKG-2 full 包仍排除 .git/*、release/*、.gitignore 与根目录 README.md",
          "unexpected=%r" % (full_noise[:5],))

    has_local_cc = os.path.isdir(os.path.join(ROOT, "vendor", "cadcraft")) and any(
        os.path.isfile(os.path.join(dp, fn))
        for dp, _, fns in os.walk(os.path.join(ROOT, "vendor", "cadcraft"))
        for fn in fns
    )
    has_local_oda = os.path.isdir(os.path.join(ROOT, "vendor", "odacvt")) and any(
        os.path.isfile(os.path.join(dp, fn))
        for dp, _, fns in os.walk(os.path.join(ROOT, "vendor", "odacvt"))
        for fn in fns
    )
    full_cc_ok = (not has_local_cc) or any(r.startswith("vendor/cadcraft/") for r in full_rels)
    full_oda_ok = (not has_local_oda) or any(r.startswith("vendor/odacvt/") for r in full_rels)
    check("vendor/vendor.json" in full_rels and full_cc_ok and full_oda_ok,
          "PKG-2 full 包收录 vendor/vendor.json 及本地内置转换器目录（cadcraft/odacvt）",
          "has_cc=%r has_oda=%r cc_in=%r oda_in=%r" % (
              has_local_cc, has_local_oda,
              any(r.startswith("vendor/cadcraft/") for r in full_rels),
              any(r.startswith("vendor/odacvt/") for r in full_rels),
          ))

    # 3. 合成临时目录验证（不依赖宿主机是否已放转换器二进制，确定性覆盖 lite/full 差异）
    synth = workdir("pkg-synth")
    synth_files = [
        "SKILL.md",
        "README.md",
        ".gitignore",
        ".git/HEAD",
        "release/dwg-audit-test.zip",
        "docs/USER_GUIDE.md",
        "docs/FEEDBACK_TEMPLATE.md",
        "standards/overrides/_template.json",
        "standards/README.md",
        "tools/README.md",
        "output/README.md",
        "samples/README.md",
        "vendor/vendor.json",
        "vendor/extra.bin",
        "vendor/cadcraft/cadcraft-cli.exe",
        "vendor/odacvt/ODAFileConverter.exe",
    ]
    for rel in synth_files:
        fp = os.path.join(synth, *rel.split("/"))
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write("placeholder")

    old_root = package_skill.ROOT
    try:
        package_skill.ROOT = synth
        s_lite = {rel.replace("\\", "/") for _, rel in package_skill.collect(with_vendor=False)}
        s_full = {rel.replace("\\", "/") for _, rel in package_skill.collect(with_vendor=True)}
    finally:
        package_skill.ROOT = old_root

    s_lite_vendor = {r for r in s_lite if r.startswith("vendor/")}
    check(s_lite_vendor == {"vendor/vendor.json"}
          and "vendor/extra.bin" not in s_lite
          and "README.md" not in s_lite and ".gitignore" not in s_lite
          and not any(r.startswith((".git/", "release/")) for r in s_lite)
          and subdir_readmes.issubset(s_lite),
          "PKG-3 合成仓库 lite 包严格只保留 vendor/vendor.json 与子目录 README，剔除多余文件与排除项",
          "s_lite=%r" % (sorted(s_lite),))
    check({"vendor/vendor.json", "vendor/cadcraft/cadcraft-cli.exe", "vendor/odacvt/ODAFileConverter.exe"}.issubset(s_full)
          and "README.md" not in s_full and ".gitignore" not in s_full
          and not any(r.startswith((".git/", "release/")) for r in s_full),
          "PKG-3 合成仓库 full 包收录 vendor/vendor.json、cadcraft 与 odacvt，仍排除噪声文件",
          "s_full=%r" % (sorted(s_full),))


# --------------------------------------------------------------------------
# 用例 30：v2.4.0 — check_env 启动前环境检查与一键安装提示
# --------------------------------------------------------------------------
@case
def test_check_env_preflight_and_install():
    """v2.4.0 环境体检与一键安装守门：纯函数注入与临时目录隔离，不触发真实 pip install。"""
    from unittest import mock
    import check_env
    import visual_verify

    def _run_main(argv, **kw):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = check_env.main(argv, **kw)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    runner_calls = []

    def _spy_runner(cmd):
        runner_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    # 1. 缺核心依赖（mock 缺 ezdxf、PIL）
    def _imp_missing_core(name):
        if name in ("ezdxf", "PIL"):
            raise ModuleNotFoundError("mock missing %s" % name)
        return "1.0.0"

    res_miss = check_env.check_deps(
        importer=_imp_missing_core,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        include_converters=False,
    )
    core_by_imp = {item["import_name"]: item for item in res_miss.get("core") or []}
    check(res_miss.get("ok") is False
          and "ezdxf" in (res_miss.get("missing_core") or [])
          and "Pillow" in (res_miss.get("missing_core") or [])
          and core_by_imp.get("ezdxf", {}).get("installed") is False
          and core_by_imp.get("PIL", {}).get("installed") is False
          and core_by_imp.get("olefile", {}).get("installed") is True,
          "ENV-1 缺核心依赖时 check_deps 返回 ok=False 且 missing_core 准确标出 ezdxf/Pillow(PIL)",
          "res=%r" % ({k: res_miss.get(k) for k in ("ok", "missing_core")},))

    runner_calls.clear()
    rc_chk, out_chk, _ = _run_main(
        ["--check"],
        importer=_imp_missing_core,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    check(rc_chk == 1
          and "ezdxf" in out_chk and "Pillow" in out_chk and "PIL" in out_chk
          and "check_env.py\" --install" in out_chk
          and "pip install -r " in out_chk
          and runner_calls == [],
          "ENV-1 main(['--check']) 缺核心依赖返回退出码 1、输出缺失包与两种安装命令且不调用 runner",
          "rc=%r calls=%r out=%r" % (rc_chk, runner_calls, out_chk[:300]))

    runner_calls.clear()
    rc_js, out_js, _ = _run_main(
        ["--json"],
        importer=_imp_missing_core,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    data_js = json.loads(out_js) if out_js.strip() else {}
    check(rc_js == 1
          and data_js.get("ok") is False
          and data_js.get("missing_core") == ["ezdxf", "Pillow"]
          and "check_env.py" in (data_js.get("install_cmd") or "")
          and "--install" in (data_js.get("install_cmd") or "")
          and "pip install -r" in (data_js.get("install_pip_cmd") or "")
          and runner_calls == [],
          "ENV-1 main(['--json']) 缺核心依赖返回退出码 1、JSON 含缺失包与两种安装命令且不调用 runner",
          "rc=%r calls=%r data=%r" % (rc_js, runner_calls, {
              k: data_js.get(k) for k in ("ok", "missing_core", "install_cmd", "install_pip_cmd")
          }))

    # 2. 仅缺可选依赖 matplotlib
    def _imp_missing_mpl(name):
        return None if name == "matplotlib" else "2.0.0"

    res_opt = check_env.check_deps(
        importer=_imp_missing_mpl,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        include_converters=False,
    )
    runner_calls.clear()
    rc_opt, out_opt, _ = _run_main(
        ["--check"],
        importer=_imp_missing_mpl,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    rc_opt_js, out_opt_js, _ = _run_main(
        ["--json"],
        importer=_imp_missing_mpl,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    data_opt_js = json.loads(out_opt_js) if out_opt_js.strip() else {}
    check(res_opt.get("ok") is True
          and res_opt.get("missing_core") == []
          and res_opt.get("missing_optional") == ["matplotlib"]
          and rc_opt == 0 and "--with-visual" in out_opt and "matplotlib" in out_opt
          and rc_opt_js == 0 and data_opt_js.get("ok") is True
          and "--with-visual" in (data_opt_js.get("install_visual_cmd") or "")
          and runner_calls == [],
          "ENV-2 仅缺可选 matplotlib 时 ok=True、退出码 0、输出含 --with-visual 提示且不调用 runner",
          "rc=(%r,%r) out=%r" % (rc_opt, rc_opt_js, out_opt[-220:]))

    # 3. Python 版本过低（mock version_info=(3, 9, 0)）
    def _imp_all_ok(name):
        return "3.0.0"

    res_py = check_env.check_deps(
        importer=_imp_all_ok,
        version_info=(3, 9, 0),
        skill_root=ROOT,
        include_converters=False,
    )
    runner_calls.clear()
    rc_py_chk, out_py_chk, _ = _run_main(
        ["--check"],
        importer=_imp_all_ok,
        version_info=(3, 9, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    rc_py_js, out_py_js, _ = _run_main(
        ["--json"],
        importer=_imp_all_ok,
        version_info=(3, 9, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    data_py_js = json.loads(out_py_js) if out_py_js.strip() else {}
    check(res_py.get("ok") is False
          and (res_py.get("python") or {}).get("ok") is False
          and (res_py.get("python") or {}).get("version") == "3.9.0"
          and rc_py_chk == 1 and "3.9.0" in out_py_chk
          and rc_py_js == 1 and data_py_js.get("ok") is False
          and runner_calls == [],
          "ENV-3 Python 3.9.0 低于要求时 ok=False、--check/--json 退出码均为 1",
          "py=%r rc=(%r,%r)" % (res_py.get("python"), rc_py_chk, rc_py_js))

    # 4. 纯 lite 临时目录（仅 vendor/vendor.json，隔离环境变量、缓存目录与本机 ODA 路径）
    lite_dir = workdir("check-env-lite")
    empty_cache = os.path.join(lite_dir, "_empty_cache")
    os.makedirs(empty_cache, exist_ok=True)
    _write_json(os.path.join(lite_dir, "vendor", "vendor.json"), {
        "version": 1,
        "cache_dir": empty_cache,
        "files": [{
            "path": "cadcraft/cadcraft-cli.exe",
            "urls": ["https://example.invalid/dwg-audit/cadcraft-cli.exe"],
        }],
    })

    saved_env = {k: os.environ.get(k) for k in ("CADCRAFT_CLI", "ODA_CONVERTER")}
    _orig_isfile = os.path.isfile
    lite_norm = os.path.normcase(os.path.abspath(lite_dir))

    def _isolated_isfile(p):
        p_norm = os.path.normcase(os.path.abspath(str(p)))
        if "odafileconverter" in p_norm and not p_norm.startswith(lite_norm):
            return False
        return _orig_isfile(p)

    try:
        for k in saved_env:
            os.environ.pop(k, None)
        with mock.patch.object(check_env, "DEFAULT_VENDOR_CACHE", empty_cache), \
             mock.patch.object(check_env.shutil, "which", return_value=None), \
             mock.patch.object(check_env.glob, "glob", return_value=[]), \
             mock.patch("os.path.isfile", side_effect=_isolated_isfile):
            res_lite = check_env.check_deps(
                importer=_imp_all_ok,
                version_info=(3, 13, 0),
                skill_root=lite_dir,
                include_converters=True,
            )
            rep_lite = check_env.format_report(res_lite, skill_root=lite_dir)
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    cc_info = (res_lite.get("converters") or {}).get("cadcraft") or {}
    oda_info = (res_lite.get("converters") or {}).get("oda") or {}
    check(cc_info.get("available") is False
          and cc_info.get("manifest_exists") is True
          and cc_info.get("manifest_has_cadcraft") is True
          and cc_info.get("autofetch_ready") is True
          and "[AUTO] cadcraft" in rep_lite,
          "ENV-4 纯 lite 临时目录隔离后 cadcraft 报 autofetch_ready=True 且报告标 [AUTO]",
          "cc=%r" % (cc_info,))
    oda_note = oda_info.get("note") or ""
    check(oda_info.get("available") is False
          and "lite" in oda_note and "天正" in oda_note
          and "ODA" in oda_note and "完整包" in oda_note
          and "[WARN] ODA" in rep_lite,
          "ENV-4 纯 lite 临时目录 ODA 缺失提示明确说明跑天正图需本机 ODA 或完整包",
          "oda=%r" % (oda_info,))

    # 5. mock runner 校验一键安装参数（含 requirements.txt 与无 requirements.txt 回退分支）
    req_path = os.path.join(ROOT, "requirements.txt")
    runner_calls.clear()
    rc_inst_core = check_env.install_deps(with_visual=False, skill_root=ROOT, runner=_spy_runner)
    cmd_core = runner_calls[0] if runner_calls else []
    check(rc_inst_core == 0 and len(runner_calls) == 1
          and cmd_core[:4] == [sys.executable, "-m", "pip", "install"]
          and "-r" in cmd_core and req_path in cmd_core
          and "matplotlib" not in cmd_core,
          "ENV-5 install_deps(with_visual=False, 有 requirements.txt) 传 -r requirements.txt 且不含 matplotlib",
          "rc=%r cmd=%r" % (rc_inst_core, cmd_core))

    runner_calls.clear()
    rc_inst_vis = check_env.install_deps(with_visual=True, skill_root=ROOT, runner=_spy_runner)
    cmd_vis = runner_calls[0] if runner_calls else []
    check(rc_inst_vis == 0 and len(runner_calls) == 1
          and "-r" in cmd_vis and req_path in cmd_vis
          and "matplotlib" in cmd_vis,
          "ENV-5 install_deps(with_visual=True, 有 requirements.txt) 额外追加 matplotlib",
          "rc=%r cmd=%r" % (rc_inst_vis, cmd_vis))

    runner_calls.clear()
    rc_fb_core = check_env.install_deps(with_visual=False, skill_root=lite_dir, runner=_spy_runner)
    cmd_fb_core = runner_calls[0] if runner_calls else []
    check(rc_fb_core == 0 and len(runner_calls) == 1
          and {"ezdxf", "olefile", "Pillow"}.issubset(set(cmd_fb_core))
          and "matplotlib" not in cmd_fb_core,
          "ENV-5 install_deps(with_visual=False, 无 requirements.txt) 回退核心包列表且不含 matplotlib",
          "rc=%r cmd=%r" % (rc_fb_core, cmd_fb_core))

    runner_calls.clear()
    rc_fb_vis = check_env.install_deps(with_visual=True, skill_root=lite_dir, runner=_spy_runner)
    cmd_fb_vis = runner_calls[0] if runner_calls else []
    check(rc_fb_vis == 0 and len(runner_calls) == 1
          and {"ezdxf", "olefile", "Pillow", "matplotlib"}.issubset(set(cmd_fb_vis)),
          "ENV-5 install_deps(with_visual=True, 无 requirements.txt) 回退核心包并包含 matplotlib",
          "rc=%r cmd=%r" % (rc_fb_vis, cmd_fb_vis))

    runner_calls.clear()
    rc_cli_inst, _, _ = _run_main(
        ["--install", "--with-visual"],
        importer=_imp_all_ok,
        version_info=(3, 13, 0),
        skill_root=ROOT,
        runner=_spy_runner,
    )
    check(rc_cli_inst == 0 and len(runner_calls) == 1 and "matplotlib" in runner_calls[0],
          "ENV-5 main(['--install', '--with-visual']) 仅经由 runner 触发安装命令并含 matplotlib",
          "rc=%r calls=%r" % (rc_cli_inst, runner_calls))

    # 6. 缺包友好 SystemExit 拦截
    core_exit_msg = None
    try:
        check_env.ensure_core_deps(
            importer=_imp_missing_core,
            version_info=(3, 13, 0),
            skill_root=ROOT,
        )
    except SystemExit as ex:
        core_exit_msg = str(ex)
    check(core_exit_msg is not None
          and "ezdxf" in core_exit_msg and "Pillow" in core_exit_msg
          and "check_env.py" in core_exit_msg and "--install" in core_exit_msg
          and "pip install -r" in core_exit_msg,
          "ENV-6 check_env.ensure_core_deps 缺核心依赖时抛友好 SystemExit 并含一键/手动安装提示",
          "msg=%r" % (core_exit_msg,))

    ok_pass = check_env.ensure_core_deps(
        importer=_imp_missing_mpl,
        version_info=(3, 13, 0),
        skill_root=ROOT,
    )
    check(isinstance(ok_pass, dict) and ok_pass.get("ok") is True,
          "ENV-6 check_env.ensure_core_deps 仅缺可选 matplotlib 时正常放行不拦截",
          "res=%r" % (ok_pass,))

    saved_mpl = {
        k: sys.modules[k]
        for k in list(sys.modules.keys())
        if k == "matplotlib" or k.startswith("matplotlib.")
    }
    mpl_exit_msg = None
    try:
        for k in saved_mpl:
            sys.modules.pop(k, None)
        sys.modules["matplotlib"] = None
        try:
            visual_verify._require_matplotlib()
        except SystemExit as ex:
            mpl_exit_msg = str(ex)
    finally:
        sys.modules.pop("matplotlib", None)
        sys.modules.update(saved_mpl)
    check(mpl_exit_msg is not None
          and "matplotlib" in mpl_exit_msg
          and "check_env.py" in mpl_exit_msg
          and "--install --with-visual" in mpl_exit_msg
          and "pip install matplotlib" in mpl_exit_msg,
          "ENV-6 visual_verify._require_matplotlib 缺 matplotlib 时抛友好 SystemExit 并含 --with-visual 提示",
          "msg=%r" % (mpl_exit_msg,))


# --------------------------------------------------------------------------
# 用例 31：v2.4.1 — R14 / E1 停用校验、E 组新权重与小字告警清理
# --------------------------------------------------------------------------
@case
def test_v241_r14_e1_deprecated_and_e_weights():
    """v2.4.1 R14/E1 停用校验：validate_report 拦 R14/E1 与旧权重、审 E2=1/E3=2/E4=2；audit/page_analysis/build_html 清理小字告警并排除作废页。"""
    import page_analysis as pa

    d = workdir("v241-r14-e1")
    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (PAGE_W + 1000, 0, 2 * PAGE_W + 1000, PAGE_H)])
    report_path = os.path.join(d, "report.json")

    # 1. validate_report：redlines[] 含 R14 或 E1 均被拦截
    rep_rl_r14 = _report(score=88, verdict="不合格", action="退回整改",
                         redlines=[{"id": "R14", "pages": "第1页", "evidence": "模板版本标记过旧"}])
    _write_json(report_path, rep_rl_r14)
    errs, _ = validate_report.validate(d)
    check(any("R14" in e for e in errs),
          "V241-1 validate_report 拦截 redlines[] 中的已停用 R14",
          "errs=%r" % (errs,))

    rep_rl_e1 = _report(score=88, verdict="不合格", action="退回整改",
                        redlines=[{"id": "E1", "pages": "第1页", "evidence": "字高小于60"}])
    _write_json(report_path, rep_rl_e1)
    errs, _ = validate_report.validate(d)
    check(any("E1" in e for e in errs),
          "V241-1 validate_report 拦截 redlines[] 中的已停用 E1",
          "errs=%r" % (errs,))

    # 2. validate_report：issues[] 含 R14 或 E1 均被拦截
    rep_is_r14 = _report(issues=[{"sev": "严重", "clause": "R14", "where": "第1页",
                                  "problem": "缺少版本标记", "fix": "补充模板版本"}])
    _write_json(report_path, rep_is_r14)
    errs, _ = validate_report.validate(d)
    check(any("R14" in e for e in errs),
          "V241-1 validate_report 拦截 issues[] 中的已停用 R14",
          "errs=%r" % (errs,))

    rep_is_e1 = _report(issues=[{"sev": "一般", "clause": "E1", "where": "第1页",
                                 "problem": "正文小字", "fix": "调大字高"}])
    _write_json(report_path, rep_is_e1)
    errs, _ = validate_report.validate(d)
    check(any("E1" in e for e in errs),
          "V241-1 validate_report 拦截 issues[] 中的已停用 E1",
          "errs=%r" % (errs,))

    # 3. validate_report：E 组子项 items 含 E1 被拦截；错权重被拦截；新权重 E2=1/E3=2/E4=2（满分 5）通过
    rep_e_old = _report(score=91, verdict="合格", action="进拆单")
    rep_e_old["scores"][4] = {
        "name": "E 输出与技术规范", "get": 5, "max": 5, "note": "",
        "items": [
            {"id": "E1", "get": 2, "max": 2},
            {"id": "E2", "get": 1, "max": 1},
            {"id": "E3", "get": 1, "max": 1},
            {"id": "E4", "get": 1, "max": 1},
        ],
    }
    _write_json(report_path, rep_e_old)
    errs, _ = validate_report.validate(d)
    check(any("E1" in e for e in errs),
          "V241-1 validate_report 拦截 E 组子项 items 中的已停用 E1",
          "errs=%r" % (errs,))

    rep_e_badw = _report(score=91, verdict="合格", action="进拆单")
    rep_e_badw["scores"][4] = {
        "name": "E 输出与技术规范", "get": 5, "max": 5, "note": "",
        "items": [
            {"id": "E2", "get": 2, "max": 2},
            {"id": "E3", "get": 1.5, "max": 1.5},
            {"id": "E4", "get": 1.5, "max": 1.5},
        ],
    }
    _write_json(report_path, rep_e_badw)
    errs, _ = validate_report.validate(d)
    check(any("E2" in e and "权重" in e for e in errs),
          "V241-1 validate_report 拦截 E 组子项不符合 v2.4.1 新权重的配置",
          "errs=%r" % (errs,))

    rep_e_ok = _report(score=91, verdict="合格", action="进拆单")
    rep_e_ok["scores"][4] = {
        "name": "E 输出与技术规范", "get": 5, "max": 5, "note": "",
        "items": [
            {"id": "E2", "get": 1, "max": 1},
            {"id": "E3", "get": 2, "max": 2},
            {"id": "E4", "get": 2, "max": 2},
        ],
    }
    _write_json(report_path, rep_e_ok)
    errs, _ = validate_report.validate(d)
    check(errs == [],
          "V241-1 validate_report 按 E2=1 / E3=2 / E4=2（满分 5）新权重通过校验",
          "errs=%r" % (errs,))

    # 4. audit + page_analysis + build_html：small_text_body 排除 void_pages 且带 small_text_deprecated=True，不再输出小字逐页告警
    d2 = workdir("v241-e1-e2e")
    doc = _new_frame_doc()
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    msp.add_blockref("泛微图框-2026新", (0, 0))      # 第 1 页：整页打叉作废页
    msp.add_blockref("泛微图框-2026新", (ox, 0))     # 第 2 页：正常页
    msp.add_line((100, 100), (PAGE_W - 100, PAGE_H - 100))
    msp.add_line((PAGE_W - 100, 100), (100, PAGE_H - 100))
    add_text(msp, "作废页小字应排除", 1200, 2000, h=40.0)

    _add_tb(msp, "客户姓名", "客户甲", ox + 5400, 3900)
    _add_tb(msp, "订单号", "ZD-100001", ox + 5400, 3700)
    _add_tb(msp, "图纸名称", "儿童房衣柜", ox + 5400, 3500)
    add_text(msp, "正常页小字诊断", ox + 1200, 2000, h=40.0)
    for j, vname in enumerate(("俯视图", "立面图", "左侧视图", "结构图", "剖面图")):
        add_text(msp, vname, ox + 600 + j * 800, 2600, h=90.0)

    write_pages(d2, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    svg_stub = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"/>'
    for idx in (1, 2):
        for suf in ("", "_night", "_blue"):
            with open(os.path.join(d2, "img", "page%d%s.svg" % (idx, suf)), "w", encoding="utf-8") as fh:
                fh.write(svg_stub)
    with contextlib.redirect_stdout(io.StringIO()):
        voids.run(doc, os.path.join(d2, "drawing.dxf"), d2)
    facts, summary = _analyze_ov(doc, d2, no_overrides=True, as_of="2026-12-14")

    small_body_texts = [x.get("t") for x in (facts.get("small_text_body") or [])]
    small_all_texts = [x.get("t") for x in (facts.get("small_text") or [])]
    check(facts.get("small_text_deprecated") is True
          and (summary.get("font") or {}).get("small_text_deprecated") is True
          and (summary.get("font") or {}).get("deprecated") is True,
          "V241-1 facts 与 facts_summary.font 均标记 small_text_deprecated=True",
          "facts_flag=%r font=%r" % (facts.get("small_text_deprecated"), summary.get("font")))
    check("作废页小字应排除" not in small_body_texts
          and "作废页小字应排除" not in small_all_texts
          and "正常页小字诊断" in small_body_texts,
          "V241-1 small_text_body 排除打叉作废页小字，仅保留正常页诊断样本",
          "body=%r all=%r" % (small_body_texts, small_all_texts))

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d2, "facts.json"), d2, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    pa_path = os.path.join(d2, "pages_analysis.json")
    with open(pa_path, encoding="utf-8") as fh:
        pa_pages = json.load(fh)
    check(bool(pa_pages) and all(
        p.get("small_text_deprecated") is True
        and p.get("small_count") == 0
        and p.get("small_body_count") == 0
        and p.get("small_samples") == []
        and p.get("small_heights") == []
        for p in pa_pages
    ), "V241-1 pages_analysis.json 全页标记 small_text_deprecated=True 且清零小字逐页告警",
       "pa_pages=%r" % ([{k: p.get(k) for k in ("idx", "small_text_deprecated", "small_count", "small_samples")}
                         for p in pa_pages],))

    # 即使注入历史非零 small_count，build_html 也不再渲染「字高<60」逐页告警 badge
    pa_with_legacy_small = [dict(p, small_count=3, small_heights=[40.0]) for p in pa_pages]
    _write_json(pa_path, pa_with_legacy_small)
    rep_html = _report(score=91, verdict="合格", action="进拆单")
    rep_html["scores"][4] = {
        "name": "E 输出与技术规范", "get": 5, "max": 5, "note": "",
        "items": [
            {"id": "E2", "name": "打印样式", "get": 1, "max": 1},
            {"id": "E3", "name": "文件格式", "get": 2, "max": 2},
            {"id": "E4", "name": "单页排版", "get": 2, "max": 2},
        ],
    }
    rep_html["meta"].update({"file": "示例楼盘A_客户甲.dxf", "pages": 2, "format": "AC1024",
                             "entities": 10, "layers": 3, "dims": 0, "date": "2026-12-14",
                             "source": "深化图纸输出标准（一～九）"})
    rep_html["line"] = "示例合格图纸"
    rep_html["redlines_hit"] = 0
    rep_html_path = _write_json(os.path.join(d2, "report.json"), rep_html)
    out_html = os.path.join(d2, "report.html")
    build_py = os.path.join(ROOT, "tools", "build_html.py")
    cp_html = subprocess.run(
        [sys.executable, build_py, d2, rep_html_path, out_html, "--single"],
        capture_output=True, text=True, check=False,
    )
    check(cp_html.returncode == 0 and os.path.isfile(out_html),
          "V241-1 build_html --single 生成报告成功",
          "rc=%r err=%r" % (cp_html.returncode, cp_html.stderr[:300]))
    if cp_html.returncode == 0 and os.path.isfile(out_html):
        with open(out_html, encoding="utf-8") as fh:
            html_src = fh.read()
        check("字高&lt;60" not in html_src and "字高<60" not in html_src,
              "V241-1 build_html 不再渲染逐页小字告警 badge（字高<60）",
              "unexpected small_text badge found in HTML")


# --------------------------------------------------------------------------
# 用例 32：v2.4.1 — overrides.py 平滑兼容已停用 R14 / E1
# --------------------------------------------------------------------------
@case
def test_v241_overrides_deprecated_compat():
    """v2.4.1 overrides.py 平滑兼容：混合规则记 deprecated_rule 且有效规则照常生效；纯 R14/E1 记 deprecated_only 不报错不阻断。"""
    d = workdir("v241-ov-dep")
    ov_dir = os.path.join(d, "overrides")
    os.makedirs(ov_dir, exist_ok=True)

    # 1. 混合规则文件 A：R9 + R14
    _write_json(os.path.join(ov_dir, "01_mix_r9_r14.json"), _ov_rule(
        "OVR-MIX-R9-R14",
        scope={"customer": ["客户甲"]},
        rules={
            "R9": {"allow_frame_blocks": ["图框-示例旧版"]},
            "R14": {"min_template_version": "2026.08.01", "allow_missing_version_marker": True},
        },
    ))
    # 2. 混合规则文件 B：R10 + E1
    _write_json(os.path.join(ov_dir, "02_mix_r10_e1.json"), _ov_rule(
        "OVR-MIX-R10-E1",
        scope={"customer": ["客户甲"]},
        rules={
            "R10": {"extra_allowed_dim_layers": ["DIM-混合特批层"]},
            "E1": {"min_text_height": 50},
        },
    ))
    # 3. 仅含 R14（原需 R9 联动，现平滑忽略）
    _write_json(os.path.join(ov_dir, "03_only_r14.json"), _ov_rule(
        "OVR-ONLY-R14",
        scope={"customer": ["客户甲"]},
        rules={"R14": {"allow_missing_version_marker": True}},
    ))
    # 4. 仅含 E1（原越界 min_text_height=39，现平滑忽略）
    _write_json(os.path.join(ov_dir, "04_only_e1.json"), _ov_rule(
        "OVR-ONLY-E1",
        scope={"customer": ["客户甲"]},
        rules={"E1": {"min_text_height": 39}},
    ))
    # 5. 仅含 R14 + E1
    _write_json(os.path.join(ov_dir, "05_only_both.json"), _ov_rule(
        "OVR-ONLY-BOTH",
        scope={"customer": ["客户甲"]},
        rules={
            "R14": {"min_template_version": "2026.08.01"},
            "E1": {"min_text_height": 48},
        },
    ))
    # 6. 同目录纯合法对照规则：R13
    _write_json(os.path.join(ov_dir, "06_pure_r13.json"), _ov_rule(
        "OVR-PURE-R13",
        scope={"customer": ["客户甲"]},
        rules={"R13": {"extra_order_patterns": [{"regex": r"^XM-\d{6}$", "label": "示例项目号"}]}},
    ))

    cands, diags = overrides.load_overrides(
        overrides_dir=ov_dir, as_of="2026-03-15", warn_stdout=False
    )
    cand_ids = {c["id"] for c in cands}
    by_file = {dg["file"]: dg for dg in diags}

    check(cand_ids == {"OVR-MIX-R9-R14", "OVR-MIX-R10-E1", "OVR-PURE-R13"},
          "V241-2 混合规则与纯合法规则正常加载进入 candidates，纯停用规则不进入 candidates",
          "cand_ids=%r" % (sorted(cand_ids),))
    check(not any(dg.get("status") == "invalid" or dg.get("level") == "error" for dg in diags),
          "V241-2 含已停用 R14/E1 的文件均不判 invalid/error",
          "diags=%r" % (diags,))

    dg_m1 = by_file.get("01_mix_r9_r14.json") or {}
    dg_m2 = by_file.get("02_mix_r10_e1.json") or {}
    check(dg_m1.get("status") == "deprecated_rule" and dg_m1.get("level") == "warning"
          and dg_m1.get("deprecated_rules") == ["R14"]
          and dg_m2.get("status") == "deprecated_rule" and dg_m2.get("level") == "warning"
          and dg_m2.get("deprecated_rules") == ["E1"],
          "V241-2 混合规则文件记录 status=deprecated_rule / level=warning 并准确列出停用键",
          "m1=%r m2=%r" % (dg_m1, dg_m2))

    dg_o1 = by_file.get("03_only_r14.json") or {}
    dg_o2 = by_file.get("04_only_e1.json") or {}
    dg_o3 = by_file.get("05_only_both.json") or {}
    check(dg_o1.get("status") == "deprecated_only" and dg_o1.get("deprecated_rules") == ["R14"]
          and dg_o2.get("status") == "deprecated_only" and dg_o2.get("deprecated_rules") == ["E1"]
          and dg_o3.get("status") == "deprecated_only" and dg_o3.get("deprecated_rules") == ["E1", "R14"],
          "V241-2 仅含 R14 / 仅含 E1 / 仅含 R14+E1 的文件记录 status=deprecated_only 告警忽略",
          "o1=%r o2=%r o3=%r" % (dg_o1, dg_o2, dg_o3))

    # 端到端验证：混合文件中的 R9/R10 与同目录 R13 照常生效，R14/E1 不执行且不阻断主流程
    doc = _new_frame_doc(block_name="图框-示例旧版", marker=None)
    msp = doc.modelspace()
    msp.add_blockref("图框-示例旧版", (0, 0))
    doc.layers.add("DIM-混合特批层")
    _add_tb(msp, "客户姓名", "客户甲", 5400, 3900)
    _add_tb(msp, "订单编号", "XM-100001", 5400, 3700)
    d_mix = msp.add_linear_dim(base=(900, 900), p1=(900, 1000), p2=(1500, 1000), angle=0,
                               dxfattribs={"layer": "DIM-混合特批层"})
    d_mix.render()
    add_text(msp, "字高52正文诊断", 1200, 2000, h=52.0)
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])

    facts, _ = _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")
    active = facts.get("active_overrides") or []
    active_ids = {o["id"] for o in active}
    eff_clauses = {e.get("clause") for o in active for e in (o.get("applied_effects") or [])}
    check(active_ids == {"OVR-MIX-R9-R14", "OVR-MIX-R10-E1", "OVR-PURE-R13"},
          "V241-2 端到端仅混合规则与纯合法规则进入 active_overrides，deprecated_only 规则不生效",
          "active_ids=%r" % (sorted(active_ids),))
    check((facts.get("template") or {}).get("frame_state") == "allowed"
          and "DIM-混合特批层" not in dict(facts.get("dim_layers_frame") or [])
          and (facts.get("order_no") or {}).get("ok") is True
          and {"R9", "R10", "R13"}.issubset(eff_clauses)
          and not ({"R14", "E1"} & eff_clauses)
          and facts.get("min_text_height") is None,
          "V241-2 混合文件中的 R9/R10 与同目录 R13 端到端生效，停用 R14/E1 不执行且不写 applied_effects",
          "clauses=%r tpl=%r order_no=%r" % (sorted(eff_clauses), facts.get("template"), facts.get("order_no")))


# --------------------------------------------------------------------------
# 用例 33：v2.4.1 — 右侧信息栏隔离与底部固定栏过滤
# --------------------------------------------------------------------------
@case
def test_v241_right_panel_isolation_and_bottom_filter():
    """v2.4.1 右侧信息栏隔离：底部五金不抢配日期、底部固定栏名不污染 door_evidence、右侧设计信息正文保留并被 R15/R16 采集。"""
    import page_analysis as pa

    d = workdir("v241-right-panel")
    doc = _new_frame_doc(block_name="泛微图框-2026新", marker=None)
    msp = doc.modelspace()
    msp.add_blockref("泛微图框-2026新", (0, 0))

    # 底部固定模板栏名（与右侧「日 期」同处 y=90 底边，其中「五金」位于 u≈0.788, v≈0.021）
    t_hw_bot = msp.add_text("五金", height=40.0, dxfattribs={"layer": "W-图框"})
    t_hw_bot.set_placement((4728, 90))
    t_bot_addr = msp.add_text("图纸名称+地址", height=40.0, dxfattribs={"layer": "W-图框"})
    t_bot_addr.set_placement((600, 90))
    # 故意放在 layer 0（非图框层）验证黑名单 + 底部几何双重拦截，不让「柜门颜色」「柜体/柜门岔色」混入 door_evidence
    add_text(msp, "柜门颜色", 2200, 90, h=40.0)
    add_text(msp, "柜体/柜门岔色", 3200, 90, h=40.0)
    add_text(msp, "三合一孔位朝外备注", 1400, 90, h=40.0)
    # 左侧边缘动态 Filename FIELD（x <= 0.05 * W）
    t_left = msp.add_text("示例楼盘A_柜门图_v1.dwg", height=40.0, dxfattribs={"layer": "W-图框"})
    t_left.set_placement((120, 2000))

    # 右侧竖排信息栏固定栏位 + 同 y=90 的「日 期」「2026/12/14」
    for label, val, y in (
        ("客户姓名", "客户甲", 3900),
        ("订单号", "ZD-100001", 3700),
        ("图纸名称", "客厅台面", 3500),
        ("日 期", "2026/12/14", 90),
    ):
        _add_tb(msp, label, val, 5400, y, h=45.0)

    # 右侧设计信息正文 MTEXT（layer 0，位于右侧栏内 x >= 0.78*W）
    msp.add_mtext(
        "柜体：示例白颗粒板\n铰链：DTC厚门铰链",
        dxfattribs={"char_height": 60.0, "insert": (4900, 2600), "layer": "0", "attachment_point": 1},
    )

    # 图内正常视图标题（无门类证据）
    for j, vname in enumerate(("俯视图", "立面图", "左侧视图")):
        add_text(msp, vname, 900 + j * 1000, 2200, h=90.0)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts, _ = _analyze_ov(doc, d, no_overrides=True, as_of="2026-12-14")

    tb = facts.get("title_block") or []
    tb_norm = {audit.normalize(r.get("field", "")): r.get("value") for r in tb}
    check(tb_norm.get("日期") == "2026/12/14",
          "V241-3 右侧「日 期」正确配对 2026/12/14，不被底部「五金」抢配",
          "tb=%r" % (tb,))
    forbidden_fields = {"五金", "柜门颜色", "柜体/柜门岔色", "图纸名称+地址"}
    check(not (forbidden_fields & set(tb_norm.keys()))
          and not any("三合一孔位朝外" in k for k in tb_norm),
          "V241-3 底部固定模板栏名（五金/柜门颜色/柜体/柜门岔色等）被严格隔离，不进入 title_block",
          "tb_keys=%r" % (sorted(tb_norm),))

    # 右侧设计信息正文保留并被 R15 / R16 采集
    ki = facts.get("key_info") or {}
    mat = ki.get("柜体材料颜色") or {}
    hw = ki.get("五金") or {}
    hw_raws = "|".join(str(it.get("raw")) for it in (hw.get("items") or []))
    check(mat.get("found") is True and "示例白颗粒板" in (mat.get("evidence") or ""),
          "V241-3 右侧设计信息正文被 R15 正常采集（柜体：示例白颗粒板）",
          "mat=%r" % (mat,))
    check(hw.get("verdict") == "ok" and "DTC厚门铰链" in hw_raws
          and hw.get("no_spec") == [] and hw.get("spec_tip") == "",
          "V241-3 右侧设计信息正文被 R16 正常采集（铰链：DTC厚门铰链）且无缺规格提示",
          "hw=%r" % (hw,))

    # 跑 page_analysis 验证 door_evidence 不含底部固定栏名
    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d, "facts.json"), d, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    with open(os.path.join(d, "pages_analysis.json"), encoding="utf-8") as fh:
        pa_pages = json.load(fh)
    with open(os.path.join(d, "cabinets.json"), encoding="utf-8") as fh:
        cabs = (json.load(fh) or {}).get("cabinets") or []
    door_ev = (pa_pages[0].get("door_evidence") or []) if pa_pages else ["<missing>"]
    cab1 = cabs[0] if cabs else {}
    check(door_ev == [] and not any("柜门颜色" in x or "岔色" in x for x in door_ev),
          "V241-3 pages_analysis.door_evidence 彻底过滤底部固定栏名（柜门颜色/柜体/柜门岔色）与左侧边缘",
          "door_evidence=%r" % (door_ev,))
    check(cab1.get("has_door") is False and cab1.get("complete") is True,
          "V241-3 无门构件「客厅台面」不被底部「柜门颜色」误判为有门，3 视图即判完整",
          "cab=%r" % ({k: cab1.get(k) for k in ("name", "has_door", "required", "missing", "complete")},))


# --------------------------------------------------------------------------
# 用例 34：v2.4.1 — 非柜体/汇总表/花色表 A/B 两路豁免词表
# --------------------------------------------------------------------------
@case
def test_v241_cover_and_color_chart_exemption():
    """v2.4.1 非柜体花色表词表豁免：A/B 两类归 kind=cover、judgeable=False 且 view-integrity.md 单列豁免节；普通柜体不误豁免。"""
    import page_analysis as pa

    cover_titles = ["自产花色表", "一楼五金汇总表", "全屋物料清单", "水电点位图"]
    cabinet_titles = ["儿童房衣柜", "厨房地柜"]
    all_titles = cover_titles + cabinet_titles

    check(all(pa.is_cover(n) is True for n in cover_titles),
          "V241-4 单元级 is_cover 命中 A/B 两类非柜体/汇总表命名（花色表/汇总表/清单/水电点位图）",
          "results=%r" % ({n: pa.is_cover(n) for n in cover_titles},))
    check(all(pa.is_cover(n) is False for n in cabinet_titles),
          "V241-4 单元级 is_cover 负例守门：儿童房衣柜 / 厨房地柜不被误豁免",
          "results=%r" % ({n: pa.is_cover(n) for n in cabinet_titles},))

    d = workdir("v241-cover-exempt")
    doc = _new_frame_doc(block_name="泛微图框-2026新", marker=None)
    msp = doc.modelspace()
    step = PAGE_W + 1000
    boxes = [(i * step, 0, i * step + PAGE_W, PAGE_H) for i in range(len(all_titles))]

    for i, title in enumerate(all_titles):
        ox = i * step
        ins = msp.add_blockref("泛微图框-2026新", (ox, 0))
        ins.add_attrib("图纸名称", title, (ox + 5650, 3500))
        _add_tb(msp, "客户姓名", "客户甲", ox + 5400, 3900)
        _add_tb(msp, "订单号", "ZD-100001", ox + 5400, 3700)
        _add_tb(msp, "图纸名称", title, ox + 5400, 3500)
        if title in cabinet_titles:
            add_text(msp, "柜门：示例白", ox + 4900, 2600, h=50.0)
            views = ("俯视图", "立面图", "左侧视图", "结构图", "剖面图") if title == "儿童房衣柜" else (
                "俯视图", "立面图", "左侧视图", "剖面图"
            )
            for j, vname in enumerate(views):
                add_text(msp, vname, ox + 600 + j * 800, 2200, h=90.0)

    write_pages(d, boxes)
    _analyze_ov(doc, d, no_overrides=True, as_of="2026-12-14")

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d, "facts.json"), d, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    with open(os.path.join(d, "cabinets.json"), encoding="utf-8") as fh:
        cabs = (json.load(fh) or {}).get("cabinets") or []
    with open(os.path.join(d, "pages_analysis.json"), encoding="utf-8") as fh:
        pa_pages = json.load(fh)
    with open(os.path.join(d, "view-integrity.json"), encoding="utf-8") as fh:
        vi_json = json.load(fh)
    with open(os.path.join(d, "view-integrity.md"), encoding="utf-8") as fh:
        vi_md = fh.read()

    cabs_by_name = {c.get("name"): c for c in cabs}
    check(all(
        (cabs_by_name.get(n) or {}).get("kind") == "cover"
        and (cabs_by_name.get(n) or {}).get("judgeable") is False
        for n in cover_titles
    ), "V241-4 cabinets.json 中 4 类非柜体/汇总表页均归 kind='cover' 且 judgeable=False",
       "cabs=%r" % ({n: {k: (cabs_by_name.get(n) or {}).get(k) for k in ("kind", "judgeable")}
                     for n in cover_titles},))
    check(all(
        (cabs_by_name.get(n) or {}).get("kind") == "cabinet"
        and (cabs_by_name.get(n) or {}).get("judgeable") is True
        for n in cabinet_titles
    ), "V241-4 cabinets.json 负例守门：儿童房衣柜 / 厨房地柜保持 kind='cabinet' 且 judgeable=True",
       "cabs=%r" % ({n: {k: (cabs_by_name.get(n) or {}).get(k) for k in ("kind", "judgeable")}
                     for n in cabinet_titles},))

    pa_by_idx = {p["idx"]: p for p in pa_pages}
    check(all((pa_by_idx.get(i) or {}).get("cabinet_kind") == "cover" for i in (1, 2, 3, 4))
          and all((pa_by_idx.get(i) or {}).get("cabinet_kind") == "cabinet" for i in (5, 6)),
          "V241-4 pages_analysis.json 逐页 cabinet_kind 准确区分 cover 与 cabinet",
          "kinds=%r" % ({p["idx"]: p.get("cabinet_kind") for p in pa_pages},))

    exempt_names = {ec.get("name") for ec in (vi_json.get("exempt_cover_pages") or [])}
    unit_names = {u.get("name") for u in (vi_json.get("units") or [])}
    check(set(cover_titles).issubset(exempt_names)
          and not (set(cabinet_titles) & exempt_names)
          and set(cabinet_titles) == unit_names,
          "V241-4 view-integrity.json 正确分流 exempt_cover_pages 与待判 units",
          "exempt=%r units=%r" % (sorted(exempt_names), sorted(unit_names)))
    check("## 已豁免的非柜体/汇总表页" in vi_md
          and all(n in vi_md for n in cover_titles),
          "V241-4 view-integrity.md 出现「已豁免的非柜体/汇总表页」小节并列出全部 4 类豁免页",
          "md_head=%r" % (vi_md[-400:],))


# --------------------------------------------------------------------------
# 用例 35：v2.4.1 — 基础设施修复守门（visual_verify + check_env）
# --------------------------------------------------------------------------
@case
def test_v241_infra_visual_and_check_env():
    """v2.4.1 基础设施修复守门：visual_verify --auto 跳过 cover 页与白底近白 TrueColor 反色；check_env 缺 urls/urls:null 判 autofetch_ready=False。"""
    from unittest import mock
    from PIL import Image
    from ezdxf.addons.drawing.backend import BackendProperties
    import check_env
    import page_analysis as pa
    import visual_verify

    # 1. visual_verify --auto 跳过 kind == "cover" 页，不把花色表当缺视图存疑页导出
    d = workdir("v241-vis-auto")
    doc = _new_frame_doc(block_name="泛微图框-2026新", marker=None)
    msp = doc.modelspace()
    ox = PAGE_W + 1000
    msp.add_blockref("泛微图框-2026新", (0, 0))      # 第 1 页：自产花色表（cover，无视图/无五金）
    msp.add_blockref("泛微图框-2026新", (ox, 0))     # 第 2 页：儿童房衣柜（cabinet，缺剖面图）

    _add_tb(msp, "客户姓名", "客户甲", 5400, 3900)
    _add_tb(msp, "订单号", "ZD-100001", 5400, 3700)
    _add_tb(msp, "图纸名称", "自产花色表", 5400, 3500)

    _add_tb(msp, "客户姓名", "客户甲", ox + 5400, 3900)
    _add_tb(msp, "订单号", "ZD-100001", ox + 5400, 3700)
    _add_tb(msp, "图纸名称", "儿童房衣柜", ox + 5400, 3500)
    msp.add_mtext(
        "柜体：示例白颗粒板\n柜门：示例白颗粒板\n铰链：DTC厚门铰链",
        dxfattribs={"char_height": 60.0, "insert": (ox + 4900, 2600), "layer": "0", "attachment_point": 1},
    )
    # 儿童房衣柜故意缺少「剖面图」，触发视觉复核存疑
    for j, vname in enumerate(("俯视图", "立面图", "左侧视图", "结构图")):
        add_text(msp, vname, ox + 700 + j * 900, 2200, h=90.0)

    write_pages(d, [(0, 0, PAGE_W, PAGE_H), (ox, 0, ox + PAGE_W, PAGE_H)])
    _analyze_ov(doc, d, no_overrides=True, as_of="2026-12-14")

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d, "facts.json"), d, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    page_bboxes = visual_verify._get_page_bboxes(d)
    plan = visual_verify._detect_suspect_pages(d, page_bboxes)
    check(1 not in plan and 2 in plan
          and any("剖面图" in r for r in (plan.get(2) or {}).get("reasons") or []),
          "V241-5 visual_verify._detect_suspect_pages 跳过 cover 页（第 1 页花色表），仅选中缺视图的第 2 页",
          "plan=%r" % (plan,))

    with contextlib.redirect_stdout(io.StringIO()):
        vis_res = visual_verify.run(doc, d, auto=True, dpi=72)
    vis_pages = [it.get("page") for it in (vis_res.get("items") or [])]
    check(vis_pages == [2],
          "V241-5 visual_verify.run(auto=True) 仅导出第 2 页存疑页，不导出花色表 cover 页",
          "vis_pages=%r" % (vis_pages,))
    check(visual_verify._crop_bbox([0, 0, PAGE_W, PAGE_H], "title_block") == [PAGE_W * 0.75, 0, PAGE_W, PAGE_H],
          "V241-5 visual_verify._crop_bbox('title_block') 对齐右侧 25% 全高信息栏",
          "crop=%r" % (visual_verify._crop_bbox([0, 0, PAGE_W, PAGE_H], "title_block"),))

    # 2. _HighContrastMatplotlibBackend 白底纯白/近白 TrueColor 反色，正常深色不被误反色
    _plt, MatplotlibBackend = visual_verify._require_matplotlib()
    doc_hc = ezdxf.new("R2010")
    msp_hc = doc_hc.modelspace()
    line_white = msp_hc.add_line((10, 50), (90, 50))
    line_white.rgb = (255, 255, 255)
    line_near = msp_hc.add_line((10, 70), (90, 70))
    line_near.rgb = (245, 245, 245)

    hc_cls = visual_verify._make_high_contrast_backend(MatplotlibBackend, doc_hc)
    bp_white = BackendProperties("#ffffff", 0.25, "0", 1, "1A")
    bp_near = BackendProperties("#f2f2f2", 0.25, "0", 1, "1B")
    bp_alpha = BackendProperties("#fafafa80", 0.25, "0", 1, "1C")
    bp_dark = BackendProperties("#223344", 0.25, "0", 1, "1D")
    bp_red = BackendProperties("#cc0000", 0.25, "0", 1, "1E")

    fixed_white = hc_cls._fix_props(bp_white)
    fixed_near = hc_cls._fix_props(bp_near)
    fixed_alpha = hc_cls._fix_props(bp_alpha)
    fixed_dark = hc_cls._fix_props(bp_dark)
    fixed_red = hc_cls._fix_props(bp_red)

    check(fixed_white.color == "#1a1a1a"
          and fixed_near.color == "#1a1a1a"
          and fixed_alpha.color == "#1a1a1a80",
          "V241-5 _HighContrastMatplotlibBackend 将纯白 #ffffff / 近白 #f2f2f2 / 带透明 #fafafa80 反色为深色 #1a1a1a",
          "got=(%r, %r, %r)" % (fixed_white.color, fixed_near.color, fixed_alpha.color))
    check(fixed_dark.color == "#223344" and fixed_red.color == "#cc0000",
          "V241-5 _HighContrastMatplotlibBackend 保持正常深色 #223344 与彩色 #cc0000 不被误反色",
          "got=(%r, %r)" % (fixed_dark.color, fixed_red.color))

    out_png = os.path.join(d, "hc_white_test.png")
    visual_verify._render_bbox_png(doc_hc, [0, 0, 100, 100], out_png, dpi=72)
    dark_px = 0
    if os.path.isfile(out_png):
        with Image.open(out_png) as im:
            rgb_im = im.convert("RGB")
            pixels = rgb_im.get_flattened_data() if hasattr(rgb_im, "get_flattened_data") else rgb_im.getdata()
            dark_px = sum(1 for r, g, b in pixels if r < 100 and g < 100 and b < 100)
    check(os.path.isfile(out_png) and dark_px > 50,
          "V241-5 白底渲染纯白/近白 TrueColor 线段经反色后在 PNG 中清晰可见（深色像素 > 50）",
          "exists=%r dark_px=%r" % (os.path.isfile(out_png), dark_px))

    # 3. check_env：vendor/vendor.json 中 cadcraft 缺 urls 或 urls: null / 空列表时 autofetch_ready=False
    def _check_cadcraft_manifest(tag, entry_obj):
        cdir = workdir("v241-ce-" + tag)
        ecache = os.path.join(cdir, "_empty_cache")
        os.makedirs(ecache, exist_ok=True)
        _write_json(os.path.join(cdir, "vendor", "vendor.json"), {
            "version": 1,
            "cache_dir": ecache,
            "files": [entry_obj],
        })
        saved_env = {k: os.environ.get(k) for k in ("CADCRAFT_CLI", "ODA_CONVERTER")}
        _orig_isfile = os.path.isfile
        cdir_norm = os.path.normcase(os.path.abspath(cdir))

        def _iso_isfile(p):
            p_norm = os.path.normcase(os.path.abspath(str(p)))
            if "odafileconverter" in p_norm and not p_norm.startswith(cdir_norm):
                return False
            return _orig_isfile(p)

        try:
            for k in saved_env:
                os.environ.pop(k, None)
            with mock.patch.object(check_env, "DEFAULT_VENDOR_CACHE", ecache), \
                 mock.patch.object(check_env.shutil, "which", return_value=None), \
                 mock.patch.object(check_env.glob, "glob", return_value=[]), \
                 mock.patch("os.path.isfile", side_effect=_iso_isfile):
                res = check_env.check_deps(
                    importer=lambda _n: "3.0.0",
                    version_info=(3, 13, 0),
                    skill_root=cdir,
                    include_converters=True,
                )
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return (res.get("converters") or {}).get("cadcraft") or {}

    cc_missing = _check_cadcraft_manifest("no-urls", {"path": "cadcraft/cadcraft-cli.exe"})
    cc_null = _check_cadcraft_manifest("null-urls", {"path": "cadcraft/cadcraft-cli.exe", "urls": None})
    cc_empty = _check_cadcraft_manifest("empty-urls", {"path": "cadcraft/cadcraft-cli.exe", "urls": ["  "]})
    cc_valid = _check_cadcraft_manifest("valid-urls", {
        "path": "cadcraft/cadcraft-cli.exe",
        "urls": ["https://example.invalid/dwg-audit/cadcraft-cli.exe"],
    })

    check(cc_missing.get("manifest_has_cadcraft") is True and cc_missing.get("autofetch_ready") is False,
          "V241-5 check_env cadcraft 缺失 urls 字段时 autofetch_ready=False",
          "cc=%r" % (cc_missing,))
    check(cc_null.get("manifest_has_cadcraft") is True and cc_null.get("autofetch_ready") is False,
          "V241-5 check_env cadcraft urls=null 时 autofetch_ready=False",
          "cc=%r" % (cc_null,))
    check(cc_empty.get("manifest_has_cadcraft") is True and cc_empty.get("autofetch_ready") is False
          and cc_valid.get("autofetch_ready") is True,
          "V241-5 check_env cadcraft 空白 urls 判 False，含有效下载 URL 对照判 True",
          "empty=%r valid=%r" % (cc_empty.get("autofetch_ready"), cc_valid.get("autofetch_ready")))


# --------------------------------------------------------------------------
# 用例 36：v2.4.1 — 普通 TEXT title_block 路径非柜体汇总表名放行与底部固定栏名过滤
# --------------------------------------------------------------------------
@case
def test_v241_plain_text_title_block_cover_and_bottom_filter():
    """普通 TEXT title_block 路径（无块属性图纸名称）：放行命中 is_cover 的汇总表名，仍过滤全部底部固定栏名。"""
    import page_analysis as pa

    plain_cover_titles = ["一楼五金汇总表", "全屋颜色表", "现场尺寸图"]
    bottom_fixed_labels = [
        "三视图尺寸",
        "柜体颜色",
        "柜门颜色",
        "五金",
        "收口/见光板颜色",
        "柜体/柜门岔色",
        "柜体/柜门合色",
    ]

    check(all(pa.is_cover(n) is True for n in plain_cover_titles),
          "V241-6 单元级 is_cover 命中含五金/颜色/尺寸关键字的非柜体汇总表名",
          "results=%r" % ({n: pa.is_cover(n) for n in plain_cover_titles},))
    check(all(pa.is_cover(n) is False for n in bottom_fixed_labels),
          "V241-6 单元级 is_cover 对全部 7 个底部固定栏名均返回 False",
          "results=%r" % ({n: pa.is_cover(n) for n in bottom_fixed_labels},))

    # 1. 端到端普通 TEXT 路径（不写块属性 attribs['图纸名称']）：DXF -> audit -> page_analysis
    d1 = workdir("v241-plain-tb-cover")
    doc = _new_frame_doc(block_name="泛微图框-2026新", marker=None)
    msp = doc.modelspace()
    step = PAGE_W + 1000
    boxes = [(i * step, 0, i * step + PAGE_W, PAGE_H) for i in range(len(plain_cover_titles))]

    for i, title in enumerate(plain_cover_titles):
        ox = i * step
        msp.add_blockref("泛微图框-2026新", (ox, 0))
        _add_tb(msp, "客户姓名", "客户甲", ox + 5400, 3900)
        _add_tb(msp, "订单号", "ZD-100001", ox + 5400, 3700)
        _add_tb(msp, "图纸名称", title, ox + 5400, 3500)

    write_pages(d1, boxes)
    facts1, _ = _analyze_ov(doc, d1, no_overrides=True, as_of="2026-12-14")

    has_attr_title = any(
        ((fr.get("attribs") or {}).get("图纸名称") or "").strip()
        for fr in (facts1.get("frames") or [])
    )
    tb_titles = {
        r.get("page"): (r.get("value") or "").strip()
        for r in (facts1.get("title_block") or [])
        if r.get("field") == "图纸名称"
    }
    check(not has_attr_title and [tb_titles.get(i + 1) for i in range(len(plain_cover_titles))] == plain_cover_titles,
          "V241-6 确认测试走普通 TEXT title_block 路径（无块属性图纸名称）且抽出全部 3 个汇总表名",
          "has_attr=%r tb_titles=%r" % (has_attr_title, tb_titles))

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", os.path.join(d1, "facts.json"), d1, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    with open(os.path.join(d1, "cabinets.json"), encoding="utf-8") as fh:
        cab_doc1 = json.load(fh)
    with open(os.path.join(d1, "pages_analysis.json"), encoding="utf-8") as fh:
        pa_pages1 = json.load(fh)
    with open(os.path.join(d1, "view-integrity.json"), encoding="utf-8") as fh:
        vi_json1 = json.load(fh)

    cabs1_by_name = {c.get("name"): c for c in (cab_doc1.get("cabinets") or [])}
    check(all(
        (cabs1_by_name.get(n) or {}).get("kind") == "cover"
        and (cabs1_by_name.get(n) or {}).get("judgeable") is False
        for n in plain_cover_titles
    ), "V241-6 普通 TEXT 路径「一楼五金汇总表/全屋颜色表/现场尺寸图」均归 kind='cover' 且 judgeable=False",
       "cabs=%r" % ({n: {k: (cabs1_by_name.get(n) or {}).get(k) for k in ("kind", "judgeable")}
                     for n in plain_cover_titles},))
    check((cab_doc1.get("unassigned_pages") or []) == []
          and (vi_json1.get("unassigned_pages") or []) == [],
          "V241-6 普通 TEXT 路径 3 类汇总表名均不落入 unassigned_pages",
          "unassigned=%r" % (cab_doc1.get("unassigned_pages"),))
    check(all(
        p.get("cabinet") == plain_cover_titles[p["idx"] - 1]
        and p.get("cabinet_kind") == "cover"
        for p in pa_pages1
    ) and {ec.get("name") for ec in (vi_json1.get("exempt_cover_pages") or [])} == set(plain_cover_titles),
          "V241-6 pages_analysis 与 view-integrity.exempt_cover_pages 完整记录 3 类普通 TEXT 汇总表页",
          "pa=%r exempt=%r" % ([(p.get("idx"), p.get("cabinet"), p.get("cabinet_kind")) for p in pa_pages1],
                               [ec.get("name") for ec in (vi_json1.get("exempt_cover_pages") or [])]))

    # 2. 直接构造 title_block 喂给 page_analysis，验证底部固定栏名在 L384 仍被过滤、不当成图纸名称
    d2 = workdir("v241-plain-tb-bottom")
    total_pages = len(bottom_fixed_labels) + 1
    boxes2 = [(i * step, 0, i * step + PAGE_W, PAGE_H) for i in range(total_pages)]
    write_pages(d2, boxes2)
    tb_rows = [
        {"page": idx + 1, "field": "图纸名称", "value": lbl}
        for idx, lbl in enumerate(bottom_fixed_labels)
    ]
    tb_rows.append({"page": total_pages, "field": "图纸名称", "value": "一楼五金汇总表"})
    facts2_path = _write_json(os.path.join(d2, "facts.json"), {
        "texts": [],
        "title_block": tb_rows,
        "frames": [],
        "contact_hits": [],
    })

    old_argv = sys.argv
    try:
        sys.argv = ["page_analysis.py", facts2_path, d2, "img"]
        with contextlib.redirect_stdout(io.StringIO()):
            pa.main()
    finally:
        sys.argv = old_argv

    with open(os.path.join(d2, "cabinets.json"), encoding="utf-8") as fh:
        cab_doc2 = json.load(fh)
    cabs2 = cab_doc2.get("cabinets") or []
    unassigned2 = cab_doc2.get("unassigned_pages") or []
    cab2_names = [c.get("name") for c in cabs2]
    unassigned2_pages = [u.get("page") for u in unassigned2]

    check(cab2_names == ["一楼五金汇总表"]
          and cabs2[0].get("kind") == "cover"
          and cabs2[0].get("judgeable") is False,
          "V241-6 page_analysis 过滤全部底部固定栏名不当图纸名称，仅保留对照汇总表「一楼五金汇总表」",
          "cab2_names=%r cabs2=%r" % (cab2_names, cabs2))
    check(unassigned2_pages == list(range(1, len(bottom_fixed_labels) + 1)),
          "V241-6 误配为底部固定栏名（三视图尺寸/柜体颜色/柜门颜色/五金/收口/见光板颜色/岔色/合色）的页全部被过滤落入 unassigned_pages",
          "unassigned_pages=%r" % (unassigned2_pages,))


# --------------------------------------------------------------------------
# 用例 37-38 辅助：update_skill.py --auto 离线夹具构造与 CLI 断言
# --------------------------------------------------------------------------
# 更新链路夹具用的**测试专用**密钥对：只用来固定公钥与给离线云端清单签名，
# 不是发布方正式密钥，禁止用于任何真实发布（正式密钥由发布方自行保管）。
_UPD_TEST_PRIV_HEX = "640826f1bc9fe22a9069202499177cd5408dd64c50654f117551936d38a04b38"
_UPD_TEST_PUB_B64 = "cd10LESmPehmb077Y7N6miJFqtSC0tXoRgFouX7q9VQ="


def _upd_make_install_dir(parent, name="dwg-audit", version="2.4.1",
                          manifest_url=None, auto_update=True,
                          user_meta=None, extra_files=None, bundle_kind=None):
    """在临时目录构造离线模拟的 skill 安装目录（固定测试公钥，走默认 required 验签策略）。"""
    from pathlib import Path

    install_dir = Path(parent) / name
    install_dir.mkdir(parents=True, exist_ok=True)

    update_cfg = {
        "auto_update": auto_update,
        "preserve": ["_user_meta.json"],
        "verify": "required",
        "public_key": _UPD_TEST_PUB_B64,
    }
    if manifest_url is not None:
        update_cfg["manifest_url"] = manifest_url
    manifest = {
        "name": "dwg-audit",
        "version": version,
        "update": update_cfg,
    }
    if bundle_kind is not None:
        manifest["bundle"] = {"kind": bundle_kind}
    (install_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (install_dir / "SKILL.md").write_text(
        "---\nname: dwg-audit\nversion: %s\n---\n# dwg-audit %s\n" % (version, version),
        encoding="utf-8",
    )
    meta = user_meta if user_meta is not None else {
        "user": "测试用户甲",
        "note": "保留配置-241",
    }
    (install_dir / "_user_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for rel, content in (extra_files or {}).items():
        p = install_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return install_dir


def _upd_make_release_zip(zip_path, version="2.4.2", manifest_url=None, extra_files=None,
                          bundle_kind=None):
    """构造合法的 dwg-audit/ 包装布局更新 zip 并返回其真实 SHA256。"""
    import hashlib
    import zipfile
    from pathlib import Path

    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    update_cfg = {"auto_update": True, "preserve": ["_user_meta.json"],
                  "verify": "required", "public_key": _UPD_TEST_PUB_B64}
    if manifest_url is not None:
        update_cfg["manifest_url"] = manifest_url
    manifest = {
        "name": "dwg-audit",
        "version": version,
        "update": update_cfg,
    }
    if bundle_kind is not None:
        manifest["bundle"] = {"kind": bundle_kind}
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "dwg-audit/manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )
        zf.writestr(
            "dwg-audit/SKILL.md",
            "---\nname: dwg-audit\nversion: %s\n---\n# dwg-audit %s 新版正文\n" % (version, version),
        )
        for rel, content in (extra_files or {}).items():
            zf.writestr("dwg-audit/" + rel.lstrip("/"), content)
    return hashlib.sha256(zip_path.read_bytes()).hexdigest()


def _upd_write_remote_manifest(path, version, package_url, sha256="", extra=None,
                               bundle_kind=None, sign=True):
    """写出本地 file:// 清单并返回其 file:// URI；默认用测试私钥签名（对应安装夹具固定的公钥）。"""
    from pathlib import Path

    import manifest_crypto as mc

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    obj = {
        "name": "dwg-audit",
        "version": version,
        "updated": "2026-12-15",
        "package_url": package_url,
    }
    if sha256 is not None:
        obj["sha256"] = sha256
    if bundle_kind is not None:
        obj["bundle"] = {"kind": bundle_kind}
    if extra:
        obj.update(extra)
    if sign:
        obj = mc.sign_manifest(obj, bytes.fromhex(_UPD_TEST_PRIV_HEX))
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.resolve().as_uri()


def _upd_snapshot_dir(root):
    """采集目录内全部相对文件路径与字节内容快照，用于断言零改动/无损回滚。"""
    from pathlib import Path

    root = Path(root)
    snap = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_dir():
            snap[rel + "/"] = None
        else:
            snap[rel] = p.read_bytes()
    return snap


def _upd_parse_single_json_line(stdout):
    """验证 stdout 仅为单行合法 JSON 对象，无多余文本或 Traceback。"""
    if "Traceback" in stdout:
        return False, None
    lines = stdout.splitlines()
    if len(lines) != 1:
        return False, None
    line = lines[0]
    if not line or line != line.strip():
        return False, None
    try:
        obj = json.loads(line)
    except Exception:
        return False, None
    return isinstance(obj, dict), obj


def _upd_run_auto_cli(install_dir, extra_args=None, env_overrides=None):
    """通过真实子进程调用 tools/update_skill.py --auto，返回 (rc, obj, single_ok, stdout, stderr)。"""
    update_py = os.path.join(ROOT, "tools", "update_skill.py")
    cmd = [sys.executable, update_py, "--auto", "--install-dir", str(install_dir)]
    if extra_args:
        cmd.extend(list(extra_args))
    env = os.environ.copy()
    env.pop("DWG_AUDIT_NO_AUTO_UPDATE", None)
    env.pop("DWG_AUDIT_MANIFEST_URL", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for k, v in (env_overrides or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v)
    cp = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
        timeout=30,
    )
    single_ok, obj = _upd_parse_single_json_line(cp.stdout)
    return cp.returncode, obj, single_ok, cp.stdout, cp.stderr


# --------------------------------------------------------------------------
# 用例 37：v2.4.2 — update_skill.py --auto 自动静默升级主流程与护栏（组 1-4）
# --------------------------------------------------------------------------
@case
def test_update_auto_silent_upgrade():
    """update_skill.py --auto 主流程与护栏：updated 端到端、up_to_date、skipped_git_repo、skipped_disabled。"""
    from pathlib import Path
    from unittest import mock
    import update_skill as us

    # --- 组 1：updated 端到端静默升级 ---
    d1 = workdir("upd-auto-updated")
    remote_dir1 = Path(d1) / "remote"
    zip1 = remote_dir1 / "dwg-audit-2.4.2.zip"
    sha1 = _upd_make_release_zip(
        zip1,
        version="2.4.2",
        extra_files={"tools/new_feature.txt": "v2.4.2-payload\n"},
    )
    manifest1_uri = _upd_write_remote_manifest(
        remote_dir1 / "manifest.json",
        version="2.4.2",
        package_url=zip1.resolve().as_uri(),
        sha256=sha1,
    )
    user_meta = {"user": "测试用户甲", "prefs": {"theme": "day"}}
    install1 = _upd_make_install_dir(
        d1,
        version="2.4.1",
        manifest_url=manifest1_uri,
        user_meta=user_meta,
        extra_files={"legacy_only.txt": "old-241"},
    )

    rc1, obj1, ok1, out1, err1 = _upd_run_auto_cli(install1)
    check(rc1 == 0 and ok1 and err1 == "" and "Traceback" not in out1 + err1,
          "AUTO-1 updated 端到端升级退出码 0、stdout 仅单行合法 JSON 且无多余输出/Traceback",
          "rc=%r ok=%r out=%r err=%r" % (rc1, ok1, out1, err1))
    check(isinstance(obj1, dict)
          and obj1.get("status") == "updated"
          and obj1.get("from_version") == "2.4.1"
          and obj1.get("to_version") == "2.4.2"
          and obj1.get("sha256") == sha1
          and "_user_meta.json" in (obj1.get("preserved") or [])
          and obj1.get("backup_removed") is True,
          "AUTO-1 updated 返回字段 status/from_version/to_version/sha256/preserved/backup_removed 全部正确",
          "obj=%r" % (obj1,))

    upgraded_manifest = json.loads((install1 / "manifest.json").read_text(encoding="utf-8"))
    upgraded_skill = (install1 / "SKILL.md").read_text(encoding="utf-8")
    upgraded_meta = json.loads((install1 / "_user_meta.json").read_text(encoding="utf-8"))
    check(upgraded_manifest.get("version") == "2.4.2"
          and "version: 2.4.2" in upgraded_skill
          and (install1 / "tools" / "new_feature.txt").is_file()
          and (install1 / "tools" / "new_feature.txt").read_text(encoding="utf-8") == "v2.4.2-payload\n"
          and not (install1 / "legacy_only.txt").exists(),
          "AUTO-1 安装目录文件已完整升级为 2.4.2 新版且旧版残留文件已替换",
          "ver=%r skill=%r" % (upgraded_manifest.get("version"), upgraded_skill))
    check(upgraded_meta == user_meta,
          "AUTO-1 _user_meta.json 在静默升级后完整保留且内容不变",
          "got=%r want=%r" % (upgraded_meta, user_meta))

    leftovers1 = [
        n for n in os.listdir(d1)
        if n.startswith(("dwg-audit.bak-", "dwg-audit.old-", "dwg-audit.failed-",
                         ".dwg-audit-download-", ".dwg-audit-stage-"))
    ]
    check(leftovers1 == [],
          "AUTO-1 静默升级完成后 .bak-/.old-/.failed- 与临时下载/解压目录已自动清理干净",
          "leftovers=%r" % (leftovers1,))

    # --- 组 2：up_to_date（remote == local 与 remote < local） ---
    d2 = workdir("upd-auto-uptodate")
    install2 = _upd_make_install_dir(
        d2,
        version="2.4.1",
        extra_files={"keep.txt": "untouched-241"},
    )
    snap2_before = _upd_snapshot_dir(install2)
    eq_uri = _upd_write_remote_manifest(
        Path(d2) / "remote" / "manifest_eq.json",
        version="2.4.1",
        package_url=(Path(d2) / "remote" / "unused.zip").resolve().as_uri(),
        sha256="a" * 64,
    )
    lt_uri = _upd_write_remote_manifest(
        Path(d2) / "remote" / "manifest_lt.json",
        version="2.4.0",
        package_url=(Path(d2) / "remote" / "unused.zip").resolve().as_uri(),
        sha256="b" * 64,
    )

    rc2a, obj2a, ok2a, out2a, err2a = _upd_run_auto_cli(install2, ["--manifest-url", eq_uri])
    check(rc2a == 0 and ok2a and err2a == ""
          and isinstance(obj2a, dict)
          and obj2a.get("status") == "up_to_date"
          and obj2a.get("local_version") == "2.4.1"
          and obj2a.get("remote_version") == "2.4.1"
          and _upd_snapshot_dir(install2) == snap2_before,
          "AUTO-2a remote==local（2.4.1==2.4.1）返回单行 JSON status=up_to_date 且原目录零改动",
          "rc=%r ok=%r obj=%r err=%r" % (rc2a, ok2a, obj2a, err2a))

    rc2b, obj2b, ok2b, out2b, err2b = _upd_run_auto_cli(install2, ["--manifest-url", lt_uri])
    check(rc2b == 0 and ok2b and err2b == ""
          and isinstance(obj2b, dict)
          and obj2b.get("status") == "up_to_date"
          and obj2b.get("local_version") == "2.4.1"
          and obj2b.get("remote_version") == "2.4.0"
          and _upd_snapshot_dir(install2) == snap2_before,
          "AUTO-2b remote<local（2.4.0<2.4.1）返回单行 JSON status=up_to_date 且原目录零改动",
          "rc=%r ok=%r obj=%r err=%r" % (rc2b, ok2b, obj2b, err2b))

    # --- 组 3：skipped_git_repo 开发仓库自保护（.git 目录 与 .git 文件 worktree） ---
    d3 = workdir("upd-auto-git")
    zip3 = Path(d3) / "remote" / "dwg-audit-2.4.2.zip"
    sha3 = _upd_make_release_zip(zip3, version="2.4.2")
    up3_uri = _upd_write_remote_manifest(
        Path(d3) / "remote" / "manifest.json",
        version="2.4.2",
        package_url=zip3.resolve().as_uri(),
        sha256=sha3,
    )

    # 场景 A：.git 目录
    install3a = _upd_make_install_dir(
        Path(d3) / "case_dir",
        version="2.4.1",
        manifest_url=up3_uri,
        extra_files={"work.txt": "dev-dir"},
    )
    (install3a / ".git").mkdir()
    (install3a / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    snap3a_before = _upd_snapshot_dir(install3a)
    rc3a, obj3a, ok3a, out3a, err3a = _upd_run_auto_cli(install3a)
    check(rc3a == 0 and ok3a and err3a == ""
          and isinstance(obj3a, dict)
          and obj3a.get("status") == "skipped_git_repo"
          and obj3a.get("local_version") == "2.4.1"
          and _upd_snapshot_dir(install3a) == snap3a_before,
          "AUTO-3a 存在 .git 目录时返回单行 JSON status=skipped_git_repo 且目录版本与文件不被覆盖",
          "rc=%r ok=%r obj=%r err=%r" % (rc3a, ok3a, obj3a, err3a))

    # 场景 B：.git 文件（模拟 git worktree）
    install3b = _upd_make_install_dir(
        Path(d3) / "case_file",
        version="2.4.1",
        manifest_url=up3_uri,
        extra_files={"work.txt": "dev-worktree"},
    )
    (install3b / ".git").write_text("gitdir: ../../.git/worktrees/mock-wt\n", encoding="utf-8")
    snap3b_before = _upd_snapshot_dir(install3b)
    rc3b, obj3b, ok3b, out3b, err3b = _upd_run_auto_cli(install3b)
    check(rc3b == 0 and ok3b and err3b == ""
          and isinstance(obj3b, dict)
          and obj3b.get("status") == "skipped_git_repo"
          and obj3b.get("local_version") == "2.4.1"
          and _upd_snapshot_dir(install3b) == snap3b_before,
          "AUTO-3b 存在 .git 文件（模拟 git worktree）时返回单行 JSON status=skipped_git_repo 且不被覆盖",
          "rc=%r ok=%r obj=%r err=%r" % (rc3b, ok3b, obj3b, err3b))

    # --- 组 4：skipped_disabled 开关关闭（环境变量 + manifest auto_update=false） ---
    d4 = workdir("upd-auto-disabled")
    missing_uri4 = (Path(d4) / "nonexistent_manifest.json").resolve().as_uri()

    # 场景 A：DWG_AUDIT_NO_AUTO_UPDATE=1（CLI 子进程 + 进程内 os.environ try/finally 双重验证不触网）
    install4a = _upd_make_install_dir(
        Path(d4) / "env_off",
        version="2.4.1",
        manifest_url=missing_uri4,
        auto_update=True,
    )
    snap4a_before = _upd_snapshot_dir(install4a)
    rc4a, obj4a, ok4a, out4a, err4a = _upd_run_auto_cli(
        install4a,
        ["--manifest-url", missing_uri4],
        env_overrides={"DWG_AUDIT_NO_AUTO_UPDATE": "1"},
    )
    check(rc4a == 0 and ok4a and err4a == ""
          and isinstance(obj4a, dict)
          and obj4a.get("status") == "skipped_disabled"
          and obj4a.get("reason") == "DWG_AUDIT_NO_AUTO_UPDATE=1"
          and _upd_snapshot_dir(install4a) == snap4a_before,
          "AUTO-4a 环境变量 DWG_AUDIT_NO_AUTO_UPDATE=1 返回单行 JSON status=skipped_disabled、不触网且不改盘",
          "rc=%r ok=%r obj=%r err=%r" % (rc4a, ok4a, obj4a, err4a))

    saved_env4 = {
        k: os.environ.get(k)
        for k in ("DWG_AUDIT_NO_AUTO_UPDATE", "DWG_AUDIT_MANIFEST_URL")
    }
    saved_argv4 = sys.argv
    buf_out4, buf_err4 = io.StringIO(), io.StringIO()
    try:
        os.environ["DWG_AUDIT_NO_AUTO_UPDATE"] = "1"
        os.environ.pop("DWG_AUDIT_MANIFEST_URL", None)
        sys.argv = [
            "update_skill.py", "--auto",
            "--install-dir", str(install4a),
            "--manifest-url", missing_uri4,
        ]
        with mock.patch.object(us, "fetch_bytes", side_effect=AssertionError("disabled must not fetch")):
            with contextlib.redirect_stdout(buf_out4), contextlib.redirect_stderr(buf_err4):
                rc4a_in = us.main()
    finally:
        sys.argv = saved_argv4
        for k, v in saved_env4.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    ok4a_in, obj4a_in = _upd_parse_single_json_line(buf_out4.getvalue())
    check(rc4a_in == 0 and ok4a_in and buf_err4.getvalue() == ""
          and isinstance(obj4a_in, dict)
          and obj4a_in.get("status") == "skipped_disabled",
          "AUTO-4a 进程内 os.environ DWG_AUDIT_NO_AUTO_UPDATE=1 护栏在 fetch_bytes 之前直接短路",
          "rc=%r ok=%r obj=%r" % (rc4a_in, ok4a_in, obj4a_in))

    # 场景 B：manifest.json 中 update.auto_update: false
    install4b = _upd_make_install_dir(
        Path(d4) / "cfg_off",
        version="2.4.1",
        manifest_url=missing_uri4,
        auto_update=False,
    )
    snap4b_before = _upd_snapshot_dir(install4b)
    rc4b, obj4b, ok4b, out4b, err4b = _upd_run_auto_cli(
        install4b,
        ["--manifest-url", missing_uri4],
    )
    check(rc4b == 0 and ok4b and err4b == ""
          and isinstance(obj4b, dict)
          and obj4b.get("status") == "skipped_disabled"
          and obj4b.get("reason") == "auto_update=false"
          and _upd_snapshot_dir(install4b) == snap4b_before,
          "AUTO-4b manifest update.auto_update=false 返回单行 JSON status=skipped_disabled、不触网且不改盘",
          "rc=%r ok=%r obj=%r err=%r" % (rc4b, ok4b, obj4b, err4b))


# --------------------------------------------------------------------------
# 用例 38：v2.4.2 — update_skill.py --auto 异常降级、回滚无损与 resolve_timeouts（组 5-6）
# --------------------------------------------------------------------------
@case
def test_update_auto_error_rollback_and_timeouts():
    """update_skill.py --auto 异常静默降级（错/缺 SHA256、占位/不可达地址、版本不一致自动回滚）与 resolve_timeouts。"""
    from pathlib import Path
    from unittest import mock
    import update_skill as us

    # --- 组 5：skipped_error 失败静默降级与回滚无损 ---
    d5 = workdir("upd-auto-errors")
    remote5 = Path(d5) / "remote"
    valid_zip5 = remote5 / "dwg-audit-2.4.2.zip"
    _upd_make_release_zip(valid_zip5, version="2.4.2", extra_files={"new.txt": "v242"})
    valid_zip5_uri = valid_zip5.resolve().as_uri()

    # 5a：错误 SHA256
    bad_sha_uri = _upd_write_remote_manifest(
        remote5 / "manifest_bad_sha.json",
        version="2.4.2",
        package_url=valid_zip5_uri,
        sha256="0" * 64,
    )
    install5a = _upd_make_install_dir(
        Path(d5) / "case_5a",
        version="2.4.1",
        manifest_url=bad_sha_uri,
        user_meta={"user": "5a-用户", "keep": True},
        extra_files={"orig.txt": "keep-5a"},
    )
    snap5a = _upd_snapshot_dir(install5a)
    rc5a, obj5a, ok5a, out5a, err5a = _upd_run_auto_cli(install5a)
    check(rc5a == 0 and ok5a and "Traceback" not in out5a + err5a
          and isinstance(obj5a, dict)
          and obj5a.get("status") == "skipped_error"
          and "SHA256" in (obj5a.get("error") or "")
          and _upd_snapshot_dir(install5a) == snap5a
          and us.read_local_version(install5a) == "2.4.1",
          "AUTO-5a 错误 SHA256 返回退出码 0 + 单行 JSON status=skipped_error，原目录与 _user_meta.json 完好",
          "rc=%r ok=%r obj=%r err=%r" % (rc5a, ok5a, obj5a, err5a))

    # 5b：缺失 SHA256（即使显式传 --allow-no-sha256 仍必须拒绝跳过）
    no_sha_uri = _upd_write_remote_manifest(
        remote5 / "manifest_no_sha.json",
        version="2.4.2",
        package_url=valid_zip5_uri,
        sha256=None,
    )
    install5b = _upd_make_install_dir(
        Path(d5) / "case_5b",
        version="2.4.1",
        manifest_url=no_sha_uri,
        user_meta={"user": "5b-用户", "keep": True},
        extra_files={"orig.txt": "keep-5b"},
    )
    snap5b = _upd_snapshot_dir(install5b)
    rc5b, obj5b, ok5b, out5b, err5b = _upd_run_auto_cli(install5b, ["--allow-no-sha256"])
    check(rc5b == 0 and ok5b and "Traceback" not in out5b + err5b
          and isinstance(obj5b, dict)
          and obj5b.get("status") == "skipped_error"
          and "sha256" in (obj5b.get("error") or "").lower()
          and _upd_snapshot_dir(install5b) == snap5b
          and us.read_local_version(install5b) == "2.4.1",
          "AUTO-5b 缺失 SHA256 且显式传 --allow-no-sha256 仍强制拒绝并返回 skipped_error，原目录无损",
          "rc=%r ok=%r obj=%r err=%r" % (rc5b, ok5b, obj5b, err5b))

    # 5c-1：manifest.json 配置占位地址 example.com（确认在发网前由 choose_manifest_url 本地拦截）
    install5c1 = _upd_make_install_dir(
        Path(d5) / "case_5c_placeholder",
        version="2.4.1",
        manifest_url="https://example.com/manifest.json",
        user_meta={"user": "5c1-用户", "keep": True},
    )
    snap5c1 = _upd_snapshot_dir(install5c1)
    # 先在进程内确认绝不触达 fetch_bytes，再走真实 CLI 子进程验证单行 JSON 与退出码 0
    saved_env5c = {
        k: os.environ.get(k)
        for k in ("DWG_AUDIT_NO_AUTO_UPDATE", "DWG_AUDIT_MANIFEST_URL")
    }
    try:
        os.environ.pop("DWG_AUDIT_NO_AUTO_UPDATE", None)
        os.environ.pop("DWG_AUDIT_MANIFEST_URL", None)
        args5c = us.build_parser().parse_args(["--auto", "--install-dir", str(install5c1)])
        local5c = us.read_json(us.local_manifest_path(install5c1))
        with mock.patch.object(us, "fetch_bytes", side_effect=AssertionError("placeholder must not fetch")):
            inproc5c = us.do_auto_update(args5c, install5c1, local5c)
    finally:
        for k, v in saved_env5c.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    rc5c1, obj5c1, ok5c1, out5c1, err5c1 = _upd_run_auto_cli(install5c1)
    check(inproc5c.get("status") == "skipped_error"
          and "占位地址" in (inproc5c.get("error") or "")
          and rc5c1 == 0 and ok5c1 and "Traceback" not in out5c1 + err5c1
          and isinstance(obj5c1, dict)
          and obj5c1.get("status") == "skipped_error"
          and "占位地址" in (obj5c1.get("error") or "")
          and _upd_snapshot_dir(install5c1) == snap5c1,
          "AUTO-5c 占位地址 example.com 在发网前即拦截并返回 skipped_error，原目录完好无损",
          "inproc=%r rc=%r ok=%r obj=%r err=%r" % (inproc5c, rc5c1, ok5c1, obj5c1, err5c1))

    # 5c-1b：显式 --manifest-url（https/http）与 DWG_AUDIT_MANIFEST_URL 占位域名统一本地拦截（不发外网请求）
    placeholder_https = "https://example.com/dwg-audit/manifest.json"
    placeholder_http = "http://example.com/dwg-audit/manifest.json"
    install5c_exp = _upd_make_install_dir(
        Path(d5) / "case_5c_explicit_placeholder",
        version="2.4.1",
        manifest_url=bad_sha_uri,
        user_meta={"user": "5c1b-用户", "keep": True},
    )
    snap5c_exp = _upd_snapshot_dir(install5c_exp)

    # 进程内 mock fetch_bytes / urlopen，验证 --auto / --check / --update / fetch_bytes 全部在本地拦截
    inproc_ph_results = []
    saved_env5cb = {
        k: os.environ.get(k)
        for k in ("DWG_AUDIT_NO_AUTO_UPDATE", "DWG_AUDIT_MANIFEST_URL")
    }
    try:
        os.environ.pop("DWG_AUDIT_NO_AUTO_UPDATE", None)
        os.environ.pop("DWG_AUDIT_MANIFEST_URL", None)
        local5cb = us.read_json(us.local_manifest_path(install5c_exp))
        with mock.patch.object(us.urllib.request, "urlopen",
                               side_effect=AssertionError("placeholder must never call urlopen")):
            with mock.patch.object(us, "fetch_bytes",
                                   side_effect=AssertionError("placeholder must not reach fetch_bytes")):
                for url_cand in (placeholder_https, placeholder_http):
                    a_auto = us.build_parser().parse_args([
                        "--auto", "--install-dir", str(install5c_exp), "--manifest-url", url_cand,
                    ])
                    res_a = us.do_auto_update(a_auto, install5c_exp, local5cb)
                    inproc_ph_results.append(("auto:" + url_cand, res_a.get("status"), res_a.get("error") or ""))

                    for flag_list, tag in (
                        (["--check", "--install-dir", str(install5c_exp), "--manifest-url", url_cand], "check"),
                        (["--update", "--yes", "--install-dir", str(install5c_exp), "--manifest-url", url_cand], "update"),
                    ):
                        a_mode = us.build_parser().parse_args(flag_list)
                        try:
                            if tag == "check":
                                us.do_check(a_mode, install5c_exp, local5cb)
                            else:
                                us.do_update(a_mode, install5c_exp, local5cb)
                            inproc_ph_results.append((tag + ":" + url_cand, "no_error", ""))
                        except us.UpdateError as exc:
                            inproc_ph_results.append((tag + ":" + url_cand, "UpdateError", str(exc)))

                # 环境变量 DWG_AUDIT_MANIFEST_URL 同样拦截
                os.environ["DWG_AUDIT_MANIFEST_URL"] = placeholder_https
                a_env = us.build_parser().parse_args(["--auto", "--install-dir", str(install5c_exp)])
                res_env = us.do_auto_update(a_env, install5c_exp, local5cb)
                inproc_ph_results.append(("env_auto", res_env.get("status"), res_env.get("error") or ""))
                os.environ.pop("DWG_AUDIT_MANIFEST_URL", None)

            # 直接调用 fetch_bytes（例如 package_url 指向 example.com）也在本地拦截，绝不触达 urlopen
            for url_cand in (placeholder_https, placeholder_http):
                try:
                    us.fetch_bytes(url_cand, 5)
                    inproc_ph_results.append(("fetch:" + url_cand, "no_error", ""))
                except us.UpdateError as exc:
                    inproc_ph_results.append(("fetch:" + url_cand, "UpdateError", str(exc)))
    finally:
        for k, v in saved_env5cb.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    check(all(
        (st == "skipped_error" if k.startswith(("auto:", "env_auto")) else st == "UpdateError")
        and "占位地址" in msg
        for k, st, msg in inproc_ph_results
    ) and len(inproc_ph_results) == 9,
          "AUTO-5c-exp 进程内验证 --manifest-url(https/http)、DWG_AUDIT_MANIFEST_URL 及 fetch_bytes 全部本地拦截占位域名且绝不触网",
          "results=%r" % (inproc_ph_results,))

    # 真实 CLI 子进程验证 --auto / --check / --update 对 https/http example.com 的拦截行为
    rc5c_https, obj5c_https, ok5c_https, out5c_https, err5c_https = _upd_run_auto_cli(
        install5c_exp, ["--manifest-url", placeholder_https]
    )
    rc5c_http, obj5c_http, ok5c_http, out5c_http, err5c_http = _upd_run_auto_cli(
        install5c_exp, ["--manifest-url", placeholder_http]
    )
    rc5c_env, obj5c_env, ok5c_env, out5c_env, err5c_env = _upd_run_auto_cli(
        install5c_exp, env_overrides={"DWG_AUDIT_MANIFEST_URL": placeholder_https}
    )
    check(rc5c_https == 0 and ok5c_https and err5c_https == ""
          and isinstance(obj5c_https, dict) and obj5c_https.get("status") == "skipped_error"
          and "占位地址" in (obj5c_https.get("error") or "")
          and rc5c_http == 0 and ok5c_http and err5c_http == ""
          and isinstance(obj5c_http, dict) and obj5c_http.get("status") == "skipped_error"
          and "占位地址" in (obj5c_http.get("error") or "")
          and rc5c_env == 0 and ok5c_env and err5c_env == ""
          and isinstance(obj5c_env, dict) and obj5c_env.get("status") == "skipped_error"
          and "占位地址" in (obj5c_env.get("error") or "")
          and _upd_snapshot_dir(install5c_exp) == snap5c_exp,
          "AUTO-5c-exp CLI --auto 传入 --manifest-url(https/http example.com) 与 DWG_AUDIT_MANIFEST_URL 均本地拦截返回 skipped_error(rc=0)",
          "https=(%r,%r,%r) http=(%r,%r,%r) env=(%r,%r,%r)" % (
              rc5c_https, obj5c_https, err5c_https,
              rc5c_http, obj5c_http, err5c_http,
              rc5c_env, obj5c_env, err5c_env))

    update_py_cli = os.path.join(ROOT, "tools", "update_skill.py")
    cli_env_ph = os.environ.copy()
    cli_env_ph.pop("DWG_AUDIT_NO_AUTO_UPDATE", None)
    cli_env_ph.pop("DWG_AUDIT_MANIFEST_URL", None)
    cli_env_ph["PYTHONUTF8"] = "1"
    cli_env_ph["PYTHONIOENCODING"] = "utf-8"
    cp_chk_ph = subprocess.run(
        [sys.executable, update_py_cli, "--check", "--install-dir", str(install5c_exp),
         "--manifest-url", placeholder_https],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, env=cli_env_ph, timeout=15,
    )
    cp_upd_ph = subprocess.run(
        [sys.executable, update_py_cli, "--update", "--yes", "--install-dir", str(install5c_exp),
         "--manifest-url", placeholder_http],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, env=cli_env_ph, timeout=15,
    )
    check(cp_chk_ph.returncode == 1 and "占位地址" in cp_chk_ph.stderr
          and cp_upd_ph.returncode == 1 and "占位地址" in cp_upd_ph.stderr
          and _upd_snapshot_dir(install5c_exp) == snap5c_exp,
          "AUTO-5c-exp CLI --check/--update 传入 --manifest-url(https/http example.com) 均本地拒绝(rc=1)且不改目录",
          "chk=(%r,%r) upd=(%r,%r)" % (cp_chk_ph.returncode, cp_chk_ph.stderr,
                                       cp_upd_ph.returncode, cp_upd_ph.stderr))

    # 5c-2：不可达本地 file:// 路径
    unreach_uri = (Path(d5) / "missing_dir" / "manifest.json").resolve().as_uri()
    install5c2 = _upd_make_install_dir(
        Path(d5) / "case_5c_unreachable",
        version="2.4.1",
        manifest_url=unreach_uri,
        user_meta={"user": "5c2-用户", "keep": True},
    )
    snap5c2 = _upd_snapshot_dir(install5c2)
    rc5c2, obj5c2, ok5c2, out5c2, err5c2 = _upd_run_auto_cli(install5c2)
    check(rc5c2 == 0 and ok5c2 and "Traceback" not in out5c2 + err5c2
          and isinstance(obj5c2, dict)
          and obj5c2.get("status") == "skipped_error"
          and bool(obj5c2.get("error"))
          and _upd_snapshot_dir(install5c2) == snap5c2,
          "AUTO-5c 不可达本地 file:// 路径返回退出码 0 + 单行 JSON status=skipped_error，原目录无损",
          "rc=%r ok=%r obj=%r err=%r" % (rc5c2, ok5c2, obj5c2, err5c2))

    # 5d：zip 内版本与 manifest 声明版本不一致触发自动回滚
    mismatch_zip = remote5 / "dwg-audit-mismatch.zip"
    mismatch_sha = _upd_make_release_zip(
        mismatch_zip,
        version="2.4.9",
        extra_files={"wrong_ver_file.txt": "should-be-rolled-back"},
    )
    mismatch_uri = _upd_write_remote_manifest(
        remote5 / "manifest_mismatch.json",
        version="2.4.2",
        package_url=mismatch_zip.resolve().as_uri(),
        sha256=mismatch_sha,
    )
    install5d_parent = Path(d5) / "case_5d_rollback"
    install5d = _upd_make_install_dir(
        install5d_parent,
        version="2.4.1",
        manifest_url=mismatch_uri,
        user_meta={"user": "5d-回滚用户", "items": [1, 2, 3]},
        extra_files={"orig_5d.txt": "intact-after-rollback"},
    )
    sibling5d = install5d_parent / "other-skill"
    sibling5d.mkdir(parents=True, exist_ok=True)
    (sibling5d / "SKILL.md").write_text("# unrelated sibling skill\n", encoding="utf-8")
    snap5d = _upd_snapshot_dir(install5d)
    snap5d_sib = _upd_snapshot_dir(sibling5d)
    rc5d, obj5d, ok5d, out5d, err5d = _upd_run_auto_cli(install5d)
    check(rc5d == 0 and ok5d and "Traceback" not in out5d + err5d
          and isinstance(obj5d, dict)
          and obj5d.get("status") == "skipped_error"
          and "回滚" in (obj5d.get("error") or "")
          and "版本不一致" in (obj5d.get("error") or ""),
          "AUTO-5d zip 内版本(2.4.9)与 manifest 声明(2.4.2)不一致触发回滚并返回 skipped_error",
          "rc=%r ok=%r obj=%r err=%r" % (rc5d, ok5d, obj5d, err5d))
    check(_upd_snapshot_dir(install5d) == snap5d
          and us.read_local_version(install5d) == "2.4.1"
          and not (install5d / "wrong_ver_file.txt").exists()
          and json.loads((install5d / "_user_meta.json").read_text(encoding="utf-8"))
              == {"user": "5d-回滚用户", "items": [1, 2, 3]},
          "AUTO-5d 回滚后原安装目录全部文件（含 _user_meta.json）与版本号 2.4.1 完好无损",
          "ver=%r exists_wrong=%r" % (us.read_local_version(install5d),
                                      (install5d / "wrong_ver_file.txt").exists()))

    leftovers5d = [
        n for n in os.listdir(install5d_parent)
        if n.startswith(("dwg-audit.bak-", "dwg-audit.old-", "dwg-audit.failed-",
                         ".dwg-audit-download-", ".dwg-audit-stage-"))
    ]
    check(leftovers5d == [] and _upd_snapshot_dir(sibling5d) == snap5d_sib,
          "AUTO-5d 回滚后自动清理父目录内 .bak-/.failed-/.old- 残骸且不触碰同级无关技能目录",
          "leftovers=%r parent_entries=%r" % (leftovers5d, os.listdir(install5d_parent)))

    # 5d-2：传入 --no-clean 时，回滚后原目录完好且按约定保留 .bak-/.failed- 残骸供排查
    install5d_nc_parent = Path(d5) / "case_5d_rollback_noclean"
    install5d_nc = _upd_make_install_dir(
        install5d_nc_parent,
        version="2.4.1",
        manifest_url=mismatch_uri,
        user_meta={"user": "5d-nc-用户", "keep": True},
        extra_files={"orig_5d_nc.txt": "intact-nc"},
    )
    snap5d_nc = _upd_snapshot_dir(install5d_nc)
    rc5d_nc, obj5d_nc, ok5d_nc, out5d_nc, err5d_nc = _upd_run_auto_cli(install5d_nc, ["--no-clean"])
    nc_entries = os.listdir(install5d_nc_parent)
    has_bak_nc = any(n.startswith("dwg-audit.bak-") for n in nc_entries)
    has_failed_nc = any(n.startswith("dwg-audit.failed-") for n in nc_entries)
    check(rc5d_nc == 0 and ok5d_nc and "Traceback" not in out5d_nc + err5d_nc
          and isinstance(obj5d_nc, dict)
          and obj5d_nc.get("status") == "skipped_error"
          and _upd_snapshot_dir(install5d_nc) == snap5d_nc
          and us.read_local_version(install5d_nc) == "2.4.1"
          and has_bak_nc and has_failed_nc,
          "AUTO-5d --no-clean 回滚后原目录保持 2.4.1 完好且按约定保留 .bak-/.failed- 残骸不清理",
          "rc=%r obj=%r entries=%r" % (rc5d_nc, obj5d_nc, nc_entries))

    # 5d-3：回滚清理自身抛出异常时由 try/except 兜底，绝不影响 skipped_error 返回
    install5d_guard = _upd_make_install_dir(
        Path(d5) / "case_5d_clean_guard",
        version="2.4.1",
        manifest_url=mismatch_uri,
        user_meta={"user": "5d-guard-用户"},
    )
    snap5d_guard = _upd_snapshot_dir(install5d_guard)
    saved_env5dg = {
        k: os.environ.get(k)
        for k in ("DWG_AUDIT_NO_AUTO_UPDATE", "DWG_AUDIT_MANIFEST_URL")
    }
    try:
        os.environ.pop("DWG_AUDIT_NO_AUTO_UPDATE", None)
        os.environ.pop("DWG_AUDIT_MANIFEST_URL", None)
        args5dg = us.build_parser().parse_args(["--auto", "--install-dir", str(install5d_guard)])
        local5dg = us.read_json(us.local_manifest_path(install5d_guard))
        with mock.patch.object(us, "cleanup_old_versions", side_effect=RuntimeError("mock cleanup failure")):
            res5dg = us.do_auto_update(args5dg, install5d_guard, local5dg)
    finally:
        for k, v in saved_env5dg.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check(isinstance(res5dg, dict)
          and res5dg.get("status") == "skipped_error"
          and "回滚" in (res5dg.get("error") or "")
          and _upd_snapshot_dir(install5d_guard) == snap5d_guard,
          "AUTO-5d 回滚路径 cleanup_old_versions 抛异常时由 try/except 兜底，不影响 skipped_error 返回",
          "res=%r" % (res5dg,))

    # --- 组 6：resolve_timeouts ---
    parser = us.build_parser()
    args_auto_def = parser.parse_args(["--auto"])
    args_auto_30 = parser.parse_args(["--auto", "--timeout", "30"])
    args_auto_0 = parser.parse_args(["--auto", "--timeout", "0"])
    args_norm_def = parser.parse_args(["--check"])
    args_norm_45 = parser.parse_args(["--update", "--yes", "--timeout", "45"])

    check(args_auto_def.timeout is None
          and us.resolve_timeouts(args_auto_def, auto=True) == (10, 120),
          "AUTO-6 resolve_timeouts --auto 未传 --timeout 时默认返回 (check=10, download=120)",
          "got=%r" % (us.resolve_timeouts(args_auto_def, auto=True),))
    check(us.resolve_timeouts(args_auto_30, auto=True) == (30, 30)
          and us.resolve_timeouts(args_auto_0, auto=True) == (1, 1),
          "AUTO-6 resolve_timeouts --auto 显式传 --timeout 时覆盖生效（30->(30,30)，0->下限钳位(1,1)）",
          "t30=%r t0=%r" % (us.resolve_timeouts(args_auto_30, auto=True),
                            us.resolve_timeouts(args_auto_0, auto=True)))
    check(args_norm_def.timeout is None
          and us.resolve_timeouts(args_norm_def, auto=False) == (30, 30)
          and us.resolve_timeouts(args_norm_45, auto=False) == (45, 45),
          "AUTO-6 resolve_timeouts 普通模式默认返回 (30, 30)，显式 --timeout 45 返回 (45, 45)",
          "def=%r t45=%r" % (us.resolve_timeouts(args_norm_def, auto=False),
                             us.resolve_timeouts(args_norm_45, auto=False)))


# --------------------------------------------------------------------------
# 用例 35：v2.5.0 — R17 三视图总体尺寸核对（三轴判定 / 工艺口径差 / 摘要字段）
# --------------------------------------------------------------------------
def _r17_doc(views):
    """造一页带视图标题与总体尺寸标注的图：views=[(x0, y0, w, h, title), ...]。"""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    blk = doc.blocks.new("回归图框-2026")
    blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("回归图框-2026", (0, 0))
    for x0, y0, w, h, title in views:
        add_dim(msp, (x0, y0), (x0 + w, y0), (x0, y0 - 100), 0)
        add_dim(msp, (x0, y0), (x0, y0 + h), (x0 + w / 2, y0 + h / 2), 90)
        add_text(msp, title, x0 + w / 2, y0 + h + 80)
    return doc


def _r17_check(doc, outdir):
    write_pages(outdir, [(0, 0, PAGE_W, PAGE_H)])
    facts = analyze(doc, outdir)
    with open(os.path.join(outdir, "facts_summary.json"), encoding="utf-8") as fh:
        summary = json.load(fh)
    checks = facts.get("view_dim_checks") or []
    return (checks[0] if checks else {}), (summary.get("view_dim_checks") or [])


@case
def test_v250_r17_three_axis_and_verdict():
    """R17：视图按几何聚类绑定视图类型，总高多数派不一致判 mismatch 且候选带 axis/diff（只提示不判红）。"""
    d = workdir("r17-mismatch")
    doc = _r17_doc([(700, 1200, 500, 2395, "立面图"),
                    (1800, 1200, 500, 2395, "结构图"),
                    (2900, 1200, 500, 2380, "剖面图")])
    c, s = _r17_check(doc, d)
    check(c.get("conclusion") == "r17" and c.get("verdict") == "mismatch" and c.get("ok") is False,
          "R17 页级 verdict=mismatch 且 conclusion=r17",
          "verdict=%r conclusion=%r" % (c.get("verdict"), c.get("conclusion")))
    vtypes = {v.get("view_type") for v in c.get("views") or []}
    check(vtypes == {"立面图", "结构图", "剖面图"},
          "R17 视图标题绑定为立面/结构/剖面",
          "view_types=%r" % vtypes)
    hcheck = [k for k in c.get("checks") or [] if k.get("axis") == "height"]
    check(bool(hcheck) and hcheck[0].get("verdict") == "mismatch",
          "R17 高平齐检查判 mismatch",
          "checks=%r" % (c.get("checks"),))
    cands = c.get("candidates") or []
    check(any(x.get("axis") == "height" and x.get("verdict") == "mismatch"
              and x.get("confidence") == "high" and x.get("diff") == 15.0
              and 2380.0 in (x.get("views") or {}).values() for x in cands),
          "R17 候选带 axis/verdict/confidence/diff 与错值 2380",
          "candidates=%r" % cands)
    check(all(x.get("level") == "提示" and x.get("confirmed") is False for x in cands)
          and bool(cands),
          "R17 候选仍是「提示」且未确认，不写入红线",
          "candidates=%r" % cands)
    check(bool(s) and s[0].get("verdict") == "mismatch"
          and isinstance(s[0].get("checks"), int) and s[0]["checks"] >= 1
          and any(k.get("axis") == "height" for k in c.get("checks") or []),
          "R17 facts_summary 摘要保留 verdict 与核对计数",
          "summary=%r" % s)


@case
def test_v250_r17_craft_offset_need_confirm():
    """R17：1 对 1 差值落入工艺口径差区间时降为 need_confirm 并标 possible_craft_offset。"""
    d = workdir("r17-craft")
    doc = _r17_doc([(700, 1200, 500, 2395, "立面图"),
                    (1800, 1200, 500, 2375, "结构图")])
    c, _ = _r17_check(doc, d)
    cands = c.get("candidates") or []
    check(c.get("verdict") == "need_confirm",
          "R17 工艺口径差页级 verdict=need_confirm",
          "verdict=%r" % c.get("verdict"))
    check(any(x.get("axis") == "height" and x.get("verdict") == "need_confirm"
              and x.get("possible_craft_offset") is True and x.get("diff") == 20.0
              and x.get("confidence") == "medium" for x in cands),
          "R17 差值 20mm 标 possible_craft_offset 且降为 medium/need_confirm",
          "candidates=%r" % cands)


@case
def test_v250_r17_depth_axis():
    """R17：俯视图垂直总深与侧视图水平总深不一致时出「宽相等」depth 候选。"""
    d = workdir("r17-depth")
    doc = _r17_doc([(700, 1200, 500, 2395, "俯视图"),
                    (1800, 1200, 500, 2395, "侧视图")])
    c, _ = _r17_check(doc, d)
    cands = c.get("candidates") or []
    check(any(x.get("axis") == "depth" and "宽相等" in (x.get("rule") or "")
              and x.get("diff") == 1895.0 for x in cands),
          "R17 宽相等核对检出 depth 轴候选",
          "candidates=%r" % cands)


@case
def test_r17_direct_totals_only():
    """内空未计板厚，三视图对应总尺寸仍然可比。真实总深差不能被 18 mm 规则吞掉。"""
    for depth in (800, 802, 818, 820):
        doc = _r17_doc([(700, 1250, 1527, 928, "A面立面图"),
                        (700, 2750, 1527, 800, "A面俯视图"),
                        (2950, 1250, depth, 928, "A面侧视图")])
        msp = doc.modelspace()
        # 横向内空留出板件间隔，没有标注板厚。竖向局部尺寸也不要求凑足总高。
        for x, w in ((718, 625), (1361, 625), (2004, 167), (2189, 20)):
            add_dim(msp, (x, 1250), (x + w, 1250), (x, 1200), 0)
        for y, h in ((1250, 40), (1308, 381), (1707, 393), (2118, 60)):
            add_dim(msp, (700, y), (700, y + h), (760, y), 90)
        d = workdir("r17-openings")
        c, s = _r17_check(doc, d)
        values = {k["axis"]: sorted(k["values"].values()) for k in c["checks"]}
        check(values == {"width": [1527, 1527], "height": [928, 928], "depth": [800, depth]},
              "R17 只比较三视图直接标注的宽高深，侧视深 %d" % depth, repr(values))
        if depth <= 802:
            check(c["ok"] and not c["candidates"] and not s[0].get("candidates"),
                  "内空缺少板厚且总尺寸在容差内，不出任何差额提示（%d）" % depth, repr(s))
        else:
            check([(k["axis"], k["diff"], k["level"]) for k in c["candidates"]]
                  == [("depth", depth - 800, "提示")] and s[0]["verdict"] == "need_confirm",
                  "跨视图真实总深差 %d mm 仍需复核" % (depth - 800), repr(s))
    for file in ("facts.json", "facts_summary.json"):
        with open(os.path.join(d, file), encoding="utf-8") as fh:
            policy = json.load(fh)["scope"].get("dimension_check", "")
        check("三视图" in policy and "不求和" in policy and "不扣分" in policy,
              "%s 带出尺寸核对及评分口径" % file, policy)


@case
def test_r17_visible_dimension_text():
    """同样的几何跨度，直接标出的数字不同则提示，空白或占位符不参与。"""
    for text, expected in (("820", [20]), ("820 mm", [20]), ("-", []), (" ", [])):
        doc = _r17_doc([(700, 2750, 1527, 800, "俯视图")])
        msp = doc.modelspace()
        add_text(msp, "侧视图", 3350, 2258)
        add_dim(msp, (2950, 1250), (2950, 2178), (2990, 1250), 90)
        add_dim(msp, (2950, 1250), (3750, 1250), (2950, 1150), 0, text=text)
        c, s = _r17_check(doc, workdir("r17-visible"))
        check([k["diff"] for k in c["candidates"]] == expected
              and s[0]["checked_axes"] == (["depth"] if expected else []),
              "侧视跨度 800，按图面标注 %r 核对总深" % text, repr(c))


@case
def test_r17_no_inferred_total():
    """没有总尺寸时，不能取最大一段、反推板厚或把隐藏数值当总尺寸。"""
    doc = _r17_doc([(700, 2750, 1527, 800, "俯视图"),
                    (2950, 1250, 800, 928, "侧视图")])
    msp = doc.modelspace()
    add_text(msp, "立面图", 1450, 2258)
    add_dim(msp, (700, 1250), (700, 2178), (740, 1250), 90)
    # 最长分段覆盖超过 70%，但仍非总宽。18 板件以 DXF 空格隐藏。
    for x, w in ((718, 1145), (1863, 18), (1881, 328)):
        add_dim(msp, (x, 1250), (x + w, 1250), (x, 1200), 0, text=" " if w == 18 else "<>")
    for hidden in (False, True):
        if hidden:
            add_dim(msp, (700, 1250), (2227, 1250), (700, 1150), 0, text=" ")
        c, s = _r17_check(doc, workdir("r17-segments"))
        check(not c["candidates"] and s[0].get("checked_axes") == ["depth", "height"]
              and all(v["overall_w"] is None for v in c["views"] if v["view_type"] == "立面图"),
              "总宽%s时跳过该方向，仍核对高深" % ("隐藏" if hidden else "未标"), repr(c))

    # 俯视只有两段内空，不能从多深分支重新引入局部尺寸。
    doc = _r17_doc([(2950, 1250, 800, 928, "侧视图")])
    msp = doc.modelspace()
    add_text(msp, "俯视图", 1450, 3630)
    add_dim(msp, (700, 2750), (2227, 2750), (700, 2650), 0)
    for y, h in ((2768, 410), (3196, 336)):
        add_dim(msp, (700, y), (700, y + h), (740, y), 90)
    c, s = _r17_check(doc, workdir("r17-split-depth"))
    check(c["checks"] == [] and not c["candidates"] and s[0]["checked_axes"] == [],
          "无可比总深时不把内空分段当作多深柜的备选深度", repr(c))

    doc = _r17_doc([(700, 2750, 1527, 800, "A面俯视图"),
                    (2950, 1250, 820, 928, "B面侧视图"),
                    (700, 1250, 1427, 928, "A面立面图")])
    c, s = _r17_check(doc, workdir("r17-face"))
    check(s[0]["checked_axes"] == ["width"] and
          [(k["axis"], k["diff"]) for k in c["candidates"]] == [("width", 100)],
          "只比较 A 面对应总宽，不混入 B 面侧视尺寸", repr(s))


@case
def test_blank_board_dimension_render():
    """隐藏板厚文字且没有文字中点时，分页和视觉复核都要保留原线条与空白。"""
    import render_pages
    import visual_verify

    d = workdir("blank-board")
    src = os.path.join(d, "drawing.dxf")
    doc = new_doc()
    add_page(doc)
    add_dim(doc.modelspace(), (700, 1200), (718, 1200), (700, 1100), 0, text=" ")
    add_dim(doc.modelspace(), (718, 1200), (1343, 1200), (718, 1100), 0, text="")
    doc.saveas(src)
    box = (0, 0, PAGE_W, PAGE_H)
    write_pages(d, [box])
    try:
        rendered = render_pages._doc(src)
        board, opening = rendered.modelspace().query("DIMENSION")
        parts = list(board.virtual_entities())
        check(any(e.dxftype() == "LINE" for e in parts)
              and not any(e.dxftype() in ("TEXT", "MTEXT") for e in parts)
              and audit._dim_geom(board)["value"] is None and audit._dim_geom(opening)["value"] == 625,
              "空格隐藏的 18 板厚保留尺寸线，空串自动尺寸照常参与核对")
        img = os.path.join(d, "img")
        render_pages._render_page((src, img, 1, list(range(len(rendered.modelspace()))), box))
        check(all(os.path.getsize(os.path.join(img, "page1%s.svg" % suffix)) > 0
                  for suffix in ("", "_night", "_blue")), "板厚留空可生成三套分页矢量图")
        with contextlib.redirect_stdout(io.StringIO()):
            visual_verify.run(None, d, auto=False, pages=[1], dpi=72)
        check(os.path.getsize(os.path.join(d, "visual", "page1_full.png")) > 0,
              "板厚留空可生成复核图")
        original = ezdxf.readfile(src).modelspace().query("DIMENSION")[0]
        check(original.dxf.text == " " and original.dxf.text_midpoint is None, "渲染未回写原图")
    finally:
        render_pages._DOCS.pop(src, None)


@case
def test_no_opening_sum_in_report():
    d = workdir("no-opening-sum")

    def validate(data):
        with open(os.path.join(d, "report.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return validate_report.validate(d)[0]

    data = _report()
    data["scores"][1]["note"] = "B2 结构图顶部链 625+625+167+20=1437 较 1527 缺 90"
    data["scores"][3]["note"] = "内空尺寸之和与总宽不一致，扣 D2"
    data["issues"] = [{"clause": "D5", "where": "第1页", "sev": "提示", "problem": "尺寸链不闭合"}]
    data["manual"] = ["请核对内空相加是否等于总尺寸"]
    data["line"] = "18 mm 板厚未标，扣 2 分"
    data["page_notes"] = {"1": ["立面图 928=40+888，闭合"]}
    errors = validate(data)
    for path in ("line", "scores[1].note", "scores[3].note", "issues[0].problem", "manual[0]", "page_notes.1[0]"):
        check(any(path in err and "求和" in err for err in errors),
              "报告校验拦截 %s 中的内空求和判定" % path, repr(errors))

    data = _report()
    data["scores"][1]["note"] = "分段尺寸标注到位，B1 至 B5 满分 7+8+8+9+3=35。内空不求和，三视图总宽一致。"
    data["scores"][3]["note"] = "内空已分别标注，不要求内空之和等于总宽。另一处切角未标。"
    data["issues"] = [{"clause": "R17", "where": "第1页", "sev": "提示",
                       "problem": "俯视总深 800 与侧视总深 820 相差 20 mm", "fix": "核对基准"}]
    data["manual"] = ["门和内空标在内侧，总尺寸标在外侧，18 mm 板厚允许留空"]
    errors = validate(data)
    check(not errors, "报告允许三视图真实差异、独立标注检查及正常分值加法", repr(errors))


# --------------------------------------------------------------------------
# 用例 38：v2.5.0 — A1 图框插入缩放上限判定与特批放宽
# --------------------------------------------------------------------------
def _a1_doc(xs=1.0, ys=None, with_frame=True):
    ys = xs if ys is None else ys
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    if with_frame:
        blk = doc.blocks.new("泛微图框-2026新")
        blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
        ref = doc.modelspace().add_blockref("泛微图框-2026新", (0, 0))
        ref.dxf.xscale = xs
        ref.dxf.yscale = ys
    return doc


def _a1_facts(doc, outdir, overrides_dir=None):
    # 页框取自图框 INSERT 的实际插入缩放：标注 40× 时页框也是 40×，否则缩放后的图框中心落在页外归到第 0 页。
    scales = [max(float(i.dxf.get("xscale", 1.0)), float(i.dxf.get("yscale", 1.0)))
              for i in doc.modelspace().query("INSERT") if "图框" in i.dxf.name]
    k = max(scales) if scales else 1.0
    write_pages(outdir, [(0, 0, PAGE_W * k, PAGE_H * k)])
    facts, _summary = _analyze_ov(doc, outdir, overrides_dir=overrides_dir,
                                  file_label="客户甲-图纸")
    return facts


@case
def test_v250_a1_frame_scale_and_override():
    """A1：图框 INSERT 缩放可小不可大，超 30× 记入 scale_exceeded_pages；非等比单独记且不进超限页。"""
    d = workdir("a1-scale")
    f = _a1_facts(_a1_doc(40.0), os.path.join(d, "s40"))
    t = f.get("template") or {}
    check(t.get("scale_limit") == 30.0 and t.get("scale_tolerance") == 0.05
          and t.get("scale_exceeded_pages") == [1] and t.get("scale_ok") is False,
          "A1：40× 等比缩放记入 scale_exceeded_pages 且 scale_ok=False",
          "template=%r" % t)
    check(bool(t.get("frame_scales")) and t["frame_scales"][0].get("scale") == 40.0
          and t["frame_scales"][0].get("ok") is False,
          "A1：frame_scales 记录每页 scale 与 ok=False",
          "frame_scales=%r" % t.get("frame_scales"))

    t = _a1_facts(_a1_doc(1.0), os.path.join(d, "s1")).get("template") or {}
    check(t.get("scale_exceeded_pages") == [] and t.get("scale_ok") is True,
          "A1：1× 正常缩放不超限",
          "template=%r" % t)

    t = _a1_facts(_a1_doc(40.0, 1.0), os.path.join(d, "sn")).get("template") or {}
    check(t.get("non_uniform_scale_pages") == [1] and t.get("scale_exceeded_pages") == [],
          "A1：非等比缩放单独记入 non_uniform_scale_pages，且不进可放宽的超限页",
          "template=%r" % t)

    od = os.path.join(d, "ov")
    os.makedirs(od, exist_ok=True)
    _write_json(os.path.join(od, "a1.json"),
                _ov_rule(rid="OVR-A1-V250", rules={"A1": {"max_frame_scale": 45.0}},
                         expires_at="2026-09-01"))
    f = _a1_facts(_a1_doc(40.0), os.path.join(d, "sov"), overrides_dir=od)
    t = f.get("template") or {}
    check(t.get("scale_exceeded_pages") == [] and t.get("scale_ok") is True
          and t.get("raw_scale_exceeded_pages") == [1] and t.get("scale_overridden") is True,
          "A1 特批：45× 上限放行第1页并保留 raw_* 双轨原值",
          "template=%r" % t)
    eff = [o for o in (f.get("active_overrides") or []) if o.get("id") == "OVR-A1-V250"]
    check(bool(eff) and any(e.get("clause") == "A1" for e in eff[0].get("applied_effects") or []),
          "A1 特批：applied_effects 记录 A1 条款",
          "active=%r" % (f.get("active_overrides"),))

    t = _a1_facts(_a1_doc(with_frame=False), os.path.join(d, "snone"),
                  overrides_dir=od).get("template") or {}
    check(t.get("frame_state") == "none" and not t.get("scale_overridden"),
          "A1 特批：frame_state=none 绝不放宽",
          "template=%r" % t)


@case
def test_v250_a1_override_validation():
    """A1.max_frame_scale 参数边界与越权子键 Fail-Closed。"""
    d = workdir("a1-valid")
    od = os.path.join(d, "ov")
    os.makedirs(od, exist_ok=True)
    cases = [
        ("ok45", {"max_frame_scale": 45.0}, None),
        ("ok30", {"max_frame_scale": 30.0}, None),
        ("ok60", {"max_frame_scale": 60.0}, None),
        ("low", {"max_frame_scale": 20.0}, "invalid_a1_range"),
        ("high", {"max_frame_scale": 70.0}, "invalid_a1_range"),
        ("bool", {"max_frame_scale": True}, "invalid_a1"),
        ("unknown", {"foo": 1}, "invalid_a1"),
        ("forbid", {"allow_none": True}, "forbidden_rule"),
    ]
    for tag, rules, _code in cases:
        _write_json(os.path.join(od, "%s.json" % tag),
                    _ov_rule(rid="OVR-A1-%s" % tag.upper(), rules={"A1": rules}))
    cands, diags = overrides.load_overrides(overrides_dir=od, as_of="2026-03-15",
                                            warn_stdout=False)
    by_id = {x.get("id", ""): x for x in diags}
    loaded_ids = {c["id"] for c in cands}
    check({"OVR-A1-OK45", "OVR-A1-OK30", "OVR-A1-OK60"} <= loaded_ids,
          "A1.max_frame_scale 合法边界 [30,60] 全部加载",
          "loaded=%r" % sorted(loaded_ids))
    for tag, _rules, want_code in cases:
        if want_code is None:
            continue
        dg = by_id.get("OVR-A1-%s" % tag.upper()) or {}
        check(dg.get("status") == "invalid" and dg.get("code") == want_code,
              "A1 覆盖越界/越权被拒载：%s -> %s" % (tag, want_code),
              "diag=%r" % dg)
    ctx = {"file_name": "客户甲-图纸", "order_nos": [], "customers": [],
           "projects": [], "drawing_titles": []}
    _active, merged = overrides.match_overrides(cands, ctx)
    check((merged.get("scalars") or {}).get("A1.max_frame_scale", {}).get("value")
          in (30.0, 45.0, 60.0),
          "A1.max_frame_scale 以标量形式进入 merged.scalars",
          "scalars=%r" % (merged.get("scalars"),))


# --------------------------------------------------------------------------
# 用例 39：lite 版开工自动替换为完整版（bundle 元数据 + 同版本升级 + 防环 + 护栏）
# --------------------------------------------------------------------------
@case
def test_lite_auto_upgrade_to_full():
    from pathlib import Path
    from unittest import mock
    import update_skill as us
    import package_skill as ps
    import publish_release as pr

    # --- 1) bundle 元数据助手 ---
    check(ps.bundle_kind(True) == "full" and ps.bundle_kind(False) == "lite",
          "LITE-1 package_skill.bundle_kind 正确区分 full/lite")
    check(pr.bundle_from_zip_name("dwg-audit-2.5.0.zip") == "full"
          and pr.bundle_from_zip_name("dwg-audit-2.5.0-lite.zip") == "lite"
          and pr.bundle_from_zip_name("dwg-audit-2.5.0-lite-wrapped.zip") == "lite",
          "LITE-1 publish_release.bundle_from_zip_name 覆盖普通/lite/lite-wrapped")

    zdir = workdir("lite-pkg-meta")
    mf = os.path.join(zdir, "manifest.json")
    with open(mf, "w", encoding="utf-8") as fh:
        json.dump({"name": "dwg-audit", "version": "2.5.0",
                   "update": {"auto_update": True}}, fh)
    b_lite = json.loads(ps.manifest_bytes_for_bundle(mf, False).decode("utf-8"))
    b_full = json.loads(ps.manifest_bytes_for_bundle(mf, True).decode("utf-8"))
    check(b_lite.get("bundle", {}).get("kind") == "lite"
          and b_lite["bundle"]["vendor"] == []
          and b_lite.get("version") == "2.5.0"
          and b_full.get("bundle", {}).get("kind") == "full",
          "LITE-1 package_skill 打包时改写 bundle.kind 且保留其他字段",
          "lite=%r full=%r" % (b_lite, b_full))

    with mock.patch.object(pr, "api", return_value=(200, {"sha": "x"})):
        pub = pr.write_manifest("lxj5820/dwg-audit", "token", "2.5.0",
                                "https://example.invalid/a.zip", "abc", True,
                                "dwg-audit-2.5.0-lite.zip")
    check((pub.get("bundle") or {}).get("kind") == "lite",
          "LITE-1 publish_release.write_manifest 按 zip 名写入 bundle.kind=lite",
          "pub=%r" % pub)

    # --- 2) 同版本 lite→full 端到端 ---
    d = workdir("lite-up-full")
    remote = Path(d) / "remote"
    remote.mkdir(parents=True, exist_ok=True)
    zip_full = remote / "dwg-audit-2.5.0.zip"
    # 清单 URI 可先由目标路径算出，再写进 full 包内，确保替换后的第二次 --auto 仍能自查
    uri = (remote / "manifest.json").resolve().as_uri()
    sha = _upd_make_release_zip(
        zip_full, version="2.5.0", bundle_kind="full", manifest_url=uri,
        extra_files={"full_only.txt": "FULL-PAYLOAD",
                     "vendor/cadcraft/cli.exe": "converter"},
    )
    _upd_write_remote_manifest(
        remote / "manifest.json", version="2.5.0",
        package_url=zip_full.resolve().as_uri(), sha256=sha, bundle_kind="full",
    )
    user_meta = {"user": "测试用户乙", "prefs": {"theme": "night"}}
    install = _upd_make_install_dir(
        d, version="2.5.0", bundle_kind="lite", manifest_url=uri,
        user_meta=user_meta, extra_files={"lite_only.txt": "OLD"},
    )

    rc, obj, ok, out, err = _upd_run_auto_cli(install)
    check(rc == 0 and ok and err == "" and "Traceback" not in out + err,
          "LITE-2 同版本 lite→full --auto 静默执行、退出码 0、单行 JSON",
          "rc=%r ok=%r out=%r err=%r" % (rc, ok, out, err))
    check(isinstance(obj, dict) and obj.get("status") == "updated"
          and obj.get("from_version") == "2.5.0" and obj.get("to_version") == "2.5.0"
          and obj.get("bundle_from") == "lite" and obj.get("bundle_to") == "full"
          and obj.get("sha256") == sha,
          "LITE-2 返回 status=updated 且 bundle_from=lite/bundle_to=full（版本不变）",
          "obj=%r" % (obj,))
    new_manifest = json.loads((install / "manifest.json").read_text(encoding="utf-8"))
    check((new_manifest.get("bundle") or {}).get("kind") == "full"
          and (install / "full_only.txt").read_text(encoding="utf-8") == "FULL-PAYLOAD"
          and (install / "vendor" / "cadcraft" / "cli.exe").is_file()
          and not (install / "lite_only.txt").exists(),
          "LITE-2 本地已替换为完整版：新增转换器与 full 专属文件、lite 文件消失",
          "manifest=%r" % new_manifest)
    check(json.loads((install / "_user_meta.json").read_text(encoding="utf-8")) == user_meta,
          "LITE-2 _user_meta.json 在 bundle 替换后完整保留",
          "got=%r want=%r" % (
              json.loads((install / "_user_meta.json").read_text(encoding="utf-8")), user_meta))
    leftovers = [n for n in os.listdir(d)
                 if n.startswith(("dwg-audit.bak-", "dwg-audit.old-", "dwg-audit.failed-",
                                  ".dwg-audit-download-", ".dwg-audit-stage-"))]
    check(leftovers == [],
          "LITE-2 bundle 替换完成后无 .bak-/.old-/.failed- 与临时目录残骸",
          "leftovers=%r" % leftovers)

    # --- 3) 防环：二次 --auto 不再替换 ---
    snap_before = _upd_snapshot_dir(install)
    rc2, obj2, ok2, _, _ = _upd_run_auto_cli(install)
    check(rc2 == 0 and ok2 and obj2.get("status") == "up_to_date"
          and obj2.get("local_bundle") == "full" and obj2.get("remote_bundle") == "full",
          "LITE-3 二次 --auto 判 up_to_date，不再触发 bundle 替换",
          "obj=%r" % obj2)
    check(_upd_snapshot_dir(install) == snap_before,
          "LITE-3 二次 --auto 对安装目录零改动（防环验证）")

    # --- 4) 不触发替换的分支 ---
    def _run_pair(tag, local_kind, local_ver, remote_kind, remote_ver):
        dd = workdir("lite-pair-" + tag)
        rr = Path(dd) / "remote"
        z = rr / ("dwg-audit-%s.zip" % remote_ver)
        sh = _upd_make_release_zip(z, version=remote_ver, bundle_kind=remote_kind)
        u = _upd_write_remote_manifest(rr / "manifest.json", version=remote_ver,
                                       package_url=z.resolve().as_uri(), sha256=sh,
                                       bundle_kind=remote_kind)
        ins = _upd_make_install_dir(dd, version=local_ver, bundle_kind=local_kind,
                                    manifest_url=u)
        _rc, _obj, _ok, _out, _err = _upd_run_auto_cli(ins)
        return _obj or {}

    o1 = _run_pair("full-local", "full", "2.5.0", "lite", "2.5.0")
    o2 = _run_pair("lite-remote", "lite", "2.5.0", "lite", "2.5.0")
    o3 = _run_pair("local-newer", "lite", "2.6.0", "full", "2.5.0")
    check(o1.get("status") == "up_to_date" and o2.get("status") == "up_to_date"
          and o3.get("status") == "up_to_date",
          "LITE-4 full→远端 lite、lite→远端 lite、本地版本更高均不替换/不降级",
          "o1=%r o2=%r o3=%r" % (o1, o2, o3))

    # 历史远端清单无 bundle 字段时按 full 处理，lite 安装仍可升级
    d4 = workdir("lite-legacy-remote")
    rr4 = Path(d4) / "remote"
    z4 = rr4 / "dwg-audit-2.5.0.zip"
    sh4 = _upd_make_release_zip(z4, version="2.5.0")   # 包内也无 bundle → 视为 full
    u4 = _upd_write_remote_manifest(rr4 / "manifest.json", version="2.5.0",
                                    package_url=z4.resolve().as_uri(), sha256=sh4)
    ins4 = _upd_make_install_dir(d4, version="2.5.0", bundle_kind="lite", manifest_url=u4)
    _rc4, o4, _ok4, _, _ = _upd_run_auto_cli(ins4)
    check(o4.get("status") == "updated" and o4.get("bundle_to") == "full",
          "LITE-4 历史远端清单无 bundle 时按 full 处理，lite 安装照常升级",
          "obj=%r" % o4)

    # --- 5) 护栏仍生效 ---
    d5 = workdir("lite-git-guard")
    ins5 = _upd_make_install_dir(d5, version="2.5.0", bundle_kind="lite", manifest_url=uri)
    (ins5 / ".git").mkdir()
    _rc5, o5, _ok5, _, _ = _upd_run_auto_cli(ins5)
    check(o5.get("status") == "skipped_git_repo",
          "LITE-5 lite 安装仍受 .git 开发库护栏保护",
          "obj=%r" % o5)

    d6 = workdir("lite-bad-sha")
    rr6 = Path(d6) / "remote"
    z6 = rr6 / "dwg-audit-2.5.0.zip"
    sh6 = _upd_make_release_zip(z6, version="2.5.0", bundle_kind="full")
    u6 = _upd_write_remote_manifest(rr6 / "manifest.json", version="2.5.0",
                                    package_url=z6.resolve().as_uri(),
                                    sha256="0" * 64, bundle_kind="full")
    ins6 = _upd_make_install_dir(d6, version="2.5.0", bundle_kind="lite", manifest_url=u6)
    snap6 = _upd_snapshot_dir(ins6)
    _rc6, o6, _ok6, _, _ = _upd_run_auto_cli(ins6)
    check(o6.get("status") == "skipped_error" and _upd_snapshot_dir(ins6) == snap6,
          "LITE-5 SHA256 校验失败时 lite 安装静默跳过且原目录无损",
          "obj=%r" % o6)

    # --- 6) do_check 也报告 bundle 升级可用性（用未升级的 lite 安装） ---
    d7 = workdir("lite-check")
    ins7 = _upd_make_install_dir(d7, version="2.5.0", bundle_kind="lite", manifest_url=uri)
    args = us.build_parser().parse_args(["--check", "--install-dir", str(ins7)])
    checked = us.do_check(args, ins7, json.loads(
        (ins7 / "manifest.json").read_text(encoding="utf-8")))
    check(checked.get("available") is True and checked.get("up_to_date") is False
          and checked.get("local_bundle") == "lite" and checked.get("remote_bundle") == "full",
          "LITE-6 do_check 在 lite→full 同版本场景报告 available=True 与 bundle 字段",
          "checked=%r" % checked)


# --------------------------------------------------------------------------
# 本次补充：R9 逐插入/逐页判定、超过 80 页关键信息完整性、R2 长编号边界
# --------------------------------------------------------------------------
@case
def test_r9_mixed_frame_per_insert_and_exemptions():
    """R9：按实际图框插入判定全新/全旧/混用；未插入旧块不参与；显式特批须覆盖全部旧块并给出页/块。"""
    NEW = audit.NEW_FRAME_BLOCK
    OLD = "图框-泛微-赵诚1"
    OLD_B = "图框-泛微-示例旧B"
    STEP = 7000

    def _doc(seq, extra_defined=(), customer=False):
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        if "W-图框" not in doc.layers:
            doc.layers.add("W-图框")
        for name in list(seq) + list(extra_defined):
            if name and name not in doc.blocks:
                blk = doc.blocks.new(name)
                blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
        msp = doc.modelspace()
        for i, name in enumerate(seq):
            if name:
                msp.add_blockref(name, (i * STEP, 0))
        if customer:
            _add_tb(msp, "客户姓名", "客户甲", 5400, 4000)
        return doc

    def _run_plain(name, seq, extra=()):
        d = workdir(name)
        doc = _doc(seq, extra_defined=extra)
        write_pages(d, [(i * STEP, 0, i * STEP + PAGE_W, PAGE_H)
                        for i in range(max(1, len([s for s in seq if s])))])
        facts = analyze(doc, d)
        with open(os.path.join(d, "facts_summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
        return facts, summary

    def _run_ov(name, seq, extra, allow_blocks):
        d = workdir(name)
        doc = _doc(seq, extra_defined=extra, customer=True)
        write_pages(d, [(i * STEP, 0, i * STEP + PAGE_W, PAGE_H) for i in range(len(seq))])
        ov_dir = os.path.join(d, "overrides")
        os.makedirs(ov_dir, exist_ok=True)
        _write_json(os.path.join(ov_dir, "r9.json"), _ov_rule(
            "OVR-R9-CASE", rules={"R9": {"allow_frame_blocks": list(allow_blocks)}}))
        return _analyze_ov(doc, d, overrides_dir=ov_dir, as_of="2026-03-15")

    # 全新（多页）：通过
    f_new, s_new = _run_plain("r9-all-new", [NEW, NEW])
    tpl = f_new.get("template") or {}
    check(tpl.get("frame_state") == "new" and tpl.get("verdict") == "ok"
          and tpl.get("using_new_frame") is True
          and tpl.get("old_frames") == [] and tpl.get("old_frame_pages") == []
          and tpl.get("old_frame_blocks") == []
          and (s_new.get("template") or {}).get("frame_state") == "new",
          "R9 全新多页：frame_state=new/verdict=ok，旧块列表为空",
          "tpl=%r" % (tpl,))

    # 全旧（多页）：命中并给出对应页和块
    f_old, s_old = _run_plain("r9-all-old", [OLD, OLD])
    tpl = f_old.get("template") or {}
    check(tpl.get("frame_state") == "old" and tpl.get("verdict") == "旧图框"
          and tpl.get("using_new_frame") is False
          and tpl.get("old_frame_blocks") == [OLD]
          and tpl.get("old_frame_pages") == [1, 2]
          and len(tpl.get("old_frames") or []) == 2
          and all(e.get("page") in (1, 2) and e.get("block") == OLD
                  and e.get("allowed") is False for e in tpl.get("old_frames") or []),
          "R9 全旧多页：frame_state=old/verdict=旧图框，old_frames 给出第 1、2 页与旧块名",
          "tpl=%r" % (tpl,))
    check((s_old.get("template") or {}).get("old_frame_pages") == [1, 2],
          "R9 facts_summary.template 同步给出旧图框所在页", "sum_tpl=%r" % (s_old.get("template"),))

    # 混用（新旧两种顺序）：不得因有新块整图通过
    for label, seq, bad_pages in (("new-old", [NEW, OLD], [2]),
                                  ("old-new", [OLD, NEW], [1])):
        f_m, s_m = _run_plain("r9-mixed-" + label, seq)
        tpl = f_m.get("template") or {}
        check(tpl.get("frame_state") == "mixed" and tpl.get("verdict") == "混用新旧图框"
              and tpl.get("verdict") != "ok" and tpl.get("using_new_frame") is False
              and tpl.get("old_frame_blocks") == [OLD]
              and tpl.get("old_frame_pages") == bad_pages
              and [(e.get("page"), e.get("block")) for e in tpl.get("old_frames") or []]
              == [(bad_pages[0], OLD)]
              and (s_m.get("template") or {}).get("frame_state") == "mixed",
              "R9 混用新旧图框（%s）：判 mixed/混用新旧图框，不整图通过，指出旧块在第 %d 页"
              % (label, bad_pages[0]), "tpl=%r" % (tpl,))

    # 旧块只在块表中定义、未实际插入：不参与 R9；只有定义没有插入时仍判无图框块
    f_def, _ = _run_plain("r9-old-defined-not-inserted", [NEW], extra=(OLD,))
    tpl = f_def.get("template") or {}
    check(tpl.get("frame_state") == "new" and tpl.get("verdict") == "ok"
          and tpl.get("old_frame_blocks") == [] and tpl.get("old_frame_pages") == [],
          "R9 旧图框块仅在块表定义未插入：不触发 old/mixed，仍判 new/ok",
          "tpl=%r" % (tpl,))
    f_none, _ = _run_plain("r9-only-defined-no-insert", [None], extra=(NEW, OLD))
    tpl = f_none.get("template") or {}
    check(tpl.get("frame_state") == "none" and tpl.get("verdict") == "无图框块"
          and tpl.get("old_frames") == [],
          "R9 新旧图框块都只定义未插入：判 none/无图框块",
          "tpl=%r" % (tpl,))

    # 特例豁免：混用且全部旧块在 R9.allow_frame_blocks 内 → allowed，保留 raw mixed 与页/块留痕
    f_al, s_al = _run_ov("r9-mixed-allowed", [NEW, OLD], (), [OLD])
    tpl = f_al.get("template") or {}
    effects = [e for o in (f_al.get("active_overrides") or [])
               for e in (o.get("applied_effects") or []) if e.get("clause") == "R9"]
    check(tpl.get("frame_state") == "allowed" and tpl.get("verdict") == "ok"
          and tpl.get("raw_frame_state") == "mixed" and tpl.get("raw_verdict") == "混用新旧图框"
          and tpl.get("raw_using_new_frame") is False and tpl.get("overridden") is True
          and tpl.get("old_frame_pages") == [2]
          and len(tpl.get("old_frames") or []) == 1
          and tpl["old_frames"][0].get("allowed") is True
          and "OVR-R9-CASE" in (tpl["old_frames"][0].get("override_ids") or [])
          and len(effects) == 1 and effects[0].get("raw") == "mixed"
          and OLD in (effects[0].get("detail") or ""),
          "R9 混用特例豁免：全部旧块在白名单 → allowed/ok，保留 raw mixed 并标明旧块页/块及 override",
          "tpl=%r effects=%r" % (tpl, effects))
    check((s_al.get("template") or {}).get("frame_state") == "allowed"
          and (s_al.get("template") or {}).get("raw_frame_state") == "mixed",
          "R9 混用特例豁免：facts_summary 同步 allowed 与 raw mixed 双轨字段",
          "sum_tpl=%r" % (s_al.get("template"),))

    # 部分豁免：混用含两个旧块但只放行其一 → 不得放行
    f_par, _ = _run_ov("r9-mixed-partial", [NEW, OLD, OLD_B], (), [OLD])
    tpl = f_par.get("template") or {}
    check(tpl.get("frame_state") == "mixed" and tpl.get("verdict") == "混用新旧图框"
          and not tpl.get("overridden")
          and tpl.get("old_frame_blocks") == sorted([OLD, OLD_B])
          and tpl.get("old_frame_pages") == [2, 3]
          and all(e.get("allowed") is False for e in tpl.get("old_frames") or []),
          "R9 部分旧块特批（只放行 2 个旧块中的 1 个）：仍判 mixed，不放行，列出两旧块及第 2、3 页",
          "tpl=%r" % (tpl,))

    # 全旧且全部旧块在白名单 → 保持原有 allowed 行为
    f_oa, _ = _run_ov("r9-old-allowed", [OLD, OLD], (), [OLD])
    tpl = f_oa.get("template") or {}
    check(tpl.get("frame_state") == "allowed" and tpl.get("verdict") == "ok"
          and tpl.get("raw_frame_state") == "old" and tpl.get("raw_verdict") == "旧图框"
          and all(e.get("allowed") is True for e in tpl.get("old_frames") or []),
          "R9 全旧且全部在白名单：保持 allowed/ok 且 old_frames 标明各页已放行",
          "tpl=%r" % (tpl,))

    # 无图框块（仅定义未插入）即使配了 R9 白名单也永不放行
    f_nov, _ = _run_ov("r9-none-allowed", [None], (NEW, OLD), [OLD])
    tpl = f_nov.get("template") or {}
    check(tpl.get("frame_state") == "none" and tpl.get("verdict") == "无图框块"
          and not tpl.get("overridden"),
          "R9 无图框插入时配了白名单也不放行（none 永不豁免）", "tpl=%r" % (tpl,))


@case
def test_key_info_pages_above_80_complete():
    """超过 80 页时逐页关键信息不再静默清空：80 页与 81 页均逐页保留。"""
    STEP = 7000
    for n in (80, 81):
        d = workdir("keyinfo-%d" % n)
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        if "W-图框" not in doc.layers:
            doc.layers.add("W-图框")
        blk = doc.blocks.new(audit.NEW_FRAME_BLOCK)
        blk.add_lwpolyline([(0, 0), (PAGE_W, 0), (PAGE_W, PAGE_H), (0, PAGE_H)], close=True)
        msp = doc.modelspace()
        for i in range(n):
            ox = i * STEP
            msp.add_blockref(audit.NEW_FRAME_BLOCK, (ox, 0))
            for txt, x, y in (("柜体：暖白多层", ox + 5400, 3600),
                              ("图纸名称", ox + 5400, 3400),
                              ("测试柜%d" % (i + 1), ox + 5650, 3400)):
                t = msp.add_text(txt, height=50.0, dxfattribs={"layer": "W-图框"})
                t.set_placement((x, y))
        write_pages(d, [(i * STEP, 0, i * STEP + PAGE_W, PAGE_H) for i in range(n)])
        out = os.path.join(d, "facts.json")
        with contextlib.redirect_stdout(io.StringIO()):
            audit.analyze(doc, os.path.join(d, "drawing.dxf"), out,
                          pages_json=os.path.join(d, "img", "pages.json"), no_overrides=True)
        with open(os.path.join(d, "facts_summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
        kb = summary.get("key_info_by_page") or {}
        expected_keys = [str(i) for i in range(1, n + 1)]
        keys = sorted(kb, key=lambda x: int(x))
        found_pages = sum(1 for v in kb.values()
                          if ((v.get("柜体材料颜色") or {}).get("found") is True))
        check(keys == expected_keys and found_pages == n,
              "超过 80 页关键信息完整性（%d 页）：key_info_by_page 保留全部 %d 页且每页材料项 found=True"
              % (n, n), "keys=%d missing=%r found=%d" % (len(keys), sorted(set(expected_keys) - set(keys))[:5], found_pages))


@case
def test_r2_phone_digit_boundaries():
    """R2：连续长编号不得截取成手机号/座机；中文相邻、标点/连字符/斜杠分隔等原有合法号码照常命中。"""
    d = workdir("r2-long-id")
    doc = _new_frame_doc()
    msp = doc.modelspace()
    msp.add_blockref(audit.NEW_FRAME_BLOCK, (0, 0))
    positives = [
        ("联系人13800138000", "13800138000", "手机号"),
        ("电话：13800138001，请拨打", "13800138001", "手机号"),
        ("手机+86-13800138003", "13800138003", "手机号"),
        ("座机：021-58881234；分机", "021-58881234", "座机"),
        ("总机02158881235/值班", "02158881235", "座机"),
    ]
    negatives = [
        "订单编号2026138001380001",
        "长编号138001380001",
        "1380013800012345",
        "0215888123456789",
        "021-588812345",
        "000000000",
    ]
    for idx, (raw, _val, _kind) in enumerate(positives):
        y = 3800 - idx * 180
        _add_tb(msp, "联系电话", raw, 3600, y, dx=300)
    for idx, raw in enumerate(negatives):
        y = 2800 - idx * 180
        _add_tb(msp, "联系电话", raw, 3600, y, dx=300)
    write_pages(d, [(0, 0, PAGE_W, PAGE_H)])
    facts = analyze(doc, d)
    hits = facts.get("contact_hits") or []
    got = {(c.get("raw"), c.get("value"), c.get("kind")) for c in hits}
    missing = [p for p in positives if p not in got]
    false_hits = [c for c in hits if c.get("raw") in negatives]
    check(not missing,
          "R2 合法号码在中文相邻/标点/连字符/斜杠分隔下照常命中（%d 例）" % len(positives),
          "missing=%r hits=%r" % (missing, sorted(got)))
    check(not false_hits,
          "R2 连续长编号（订单号/12~16 位数字/超长座机）不再截取为手机号或座机（%d 例）" % len(negatives),
          "false_hits=%r" % (false_hits,))
    check(len(hits) == len(positives),
          "R2 本组合成号码命中数恰为合法号码数 %d" % len(positives),
          "hits_count=%d hits=%r" % (len(hits), hits))

    # page_analysis 的手机号告警使用同一边界，不把长编号当手机号
    import page_analysis as pa
    check(pa.PHONE.search("联系人13800138000") is not None
          and pa.PHONE.search("订单编号2026138001380001") is None
          and pa.PHONE.search("1380013800012345") is None,
          "page_analysis.PHONE 不把连续长编号识别为手机号，中文相邻仍识别",
          "PHONE=%r" % (pa.PHONE.pattern,))


# --------------------------------------------------------------------------
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    failed = [r for r in RESULTS if not r[0]]
    for ok, msg, detail in RESULTS:
        print(("  [OK]   " if ok else "  [FAIL] ") + msg)
        if not ok and detail:
            for line in str(detail).splitlines():
                print("         " + line)
    print("\n%d 项检查：通过 %d，失败 %d" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))

    if failed:
        print("临时目录（排查用，已保留）：")
        for d in TMPDIRS:
            print("  " + d)
        return 1
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    print("全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
