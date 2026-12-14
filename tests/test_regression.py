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
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import ezdxf                                     # noqa: E402
from ezdxf.math import BoundingBox2d             # noqa: E402

import audit                                     # noqa: E402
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


def add_dim(msp, p1, p2, base, angle):
    """画一条线性标注并立即渲染（渲染后才有 defpoint2/3 与 text_midpoint）。"""
    dim = msp.add_linear_dim(base=base, p1=p1, p2=p2, angle=angle)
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
    bad["issues"] = [{"sev": "一般", "clause": "E1", "where": "第0页", "problem": "p", "fix": "f"}]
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
# 用例 12：R9 / R14 图框与制图模板版本边界
# --------------------------------------------------------------------------
@case
def test_r9_r14_template_and_frame():
    """R9/R14 模板与图框版本：新图框达标/斜杠新版/过旧/无标记、旧图框、无图框块。"""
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
        return analyze(doc, d).get("template") or {}

    t1 = _run("ok", "泛微图框-2026新", "泛微-制图模板 2026.11.24更新")
    check(t1.get("frame_state") == "new" and t1.get("using_new_frame") is True,
          "R9 新图框「泛微图框-2026新」识别为 frame_state=new", "tpl=%r" % (t1,))
    check(t1.get("version") == "2026.11.24" and t1.get("verdict") == "ok",
          "R14 最低达标版本 2026.11.24 判 verdict=ok", "tpl=%r" % (t1,))

    t2 = _run("slash", "泛微图框-2026新", "泛微-制图模板 2026/12/01更新")
    check(t2.get("frame_state") == "new" and t2.get("version") == "2026/12/01",
          "R14 斜杠版本写法 2026/12/01 被正确提取", "tpl=%r" % (t2,))
    check(t2.get("verdict") == "ok",
          "R14 更高版本 2026/12/01 判 verdict=ok", "tpl=%r" % (t2,))

    t3 = _run("oldver", "泛微图框-2026新", "泛微-制图模板 2026.8.17更新")
    check(t3.get("frame_state") == "new" and t3.get("version") == "2026.8.17",
          "R14 过旧版本 2026.8.17 被正确提取", "tpl=%r" % (t3,))
    check(t3.get("verdict") == "模板版本过旧",
          "R14 过旧版本判 verdict=模板版本过旧", "tpl=%r" % (t3,))

    t4 = _run("nomark", "泛微图框-2026新", None)
    check(t4.get("frame_state") == "new" and t4.get("version") is None,
          "R14 新图框无版本标记时 version 为 None", "tpl=%r" % (t4,))
    check(t4.get("verdict") == "未带版本标记",
          "R14 新图框无版本标记判 verdict=未带版本标记", "tpl=%r" % (t4,))

    t5 = _run("oldframe", "图框-泛微-赵诚1", None)
    check(t5.get("frame_state") == "old" and t5.get("using_new_frame") is False,
          "R9 旧图框块「图框-泛微-赵诚1」识别为 frame_state=old", "tpl=%r" % (t5,))
    check(t5.get("verdict") == "旧图框",
          "R9 旧图框判 verdict=旧图框", "tpl=%r" % (t5,))

    t6 = _run("noframe", "普通构件块", None)
    check(t6.get("frame_state") == "none" and t6.get("using_new_frame") is False,
          "R9 无含「图框」块插入时识别为 frame_state=none", "tpl=%r" % (t6,))
    check(t6.get("verdict") == "无图框块",
          "R9 无图框块判 verdict=无图框块", "tpl=%r" % (t6,))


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
          and bool(hw_nospec.get("no_spec")) and bool(hw_nospec.get("spec_tip")),
          "R16 缺规格只提示不判红：「铰链：百隆」verdict=ok 且 no_spec/spec_tip 非空",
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
