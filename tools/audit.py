# -*- coding: utf-8 -*-
"""深化图纸要素抽取：输出 facts.json，供判定红线使用。

用法:
    python audit.py <dxf> <输出 facts.json> [pages.json] [--hw 产品库.json]

只做「事实采集」，不做合规判断。判断留给调用方按 standards/redlines.md 执行。

五金口径（v2.4.1）：只核对右侧信息栏内五金厂家/名称是否与产品库一致，
彻底取消缺规格提醒（no_spec 恒为空列表，spec_tip 恒为空串）。产品库查找顺序：
--hw 指定 → 输出目录 hardware_library.json / 产品库.json → standards/hardware-library.json
（后者为本公司产品明细编译出的内置库，含 11 类 352 项名称与对应品牌）
"""
import sys
import os
import re
import json
import math
import collections

import ezdxf
from ezdxf import bbox as ezbbox

# ---------------- 字段词表 ----------------
CUSTOMER_FIELDS = ("客户", "业主", "甲方", "终端客户", "设计师", "设计", "联系人",
                   "收货人", "联系电话", "手机", "电话")
OURS_FIELDS = ("制图", "绘图", "审核", "校对", "批准", "业务", "店长", "销售",
               "负责人", "拆单", "下单", "工艺", "安装", "项目经理", "图纸")
NEUTRAL_FIELDS = ("日期", "页码", "图号", "版本", "比例", "编号", "订单号", "名称", "地址",
                  "颜色", "材料", "门型", "五金", "灯带", "台面", "收口", "封板")

PATTERNS = {
    # 号码两侧不得紧邻数字，避免从更长编号中截取子串；中文、标点、分隔符等非数字相邻仍照常命中。
    "手机号": r"(?<!\d)1[3-9]\d{9}(?!\d)",
    # 排除 10–12 位全零占位符（如 0000000000 / 000-00000000 / 0000-00000000）
    "座机": r"(?<!\d)(?!0{3,4}-?0{7,8})0\d{2,3}-?\d{7,8}(?!\d)",
    "邮箱": r"[\w.\-]+@[\w\-]+\.[a-zA-Z]{2,}",
    "网址": r"(https?://|www\.)",
    "微信号": r"(微信|weixin|vx|VX|加我)",
    "QQ号": r"(QQ|扣扣)[:：]?\s*\d{5,}",
    "门店信息": r"(经销|代理|专卖店|旗舰店|门店|加盟|展厅)",
}
CONTACT_KINDS = ("手机号", "座机", "邮箱", "微信号", "QQ号")
PHONE_RE = re.compile(
    r"(?<!\d)(?:1[3-9]\d{9}|(?!0{3,4}-?0{7,8})0\d{2,3}-?\d{7,8})(?!\d)")
# 制图栏：允许署我方设计师姓名 + 电话（2026-11-18 业务口径）
DRAWING_FIELDS = ("制图", "绘图", "设计人", "制图人", "制图者")

# 图框块名判定（R9：只判断图框块名为「泛微图框-2026新」）
NEW_FRAME_BLOCK = "泛微图框-2026新"
# 图框块插入缩放倍数判定（A1：可以小，不能大；scale <= MAX_FRAME_SCALE + FRAME_SCALE_TOL 合格）
MAX_FRAME_SCALE = 30.0
FRAME_SCALE_TOL = 0.05

# 图框底部固定模板栏名黑名单（归一化去空白/冒号/下划线/连字符后匹配）与右侧竖排信息栏锚点
BOTTOM_FIXED_LABELS = {
    "图纸名称+地址",
    "三视图尺寸",
    "柜体颜色",
    "柜门颜色",
    "收口/见光板颜色",
    "柜体/柜门岔色",
    "柜体/柜门合色",
}
RIGHT_PANEL_ANCHORS = {
    "客户姓名", "安装地址", "图纸名称", "订单号", "订单编号",
    "制图", "审核", "日期",
}


def _page_right_bounds(page_items, page_box):
    """计算单页右侧竖排信息栏的几何边界 (right_panel_x, bottom_right_x)。

    - right_panel_x：右侧信息栏（含右侧设计信息正文 MTEXT/TEXT）左边界，默认 x0 + 0.78*W，
      兼顾锚点略左偏的旧图框或窄图框布局。
    - bottom_right_x：底部区域（y <= y0 + 0.08*H）中右侧信息栏的左边界，
      锚定到右侧竖排固定栏（客户姓名/安装地址/图纸名称/订单号/制图/审核/日期）左边缘略留余量，
      确保底部「五金」固定栏名（实测 u≈0.788, v≈0.021）严格落在非审核区，不再抢配右侧「日期」值。
    """
    x0, y0, x1, y1 = page_box
    w = max(x1 - x0, 1.0)
    base_rx = x0 + 0.78 * w
    anchor_xs = [
        it["x"] for it in (page_items or [])
        if normalize(it.get("t", "")) in RIGHT_PANEL_ANCHORS
        and it.get("x", x0) >= x0 + 0.72 * w
    ]
    if anchor_xs:
        ax_min = min(anchor_xs)
        right_panel_x = min(base_rx, ax_min - 0.02 * w)
        bottom_right_x = max(base_rx, ax_min - 0.03 * w)
    else:
        right_panel_x = base_rx
        bottom_right_x = base_rx
    return right_panel_x, bottom_right_x


def _is_non_audit_zone(it, page_box=None, bottom_right_x=None):
    """判断文字是否属于图框底部/左侧非审核区或底部固定模板栏名黑名单。

    用于 pair_title_block / find_key_info 过滤，彻底隔离：
      1) 底部固定栏名黑名单（图纸名称+地址、三视图尺寸、柜体颜色、柜门颜色、收口/见光板颜色、
         柜体/柜门岔色、柜体/柜门合色）与含「三合一孔位朝外」的底部备注；
      2) 页框底边且在右侧栏以左（y <= y0 + 0.08*H 且 x < bottom_right_x），含底部「五金」栏名；
      3) 页框左侧边缘（x <= x0 + 0.05*W）动态 Filename FIELD。
    """
    nt = normalize(it.get("t", ""))
    if nt in BOTTOM_FIXED_LABELS or "三合一孔位朝外" in nt:
        return True
    if page_box is not None:
        x0, y0, x1, y1 = page_box
        w = max(x1 - x0, 1.0)
        h = max(y1 - y0, 1.0)
        ix, iy = it.get("x", 0.0), it.get("y", 0.0)
        # 左侧边缘动态 Filename FIELD
        if ix <= x0 + 0.05 * w:
            return True
        # 底部非审核区（右侧栏以左）
        brx = bottom_right_x if bottom_right_x is not None else (x0 + 0.78 * w)
        if iy <= y0 + 0.08 * h:
            if ix < brx:
                return True
            # 兜底：无右侧锚点时，底部区裸「五金」固定栏名仍剔除（右侧栏不会出现裸「五金」栏名）
            if nt == "五金" and ix < x0 + 0.84 * w:
                return True
    return False


def _filter_right_panel_items(page_items, page_box):
    """过滤单页文字，只保留右侧信息栏审核区（剔除底部固定栏名/底部非审核区/左侧边缘）。"""
    if not page_box:
        return [it for it in page_items if not _is_non_audit_zone(it)]
    right_panel_x, bottom_right_x = _page_right_bounds(page_items, page_box)
    cleaned = [
        it for it in page_items
        if not _is_non_audit_zone(it, page_box=page_box, bottom_right_x=bottom_right_x)
    ]
    right_only = [it for it in cleaned if it.get("x", 0.0) >= right_panel_x]
    return right_only if right_only else cleaned


def normalize(s):
    return re.sub(r"[\s:：_\-]+", "", s or "")


def classify_field(label):
    """按栏位名判断该栏归属：客户方 / 我方 / 其他。"""
    n = normalize(label)
    if not n:
        return "unknown"
    for k in CUSTOMER_FIELDS:
        if k in n:
            return "customer_side"
    for k in OURS_FIELDS:
        if k in n:
            return "ours"
    return "unknown"


def is_drawing_field(label):
    """制图栏（含绘图/制图人）：允许写我方设计师姓名+电话，不判红线、不扣分。"""
    n = normalize(label)
    return bool(n) and any(k in n for k in DRAWING_FIELDS)


def name_of(s):
    """从「姓名-138xxxx」里剥出姓名，用于和制图栏署名比对。"""
    s = PHONE_RE.sub("", s or "")
    s = re.sub(r"[\s:：_\-—·,，.。()（）/\\]+", "", s)
    s = re.sub(r"[A-Za-z0-9°]+", "", s)
    return s


def drawing_signers(title_block):
    """图框页「制图/绘图」栏已署的姓名，按页收集；用于识别同人写在「设计师」栏的情况。"""
    out = {}
    for r in title_block or []:
        if not is_drawing_field(r.get("field", "")):
            continue
        n = name_of(r.get("value", ""))
        if len(n) >= 2:
            out.setdefault(r.get("page", 0), set()).add(n)
    return out


def drawing_phones(title_block):
    """图框页「制图/绘图」栏已署的号码。同一号码写在「电话」栏也视为我方，不判 R2。"""
    out = set()
    for r in title_block or []:
        if not is_drawing_field(r.get("field", "")):
            continue
        for m in PHONE_RE.finditer(r.get("value") or ""):
            out.add(m.group())
    return out


def txt_of(e):
    ty = e.dxftype()
    # ATTRIB 必须走 dxf.text，否则块属性值会被整条丢掉
    # （视图标题「a剖面图」、部分模板的信息栏值都存在属性里）
    if ty in ("TEXT", "ATTRIB", "ATTDEF"):
        return e.dxf.text or ""
    if ty == "MTEXT":
        try:
            return e.plain_text()
        except Exception:
            return e.text or ""
    return ""


def hgt_of(e):
    h = getattr(e.dxf, "height", 0) or 0
    if e.dxftype() == "MTEXT":
        h = getattr(e.dxf, "char_height", 0) or h
    return round(float(h), 1)


def bbox_of(e):
    """文字实体的精确外框（模型坐标，含字形宽度、对齐、旋转）。

    比「字符数 × 字高」估算准得多：居中文字的 x 是中心、MTEXT 有换行、
    旋转文字有倾角，靠估算都会偏。算不出就返回 None，上层退回估算。
    """
    try:
        from ezdxf import bbox as _bb
        b = _bb.extents([e])
        if b.has_data:
            return [round(b.extmin.x, 1), round(b.extmin.y, 1),
                    round(b.extmax.x, 1), round(b.extmax.y, 1)]
    except Exception:
        pass
    return None


def align_of(e):
    """返回 (halign, valign)。

    TEXT/ATTRIB：halign 0=左 1=中 2=右 3=aligned 4=middle 5=fit；valign 0=基线 1=底 2=中 3=顶
    MTEXT：attachment_point 1..9（上中下 × 左中右），折算成同一套语义。

    不记这个，标注框就只能按「左对齐 + 基线」算，遇到居中的信息栏值会整体右偏半个字宽。
    """
    ty = e.dxftype()
    if ty in ("TEXT", "ATTRIB", "ATTDEF"):
        try:
            return int(getattr(e.dxf, "halign", 0) or 0), int(getattr(e.dxf, "valign", 0) or 0)
        except Exception:
            return 0, 0
    if ty == "MTEXT":
        try:
            a = int(getattr(e.dxf, "attachment_point", 1) or 1)
        except Exception:
            a = 1
        hcol = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2, 7: 0, 8: 1, 9: 2}.get(a, 0)
        vrow = {1: 3, 2: 3, 3: 3, 4: 2, 5: 2, 6: 2, 7: 0, 8: 0, 9: 0}.get(a, 3)
        # 统一到 TEXT 的 valign 语义：0 基线 / 1 底 / 2 中 / 3 顶
        return hcol, (3 if vrow == 3 else (2 if vrow == 2 else 0))
    return 0, 0


def _rotation_of(e):
    """实体在所在坐标系里的旋转角（度）。MTEXT 可能由 text_direction 表示。"""
    try:
        if hasattr(e, "get_rotation"):
            return float(e.get_rotation() or 0.0)
    except Exception:
        pass
    try:
        return float(e.dxf.get("rotation", 0.0) or 0.0)
    except Exception:
        return 0.0


def _rotate_box_around(box, ox, oy, degrees):
    """把轴对齐矩形绕 (ox, oy) 旋转，返回旋转后四角的轴对齐外框。"""
    x0, y0, x1, y1 = box
    rad = math.radians(float(degrees or 0.0))
    c, s = math.cos(rad), math.sin(rad)
    xs, ys = [], []
    for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1)):
        dx, dy = x - ox, y - oy
        xs.append(ox + dx * c - dy * s)
        ys.append(oy + dx * s + dy * c)
    return [min(xs), min(ys), max(xs), max(ys)]


def _mtext_local_bbox(world_e):
    """取 MTEXT 去掉自身旋转并移到原点后的轴对齐外框（保持字高与行距缩放）。"""
    try:
        flat = world_e.copy()
        try:
            if flat.dxf.hasattr("text_direction"):
                flat.dxf.discard("text_direction")
        except Exception:
            pass
        flat.dxf.rotation = 0.0
        flat.dxf.insert = (0, 0, 0)
        return bbox_of(flat)
    except Exception:
        return None


def _mtext_line_boxes_world(world_e, text, fallback_bb, char_h, halign=0, valign=3):
    """多行 MTEXT 的行级世界外框：在局部未旋转坐标系拆行，再按实际旋转角落图。

    旧实现只看轴对齐 bbox 猜测横排/竖排，遇到 45° 等任意角度、嵌套块旋转或缩放会错位；
    这里用已应用父级变换的实体副本还原真实旋转，返回每行的轴对齐外框。
    """
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in re.split(r"[\n\r]+", text or "")]
    lines = [ln for ln in lines if ln]
    if len(lines) < 2:
        return []
    lbb = _mtext_local_bbox(world_e)
    if not lbb or lbb[2] <= lbb[0] or lbb[3] <= lbb[1]:
        return _mtext_line_boxes(text, fallback_bb, char_h, halign, valign)
    x0, y0, x1, y1 = lbb
    lw_all, lh_all = x1 - x0, y1 - y0
    n = len(lines)
    max_len = max(len(ln) for ln in lines) or 1
    slot_h = lh_all / float(n)
    try:
        ins = world_e.dxf.insert
        ox, oy = float(ins.x), float(ins.y)
    except Exception:
        ox, oy = 0.0, 0.0
    rot = _rotation_of(world_e)
    out = []
    for i, ln in enumerate(lines):
        lw = lw_all * (len(ln) / float(max_len))
        if halign in (1, 4):
            lx0 = x0 + (lw_all - lw) / 2.0
        elif halign == 2:
            lx0 = x1 - lw
        else:
            lx0 = x0
        top = y1 - i * slot_h
        local_box = [lx0, top - slot_h, lx0 + lw, top]
        wb = _rotate_box_around(local_box, 0.0, 0.0, rot)
        wb = [wb[0] + ox, wb[1] + oy, wb[2] + ox, wb[3] + oy]
        out.append({"t": ln, "bbox": [round(v, 1) for v in wb]})
    return out


def _mtext_line_boxes(text, bb, char_h, halign=0, valign=3, line_ratio=1.66):
    """多行 MTEXT 的行级外框。返回 [{"t": 行文本, "bbox": [x0,y0,x1,y1]}, ...]

    为什么要拆：标注锚点常只命中多行里的某一行（如设计信息里的「铰链：DTC厚门铰链」），
    若拿整块 bbox 去画框，实测整块高 17.9 倍字高，画出来会罩住整栏。
    行距按 AutoCAD 默认 1.66×字高；堆叠方向用「bbox 边 vs 行数×行距」比对判定，兼容 90° 旋转。
    """
    if not bb or not char_h or not text:
        return []
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in re.split(r"[\n\r]+", text)]
    lines = [ln for ln in lines if ln]
    if len(lines) < 2:
        return []
    x0, y0, x1, y1 = bb[0], bb[1], bb[2], bb[3]
    w, hh = x1 - x0, y1 - y0
    n = len(lines)
    lh = char_h * line_ratio
    # 竖直堆叠（普通横排文字）：bbox 高度 ≈ 行数×行距
    if abs(hh - n * lh) <= abs(w - n * lh):
        lh = hh / float(n) if hh > 0 else lh
        max_len = max(len(ln) for ln in lines) or 1
        out = []
        for i, ln in enumerate(lines):
            top = y1 - i * lh
            lw = w * (len(ln) / float(max_len))
            if halign in (1, 4):
                lx0 = x0 + (w - lw) / 2.0
            elif halign == 2:
                lx0 = x1 - lw
            else:
                lx0 = x0
            out.append({"t": ln, "bbox": [round(lx0, 1), round(top - lh, 1),
                                          round(lx0 + lw, 1), round(top, 1)]})
        return out
    # 水平堆叠（文字旋转 90°）：行沿 x 排列，每行沿 y 展开
    lh = w / float(n) if w > 0 else lh
    max_len = max(len(ln) for ln in lines) or 1
    out = []
    for i, ln in enumerate(lines):
        left = x0 + i * lh
        seg = hh * (len(ln) / float(max_len))
        ly0 = y0 + (hh - seg) / 2.0 if valign in (1, 2) else y0
        out.append({"t": ln, "bbox": [round(left, 1), round(ly0, 1),
                                      round(left + lh, 1), round(ly0 + seg, 1)]})
    return out


def collect_texts(msp, depth=6):
    """收集全部文字，含图框块内部（嵌套块递归展开）。

    遍历块定义 + Matrix44 累乘变换，**不用 virtual_entities**：实测嵌套块
    （U家柜体图框 → 图框-泛微-赵诚）带缩放时，virtual_entities 抛
    ACDB_BLOCKREPRESENTATION_DATA 异常被 except 跳过，整段信息栏漏采。
    手动矩阵把块内文字的坐标、字高正确换算到世界系。
    """
    from ezdxf.math import Matrix44, Vec3
    try:
        from text_metrics import render_glyph_layout as _glyph_layout
    except Exception:
        _glyph_layout = None

    doc = msp.doc
    items = []

    def _scale(mat):
        try:
            sx = (mat[0][0] ** 2 + mat[1][0] ** 2 + mat[2][0] ** 2) ** 0.5
            sy = (mat[0][1] ** 2 + mat[1][1] ** 2 + mat[2][1] ** 2) ** 0.5
            s = (sx + sy) / 2.0
            return s if s > 1e-9 else 1.0
        except Exception:
            return 1.0

    def _world_text(e, mat):
        """把文字实体按父级矩阵变换到世界坐标；返回独立副本，供精确 bbox 与行框复用。"""
        try:
            we = e.copy()
            we.transform(mat)
            return we
        except Exception:
            return None

    def push(e, src, mat, scale, text=None):
        t = (text if text is not None else txt_of(e)).strip()
        if not t:
            return
        we = _world_text(e, mat)
        if we is not None:
            try:
                p = we.dxf.insert
                x, y = float(p.x), float(p.y)
            except Exception:
                we = None
        if we is None:
            try:
                p = mat.transform(Vec3(e.dxf.insert))
                x, y = float(p.x), float(p.y)
            except Exception:
                return
            ha, va = align_of(e)
            try:
                hval = round(float(hgt_of(e)) * scale, 1)
            except Exception:
                hval = 0.0
            rot = _rotation_of(e)
            bb = bbox_of(e)
            if bb:
                try:
                    pts = [mat.transform(Vec3(u, v, 0)) for u, v in (
                        (bb[0], bb[1]), (bb[0], bb[3]), (bb[2], bb[1]), (bb[2], bb[3]))]
                    bb = [round(min(p.x for p in pts), 1), round(min(p.y for p in pts), 1),
                          round(max(p.x for p in pts), 1), round(max(p.y for p in pts), 1)]
                except Exception:
                    bb = None
        else:
            ha, va = align_of(we)
            try:
                hval = round(float(hgt_of(we)), 1)
            except Exception:
                hval = round(float(hgt_of(e)) * scale, 1)
            rot = _rotation_of(we)
            bb = bbox_of(we)
            bbox_source = "ezdxf"
            glyph_lines = None
            if _glyph_layout is not None and e.dxftype() in ("TEXT", "MTEXT", "ATTRIB"):
                try:
                    gb, gl = _glyph_layout(doc, we)
                except Exception:
                    gb, gl = None, []
                if gb:
                    bb = gb
                    glyph_lines = gl
                    bbox_source = "rendered_glyphs"

        rec = {"t": t, "h": hval, "x": round(x, 2), "y": round(y, 2),
               "halign": ha, "valign": va, "rotation": round(rot, 3),
               "layer": e.dxf.layer, "type": e.dxftype(), "src": src}
        if we is not None:
            rec["bbox_source"] = bbox_source
        if bb:
            rec["bbox"] = bb
        # 多行 MTEXT 附行级外框：与最终 SVG 同一套字形路径按行取外框；失败才回退旧估算
        if text is None and e.dxftype() == "MTEXT" and we is not None:
            ls = None
            if glyph_lines and len(glyph_lines) >= 2:
                ls = [{"t": ln["t"], "bbox": ln["bbox"]} for ln in glyph_lines]
            elif "\n" in t or "\r" in t:
                try:
                    ls = _mtext_line_boxes_world(we, t, rec.get("bbox"), hval, ha, va)
                except Exception:
                    ls = []
            if ls:
                rec["mt_lines"] = ls
        items.append(rec)

    def walk(entities, level, src, mat):
        scale = _scale(mat)
        for e in entities:
            kind = e.dxftype()
            try:
                if kind in ("TEXT", "MTEXT"):
                    push(e, src, mat, scale)
                elif kind == "ATTDEF":
                    # 有的模板把填写内容写进 ATTDEF 的 tag（组码 2），组码 1 只是栏名
                    push(e, src + ":attdef", mat, scale)
                    tag = (e.dxf.get("tag", "") or "").strip()
                    head = txt_of(e).strip()
                    if tag and tag != head and len(tag) <= 24 and re.search(r"[一-鿿]", tag):
                        push(e, src + ":attdef-tag", mat, scale, text=tag)
                elif kind == "INSERT":
                    for a in getattr(e, "attribs", []):     # 块属性
                        if a.dxf.text.strip():
                            push(a, src + ">attr", mat, scale)
                    if level < depth:
                        # ezdxf 采用行向量矩阵：p * M_local * M_parent，组合顺序必须是 local @ parent。
                        # 旧写法 mat @ e.matrix44() 会把父级平移一起缩放/旋转，嵌套块文字整体漂移。
                        walk(doc.blocks[e.dxf.name], level + 1,
                             "%s>%s" % (src, e.dxf.name) if src else e.dxf.name,
                             e.matrix44() @ mat)
            except Exception:
                continue

    walk(msp, 0, "", Matrix44())
    return items


def find_label(items, idx):
    """找某段文字所属的栏位名：优先同行左侧最近，其次正上方最近（限同页）。"""
    t = items[idx]
    page = t.get("page", 0)
    x, y, h = t["x"], t["y"], max(t["h"], 60)
    # 同一行的优先（多列信息栏里，别的行的栏名往往更近，只按 dx 比会判错）
    best, best_key = None, None
    for j, o in enumerate(items):
        if j == idx or o.get("page", 0) != page:
            continue
        if len(o["t"]) > 10:          # 找的就是栏名，不能把栏名排除掉
            continue
        dy = abs(o["y"] - y)
        if dy > max(120, h * 1.3):
            continue
        dx = x - o["x"]
        if dx <= 0 or dx > 4200:              # 只取左侧
            continue
        if best_key is None or dx < best_key:   # 同行内取最近的那个栏名
            best, best_key = o, dx
    if best:
        return best["t"], "left"

    # 回退：正上方（标签在上、值在下）
    best, best_dy = None, None
    for j, o in enumerate(items):
        if o.get("page", 0) != page:
            continue
        if len(o["t"]) > 10:
            continue
        dy = o["y"] - y
        if dy <= 0 or dy > 1400:
            continue
        if abs(o["x"] - x) > 900:
            continue
        if best_dy is None or dy < best_dy:
            best, best_dy = o, dy
    if best:
        return best["t"], "above"
    return "", "none"


def _is_placeholder_contact(kind, val):
    """过滤占位符号码：去连字符后为 10–12 位全零的座机号视为占位符，不进 contact_hits。"""
    if kind == "座机":
        digits = (val or "").replace("-", "")
        if 10 <= len(digits) <= 12 and set(digits) == {"0"}:
            return True
    return False


def _is_order_field(label):
    """新图框「订单号」与旧图框「订单编号」等价。"""
    n = normalize(label)
    return "订单编号" in n or "订单号" in n


def scan_contacts(items, signers=None, drawing_phone_set=None):
    """联系方式命中 + 栏位归属。这一步决定了 R2 是红线、放行还是扣分项。

    `in_frame` 是 R2 的前置条件：只有落在图框页内（page>=1）的联系方式才参与红线判定。
    图框外属于客户原图区（page==0），原图内容一律不判，见 standards/redlines.md「判定范围」。

    `allowed=True` 的三类放行（2026-11-18 业务口径）：
      1. 制图/绘图栏位里的姓名+电话 —— 我方设计师署名，正常做法
      2. 「设计师」栏，但署名与同页制图栏是同一人 —— 实际是同一名我方设计员
      3. 号码与制图栏署名的号码相同（写在「电话」栏也一样） —— 同一名我方人员
    """
    signers = signers or {}
    drawing_phone_set = drawing_phone_set or set()
    hits = []
    seen = set()
    for i, it in enumerate(items):
        values = []
        for kind in CONTACT_KINDS:
            for m in re.finditer(PATTERNS[kind], it["t"]):
                val = m.group()
                if _is_placeholder_contact(kind, val):
                    continue
                values.append((kind, val))
        if not values:
            continue
        label, where = find_label(items, i)
        kind_of_field = classify_field(label)
        page = it.get("page", 0)
        allowed, reason = False, ""
        nlab = normalize(label)
        if is_drawing_field(label):
            kind_of_field = "ours_drawing"
            allowed, reason = True, "制图栏位：允许我方设计师姓名+电话"
        elif kind_of_field == "customer_side" and "设计" in nlab:
            nm = name_of(it["t"])
            if nm and any(nm in s or s in nm for s in signers.get(page, ())):
                kind_of_field = "ours_drawing"
                allowed, reason = True, "与同页制图栏署名同一人，按我方制图人员处理"
        if not allowed and any(v in drawing_phone_set for _, v in values):
            kind_of_field = "ours_drawing"
            allowed, reason = True, "号码与制图栏署名一致，按我方人员处理"
        for kind, val in values:
            key = (val, it["x"], it["y"])
            if key in seen:
                continue
            seen.add(key)
            hits.append({
                "value": val,
                "kind": kind,
                "field": label,
                "field_where": where,
                "field_owner": kind_of_field,
                "allowed": allowed,
                "allow_reason": reason,
                "in_frame": page >= 1,
                "raw": it["t"][:60],
                "x": it["x"], "y": it["y"], "h": it["h"], "layer": it["layer"],
                "page": page,
            })
    return hits


LABELISH_SUFFIX = ("颜色", "五金", "拉手", "封板", "收口", "门型", "型号", "地址",
                   "名称", "编号", "签字", "页码", "日期", "数量", "规格", "备注",
                   "材料", "工艺", "板")


def _looks_labelish(s):
    """短且以栏名常见后缀结尾的文字，多半是栏名而不是值。"""
    n = normalize(s)
    if len(n) > 6:
        return False
    return any(n.endswith(x) for x in LABELISH_SUFFIX) or _is_label(s)


def _is_label(s):
    """判断一段文字是不是栏名（而不是值）。"""
    n = normalize(s)
    if not n or len(n) > 8:
        return False
    return any(k in n for k in CUSTOMER_FIELDS + OURS_FIELDS + NEUTRAL_FIELDS)


# 图内工艺说明：含工艺动作的长文字，虽含「工艺/台面」等栏名词，但不是信息栏栏名。
# 实测「阳角做海棠角工艺」被 _is_label 误判为栏名，抢配了订单编号 ZD-100003。
_CRAFT_NOTE_RE = re.compile(
    r"海棠角|倒装|内退|加宽|前移|下移|左移|右移|居中|现场|开孔|做整块|"
    r"封边|见光|收口条|垫条|理线|开槽|下吊")


def _is_craft_note(t):
    """含工艺动作的长说明文字（>4字），不是信息栏的固定栏名。"""
    return len(t.strip()) > 4 and bool(_CRAFT_NOTE_RE.search(t))


def pair_title_block(items, page_boxes=None):
    """按页配对信息栏字段，避免多页并排时把别页的文字当成本页的值。

    只配对图框页（page>=1）的右侧信息栏审核区，彻底隔离底部固定栏名/非审核区与左侧边缘。
    page==0 是客户原图区，那里的「客户信息 / 设计师 / 门铰类型」
    是原图自己的图签，不是本单信息栏，混进来会直接判错 R13。
    """
    pages = {}
    for it in items:
        pages.setdefault(it.get("page", 0), []).append(it)
    has_frames = any(pg >= 1 for pg in pages)
    out = []
    for pg in sorted(pages):
        if has_frames and pg < 1:
            continue
        pbox = (page_boxes[pg - 1]
                if page_boxes and isinstance(pg, int) and 1 <= pg <= len(page_boxes)
                else None)
        scoped = _filter_right_panel_items(pages[pg], pbox)
        for r in _pair_one_page(scoped):
            r["page"] = pg
            out.append(r)
    return out


def _pair_one_page(items):
    labels, seen = [], set()
    for it in sorted(items, key=lambda a: -a["y"]):
        if len(it["t"]) > 8 or not _is_label(it["t"]):
            continue
        if _is_craft_note(it["t"]):
            continue                      # 图内工艺说明（如「阳角做海棠角工艺」）不是信息栏栏名
        key = normalize(it["t"])
        if key in seen:
            continue
        seen.add(key)
        labels.append(it)

    # 配对阈值按该页栏名中位字高归一化：不同图框缩放差异大（实测栏名字高 30~75），
    # 固定像素阈值会在部分页漏配、或让远处图内文字跨栏抢配。
    hs = sorted(it["h"] for it in labels if it.get("h"))
    h_med = hs[len(hs) // 2] if hs else 40.0
    dy_tol = max(60.0, h_med * 1.8)
    dx_max = min(4200.0, max(1500.0, h_med * 45.0))
    dy_below = -max(400.0, h_med * 12.0)

    used = {}
    result = []

    for it in labels:
        best, bkey = None, None
        for o in items:
            if o is it or id(o) in used or _looks_labelish(o["t"]):
                continue
            if abs(o["y"] - it["y"]) > dy_tol:
                continue
            dx = o["x"] - it["x"]
            if dx <= -300 or dx > dx_max:    # 允许值与本栏列基本对齐（dx≈0），但不跨栏
                continue
            k = (abs(o["y"] - it["y"]), dx)
            if bkey is None or k < bkey:
                best, bkey = o, k
        if best is not None:
            used[id(best)] = it["t"]
        result.append({"field": it["t"].strip(),
                       "value": best["t"].strip() if best else "",
                       "x": it["x"], "y": it["y"]})

    for r in result:
        if r["value"]:
            continue
        lab = next((it for it in labels if normalize(it["t"]) == normalize(r["field"])), None)
        if lab is None:
            continue
        best, bkey = None, None
        for o in items:
            if o is lab or id(o) in used or _looks_labelish(o["t"]):
                continue
            dy = o["y"] - lab["y"]
            if not (dy_below <= dy <= -dy_tol):
                continue
            dx = o["x"] - lab["x"]
            if dx < 0 or dx > min(1400.0, dx_max):
                continue
            k = (-dy, dx)
            if bkey is None or k < bkey:
                best, bkey = o, k
        if best is not None:
            used[id(best)] = lab["t"]
            r["value"] = best["t"].strip()

    return result



# 信息栏关键项（R15 柜体材料颜色 / R16 五金名称）
# 2026-11-20：允许「柜体（橙）：新悦胡桃 多层」这类带括注的写法。
# 泛微模板把柜体/柜门的配色分组写在括号里，旧正则只认「柜体：」会漏判成缺项。
MATERIAL_RE = re.compile(
    r"柜体\s*(?:[（(][^）)]{0,8}[）)])?\s*(?:/\s*柜门|材料|颜色|色)?\s*[：:]\s*\S")
# 「栏名：值」结构识别（设计信息正文按此保留，见 find_key_info）
LABEL_LINE_RE = re.compile(r"^[^：:]{1,10}[：:]")

# 五金（2026-11-18 口径）：只核对**名称**是否与产品库/标准词表一致；
# 规格缺失只作提醒，不再判红线。SPEC_RE 仅用于生成提示，不参与否决。
HW_ALIASES = {
    "铰链": ("铰链", "合页", "烟斗铰", "烟斗合页", "阻尼铰"),
    "抽轨": ("抽轨", "导轨", "滑轨", "三节轨", "骑马抽", "隐藏轨"),
    "拉手": ("拉手", "把手", "拉手条", "暗拉手"),
    "反弹器": ("反弹器", "碰珠", "弹跳", "按弹"),
    "气撑": ("气撑", "气压撑", "翻门撑", "支撑杆"),
    "衣通": ("衣通", "挂衣杆", "衣杆"),
    "拉篮": ("拉篮", "碗篮", "调味篮", "抽屉篮"),
    "米箱": ("米箱", "米桶"),
    "裤架": ("裤架", "裤抽"),
    "挂衣钩": ("挂衣钩", "衣钩"),
    "五金套件": ("五金套件", "配件包", "门五金"),
}
HARDWARE_KEY = tuple(sorted({k for v in HW_ALIASES.values() for k in v} | {"五金"}))
SPEC_RE = re.compile(
    r"\d|[一二三四五六七八九十]\s*(节|段|折|层|档|寸|孔)"
    r"|阻尼|快装|缓冲|液压|静音|隐藏|全拉|半拉|直弯|中弯|大弯|十字|明装|暗装|°|mm",
    re.I)

DEFAULT_HW_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "standards", "hardware-library.json")


def load_hw_library(explicit=None, outdir=None):
    """产品库查找：--hw 指定 → 输出目录 hardware_library.json / 产品库.json → 内置库。

    文件格式：{"categories":[{"name":"铰链","aliases":["合页"],
                              "brands":["百隆","DTC"],"products":["95°厚门集成阻尼铰链（百隆）"]}]}
    brands 用于品牌级核对，products 用于名称级核对；两者可只给其一。
    """
    cands = []
    if explicit:
        cands.append(explicit)
    if outdir:
        cands += [os.path.join(outdir, "hardware_library.json"),
                  os.path.join(outdir, "产品库.json")]
    cands.append(DEFAULT_HW_LIB)
    for p in cands:
        if not (p and os.path.exists(p)):
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception as ex:
            print("产品库读取失败，改用内置标准词表：%s (%s)" % (p, ex))
            continue
        raw = data.get("categories") or []
        if isinstance(raw, dict):
            raw = [{"name": k, "products": v} for k, v in raw.items()]
        cats = {}
        for c in raw:
            nm = (c.get("name") or "").strip()
            if not nm:
                continue
            cats[nm] = {
                "name": nm,
                "aliases": [a for a in (c.get("aliases") or []) if a],
                "brands": [str(b) for b in (c.get("brands") or []) if str(b).strip()],
                "products": [str(x) for x in (c.get("products") or []) if str(x).strip()],
                # strict = 名称对不上判 R16；hint = 只提示不判红（拉手/衣通/挂衣钩）
                "policy": c.get("policy") or "strict",
            }
        if cats:
            return {"loaded": True, "path": p, "categories": cats,
                    "meta": data.get("meta") or {}}
    return {"loaded": False, "path": "", "categories": {}, "meta": {}}


def alias_map_of(lib):
    """别名 → 标准名称。内置词表打底，产品库可覆盖/补充。"""
    m = {}
    for cat, aliases in HW_ALIASES.items():
        for a in aliases:
            m[a] = cat
    for cat, c in (lib.get("categories") or {}).items():
        m[cat] = cat
        for a in c.get("aliases") or []:
            m[a] = cat
    return m


HW_SPEC_WORDS = ("阻尼", "快装", "缓冲", "液压", "静音", "全拉", "半拉", "全盖", "半盖", "无盖",
                 "分左右", "不分左右", "左右", "窄抽", "宽抽", "板", "厚门", "固装", "集成")


def norm_hw(s):
    """五金比对用归一化：统一括号/大小写，去掉空白与分隔符，保留中文与字母数字。"""
    s = str(s or "").lower()
    s = s.replace("（", "(").replace("）", ")").replace("　", " ")
    return re.sub(r"[\s:：_\-—–·,，.。/\\|#]+", "", s)


def hw_core(name):
    """产品全名去掉括号里的品牌/规格，剩下的核心名用于名称匹配。"""
    return norm_hw(re.sub(r"[（(][^）)]*[）)]", "", name or ""))


def hw_name_only(value):
    """去掉数字/单位/规格词后还剩多少中文，用于区分「只写了规格」和「写了名称」。"""
    s = norm_hw(value)
    s = re.sub(r"[0-9a-z.°%+]+", "", s)
    for w in HW_SPEC_WORDS:
        s = s.replace(w, "")
    return re.sub(r"[()（）/、]", "", s)


def _coverage(v, core):
    """值里的字有多大比例能在产品核心名里按顺序找到（衡量「是不是同一类叫法」）。"""
    import difflib
    sm = difflib.SequenceMatcher(None, v, core, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks()) / max(len(v), 1)


def _brand_in_value(brand, norm_val):
    """检查品牌名是否出现在归一化后的五金值中（短 ASCII 品牌避免误伤英文词内子串）。"""
    nb = norm_hw(brand)
    if not nb:
        return False
    if nb.isascii():
        return bool(re.search(r"(?<![a-z])" + re.escape(nb) + r"(?![a-z])", norm_val))
    return nb in norm_val


def _suggest_hw(v, prods):
    """名称对不上时，给出最接近的 1–2 个产品库名称方便整改。"""
    try:
        import difflib
        cores = [(hw_core(p), p) for p in prods if len(hw_core(p)) >= 3]
        close = difflib.get_close_matches(v, [c for c, _ in cores], n=2, cutoff=0.35)
        return [p for c, p in cores if c in close][:2]
    except Exception:
        return []


def match_hw_item(cat, value, lib_cat, all_brands):
    """判断一项五金名称是否与产品库一致。

    返回 (状态, 方式, 命中项, 建议)。状态：match / spec_only / hint / mismatch
    - 品牌在该类别 -> match(brand)
    - 出现其他类别专属品牌（非本类品牌）-> mismatch/hint(cross_brand)，优先于产品核心名子串匹配
    - 产品核心名互为子串 -> match(product)
    - 值的字面 ≥70% 落在某产品核心名里 -> match(partial)，如「托底轨道」≈「托底反弹轨…」
    - 只写规格（155°、全拉450）-> spec_only，交给人工，不判不一致
    - 类别 policy = hint（拉手/衣通/挂衣钩）-> 对不上只提示，不判 R16
    - 其余 -> mismatch（附最接近的产品名）
    """
    v = norm_hw(value)
    if not v:
        return "spec_only", "", "", []
    brands = lib_cat.get("brands") or []
    for b in brands:
        nb = norm_hw(b)
        if nb and nb in v:
            return "match", "brand", b, []
    prods = lib_cat.get("products") or []
    # 跨类品牌优先于通用产品核心名匹配：如「希勒快装铰链」不得因「快装铰链」放行
    cross = [b for b in sorted(all_brands) if b not in brands and _brand_in_value(b, v)]
    if cross:
        state = "hint" if lib_cat.get("policy") == "hint" else "mismatch"
        return state, "cross_brand", "、".join(cross), _suggest_hw(v, prods)
    for p in prods:
        core = hw_core(p)
        if len(core) >= 3 and (core in v or v in core):
            return "match", "product", p, []
    best, best_p = 0.0, ""
    for p in prods:
        core = hw_core(p)
        if len(core) >= 3:
            c = _coverage(v, core)
            if c > best:
                best, best_p = c, p
    if best >= 0.7:
        return "match", "partial", best_p, []
    if len(hw_name_only(v)) < 2:
        return "spec_only", "", "", []
    # 名称对不上：给出最接近的产品名，方便整改
    sug = _suggest_hw(v, prods)
    state = "hint" if lib_cat.get("policy") == "hint" else "mismatch"
    return state, "name", "", sug


def hw_cats(text, alias_map):
    """一段文字里识别出的五金类别（最长别名优先，避免「抽轨」被「轨」截断）。"""
    s = normalize(text)
    found = []
    for a in sorted(alias_map, key=len, reverse=True):
        if len(a) >= 2 and a in s and alias_map[a] not in found:
            found.append(alias_map[a])
    return found


GENERIC_HW = ("五金", "五金配件", "五金品牌", "五金件", "五金类")
# 客户自备/甲供：不是产品库里的产品，不参与名称核对
# 2026-11-20：「碗篮自备」是「碗篮：客户自备」的缩写，旧正则漏掉会误判成名称不一致。
EXT_SUPPLY = re.compile(r"客户自备|客户提供|甲供|自购|业主自备|客户自理|甲供材|自备")
PLACEHOLDER_VAL = re.compile(r"^[\s*\-_—=/\\]+$")

# 信息栏栏名的常见后缀：无冒号独立成行的这类短词是栏名，不是填报值。
# 实测「抽轨类型 / 门板拉手 / 外抽拉手 / 其它五金」被当成五金项，误判 name_mismatch。
_BARE_LABEL_TAIL = ("类型", "类别", "方式", "颜色", "五金", "拉手", "封板", "收口",
                    "门型", "型号", "地址", "名称", "编号", "签字", "页码", "日期",
                    "数量", "规格", "备注", "材料", "工艺", "板")


def _is_bare_label(t):
    """无冒号独立成行的文字，若是栏名（后缀命中或本来就是栏名）则不是填报值。"""
    n = normalize(t)
    if not n or len(n) > 12:
        return False
    return any(n.endswith(x) for x in _BARE_LABEL_TAIL) or _is_label(t)


def parse_hw_items(lines, alias_map):
    """从信息栏行里抽五金项：名称（类别）+ 值（品牌/型号/规格，可选）。

    返回 (items, generic)：`五金：图特` 这类只写总品牌的行走 generic，
    它的名称无从核对，不能当成「名称无法归类」去卡 R16。
    只有栏名没有值的行（「上柜拉手：」）、模板占位（「**-**」）直接跳过。
    """
    items, generic, seen = [], [], set()
    for t in lines:
        if not any(k in t for k in HARDWARE_KEY):
            continue
        m = re.match(r"^(.{1,16}?)\s*[：:]\s*(.+)$", t)
        if not m and t.rstrip().endswith(("：", ":")):
            continue
        head, val = (m.group(1), m.group(2)) if m else ("", t)
        if not m and _is_bare_label(t):
            continue                      # 无冒号独立成行的栏名（抽轨类型/门板拉手…），不是填报值
        if not head and normalize(val) in GENERIC_HW:
            continue                      # 模板栏名「五金」，不是填报内容
        if PLACEHOLDER_VAL.match(val.strip()):
            continue
        raw = t[:80]
        if raw in seen:
            continue
        seen.add(raw)
        if normalize(head) in GENERIC_HW:
            generic.append(raw)
            continue
        cats = hw_cats(head, alias_map) or hw_cats(val, alias_map)
        items.append({"raw": raw, "head": head.strip(), "value": val.strip()[:60],
                      "cats": cats, "has_spec": bool(SPEC_RE.search(val)),
                      "external": bool(EXT_SUPPLY.search(val)),
                      "state": None, "match_by": "", "hit": "", "suggest": []})
    return items, generic


def _info_lines(panel):
    """把信息栏文字按行摊开；多行 MTEXT 逐行处理。"""
    for it in panel:
        for seg in re.split(r"[\n\r]+", it["t"]):
            t = re.sub(r"\s+", " ", seg).strip()
            if t:
                yield t


# 订单编号格式（2026-11-18 业务口径，2026-12-14 从严）：严格 ASCII 的 ZD-XXXXXX 或 BJ-XXXXXX（大小写不敏感）
ORDER_RE = re.compile(r"^(?:ZD|BJ)-[0-9]{6}$", re.I | re.A)


def _page_ranges(nums):
    """[1,2,3,7] → '1–3、7'"""
    nums = sorted({int(x) for x in nums if x})
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else "%d–%d" % (nums[i], nums[j]))
        i = j + 1
    return "、".join(out)


def check_order_no(title_block):
    """校验信息栏「订单编号 / 订单号」：存在性 + 格式（ZD-/BJ- + 6 位数字）。

    **逐页判**，任何一页缺失或格式不符都算不通过；报告要写清哪几页是什么值。
    格式只认半角 `ZD-六位数字` / `BJ-六位数字`（大小写不敏感，允许首尾空白），其余一律不合格 ——
    `99999999`、`ZD-1234`、`ZD123456`、`BJ-1234567`、`ZD－123456`、`ZD - 123456`、`ZD 123456` 等均判错。
    """
    per_page = {}
    for r in title_block or []:
        if not _is_order_field(r.get("field", "")):
            continue
        pno, v = r.get("page"), (r.get("value") or "").strip()
        if not pno:
            continue
        # 同页可能有多条配对结果，非空的优先
        if pno not in per_page or (not per_page[pno] and v):
            per_page[pno] = v

    if not per_page:
        return {"field": "订单编号", "pattern": "ZD-XXXXXX / BJ-XXXXXX（前缀 + 6 位数字）",
                "values": [], "ok": False, "reason": "未采集到订单编号栏",
                "pages": [], "per_page": {}, "bad_pages": [], "good_pages": []}

    detail, bad, good = {}, [], []
    for pno, v in sorted(per_page.items()):
        ok_p = bool(v) and bool(ORDER_RE.match(v))
        detail[str(pno)] = {"value": v, "ok": ok_p}
        (good if ok_p else bad).append(pno)

    uniq = list(dict.fromkeys([v for v in per_page.values() if v]))

    if not bad:
        reason = ""
    else:
        blanks = [p for p in bad if not per_page.get(p)]
        wrong = [p for p in bad if per_page.get(p)]
        parts = []
        if wrong:
            by_val = {}
            for p in wrong:
                by_val.setdefault(per_page[p], []).append(p)
            parts.append("、".join("第%s页填「%s」" % (_page_ranges(ps), v)
                                   for v, ps in by_val.items()))
        if blanks:
            parts.append("第%s页未填" % _page_ranges(blanks))
        reason = "%s；只认 ZD-XXXXXX 或 BJ-XXXXXX（前缀 + 6 位数字）" % "，".join(parts)

    return {
        "field": "订单编号",
        "pattern": "ZD-XXXXXX / BJ-XXXXXX（前缀 + 6 位数字）",
        "values": uniq[:8],
        "ok": not bad,
        "reason": reason,
        "pages": sorted(per_page),
        "per_page": detail,
        "bad_pages": bad,
        "good_pages": good,
    }


def find_key_info(items, title_block, hw_lib=None, page_boxes=None):
    """只在右侧信息栏审核区内找，避免把图内说明或底部固定模板栏名当成已填写。

    信息栏范围 = 该页所有栏名/栏值坐标的外包框（略放宽），传入 page_boxes 时叠加右侧栏几何隔离。
    五金口径（v2.4.1）：只核对厂家/名称是否在产品库/标准词表，彻底取消缺规格提醒。
    """
    hw_lib = hw_lib or {"loaded": False, "path": "", "categories": {}}
    # 先按页剔除底部固定栏名黑名单、底部非审核区与左侧边缘；传入 page_boxes 时仅保留右侧信息栏带
    if page_boxes:
        by_pg_raw = {}
        for it in items:
            by_pg_raw.setdefault(it.get("page", 0), []).append(it)
        bounds_by_pg = {}
        for pg, p_its in by_pg_raw.items():
            if isinstance(pg, int) and 1 <= pg <= len(page_boxes):
                bounds_by_pg[pg] = (page_boxes[pg - 1], _page_right_bounds(p_its, page_boxes[pg - 1]))
        filtered_items = []
        for it in items:
            pg = it.get("page", 0)
            if pg in bounds_by_pg:
                pbox, (rx_min, brx_min) = bounds_by_pg[pg]
                if _is_non_audit_zone(it, page_box=pbox, bottom_right_x=brx_min):
                    continue
                if it.get("x", 0.0) < rx_min:
                    continue
            else:
                if _is_non_audit_zone(it):
                    continue
            filtered_items.append(it)
    else:
        filtered_items = [it for it in items if not _is_non_audit_zone(it)]

    pts = {}
    for r in title_block:
        pts.setdefault(r.get("page", 0), []).append((r["x"], r["y"]))
    boxes = {}
    for pg, xy in pts.items():
        xs = [p[0] for p in xy]
        ys = [p[1] for p in xy]
        boxes[pg] = (min(xs) - 1500, min(ys) - 1500, max(xs) + 3000, max(ys) + 1500)

    # page=0 表示不属于任何页框（客户原图、旧模板残留），不能算作本单信息栏
    framed = {pg for pg in boxes if pg >= 1}
    panel = [it for it in filtered_items
             if (it.get("page", 0) in framed or not framed)
             and (lambda b: b and b[0] <= it["x"] <= b[2] and b[1] <= it["y"] <= b[3])(
                 boxes.get(it.get("page", 0)))]
    # 只取图框信息栏文字：图内工艺标注（is_frame=False，如「上翻门（配气撑）」「抽轨类型」）
    # 虽落在信息栏外包框附近，但不是填报内容，剔除以免误判五金/材料颜色。
    # 例外：「设计信息」正文常以 layer 0 的 MTEXT 直接画在信息栏里，形如
    # 「柜体：凝脂白-多层」「铰链：DTC厚门铰链」——它带了「栏名：值」结构，必须保留，
    # 否则 R15/R16 会假阳性（实测示例楼盘D ZD-100004：材料与五金全写在设计信息里）。
    framed_panel = [it for it in panel if it.get("is_frame")]
    if framed_panel:
        labelled = [it for it in panel
                    if not it.get("is_frame") and LABEL_LINE_RE.search((it.get("t") or "").strip())]
        panel = framed_panel + labelled
    lines = list(_info_lines(panel))

    out = {}

    # R15 柜体材料颜色
    hit = next((t[:80] for t in lines if MATERIAL_RE.search(t)), None)
    out["柜体材料颜色"] = {"found": bool(hit), "evidence": hit or "", "where": "信息栏" if hit else ""}

    # R16 五金名称：与产品库/标准词表核对，不看规格
    alias_map = alias_map_of(hw_lib)
    hw, hw_generic = parse_hw_items(lines, alias_map)
    lib_cats = hw_lib.get("categories") or {}
    all_brands = {b for c in lib_cats.values() for b in (c.get("brands") or [])}
    unknown, unmatched, spec_only, hints, external = [], [], [], [], []
    for it in hw:
        if it.get("external"):
            external.append(it["raw"])
            it["state"] = "external"
            continue
        if not it["cats"]:
            unknown.append(it["raw"])
            it["state"] = "unknown"
            continue
        if not hw_lib["loaded"]:
            it["state"] = "no_lib"
            continue
        miss = [c for c in it["cats"] if c not in lib_cats]
        if miss:
            unknown.append(it["raw"])
            it["state"] = "unknown"
            continue
        st, by, hit, sug = match_hw_item(it["cats"][0], it["value"],
                                         lib_cats[it["cats"][0]], all_brands)
        it.update({"state": st, "match_by": by, "hit": hit, "suggest": sug})
        if st == "mismatch":
            unmatched.append(it["raw"])
        elif st == "spec_only":
            spec_only.append(it["raw"])
        elif st == "hint":
            hints.append(it["raw"])

    if not hw and not hw_generic:
        verdict, ev = "no_items", "信息栏未出现任何五金项"
    elif not hw:
        verdict, ev = "need_confirm", "仅写「五金：品牌」，未列具体五金名称：" + " / ".join(hw_generic[:3])
    elif not hw_lib["loaded"]:
        verdict, ev = "need_confirm", "未加载产品库，五金名称未核对"
    elif unmatched:
        verdict, ev = "name_mismatch", "产品库无对应名称：" + " / ".join(x[:32] for x in unmatched[:3])
    elif unknown:
        verdict, ev = "need_confirm", "五金名称无法归类，需人工核对：" + " / ".join(x[:30] for x in unknown[:4])
    else:
        verdict, ev = "ok", hw[0]["raw"]

    out["五金"] = {
        "found": verdict == "ok",
        "verdict": verdict,
        "evidence": ev,
        "where": "信息栏",
        "items": hw,
        "generic": hw_generic[:4],
        "unknown": unknown[:6],
        "unmatched": unmatched[:6],
        "spec_only": spec_only[:6],
        "hints": hints[:6],
        "external": external[:6],
        # v2.4.1 口径：五金只核厂家/名称，彻底取消缺规格提示
        "no_spec": [],
        "spec_tip": "",
        "hint_tip": ("%d 项五金名称在库中无对应，仅提示（拉手/衣通/挂衣钩 允许描述性写法）" % len(hints))
                    if hints else "",
        "library": {"loaded": hw_lib["loaded"], "path": hw_lib["path"],
                    "source": (hw_lib.get("meta") or {}).get("source", ""),
                    "rows": (hw_lib.get("meta") or {}).get("rows_hardware"),
                    "categories": len(lib_cats)},
    }
    return out


def _compact_key_info(key_info):
    """把 find_key_info() 的结果压成判定够用的摘要，去掉重复明细。"""
    out = {}
    for k, v in (key_info or {}).items():
        if not isinstance(v, dict):
            out[k] = v
            continue
        c = {"found": v.get("found"), "where": v.get("where", "")}
        for f in ("verdict", "raw_verdict", "evidence", "generic", "unknown", "unmatched",
                  "raw_unmatched", "spec_only", "hints", "raw_hints", "external", "no_spec",
                  "spec_tip", "hint_tip", "library", "overridden", "override_ids"):
            val = v.get(f)
            if val not in ("", None, [], {}):
                c[f] = val
        out[k] = c
    return out


def _compact_view_dims(view_dim_checks):
    """摘要版三视图核对：一致页只留一行结论，有候选/冲突才展开明细与尺寸坐标。

    完整视图清单（每个视图的包围盒、覆盖率、对齐比对）只留在 facts.json，
    避免把几十 KB 的几何明细塞进 AI 的上下文。
    """
    out = []
    for c in view_dim_checks or []:
        cands = c.get("candidates") or []
        verdict = c.get("verdict") or ("ok" if not cands else "need_confirm")
        row = {"page": c.get("page"), "ok": not cands,
               "verdict": verdict,
               "views": len(c.get("views") or []),
               "checks": len(c.get("checks") or []),
               "checked_axes": sorted({k["axis"] for k in c.get("checks") or [] if k.get("axis")})}
        if cands:
            row["candidates"] = [
                {"rule": k.get("rule"), "axis": k.get("axis"),
                 "verdict": k.get("verdict"), "confidence": k.get("confidence"),
                 "possible_craft_offset": bool(k.get("possible_craft_offset")),
                 "diff": k.get("diff"),
                 "views": k.get("views"), "points": k.get("points"),
                 "detail": k.get("detail")}
                for k in cands]
        out.append(row)
    return out


def build_facts_summary(facts, page_boxes, void_pages, page_key_info):
    """生成 facts_summary.json 的内容：保留判定所需事实，去掉原始 texts。"""
    def _clip(s, n=80):
        return s[:n] if isinstance(s, str) else s

    tb_by_page = {}
    for r in facts.get("title_block") or []:
        tb_by_page.setdefault(str(r.get("page", 0)), []).append(
            {"field": r.get("field", ""), "value": r.get("value", "")})

    contacts = []
    for c in facts.get("contact_hits") or []:
        contacts.append({k: _clip(c.get(k), 60) for k in
                         ("value", "kind", "field", "field_owner", "allowed",
                          "allow_reason", "page", "raw")})
    contacts_orig = facts.get("contact_hits_original") or []

    frames = []
    for f in facts.get("frames") or []:
        frames.append({
            "block": f.get("block"),
            "page": f.get("page"),
            "bbox": f.get("bbox"),
            "xscale": f.get("xscale"),
            "yscale": f.get("yscale"),
            "scale": f.get("scale"),
            "attribs": {k: _clip(v) for k, v in (f.get("attribs") or {}).items()},
        })

    small_body = []
    for t in (facts.get("small_text_body") or [])[:20]:
        small_body.append({"t": _clip(t.get("t"), 50), "h": t.get("h"),
                           "layer": t.get("layer")})

    scope = dict(facts.get("scope") or {})
    scope["original_samples"] = (scope.get("original_samples") or [])[:5]

    summary = {
        "schema": "dwg-audit/facts-summary/1",
        "note": ("精简事实汇总，供 AI 按 standards/redlines.md 判定；"
                 "完整原始文字见同目录 facts.json 的 texts 字段。"
                 "page=0 为客户原图区，不参与任何红线与打分判定。"),
        "file": facts.get("file"),
        "dxf": facts.get("dxf") or facts.get("file"),
        "dxfversion": facts.get("dxfversion"),
        "size_mb": facts.get("size_mb"),
        "units": facts.get("units"),
        "counts": {
            "entities": facts.get("entity_total"),
            "layers": facts.get("layer_count"),
            "texts": facts.get("text_count"),
            "dimensions": facts.get("dim_count"),
            "frames": facts.get("frame_insert_count"),
            "pages": len(page_boxes or []),
            "void_pages": sorted(void_pages or []),
        },
        "scope": scope,
        "frame_pages": [{"page": i, "bbox": [round(v) for v in bb]}
                        for i, bb in enumerate(page_boxes or [], 1)],
        "frames": frames,
        "template": facts.get("template"),
        "title_block_by_page": tb_by_page,
        "key_info_by_page": page_key_info or {},
        "key_info": _compact_key_info(facts.get("key_info")),
        "order_no": facts.get("order_no"),
        "view_dim_checks": _compact_view_dims(facts.get("view_dim_checks")),
        "contacts": {
            "in_frame": contacts,
            "original_count": len(contacts_orig),
            "original_samples": [{k: _clip(c.get(k), 60) for k in
                                  ("value", "kind", "field", "raw")}
                                 for c in contacts_orig[:5]],
        },
        "other_hits": facts.get("other_hits") or {},
        "other_hits_original_count": len(facts.get("other_hits_original") or {}),
        "font": {
            "deprecated": True,
            "small_text_deprecated": True,
            "note": "E1 字高审核已于 v2.4.1 停用，标注/正文/表头字高一律不审，以下仅作历史诊断参考",
            "height_dist": facts.get("height_dist"),
            "small_text_count": facts.get("small_text_count"),
            "small_text_body_count": facts.get("small_text_body_count"),
            "zero_height_count": facts.get("zero_height_count"),
            "frame_text_count": (facts.get("scope") or {}).get("frame_text_count"),
            "frame_small_text_count": (facts.get("scope") or {}).get("frame_small_text_count"),
            "small_text_body": small_body,
        },
        "layers": {
            "count": facts.get("layer_count"),
            "top_use": facts.get("layer_use"),
            "frame_block_names": facts.get("frame_block_names"),
        },
        "dimensions": {
            "count": facts.get("dim_count"),
            "layers": facts.get("dim_layers"),
            "in_frame_layers": facts.get("dim_layers_frame"),
        },
        "blocks": facts.get("block_inserts"),
        "hw_library": facts.get("hw_library"),
        "active_overrides": facts.get("active_overrides") or [],
        "override_diagnostics": facts.get("override_diagnostics") or [],
    }
    if facts.get("dim_layers_frame_override"):
        _r10o = facts["dim_layers_frame_override"]
        summary["dimensions"].update({
            "overridden": True,
            "override_ids": _r10o.get("override_ids") or [],
            "raw_in_frame_layers": _r10o.get("raw_dim_layers_frame"),
            "allowed_layers": _r10o.get("allowed_layers"),
            "matched_layers": _r10o.get("matched_layers"),
        })
    return summary


# ---------------------------------------------------------------------------
# 三视图柜体总体尺寸核对（R17：单页长/高/深三轴核对 + 结构化视图输出供跨页汇总）
#
# 设计原则：
#   a. 仅扫描 page >= 1、非打叉作废页、且位于图框绘图区（x <= x0 + 0.78*W，排除右侧信息栏与底栏）的标注；
#   b. 按包围盒间隙聚类成视图区域，结合邻近非歧义视图标题绑定 view_type 与归一化 face_id；
#      动态块同坐标并存多个互斥视图类型时标 ambiguous，保持 view_type="unknown"；
#   c. 附件小件隔离：聚类附近带附件词且 view_type=="unknown" 时标 is_attachment=True，不参与主柜比对；
#   d. 单页执行三轴核对：长对正（总宽 W，投影对齐）、高平齐（总高 H，投影对齐）、
#      宽相等（总深 D：俯视图垂直总深 ↔ 侧视图/剖面图水平总深，多深优先做集合包含校验 ±2.0mm）；
#   e. 统一容差 DIM_TOL = 2.0mm，识别 1 对 1 工艺口径差并输出三态 verdict ∈ {ok, mismatch, need_confirm}，
#      同时保留 candidates[] 兼容字段（level/confirmed/rule/points 等）。
# ---------------------------------------------------------------------------
_VIEW_MAP = {
    "俯视图": "top", "平面图": "top",
    # 门图归入立面图（2026-12-12）；此处只用于尺寸核对的分组，与 R6 完整性判定分开
    "立面图": "elevation", "门图": "elevation", "门板图": "elevation", "门型图": "elevation",
    "立面门型图": "elevation",
    "结构图": "structure", "内部结构图": "structure",
    # 剖面与侧视在尺寸核对里同组（都要核总高/总深），R6 完整性判定则分开（见 page_analysis.py）
    "侧视图": "side", "剖面图": "side", "剖视图": "side",
}
_VIEW_TITLE_PATTERNS = [
    ("立面门型图", "立面图"),
    ("柜体结构图", "结构图"),
    ("内部结构图", "结构图"),
    ("平面结构图", "俯视图"),
    ("上柜平面", "俯视图"),
    ("下柜平面", "俯视图"),
    ("左侧视图", "侧视图"),
    ("右侧视图", "侧视图"),
    ("左视图", "侧视图"),
    ("右视图", "侧视图"),
    ("门板图", "立面图"),
    ("门型图", "立面图"),
    ("柜体图", "结构图"),
    ("俯视图", "俯视图"),
    ("平面图", "俯视图"),
    ("顶视图", "俯视图"),
    ("仰视图", "俯视图"),
    ("立面图", "立面图"),
    ("结构图", "结构图"),
    ("侧视图", "侧视图"),
    ("剖面图", "剖面图"),
    ("剖视图", "剖面图"),
    ("门图", "立面图"),
    ("正面图", "立面图"),
    ("剖图", "剖面图"),
    ("俯视", "俯视图"),
    ("立面", "立面图"),
    ("结构", "结构图"),
    ("侧视", "侧视图"),
    ("剖面", "剖面图"),
    ("剖视", "剖面图"),
]
_VIEW_TITLE_EXCLUDE = (
    "平面布局", "平面布置", "原始平面", "原始结构", "三视图尺寸",
    "大样", "放大", "节点",
)
_ATTACHMENT_KWS = ("辅助板", "墙板", "收口", "踢脚", "盖线板", "大样", "放大")
_KITCHEN_FUZZY_KWS = ("橱柜", "厨柜", "厨房", "吊柜", "上柜", "下柜", "地柜", "高柜", "台面")
_CRAFT_OFFSET_H_VALS = (18.0, 20.0, 36.0, 50.0, 60.0, 80.0, 100.0)

_FACE_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z])(?:[-—]\1)?(?:面)?[-_·]?"
    r"(?:立面|结构|俯视|平面|顶视|仰视|侧视|左视|右视|剖面|剖视|剖|门板|门型|门|柜体|正面)"
)
_FACE_SUFFIX_RE = re.compile(
    r"(?:立面图?|结构图?|俯视图?|平面图?|顶视图?|仰视图?|侧视图?|左视图?|右视图?|"
    r"剖面图?|剖视图?|剖图?|门板图?|门型图?|门图?|柜体图?|正面图?)"
    r"[-_·]?([A-Z])(?:面)?(?![A-Za-z0-9])"
)

_VIEW_MIN_COVERAGE = 0.6      # 总体尺寸至少要覆盖视图该向跨度的 60%，否则不参与核对
DIM_TOL = 2.0                 # R17 统一尺寸一致性容差（图纸单位，通常为 mm）
_VIEW_DIM_TOL = DIM_TOL       # 向后兼容别名
_VIEW_CLUSTER_GAP = 0.01      # 视图聚类的间隙容差 = 页框长边 × 该比例


def _to_halfwidth_ascii(s):
    """将全角英数字（Ａ-Ｚ/ａ-ｚ/０-９）转为半角，便于归一化面号。"""
    out = []
    for ch in (s or ""):
        code = ord(ch)
        if 0xFF21 <= code <= 0xFF3A or 0xFF41 <= code <= 0xFF5A or 0xFF10 <= code <= 0xFF19:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _parse_view_title(text):
    """解析视图标题文本，返回 (view_type, face_id)。

    view_type ∈ {"俯视图", "立面图", "结构图", "侧视图", "剖面图"} 或 None；
    face_id ∈ {"A", "B", "C", "D", ...} 或 None。
    """
    raw = _to_halfwidth_ascii(str(text or "").strip())
    if not raw or ":" in raw or "：" in raw:
        return None, None
    compact = re.sub(r"\s+", "", raw)
    if not compact or len(compact) > 18:
        return None, None
    if any(ex in compact for ex in _VIEW_TITLE_EXCLUDE):
        return None, None
    if normalize(compact) in BOTTOM_FIXED_LABELS:
        return None, None
    view_type = None
    for kw, vt in _VIEW_TITLE_PATTERNS:
        if kw in compact:
            view_type = vt
            break
    if view_type is None:
        return None, None
    upper = compact.upper()
    face_id = None
    m = _FACE_PREFIX_RE.search(upper)
    if m:
        face_id = m.group(1)
    else:
        m2 = _FACE_SUFFIX_RE.search(upper)
        if m2:
            face_id = m2.group(1)
    return view_type, face_id


def _is_craft_offset(axis, diff):
    """判断 1 对 1（无第 3 视图多数派佐证）的尺寸差值是否落入常见工艺口径差区间。

    - depth（总深 D）：[16, 27] 或 [7, 11]（门板厚/背板/封边等）
    - height（总高 H）：{18, 20, 36, 50, 60, 80, 100}（每个值 ±2mm，踢脚/顶封板/台面等）
    - width（总宽 W）：[16, 52]（收口条/见光板/封板等）
    """
    d = abs(float(diff))
    if axis == "depth":
        return (16.0 <= d <= 27.0) or (7.0 <= d <= 11.0)
    if axis == "height":
        return any(abs(d - v) <= 2.0 for v in _CRAFT_OFFSET_H_VALS)
    if axis == "width":
        return 16.0 <= d <= 52.0
    return False


def _point_to_bbox_dist(px, py, bb):
    """点 (px, py) 到矩形 bbox=(x0,y0,x1,y1) 的 (dx, dy, euclidean_dist)。"""
    x0, y0, x1, y1 = bb
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return dx, dy, math.hypot(dx, dy)


def _extract_top_depths(ds, gx0, gx1, gy0, gy1, overall_v):
    """从俯视图的垂直标注中提取全部有效总深候选（支持 L 型/错层/多深柜体）。

    按水平位置分列，每列取跨度最大且覆盖率 >= 35%（值 >= 100mm）的垂直标注，
    避免同一侧内部的隔板/背板细碎尺寸混入多深集合。
    """
    gw = max(float(gx1) - float(gx0), 1.0)
    gh = max(float(gy1) - float(gy0), 1.0)
    vals = []
    if overall_v and "rejected" not in overall_v:
        vals.append(float(overall_v["value"]))
    vds = [d for d in ds if d.get("ori") == "v"]
    if vds:
        col_gap = max(gw * 0.15, 100.0)
        sorted_vds = sorted(vds, key=lambda d: (d["geom"][0] + d["geom"][2]) / 2.0)
        cols = [[sorted_vds[0]]]
        for d in sorted_vds[1:]:
            cx = (d["geom"][0] + d["geom"][2]) / 2.0
            prev_cx = (cols[-1][-1]["geom"][0] + cols[-1][-1]["geom"][2]) / 2.0
            if cx - prev_cx > col_gap:
                cols.append([d])
            else:
                cols[-1].append(d)
        for col in cols:
            best_d = None
            best_cov = 0.0
            for d in col:
                a, b = d["span"]
                cov = max(0.0, min(b, gy1) - max(a, gy0)) / gh
                if best_d is None or cov > best_cov + 1e-9:
                    best_d, best_cov = d, cov
            if best_d is not None and best_cov >= 0.35 and float(best_d["value"]) >= 100.0:
                vals.append(float(best_d["value"]))
    if not vals:
        return []
    return [b[0] for b in _dim_buckets(vals, tol=DIM_TOL)]


def _dim_geom(d):
    """取一个 DIMENSION 的几何摘要，失败返回 None。

    返回 value（标注值）、ori（h/v）、span（该方向起止坐标）、geom（定义点包围盒）、
    bbox（含标注文字的包围盒）、text（标注文字中点）。
    """
    try:
        pts = []
        for name in ("defpoint", "defpoint2", "defpoint3"):
            if d.dxf.hasattr(name):
                p = getattr(d.dxf, name)
                pts.append((float(p.x), float(p.y)))
        if not pts:
            return None
        tm = getattr(d.dxf, "text_midpoint", None)
        text = (float(tm.x), float(tm.y)) if tm is not None else pts[0]
        # 空串和 <> 表示自动标注。手工改为明确数值时以图面文字为准。
        # 空格隐藏文字，其他不可读的替代文字也不能用几何长度冒充标注值。
        label = getattr(d.dxf, "text", "") or ""
        if not label or "<>" in label:
            value = float(d.get_measurement())
        else:
            number = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:mm|毫米)?", label.strip(), re.I)
            value = float(number[1]) if number else None
    except Exception:
        return None
    if value is not None and value <= 1.0:
        return None
    p2 = pts[1] if len(pts) > 1 else pts[0]
    p3 = pts[2] if len(pts) > 2 else pts[0]
    if abs(p3[0] - p2[0]) >= abs(p3[1] - p2[1]):
        ori, span = "h", (min(p2[0], p3[0]), max(p2[0], p3[0]))
    else:
        ori, span = "v", (min(p2[1], p3[1]), max(p2[1], p3[1]))
    gx = [p[0] for p in pts]
    gy = [p[1] for p in pts]
    bx = gx + [text[0]]
    by = gy + [text[1]]
    return {
        "value": round(value, 1) if value is not None else None,
        "ori": ori,
        "span": span,
        "dim_line": round(pts[0][1 if ori == "h" else 0], 1),
        "geom": (min(gx), min(gy), max(gx), max(gy)),
        "bbox": (min(bx), min(by), max(bx), max(by)),
        "text": (round(text[0], 1), round(text[1], 1)),
    }


def _cluster_boxes(boxes, gap):
    """按包围盒间隙聚类（并查集）：间隙 <= gap 视为同一个视图。

    同列上下排布的两个视图之间必有明显空档（远大于 gap），因此不会被并到一起；
    同一视图内的横竖标注、引线、文字互相贴近，能连成一片。
    """
    n = len(boxes)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    order = sorted(range(n), key=lambda i: boxes[i][0])
    for oi, i in enumerate(order):
        xi0, yi0, xi1, yi1 = boxes[i]
        for j in order[oi + 1:]:
            xj0, yj0, xj1, yj1 = boxes[j]
            if xj0 > xi1 + gap:
                break                       # 按 x0 排序，后面只会更远
            if xj1 < xi0 - gap or yj1 < yi0 - gap or yj0 > yi1 + gap:
                continue
            union(i, j)

    groups = collections.defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    return [sorted(v) for v in groups.values()]


def _overall_candidates(ds):
    """只允许单条可见标注代表总体尺寸，不能把同线最长一段当成总体。

    看同一标注线的起止位置，不相加、不补板厚。隐藏文字的板件仍可标识
    分段边界，但其测量值不参与核对。不同标注线独立处理，保留多深柜。
    """
    lines = collections.defaultdict(list)
    for d in ds:
        lines[d["ori"], d.get("dim_line")].append(d)
    candidates = []
    for line in lines.values():
        lo = min(d["span"][0] for d in line)
        hi = max(d["span"][1] for d in line)
        for d in line:
            a, b = d["span"]
            if d["value"] is not None and a <= lo + DIM_TOL and b >= hi - DIM_TOL:
                candidates.append(d)
    return candidates


def _pick_overall(entries, lo, hi):
    """在同一个视图的同一方向标注里选「总体尺寸」：取覆盖率最大的一条。

    覆盖率 = 标注跨度 / 视图该向总跨度（裁剪到视图范围内，0~1）。
    内部隔板、分层标注只覆盖一小段；总体尺寸覆盖整幅。不用 max()，因为同一视图里
    深度 390 与高度 2395 可能同时存在，谁大并不代表谁是总体。
    """
    ext = max(float(hi) - float(lo), 1e-9)
    best = None
    for e in entries:
        a, b = e["span"]
        cov = max(0.0, min(b, hi) - max(a, lo)) / ext
        if best is None or cov > best["coverage"] + 1e-9:
            best = {"value": e["value"],
                    "coverage": min(cov, 1.0),
                    "span": [round(a, 1), round(b, 1)],
                    "text": list(e["text"])}
    if best is None:
        return None
    best["coverage"] = round(best["coverage"], 3)
    if best["coverage"] < _VIEW_MIN_COVERAGE:
        best["rejected"] = ("覆盖率 %.0f%% < %.0f%%，未当作总体尺寸"
                            % (best["coverage"] * 100, _VIEW_MIN_COVERAGE * 100))
    return best


def _dim_buckets(values, tol=None):
    """把尺寸值合并成「互不相同」的桶，返回 [(代表值, [原值...])]，按值升序。"""
    tol = DIM_TOL if tol is None else tol
    buckets = []
    for v in sorted(values):
        if buckets and abs(v - buckets[-1][0]) <= tol:
            buckets[-1][1].append(v)
        else:
            buckets.append([v, [v]])
    return [(b[0], b[1]) for b in buckets]


def _view_dim_check(page_no, page_box, dim_geoms, items, body_ratio=0.78):
    """单页三视图总体尺寸核对（R17），输出结构化视图与三轴判定。无标注时返回 None。"""
    x0, y0, x1, y1 = page_box
    pw, ph = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
    body_xmax = x0 + pw * body_ratio     # 排除右侧信息栏
    bottom_ymax = y0 + ph * 0.05         # 排除底栏
    gap = max(pw, ph) * _VIEW_CLUSTER_GAP

    geo = []
    for g in dim_geoms or []:
        bx = g["bbox"]
        cx, cy = (bx[0] + bx[2]) / 2.0, (bx[1] + bx[3]) / 2.0
        if cx > body_xmax or not (x0 <= cx <= x1 and y0 <= cy <= y1):
            continue
        if cy <= bottom_ymax or bx[3] <= y0 + ph * 0.08:
            continue
        geo.append(g)
    if not geo:
        return None

    groups = _cluster_boxes([g["bbox"] for g in geo], gap)

    # 扫描页内绘图区文字：收集视图标题点、附件小件提示词与橱柜/上下柜模糊场景词
    label_pts = collections.defaultdict(list)   # (rx, ry) -> [(view_type, face_id, raw_text)]
    attach_pts = []                             # [(x, y, kw, raw_text)]
    page_kitchen_fuzzy = False
    for it in items:
        if it.get("page") != page_no:
            continue
        ix, iy = float(it.get("x", 0.0)), float(it.get("y", 0.0))
        raw_t = str(it.get("t") or "").strip()
        if not raw_t:
            continue
        nt = normalize(raw_t)
        if nt in BOTTOM_FIXED_LABELS or "三合一孔位朝外" in nt:
            continue
        # 橱柜/上下柜模糊词检查（含图纸名称，排除底部固定栏名）
        if not it.get("is_frame") and any(k in raw_t for k in _KITCHEN_FUZZY_KWS):
            page_kitchen_fuzzy = True
        if ix > body_xmax or iy <= bottom_ymax:
            continue
        vt, fid = _parse_view_title(raw_t)
        if vt is not None:
            key = (int(round(ix, -1)), int(round(iy, -1)))
            label_pts[key].append((vt, fid, raw_t[:24]))
            continue
        if len(nt) <= 24:
            for akw in _ATTACHMENT_KWS:
                if akw in raw_t:
                    attach_pts.append((ix, iy, akw, raw_t[:24]))
                    break

    # 先构建原始几何聚类
    raw_clusters = []
    for gi, idxs in enumerate(groups, 1):
        ds = [geo[i] for i in idxs]
        gx0 = min(d["geom"][0] for d in ds)
        gx1 = max(d["geom"][2] for d in ds)
        gy0 = min(d["geom"][1] for d in ds)
        gy1 = max(d["geom"][3] for d in ds)
        raw_clusters.append({
            "gi": gi,
            "ds": ds,
            "bbox": (gx0, gy0, gx1, gy1),
        })
    # 按坐标稳定排序后再编号 v1, v2, ...
    raw_clusters.sort(key=lambda c: (round(c["bbox"][0], -2), -round(c["bbox"][1], -2)))

    # 视图标题点归属到距离最近的合法聚类（避免无标题小件误抢远处主视图标题）
    cluster_labels = collections.defaultdict(list)  # ci -> [(dist, key, recs)]
    for key, recs in label_pts.items():
        lx, ly = float(key[0]), float(key[1])
        best_ci, best_rank = None, None
        for ci, cl in enumerate(raw_clusters):
            gx0, gy0, gx1, gy1 = cl["bbox"]
            gw, gh = max(gx1 - gx0, 1.0), max(gy1 - gy0, 1.0)
            dx, dy, dist = _point_to_bbox_dist(lx, ly, cl["bbox"])
            max_dx = max(gw * 0.65, pw * 0.08)
            max_dy = max(gh * 0.65, ph * 0.14)
            max_dist = max(max(gw, gh) * 0.85, max(pw, ph) * 0.14)
            if dx <= max_dx and dy <= max_dy and dist <= max_dist:
                rank = (dist, dx, dy)
                if best_rank is None or rank < best_rank:
                    best_ci, best_rank = ci, rank
        if best_ci is not None:
            cluster_labels[best_ci].append((best_rank[0], key, recs))

    # 附件词归属到距离最近的合法聚类
    cluster_attach = collections.defaultdict(list)  # ci -> [(dist, kw, raw_t)]
    for ax, ay, akw, araw in attach_pts:
        best_ci, best_rank = None, None
        for ci, cl in enumerate(raw_clusters):
            gx0, gy0, gx1, gy1 = cl["bbox"]
            gw, gh = max(gx1 - gx0, 1.0), max(gy1 - gy0, 1.0)
            dx, dy, dist = _point_to_bbox_dist(ax, ay, cl["bbox"])
            max_dx = max(gw * 0.85, pw * 0.08)
            max_dy = max(gh * 0.85, ph * 0.10)
            max_dist = max(max(gw, gh) * 0.95, max(pw, ph) * 0.11)
            if dx <= max_dx and dy <= max_dy and dist <= max_dist:
                rank = (dist, dx, dy)
                if best_rank is None or rank < best_rank:
                    best_ci, best_rank = ci, rank
        if best_ci is not None:
            cluster_attach[best_ci].append((best_rank[0], akw, araw))

    views = []
    for ci, cl in enumerate(raw_clusters):
        gx0, gy0, gx1, gy1 = cl["bbox"]
        ds = cl["ds"]
        hint = None
        view_type = "unknown"
        face_id = None
        bound_lbls = cluster_labels.get(ci) or []
        if bound_lbls:
            bound_lbls.sort(key=lambda x: x[0])
            _, key, recs = bound_lbls[0]
            uniq_vts = sorted({r[0] for r in recs})
            uniq_names = sorted({r[2] for r in recs})
            is_amb = len(uniq_vts) > 1
            hint = {
                "names": uniq_names,
                "view_types": uniq_vts,
                "at": [key[0], key[1]],
                "ambiguous": is_amb,
            }
            if not is_amb:
                view_type = uniq_vts[0]
                fids = sorted({r[1] for r in recs if r[1]})
                face_id = fids[0] if len(fids) == 1 else None

        is_attachment = False
        att_kw = None
        if view_type == "unknown":
            att_list = cluster_attach.get(ci) or []
            if att_list:
                att_list.sort(key=lambda x: x[0])
                is_attachment = True
                att_kw = att_list[0][1]

        totals = _overall_candidates(ds)
        overall_w = _pick_overall([d for d in totals if d["ori"] == "h"], gx0, gx1)
        overall_h = _pick_overall([d for d in totals if d["ori"] == "v"], gy0, gy1)
        if view_type == "俯视图":
            overall_d = overall_h
            overall_d_values = _extract_top_depths(totals, gx0, gx1, gy0, gy1, overall_h)
        elif view_type in ("侧视图", "剖面图"):
            overall_d = overall_w
            overall_d_values = [overall_d["value"]] if overall_d and "rejected" not in overall_d else []
        else:
            overall_d = None
            overall_d_values = []

        vrec = {
            "page": page_no,
            "view": "v%d" % (ci + 1),
            "view_type": view_type,
            "face_id": face_id,
            "is_attachment": is_attachment,
            "bbox": [round(v, 1) for v in (gx0, gy0, gx1, gy1)],
            "dim_count": len(ds),
            "overall_w": overall_w,
            "overall_h": overall_h,
            "overall_d": overall_d,
            "overall_d_values": overall_d_values,
            "label_hint": hint,
        }
        if att_kw:
            vrec["attachment_kw"] = att_kw
        views.append(vrec)

    # 同柜多面时，未标面的视图不能把 A、B 面串进同一组。单面页保留原有投影配对。
    faces = {v["face_id"] for v in views if v["face_id"]}
    by_face = collections.defaultdict(list)
    for v in views:
        by_face[v["face_id"] if len(faces) > 1 else None].append(v)
    checks, candidates = [], []
    for group in by_face.values():
        axis_checks, conflicts = _compare_view_totals(page_no, group, page_kitchen_fuzzy)
        checks.extend(axis_checks)
        candidates.extend(conflicts)

    if any(c.get("verdict") == "mismatch" for c in candidates):
        page_verdict = "mismatch"
    elif candidates:
        page_verdict = "need_confirm"
    else:
        page_verdict = "ok"

    return {
        "page": page_no,
        "conclusion": "r17",
        "verdict": page_verdict,
        "note": ("R17 三视图总体尺寸核对：只比对应视图直接标注的总尺寸，"
                 "内空分段不求和。仅核对 checks 所列方向（容差 ±2.0mm），差异只作提示。"),
        "ok": not candidates,
        "tolerance": DIM_TOL,
        "views": views,
        "checks": checks,
        "conflicts": candidates,     # 兼容旧字段名
        "candidates": candidates,
    }


def _compare_view_totals(page_no, views, page_kitchen_fuzzy):
    """在同一组对应视图内分别比较总宽、总高、总深。"""
    def _usable(o):
        return o if (o and "rejected" not in o) else None

    # 投影对齐：真实三视图按制图规则对齐——立面/俯视/结构同列上下时 x 向重合（长对正），
    # 立面/结构/剖面并排时 y 向重合（高平齐）。
    def _aligned(span_a, span_b, min_cov=0.7):
        (a0, a1), (b0, b1) = span_a, span_b
        la, lb = a1 - a0, b1 - b0
        if la <= 0 or lb <= 0:
            return False
        lo, hi = max(a0, b0), min(a1, b1)
        ov = hi - lo
        if ov <= 0:
            return False
        return ov / la >= min_cov and ov / lb >= min_cov

    def _pt_of(v, o):
        return {
            "page": page_no,
            "view": v["view"],
            "view_type": v["view_type"],
            "face_id": v["face_id"],
            "value": o["value"],
            "x": o["text"][0],
            "y": o["text"][1],
            "span": o["span"],
            "coverage": o["coverage"],
        }

    def _emit_group_conflict(axis, rule, human, entries, fuzzy_scene=False):
        """对一组存在超容差差异的视图生成 checks 判定与 candidates 条目。"""
        buckets = _dim_buckets([e[1]["value"] for e in entries], tol=DIM_TOL)
        agree_n = max(len(b[1]) for b in buckets)
        majority = [b for b in buckets if len(b[1]) == agree_n and agree_n >= 2]
        out_cands = []

        if majority:
            maj_val = majority[0][0]
            peers = [(v, o) for v, o in entries if abs(o["value"] - maj_val) <= DIM_TOL]
            for value, _members in buckets:
                if abs(value - maj_val) <= DIM_TOL:
                    continue
                for v, o in [(v2, o2) for v2, o2 in entries
                             if abs(o2["value"] - value) <= DIM_TOL]:
                    diff = round(abs(o["value"] - maj_val), 1)
                    if fuzzy_scene and axis == "height":
                        verdict, conf = "need_confirm", "medium"
                        tail = "（页内含橱柜/上下柜特征，总高差异降为人工复核确认）"
                    else:
                        verdict, conf = "mismatch", "high"
                        tail = "（已有 %d 个视图多数派佐证，判定 R17 尺寸不一致）" % len(peers)
                    out_cands.append({
                        "rule": rule,
                        "level": "提示",
                        "confirmed": False,
                        "verdict": verdict,
                        "confidence": conf,
                        "possible_craft_offset": False,
                        "diff": diff,
                        "axis": axis,
                        "views": {v["view"]: o["value"],
                                  **{p[0]["view"]: p[1]["value"] for p in peers}},
                        "view_types": {v["view"]: v["view_type"],
                                       **{p[0]["view"]: p[0]["view_type"] for p in peers}},
                        "points": [_pt_of(v, o)],
                        "detail": ("视图 %s（%s）的%s为 %s，与另外 %d 个视图一致值 %s 相差 %smm；%s"
                                   % (v["view"], v["view_type"], human, o["value"], len(peers),
                                      "、".join(str(p[1]["value"]) for p in peers), diff, tail)),
                    })
        elif len(entries) == 2:
            (v1, o1), (v2, o2) = entries
            diff = round(abs(o1["value"] - o2["value"]), 1)
            craft = _is_craft_offset(axis, diff)
            both_typed = (v1["view_type"] != "unknown" and v2["view_type"] != "unknown")
            if craft:
                verdict = "need_confirm"
                conf = "medium"
                detail = (
                    "视图 %s（%s）与 %s（%s）的%s分别为 %s / %s（差值 %smm），"
                    "落入常见工艺口径差区间（门板厚/背板/踢脚/收口等）；"
                    "需复核区分「同基准标错 vs 异基准口径差」"
                    % (v1["view"], v1["view_type"], v2["view"], v2["view_type"],
                       human, o1["value"], o2["value"], diff)
                )
            elif fuzzy_scene and axis in ("height", "depth"):
                verdict = "need_confirm"
                conf = "low"
                detail = (
                    "视图 %s（%s）与 %s（%s）的%s不一致（%s / %s，差值 %smm），"
                    "页内存在橱柜/上下柜或多深特征，需人工/视觉复核确认"
                    % (v1["view"], v1["view_type"], v2["view"], v2["view_type"],
                       human, o1["value"], o2["value"], diff)
                )
            elif both_typed:
                verdict = "mismatch"
                conf = "high"
                detail = (
                    "视图 %s（%s）与 %s（%s）的%s不一致（%s / %s，差值 %smm > %smm），"
                    "视图类型明确且非工艺口径差，判定 R17 尺寸不一致"
                    % (v1["view"], v1["view_type"], v2["view"], v2["view_type"],
                       human, o1["value"], o2["value"], diff, DIM_TOL)
                )
            else:
                verdict = "need_confirm"
                conf = "low"
                detail = (
                    "投影对齐的视图 %s（%s）与 %s（%s）的%s不一致（%s / %s，差值 %smm），"
                    "存在未定型标题且无第三视图佐证，需人工/视觉复核确认"
                    % (v1["view"], v1["view_type"], v2["view"], v2["view_type"],
                       human, o1["value"], o2["value"], diff)
                )
            out_cands.append({
                "rule": rule,
                "level": "提示",
                "confirmed": False,
                "verdict": verdict,
                "confidence": conf,
                "possible_craft_offset": craft,
                "diff": diff,
                "axis": axis,
                "views": {v1["view"]: o1["value"], v2["view"]: o2["value"]},
                "view_types": {v1["view"]: v1["view_type"], v2["view"]: v2["view_type"]},
                "points": [_pt_of(v1, o1), _pt_of(v2, o2)],
                "detail": detail,
            })
        else:
            # 3+ 视图互不一致（无多数派）
            vals = [o["value"] for _, o in entries]
            diff = round(max(vals) - min(vals), 1)
            all_typed = all(v["view_type"] != "unknown" for v, _ in entries)
            if fuzzy_scene and axis in ("height", "depth"):
                verdict, conf = "need_confirm", "medium"
            elif all_typed:
                verdict, conf = "mismatch", "high"
            else:
                verdict, conf = "need_confirm", "low"
            out_cands.append({
                "rule": rule,
                "level": "提示",
                "confirmed": False,
                "verdict": verdict,
                "confidence": conf,
                "possible_craft_offset": False,
                "diff": diff,
                "axis": axis,
                "views": {v["view"]: o["value"] for v, o in entries},
                "view_types": {v["view"]: v["view_type"] for v, _ in entries},
                "points": [_pt_of(v, o) for v, o in entries],
                "detail": ("同轴 %d 个视图的%s互不一致（%s，最大差值 %smm）"
                           % (len(entries), human,
                              " / ".join("%s=%s" % (v["view"], o["value"]) for v, o in entries),
                              diff)),
            })
        return out_cands

    AXES = (
        ("width", "长对正（总宽不一致）", "总宽", "overall_w", ("侧视图", "剖面图")),
        ("height", "高平齐（总高不一致）", "总高", "overall_h", ("俯视图",)),
    )

    checks, candidates = [], []
    for axis, rule, human, key, excl_types in AXES:
        cands_idx = [
            i for i, v in enumerate(views)
            if not v.get("is_attachment")
            and v.get("view_type") not in excl_types
            and _usable(v.get(key))
        ]
        parent = {i: i for i in cands_idx}

        def find(i, _p=parent):
            while _p[i] != i:
                _p[i] = _p[_p[i]]
                i = _p[i]
            return i

        for oi, i in enumerate(cands_idx):
            for j in cands_idx[oi + 1:]:
                if _aligned(_usable(views[i][key])["span"], _usable(views[j][key])["span"]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[rj] = ri

        comps = collections.defaultdict(list)
        for i in cands_idx:
            comps[find(i)].append(i)

        for idxs in comps.values():
            if len(idxs) < 2:
                continue
            entries = [(views[i], _usable(views[i][key])) for i in idxs]
            buckets = _dim_buckets([e[1]["value"] for e in entries], tol=DIM_TOL)
            agree_n = max(len(b[1]) for b in buckets)
            if len(buckets) == 1:
                checks.append({
                    "axis": axis,
                    "views": [v["view"] for v, _ in entries],
                    "values": {v["view"]: o["value"] for v, o in entries},
                    "agree": [b[0] for b in buckets if len(b[1]) == agree_n],
                    "ok": True,
                    "verdict": "ok",
                })
                continue
            new_cands = _emit_group_conflict(
                axis, rule, human, entries, fuzzy_scene=page_kitchen_fuzzy
            )
            grp_verdict = (
                "mismatch" if any(c["verdict"] == "mismatch" for c in new_cands)
                else "need_confirm"
            )
            checks.append({
                "axis": axis,
                "views": [v["view"] for v, _ in entries],
                "values": {v["view"]: o["value"] for v, o in entries},
                "agree": [b[0] for b in buckets if len(b[1]) == agree_n],
                "ok": False,
                "verdict": grp_verdict,
            })
            candidates.extend(new_cands)

    # 单页「宽相等（总深 D）」：俯视图垂直总深 ↔ 侧视图/剖面图水平总深
    top_depth_views = [
        v for v in views
        if not v.get("is_attachment")
        and v.get("view_type") == "俯视图"
        and (_usable(v.get("overall_d")) or v.get("overall_d_values"))
    ]
    side_depth_views = [
        v for v in views
        if not v.get("is_attachment")
        and v.get("view_type") in ("侧视图", "剖面图")
        and _usable(v.get("overall_d"))
    ]
    if top_depth_views and side_depth_views:
        raw_top_ds = []
        for tv in top_depth_views:
            if tv.get("overall_d_values"):
                raw_top_ds.extend(tv["overall_d_values"])
            elif _usable(tv.get("overall_d")):
                raw_top_ds.append(_usable(tv["overall_d"])["value"])
        top_depths = [b[0] for b in _dim_buckets(raw_top_ds, tol=DIM_TOL)] if raw_top_ds else []

        if len(top_depths) > 1:
            # 多深俯视图：优先做集合包含校验 ±DIM_TOL
            unmatched_sides = []
            for sv in side_depth_views:
                so = _usable(sv["overall_d"])
                if not any(abs(so["value"] - td) <= DIM_TOL for td in top_depths):
                    unmatched_sides.append((sv, so))
            vals_map = {}
            for tv in top_depth_views:
                to = _usable(tv.get("overall_d"))
                vals_map[tv["view"]] = (to["value"] if to else top_depths[0])
            for sv in side_depth_views:
                vals_map[sv["view"]] = _usable(sv["overall_d"])["value"]
            if not unmatched_sides:
                checks.append({
                    "axis": "depth",
                    "mode": "set_inclusion",
                    "top_depths": top_depths,
                    "views": [v["view"] for v in top_depth_views + side_depth_views],
                    "values": vals_map,
                    "agree": top_depths,
                    "ok": True,
                    "verdict": "ok",
                })
            else:
                checks.append({
                    "axis": "depth",
                    "mode": "set_inclusion",
                    "top_depths": top_depths,
                    "views": [v["view"] for v in top_depth_views + side_depth_views],
                    "values": vals_map,
                    "agree": top_depths,
                    "ok": False,
                    "verdict": "need_confirm",
                })
                for sv, so in unmatched_sides:
                    min_diff = round(min(abs(so["value"] - td) for td in top_depths), 1)
                    craft = _is_craft_offset("depth", min_diff)
                    pts = [_pt_of(sv, so)]
                    for tv in top_depth_views:
                        to = _usable(tv.get("overall_d"))
                        if to:
                            pts.append(_pt_of(tv, to))
                    candidates.append({
                        "rule": "宽相等（总深不一致）",
                        "level": "提示",
                        "confirmed": False,
                        "verdict": "need_confirm",
                        "confidence": "medium" if craft else "low",
                        "possible_craft_offset": craft,
                        "diff": min_diff,
                        "axis": "depth",
                        "top_depths": top_depths,
                        "views": vals_map,
                        "view_types": {v["view"]: v["view_type"] for v in top_depth_views + side_depth_views},
                        "points": pts,
                        "detail": (
                            "多深场景下视图 %s（%s）的总深 %s 未命中俯视图有效深度集合 %s（最小差值 %smm），%s"
                            % (sv["view"], sv["view_type"], so["value"], top_depths, min_diff,
                               "落入工艺口径差区间，需复核区分「同基准标错 vs 异基准口径差」"
                               if craft else "需人工/视觉复核确认对应断面深度")
                        ),
                    })
        elif len(top_depths) == 1:
            entries = []
            for tv in top_depth_views:
                to = _usable(tv.get("overall_d"))
                if to:
                    entries.append((tv, to))
            for sv in side_depth_views:
                so = _usable(sv.get("overall_d"))
                if so:
                    entries.append((sv, so))
            if len(entries) >= 2:
                buckets = _dim_buckets([e[1]["value"] for e in entries], tol=DIM_TOL)
                agree_n = max(len(b[1]) for b in buckets)
                if len(buckets) == 1:
                    checks.append({
                        "axis": "depth",
                        "views": [v["view"] for v, _ in entries],
                        "values": {v["view"]: o["value"] for v, o in entries},
                        "agree": [b[0] for b in buckets if len(b[1]) == agree_n],
                        "ok": True,
                        "verdict": "ok",
                    })
                else:
                    new_cands = _emit_group_conflict(
                        "depth", "宽相等（总深不一致）", "总深", entries,
                        fuzzy_scene=page_kitchen_fuzzy
                    )
                    grp_verdict = (
                        "mismatch" if any(c["verdict"] == "mismatch" for c in new_cands)
                        else "need_confirm"
                    )
                    checks.append({
                        "axis": "depth",
                        "views": [v["view"] for v, _ in entries],
                        "values": {v["view"]: o["value"] for v, o in entries},
                        "agree": [b[0] for b in buckets if len(b[1]) == agree_n],
                        "ok": False,
                        "verdict": grp_verdict,
                    })
                    candidates.extend(new_cands)

    return checks, candidates


def _apply_template_overrides(template, merged, record_effect):
    """对 template（R9 / A1.max_frame_scale）应用局部口径覆盖，严格保留双轨原值。

    底线约束：
      - frame_state == 'none'（无图框块）严禁放行 R9 或放宽 A1.max_frame_scale；
      - A1.max_frame_scale 绝不放宽非等比缩放（non_uniform_scale_pages）；
      - 仅在确实放行了原本超限的页时记录 A1 applied_effects。
    """
    if not isinstance(template, dict) or not merged:
        return
    raw_frame_state = template.get("frame_state")
    if raw_frame_state == "none":
        # 铁律：无图框块严禁放行
        return

    raw_verdict = template.get("verdict")
    raw_using_new = template.get("using_new_frame")
    allow_blocks = merged.get("R9.allow_frame_blocks") or []
    allowed_map = {e["value"]: e["override_id"] for e in allow_blocks}

    used_oids = list(template.get("override_ids") or [])

    # R9：放行指定旧图框块（全旧或新旧混用均按实际插入的旧块判断，新块不需也不可替代豁免）
    if raw_frame_state in ("old", "mixed") and allowed_map:
        fb = template.get("frame_blocks") or []
        old_blocks = [b for b in fb if b != NEW_FRAME_BLOCK]
        if old_blocks and all(b in allowed_map for b in old_blocks):
            matched_blocks = old_blocks
            r9_oids = []
            for b in matched_blocks:
                oid = allowed_map[b]
                if oid not in r9_oids:
                    r9_oids.append(oid)
                if oid not in used_oids:
                    used_oids.append(oid)
            template["frame_state"] = "allowed"
            template["verdict"] = "ok"
            template["raw_frame_state"] = raw_frame_state
            template["raw_verdict"] = raw_verdict
            template["raw_using_new_frame"] = raw_using_new
            template["overridden"] = True
            template["override_ids"] = used_oids
            old_frames = template.get("old_frames")
            if isinstance(old_frames, list):
                for ent in old_frames:
                    if not isinstance(ent, dict):
                        continue
                    blk = ent.get("block")
                    if blk in allowed_map:
                        ent["allowed"] = True
                        oid = allowed_map[blk]
                        oids = ent.setdefault("override_ids", [])
                        if oid not in oids:
                            oids.append(oid)
            for oid in r9_oids:
                record_effect(oid, {
                    "clause": "R9",
                    "target": "template.frame_state",
                    "raw": raw_frame_state,
                    "effective": "allowed",
                    "detail": "放行旧图框块：%s" % "、".join(matched_blocks),
                })

    # A1.max_frame_scale：放宽图框块插入缩放上限（[30.0, 60.0]，不放宽非等比缩放或无图框块）
    a1_scalar = (merged.get("scalars") or {}).get("A1.max_frame_scale")
    if isinstance(a1_scalar, dict) and a1_scalar.get("value") is not None:
        new_limit = float(a1_scalar["value"])
        a1_oid = str(a1_scalar.get("override_id") or "")
        raw_limit = float(template.get("scale_limit", MAX_FRAME_SCALE))
        tol = float(template.get("scale_tolerance", FRAME_SCALE_TOL))
        frame_scales = template.get("frame_scales") or []
        raw_exceeded = list(template.get("scale_exceeded_pages") or [])
        raw_scale_ok = bool(template.get("scale_ok", True))
        if raw_exceeded and frame_scales:
            new_exceeded = sorted({
                int(fs["page"]) for fs in frame_scales
                if float(fs.get("scale", 0.0)) > new_limit + tol
            })
            released_pages = [p for p in raw_exceeded if p not in new_exceeded]
            if released_pages:
                template["raw_scale_limit"] = raw_limit
                template["raw_scale_exceeded_pages"] = raw_exceeded
                template["raw_scale_ok"] = raw_scale_ok
                template["scale_limit"] = new_limit
                for fs in frame_scales:
                    fs_ok = float(fs.get("scale", 0.0)) <= new_limit + tol
                    if fs_ok != fs.get("ok"):
                        fs["raw_ok"] = fs.get("ok")
                    fs["ok"] = fs_ok
                template["scale_exceeded_pages"] = new_exceeded
                template["scale_ok"] = not new_exceeded
                template["scale_overridden"] = True
                template["scale_override_id"] = a1_oid
                if a1_oid and a1_oid not in used_oids:
                    used_oids.append(a1_oid)
                if used_oids:
                    template["overridden"] = True
                    template["override_ids"] = used_oids
                record_effect(a1_oid, {
                    "clause": "A1",
                    "target": "template.scale_limit",
                    "raw": raw_limit,
                    "effective": new_limit,
                    "pages": released_pages,
                    "detail": "图框缩放上限由 %.1f× 放宽至 %.1f×，放行第%s页"
                              % (raw_limit, new_limit, _page_ranges(released_pages)),
                })


def _apply_order_no_overrides(order_no, merged, record_effect):
    """对 order_no（R13）应用扩展订单号正则；严禁放宽空单号。"""
    if not isinstance(order_no, dict) or not merged:
        return
    extra_pats = merged.get("R13.extra_order_patterns") or []
    orig_bad = list(order_no.get("bad_pages") or [])
    if not extra_pats or not orig_bad:
        return

    compiled = []
    for p in extra_pats:
        try:
            compiled.append((re.compile(p["regex"]), p["label"], p["override_id"]))
        except re.error:
            continue
    if not compiled:
        return

    orig_ok = order_no.get("ok")
    orig_good = list(order_no.get("good_pages") or [])
    orig_reason = order_no.get("reason", "")
    per_page = order_no.get("per_page") or {}

    new_bad = []
    new_good = list(orig_good)
    used_oids = []
    changed_by_oid = {}

    for pno in orig_bad:
        rec = per_page.get(str(pno))
        val = (rec.get("value") or "").strip() if isinstance(rec, dict) else ""
        if not val:
            # 严禁放宽空单号
            new_bad.append(pno)
            continue
        hit = None
        for rx, lbl, oid in compiled:
            if rx.fullmatch(val):
                hit = (lbl, oid)
                break
        if hit:
            lbl, oid = hit
            rec["raw_ok"] = False
            rec["ok"] = True
            rec["overridden"] = True
            rec["override_id"] = oid
            rec["matched_pattern"] = lbl
            new_good.append(pno)
            if oid not in used_oids:
                used_oids.append(oid)
            changed_by_oid.setdefault(oid, []).append((pno, val, lbl))
        else:
            new_bad.append(pno)

    if not used_oids:
        return

    order_no["raw_ok"] = orig_ok
    order_no["raw_bad_pages"] = orig_bad
    order_no["raw_good_pages"] = orig_good
    order_no["raw_reason"] = orig_reason
    order_no["bad_pages"] = sorted(new_bad)
    order_no["good_pages"] = sorted(new_good)
    order_no["ok"] = not new_bad
    order_no["overridden"] = True
    order_no["override_ids"] = used_oids

    if not new_bad:
        order_no["reason"] = ""
    else:
        blanks = [p for p in new_bad if not ((per_page.get(str(p)) or {}).get("value") or "").strip()]
        wrong = [p for p in new_bad if ((per_page.get(str(p)) or {}).get("value") or "").strip()]
        parts = []
        if wrong:
            by_val = {}
            for p in wrong:
                by_val.setdefault((per_page.get(str(p)) or {}).get("value", ""), []).append(p)
            parts.append("、".join("第%s页填「%s」" % (_page_ranges(ps), v)
                                   for v, ps in by_val.items()))
        if blanks:
            parts.append("第%s页未填" % _page_ranges(blanks))
        order_no["reason"] = "%s；只认 ZD-XXXXXX 或 BJ-XXXXXX（前缀 + 6 位数字）及已审批扩展格式" % "，".join(parts)

    for oid, hits in changed_by_oid.items():
        ps = sorted(h[0] for h in hits)
        labels = sorted({h[2] for h in hits})
        record_effect(oid, {
            "clause": "R13",
            "target": "order_no",
            "pages": ps,
            "detail": "第%s页订单号命中扩展格式（%s）" % (_page_ranges(ps), "、".join(labels)),
        })


def _apply_hw_overrides(hw_info, merged, record_effect=None):
    """对 key_info['五金']（R16）应用扩展品牌/产品/仅提示类别；严禁放行 no_items。"""
    if not isinstance(hw_info, dict) or not merged:
        return
    if hw_info.get("verdict") == "no_items":
        # 严禁放行无五金项
        return

    extra_brands = merged.get("R16.extra_brands") or {}
    extra_products = merged.get("R16.extra_products") or {}
    hint_cats = {x["value"]: x["override_id"] for x in (merged.get("R16.hint_categories") or [])}
    if not (extra_brands or extra_products or hint_cats):
        return

    hw_items = hw_info.get("items") or []
    if not hw_items:
        return

    orig_verdict = hw_info.get("verdict")
    orig_found = hw_info.get("found")
    orig_unmatched = list(hw_info.get("unmatched") or [])
    orig_hints = list(hw_info.get("hints") or [])

    used_oids = []
    details_by_oid = {}

    for it in hw_items:
        st = it.get("state")
        if st not in ("mismatch", "hint", "unknown"):
            continue
        cats = it.get("cats") or []
        if not cats:
            continue
        cat = cats[0]
        v = norm_hw(it.get("value") or "")
        matched = False

        # 1) 扩展品牌
        for entry in (extra_brands.get(cat) or []):
            brand, oid = entry["value"], entry["override_id"]
            if _brand_in_value(brand, v):
                it["raw_state"] = st
                it["raw_match_by"] = it.get("match_by", "")
                it["state"] = "match"
                it["match_by"] = "override"
                it["hit"] = brand
                it["suggest"] = []
                it["overridden"] = True
                it["override_id"] = oid
                if oid not in used_oids:
                    used_oids.append(oid)
                details_by_oid.setdefault(oid, []).append(
                    "五金「%s」命中扩展品牌 %s" % (it.get("raw", ""), brand)
                )
                matched = True
                break
        if matched:
            continue

        # 2) 扩展产品
        for entry in (extra_products.get(cat) or []):
            prod, oid = entry["value"], entry["override_id"]
            core = hw_core(prod)
            np = norm_hw(prod)
            if (len(core) >= 2 and (core in v or v in core)) or (np and np in v):
                it["raw_state"] = st
                it["raw_match_by"] = it.get("match_by", "")
                it["state"] = "match"
                it["match_by"] = "override"
                it["hit"] = prod
                it["suggest"] = []
                it["overridden"] = True
                it["override_id"] = oid
                if oid not in used_oids:
                    used_oids.append(oid)
                details_by_oid.setdefault(oid, []).append(
                    "五金「%s」命中扩展产品 %s" % (it.get("raw", ""), prod)
                )
                matched = True
                break
        if matched:
            continue

        # 3) 降级为仅提示类别
        if st == "mismatch" and cat in hint_cats:
            oid = hint_cats[cat]
            it["raw_state"] = "mismatch"
            it["state"] = "hint"
            it["overridden"] = True
            it["override_id"] = oid
            if oid not in used_oids:
                used_oids.append(oid)
            details_by_oid.setdefault(oid, []).append(
                "类别「%s」降级为仅提示（%s）" % (cat, it.get("raw", ""))
            )

    if not used_oids:
        return

    unmatched = [x["raw"] for x in hw_items if x.get("state") == "mismatch"]
    unknown = [x["raw"] for x in hw_items if x.get("state") == "unknown"]
    hints = [x["raw"] for x in hw_items if x.get("state") == "hint"]
    spec_only = [x["raw"] for x in hw_items if x.get("state") == "spec_only"]
    external = [x["raw"] for x in hw_items if x.get("state") == "external"]

    if not (hw_info.get("library") or {}).get("loaded"):
        new_verdict, new_ev = "need_confirm", "未加载产品库，五金名称未核对"
    elif unmatched:
        new_verdict, new_ev = "name_mismatch", "产品库无对应名称：" + " / ".join(x[:32] for x in unmatched[:3])
    elif unknown:
        new_verdict, new_ev = "need_confirm", "五金名称无法归类，需人工核对：" + " / ".join(x[:30] for x in unknown[:4])
    else:
        new_verdict, new_ev = "ok", hw_items[0]["raw"]

    if new_verdict != orig_verdict:
        hw_info["raw_verdict"] = orig_verdict
        hw_info["raw_found"] = orig_found
    hw_info["raw_unmatched"] = orig_unmatched
    hw_info["raw_hints"] = orig_hints
    hw_info["found"] = (new_verdict == "ok")
    hw_info["verdict"] = new_verdict
    hw_info["evidence"] = new_ev
    hw_info["unmatched"] = unmatched[:6]
    hw_info["unknown"] = unknown[:6]
    hw_info["hints"] = hints[:6]
    hw_info["spec_only"] = spec_only[:6]
    hw_info["external"] = external[:6]
    hw_info["hint_tip"] = (
        "%d 项五金名称在库中无对应，仅提示（含特批降级或拉手/衣通/挂衣钩）" % len(hints)
    ) if hints else ""
    hw_info["overridden"] = True
    hw_info["override_ids"] = used_oids

    if record_effect:
        for oid, details in details_by_oid.items():
            record_effect(oid, {
                "clause": "R16",
                "target": "key_info.五金",
                "raw_verdict": orig_verdict,
                "effective_verdict": new_verdict,
                "detail": "；".join(details[:4]),
            })


def _apply_dim_layer_overrides(dim_layers_frame_counter, merged, record_effect):
    """对 dim_layers_frame（R10）应用扩展允许标注图层，保留主标准原统计并输出放宽结果。"""
    raw_list = [[k, v] for k, v in dim_layers_frame_counter.most_common(8)]
    extra_layers = (merged or {}).get("R10.extra_allowed_dim_layers") or []
    if not extra_layers or not dim_layers_frame_counter:
        return dim_layers_frame_counter.most_common(8), None

    allowed_low = {e["value"].lower(): (e["value"], e["override_id"]) for e in extra_layers}
    matched_layers = []
    remaining = collections.Counter()
    used_oids = []
    by_oid = {}

    for lyr, cnt in dim_layers_frame_counter.items():
        if str(lyr).lower() in allowed_low:
            _, oid = allowed_low[str(lyr).lower()]
            matched_layers.append([lyr, cnt])
            if oid not in used_oids:
                used_oids.append(oid)
            by_oid.setdefault(oid, []).append("%s(%d)" % (lyr, cnt))
        else:
            remaining[lyr] = cnt

    if not matched_layers:
        return dim_layers_frame_counter.most_common(8), None

    eff_list = [[k, v] for k, v in remaining.most_common(8)]
    for oid, ls in by_oid.items():
        record_effect(oid, {
            "clause": "R10",
            "target": "dim_layers_frame",
            "detail": "放行标注图层：%s" % "、".join(ls),
            "matched_layers": ls,
        })

    ovr_meta = {
        "overridden": True,
        "override_ids": used_oids,
        "allowed_layers": [e["value"] for e in extra_layers],
        "matched_layers": matched_layers,
        "raw_dim_layers_frame": raw_list,
    }
    return eff_list, ovr_meta


def analyze(doc, path, outpath, pages_json=None, hw_arg=None,
            file_label=None, dxf_label=None,
            overrides_dir=None, no_overrides=False, as_of=None):
    """从已加载的 doc 采集事实，写 facts.json 与 facts_summary.json。

    run_all.py 传入同一份 doc 以复用 DXF 解析；独立 CLI 也走这里。
    facts.json 的字段与旧版完全一致；facts_summary.json 为额外产物。
    """
    msp = doc.modelspace()
    items = collect_texts(msp)

    # 分页信息：用于把文字归属到具体页，避免多页并排时坐标串页
    page_boxes = []
    if pages_json and os.path.exists(pages_json):
        meta = json.load(open(pages_json, encoding="utf-8"))
        page_boxes = [tuple(p["bbox"]) for p in meta.get("pages", [])]

    def _page_of_point(x, y):
        # 页框可能重叠（图框紧挨）：取**中心距离最近**的匹配页框。
        # 取首个或面积最小都会把信息栏错归到相邻页（重叠页框常等宽等高），
        # 文字更靠近它所属图框的中心，归页才准。
        best, best_d = 0, None
        for i, (x0, y0, x1, y1) in enumerate(page_boxes, 1):
            if x0 <= x <= x1 and y0 <= y <= y1:
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                d = (x - cx) ** 2 + (y - cy) ** 2
                if best_d is None or d < best_d:
                    best, best_d = i, d
        return best

    def page_of(it):
        x, y = it.get("x"), it.get("y")
        pg = _page_of_point(x, y) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else 0
        if pg:
            return pg
        # 页边文字：插入点可能刚好落在框外（对齐锚点/旋转/浮点误差），但文字本体在框内。
        # 仅当文字框中心落入页框，或与某页重叠达到文字框面积一半时才兜底归页，避免抓走原图区。
        bb = it.get("bbox")
        if not bb or len(bb) != 4:
            return 0
        bx0, by0, bx1, by1 = [float(v) for v in bb]
        area = max(bx1 - bx0, 0.0) * max(by1 - by0, 0.0)
        if area <= 0:
            return 0
        cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
        best, best_key = 0, None
        for i, (x0, y0, x1, y1) in enumerate(page_boxes, 1):
            iw = min(bx1, x1) - max(bx0, x0)
            ih = min(by1, y1) - max(by0, y0)
            inter = max(iw, 0.0) * max(ih, 0.0)
            center_in = x0 <= cx <= x1 and y0 <= cy <= y1
            if not center_in and inter / area < 0.5:
                continue
            pcx, pcy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            key = (1 if center_in else 0, inter, -((cx - pcx) ** 2 + (cy - pcy) ** 2))
            if best_key is None or key > best_key:
                best, best_key = i, key
        return best

    for it in items:
        it["page"] = page_of(it)

    # 图框块
    frame_names = sorted({b.name for b in doc.blocks
                          if not b.name.startswith("*") and "图框" in b.name})
    frames = []
    cache = ezbbox.Cache()
    for ins in msp.query("INSERT"):
        if "图框" in ins.dxf.name:
            try:
                b = ezbbox.extents([ins], cache=cache)
                box = [round(b.extmin.x), round(b.extmin.y), round(b.extmax.x), round(b.extmax.y)]
            except Exception:
                box = None
            try:
                xs, ys = float(ins.dxf.get("xscale", 1.0)), float(ins.dxf.get("yscale", 1.0))
            except Exception:
                xs, ys = 1.0, 1.0
            rec = {
                "block": ins.dxf.name,
                "bbox": box,
                "attribs": {a.dxf.tag: a.dxf.text for a in ins.attribs},
                "xscale": round(xs, 6),
                "yscale": round(ys, 6),
                "scale": round(max(xs, ys), 6),
            }
            if box:
                cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
                rec["page"] = page_of({"x": cx, "y": cy})
            frames.append(rec)

    # 图框块名判定（R9：只判断图框块名为「泛微图框-2026新」）
    #   · frame_state: "new"（全部插入均为标准块）/ "mixed"（新旧混用）/ "old"（全旧）/ "none"（无插入）
    #   · "new" 标准通过；经 overrides R9 放行（全部旧块在特批白名单）为 "allowed"；
    #     "mixed" / "old" / "none" 原始判定均命中 R9，不得因混用中存在新块而整图通过。
    frame_blocks = sorted({f["block"] for f in frames})
    old_frames = [f for f in frames if f["block"] != NEW_FRAME_BLOCK]
    standard_frames = [f for f in frames if f["block"] == NEW_FRAME_BLOCK]
    old_frame_blocks = sorted({f["block"] for f in old_frames})
    old_frame_pages = sorted({
        int(f["page"]) for f in old_frames
        if isinstance(f.get("page"), int) and f.get("page") >= 1
    })
    if not frame_blocks:
        tpl_frame = "none"
    elif not old_frames:
        tpl_frame = "new"
    elif standard_frames:
        tpl_frame = "mixed"
    else:
        tpl_frame = "old"
    if tpl_frame == "new":
        tpl_verdict = "ok"
    elif tpl_frame == "mixed":
        tpl_verdict = "混用新旧图框"
    elif tpl_frame == "old":
        tpl_verdict = "旧图框"
    else:
        tpl_verdict = "无图框块"
    template = {
        "frame_blocks": frame_blocks,
        "old_frame_blocks": old_frame_blocks,
        "old_frame_pages": old_frame_pages,
        "old_frames": [
            {
                "page": (int(f.get("page"))
                         if isinstance(f.get("page"), int) and f.get("page") >= 1 else None),
                "block": f["block"],
                "allowed": False,
            }
            for f in sorted(
                old_frames,
                key=lambda x: (
                    x.get("page") if isinstance(x.get("page"), int) else 0,
                    x.get("block") or "",
                ),
            )
        ],
        "new_frame_block": NEW_FRAME_BLOCK,
        "using_new_frame": tpl_frame == "new",
        "frame_state": tpl_frame,
        "verdict": tpl_verdict,
        "rule": "R9：只判断图框块名为「%s」" % NEW_FRAME_BLOCK,
    }

    # A1 图框插入缩放判定（可以小，不能大）：按页收集图框 INSERT 的缩放倍数。
    # 非等比缩放单独记入 non_uniform_scale_pages，且不进 scale_exceeded_pages
    # —— A1.max_frame_scale 特批只放宽等比放大的上限，绝不放宽非等比缩放。
    frame_scales = []
    scale_exceeded_pages, non_uniform_scale_pages = [], []
    for fr in frames:
        pno = fr.get("page")
        if not isinstance(pno, int) or pno < 1:
            continue
        xs, ys = fr.get("xscale"), fr.get("yscale")
        if xs is None or ys is None:
            continue
        sc = float(fr.get("scale") or max(xs, ys))
        uniform = math.isclose(xs, ys, abs_tol=FRAME_SCALE_TOL)
        frame_scales.append({
            "page": pno,
            "scale": sc,
            "xscale": xs,
            "yscale": ys,
            "ok": bool(uniform and sc <= MAX_FRAME_SCALE + FRAME_SCALE_TOL),
        })
        if not uniform:
            non_uniform_scale_pages.append(pno)
        elif sc > MAX_FRAME_SCALE + FRAME_SCALE_TOL:
            scale_exceeded_pages.append(pno)
    scale_exceeded_pages = sorted(set(scale_exceeded_pages))
    non_uniform_scale_pages = sorted(set(non_uniform_scale_pages))
    template.update({
        "scale_limit": MAX_FRAME_SCALE,
        "scale_tolerance": FRAME_SCALE_TOL,
        "frame_scales": frame_scales,
        "scale_exceeded_pages": scale_exceeded_pages,
        "scale_ok": not scale_exceeded_pages,
        "non_uniform_scale_pages": non_uniform_scale_pages,
    })

    # 图框文字标记：提前打标供信息栏/非审核区隔离与下游模块复用
    # 三类都算图框文字：图框块内文字 / 块属性（页码、图纸名称）/ 图框类图层上的文字
    def mark_frame_text(t):
        src = t.get("src") or ""
        layer = t.get("layer") or ""
        if "图框" in layer or "图框" in src:
            return True
        if src.endswith(">attr"):
            head = src[:-5]
            return not head or head in frame_names or "图框" in head
        return src.split(">")[0] in frame_names if src else False

    for t in items:
        t["is_frame"] = mark_frame_text(t)

    # 打叉作废页：整页不参与判定（redlines.md「不复核区域」）。
    # 只认 voids.json["pages"] 里明确 void == True（覆盖 ≥50%）的页，不能把覆盖不足半页的弱重叠页误当成作废页！
    void_pages = set()
    _void_path = os.path.join(os.path.dirname(os.path.abspath(outpath)), "voids.json")
    if os.path.isfile(_void_path):
        try:
            _vd = json.load(open(_void_path, encoding="utf-8"))
            _vp = _vd.get("pages") or {}
            if isinstance(_vp, dict) and _vp:
                for _pk, _pv in _vp.items():
                    if isinstance(_pv, dict) and _pv.get("void") is True and str(_pk).isdigit():
                        void_pages.add(int(_pk))
            else:
                for _v in _vd.get("voids") or []:
                    if _v.get("level") == "strong":
                        _cov = _v.get("coverage") or {}
                        for _p in _v.get("pages") or []:
                            if not _cov or _cov.get(str(_p), 1.0) >= 0.5:
                                void_pages.add(int(_p))
        except Exception:
            void_pages = set()

    # 信息栏配对先做：联系方式需要「制图栏署名」来判断「设计师」栏是不是我方同一个人
    tb = pair_title_block(items, page_boxes=page_boxes)
    if void_pages:
        tb = [r for r in tb if r.get("page") not in void_pages]
    # 过滤掉底部/边框固定模板栏名（不检查图框固定模板内容）
    tb = [r for r in tb
          if normalize(r.get("field", "")) not in BOTTOM_FIXED_LABELS
          and "三合一孔位朝外" not in normalize(r.get("field", ""))]

    # 右侧信息栏专项补全（如「泛微图框-2026新」右侧竖排信息栏；自动跳过底部/边框固定模板栏名）
    _RIGHT_LABELS = {
        "客户姓名": "客户姓名", "安装地址": "安装地址", "图纸名称": "图纸名称",
        "订单号": "订单编号", "订单编号": "订单编号",
        "柜体": "柜体材料颜色", "柜门": "柜门材料颜色",
        "铰链": "五金-铰链", "抽轨": "五金-抽轨", "反弹器": "五金-反弹器",
        "拉手": "五金-拉手", "衣通": "五金-衣通",
        "制图": "制 图", "审核": "审 核", "日期": "日 期",
    }
    def _tb_norm_key(field):
        n = normalize(field)
        return "订单编号" if n == "订单号" else n

    _existing_tb_keys = {(r.get("page"), _tb_norm_key(r.get("field", ""))) for r in tb}
    _existing_tb_nonempty = {
        (r.get("page"), _tb_norm_key(r.get("field", "")))
        for r in tb if (r.get("value") or "").strip()
    }
    for _pno, _pb in enumerate(page_boxes, 1):
        if _pno in void_pages:
            continue
        _x0, _y0, _x1, _y1 = _pb
        _pw, _ph = max(_x1 - _x0, 1.0), max(_y1 - _y0, 1.0)
        _p_all = [it for it in items if it.get("page") == _pno]
        _rx_min, _brx_min = _page_right_bounds(_p_all, _pb)
        _ry_min = _y0 + _ph * 0.01
        _ritems = [
            it for it in _p_all
            if it.get("x", 0) >= _rx_min and it.get("y", 0) >= _ry_min
            and not _is_non_audit_zone(it, page_box=_pb, bottom_right_x=_brx_min)
        ]
        if not _ritems:
            continue
        _labels = []
        _vals = []
        for it in _ritems:
            _nt = normalize(it.get("t", ""))
            if _nt in _RIGHT_LABELS:
                _labels.append((it, _RIGHT_LABELS[_nt]))
            elif _nt not in BOTTOM_FIXED_LABELS and _nt != "五金":
                _vals.append(it)
        for _lit, _fname in _labels:
            _fkey = (_pno, _tb_norm_key(_fname))
            if _fkey in _existing_tb_nonempty:
                continue
            _lx, _ly = _lit.get("x", 0), _lit.get("y", 0)
            # 优先同行右侧（dx > 0, |dy| <= 45），再考虑紧邻下方（-130 <= dy < -45）
            _same_row = [(_vit, (_vit.get("x", 0) - _lx) + abs(_vit.get("y", 0) - _ly) * 5)
                         for _vit in _vals
                         if _vit.get("x", 0) > _lx and abs(_vit.get("y", 0) - _ly) <= 45]
            if _same_row:
                _best = min(_same_row, key=lambda r: r[1])[0]
            else:
                _below = [(_vit, abs(_vit.get("y", 0) - _ly) * 2 + abs(_vit.get("x", 0) - _lx) * 0.5)
                          for _vit in _vals
                          if -130 <= (_vit.get("y", 0) - _ly) < -45 and -50 <= (_vit.get("x", 0) - _lx) <= _pw * 0.25]
                _best = min(_below, key=lambda r: r[1])[0] if _below else None
            if _best is not None:
                tb.append({
                    "page": _pno,
                    "field": _fname,
                    "value": _best.get("t", "").strip(),
                    "x": _best.get("x", 0),
                    "y": _best.get("y", 0),
                    "source": "right_panel",
                })
                _existing_tb_keys.add(_fkey)
                _existing_tb_nonempty.add(_fkey)
            elif _fname == "订单编号" and _fkey not in _existing_tb_keys:
                # 新/旧图框「订单号 / 订单编号」栏存在但留空时也要入 tb，确保逐页检出缺失
                tb.append({
                    "page": _pno,
                    "field": _fname,
                    "value": "",
                    "x": _lx,
                    "y": _ly,
                    "source": "right_panel",
                })
                _existing_tb_keys.add(_fkey)

    # 联系方式与合规扫描
    # 判定范围：只判图框内（page>=1）。图框外是客户原图区，原图一律不判（见 redlines.md）。
    contacts_all = scan_contacts(items, drawing_signers(tb), drawing_phones(tb))
    contacts = [c for c in contacts_all if c["in_frame"]]
    # 整页作废（voids.json strong）的页不参与任何判定：命中一律挪到 contact_hits_void 只作记录。
    # 实测示例楼盘D ZD-100004 的作废页里带客户电话，若不过滤会直接判成 R2。
    contacts_void = [c for c in contacts if c.get("page") in void_pages]
    contacts = [c for c in contacts if c.get("page") not in void_pages]
    contacts_orig = [c for c in contacts_all if not c["in_frame"]]

    in_frame_texts = [t for t in items if t.get("page", 0) >= 1]
    # R1「门店信息」等扫描同样只认未作废的图框页
    judge_texts = [t for t in in_frame_texts if t.get("page") not in void_pages]
    orig_texts = [t for t in items if t.get("page", 0) == 0]
    has_frames = bool(in_frame_texts)

    def scan_other(seq):
        blob = "\n".join(t["t"] for t in seq)
        out = {}
        for k, p in PATTERNS.items():
            if k in CONTACT_KINDS:
                continue
            found = sorted(set(re.findall(p, blob)))
            if found:
                out[k] = found[:20]
        return out

    other = scan_other(judge_texts if has_frames else items)
    other_orig = scan_other(orig_texts) if has_frames else {}

    # 标注：区分图框内 / 原图区，D 组只认图框内的（A3 已停用，不再涉及）
    dims = list(msp.query("DIMENSION"))

    def dim_in_frame(d):
        try:
            p = d.dxf.defpoint
            return page_of({"x": float(p.x), "y": float(p.y)}) >= 1
        except Exception:
            return False

    dim_layers = collections.Counter(d.dxf.layer for d in dims)
    dim_layers_frame = collections.Counter(d.dxf.layer for d in dims if dim_in_frame(d))

    # 三视图柜体尺寸核对：用几何定位，比较可读总尺寸（只出候选提示）。
    _page_dims = collections.defaultdict(list)
    for _d in dims:
        _g = _dim_geom(_d)
        if _g is None:
            continue
        _bb = _g["bbox"]
        _pg = page_of({"x": (_bb[0] + _bb[2]) / 2.0, "y": (_bb[1] + _bb[3]) / 2.0})
        if _pg >= 1:
            _page_dims[_pg].append(_g)
    view_dim_checks = []
    for _pno, _pb in enumerate(page_boxes, 1):
        if _pno in void_pages:
            continue
        _res = _view_dim_check(_pno, _pb, _page_dims.get(_pno) or [], items)
        if _res:
            view_dim_checks.append(_res)

    # 字高诊断统计（E1 字高审核已于 v2.4.1 停用，仅保留向后兼容诊断字段并排除 void_pages，绝不用于扣分/告警）
    non_frame = [t for t in items if not t["is_frame"]]
    frame_texts = [t for t in items if t["is_frame"]]
    dist = collections.Counter(t["h"] for t in non_frame)
    small = [t for t in non_frame if 0 < t["h"] < 60 and t.get("page", 0) not in void_pages]
    # 正文小字再排除不属于任何页框的原图区（page=0）与打叉作废页（void_pages）
    small_body = [t for t in small if (not has_frames or t.get("page", 0) >= 1) and t.get("page", 0) not in void_pages]
    frame_small_count = sum(1 for t in frame_texts if 0 < t["h"] < 60)

    # 标注 / 图层 / 块
    layers = sorted(l.dxf.name for l in doc.layers)
    layer_use = collections.Counter(e.dxf.layer for e in msp)
    ins_cnt = collections.Counter(e.dxf.name for e in msp.query("INSERT"))

    hw_lib = load_hw_library(hw_arg, os.path.dirname(os.path.abspath(outpath)))
    items_scoped = [it for it in items if it.get("page") not in void_pages] if void_pages else items
    key_info = find_key_info(items_scoped, tb, hw_lib, page_boxes=page_boxes)
    order_no = check_order_no(tb)

    # 局部口径覆盖：在 title_block（仅 page>=1 非作废页）与原始 order_no 提取完成后统一匹配
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import overrides as _ovr

    _match_ctx = _ovr.build_match_context(
        file_name=file_label or os.path.basename(path),
        title_block=tb,
        order_no=order_no,
        frames=frames,
        page_boxes=page_boxes,
        void_pages=void_pages,
    )
    active_overrides, merged_overrides, override_diagnostics = _ovr.resolve_overrides(
        _match_ctx,
        overrides_dir=overrides_dir,
        no_overrides=no_overrides,
        as_of=as_of,
    )
    _ovr_by_id = {o["id"]: o for o in active_overrides}

    def _record_effect(oid, effect):
        target = _ovr_by_id.get(oid)
        if target is not None:
            target.setdefault("applied_effects", []).append(effect)

    # 双轨注入覆盖效果（绝不抹除主标准原值；R14/E1 已于 v2.4.1 停用，不再执行覆盖）
    _apply_template_overrides(template, merged_overrides, _record_effect)
    _apply_order_no_overrides(order_no, merged_overrides, _record_effect)
    _apply_hw_overrides(key_info.get("五金"), merged_overrides, _record_effect)
    eff_dim_layers_frame, dim_layers_frame_ovr = _apply_dim_layer_overrides(
        dim_layers_frame, merged_overrides, _record_effect
    )

    # 按页关键项（只用于 facts_summary.json，不写进 facts.json）
    # 不再按总页数阈值整批省略：无论多少页都逐页保留，避免大项目 R15/R16 静默丢页。
    page_key_info = {}
    by_page = {}
    for r in tb:
        by_page.setdefault(r.get("page"), []).append(r)
    items_by_page = {}
    for it in items_scoped:
        items_by_page.setdefault(it.get("page"), []).append(it)
    for pg in sorted(p for p in by_page if isinstance(p, int) and p >= 1):
        p_items = items_by_page.get(pg) or []
        if p_items:
            p_ki = find_key_info(p_items, by_page[pg], hw_lib, page_boxes=page_boxes)
            _apply_hw_overrides(p_ki.get("五金"), merged_overrides, record_effect=None)
            page_key_info[str(pg)] = _compact_key_info(p_ki)

    size_mb = round(os.path.getsize(path) / 1048576, 2) if os.path.exists(path) else None

    facts = {
        "file": file_label or os.path.basename(path),
        "dxfversion": doc.dxfversion,
        "size_mb": size_mb,
        "units": doc.header.get("$INSUNITS"),
        "entity_total": len(msp),
        "layer_count": len(layers),
        "layers": layers,
        "layer_use": layer_use.most_common(20),
        "text_count": len(items),
        "texts": items,
        "frame_block_names": frame_names,
        "frame_insert_count": len(frames),
        "template": template,
        "frames": frames,
        "scope": {
            "rule": "只判图框内（texts[].page >= 1）；图框外的客户原图区（page == 0）不参与任何红线与打分判定",
            "frame_pages": len(page_boxes),
            "void_pages": sorted(void_pages),
            "text_in_frame": len(in_frame_texts),
            "text_in_original": len(orig_texts),
            "original_samples": [{"t": t["t"][:40], "x": t["x"], "y": t["y"]}
                                 for t in orig_texts][:20],
            "dimension_check": ("只核对同柜同面三视图直接标注的对应总宽、总高、总深，缺少可比值就跳过该方向。"
                                "内空和分段不求和，18 mm 板厚允许留空，不补算、不提示、不扣分。"),
            "font_check": "E1 字高审核已于 v2.4.1 停用（标注/正文/表头字高一律不审）；small_text_body 仅作历史诊断参考",
            "frame_text_count": len(frame_texts),
            "frame_small_text_count": frame_small_count,
        },
        "contact_hits": contacts,
        # 作废页上的联系方式：只作记录，不判 R2、不进 redlines（见 redlines.md「不复核区域」）
        "contact_hits_void": [{"value": c.get("value"), "page": c.get("page"),
                               "field": c.get("field")} for c in contacts_void],
        "contact_hits_original": contacts_orig,
        "other_hits": other,
        "other_hits_original": other_orig,
        "title_block": tb,
        "key_info": key_info,
        "order_no": order_no,
        "view_dim_checks": view_dim_checks,
        "hw_library": {"loaded": hw_lib["loaded"], "path": hw_lib["path"],
                       "source": (hw_lib.get("meta") or {}).get("source", ""),
                       "rows": (hw_lib.get("meta") or {}).get("rows_hardware"),
                       "categories": sorted((hw_lib.get("categories") or {}).keys())},
        "height_dist": [[h, c] for h, c in dist.most_common(15)],
        "small_text_deprecated": True,
        "small_text_count": len(small),
        "small_text": [{"t": t["t"][:50], "h": t["h"], "layer": t["layer"]} for t in small][:40],
        "small_text_body_count": len(small_body),
        "small_text_body": [{"t": t["t"][:50], "h": t["h"], "layer": t["layer"]}
                            for t in small_body][:40],
        "zero_height_count": sum(1 for t in non_frame if t["h"] == 0),
        "dim_count": len(dims),
        "dim_layers": dim_layers.most_common(8),
        "dim_layers_frame": eff_dim_layers_frame,
        "block_inserts": ins_cnt.most_common(25),
        "active_overrides": active_overrides,
        "override_diagnostics": override_diagnostics,
    }
    if dim_layers_frame_ovr:
        facts["raw_dim_layers_frame"] = dim_layers_frame_ovr["raw_dim_layers_frame"]
        facts["dim_layers_frame_override"] = dim_layers_frame_ovr
    if dxf_label:
        facts["dxf"] = dxf_label
    with open(outpath, "w", encoding="utf-8") as fh:
        json.dump(facts, fh, ensure_ascii=False, indent=1)

    summary_path = os.path.join(os.path.dirname(os.path.abspath(outpath)),
                                "facts_summary.json")
    summary = build_facts_summary(facts, page_boxes, void_pages, page_key_info)
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1)

    cust = [c for c in contacts if c["field_owner"] == "customer_side" and not c["allowed"]]
    ours = [c for c in contacts if c["field_owner"] in ("ours", "ours_drawing") or c["allowed"]]
    unk = [c for c in contacts if c["field_owner"] == "unknown"]
    print("实体 %d / 图层 %d / 文字 %d / 标注 %d"
          % (len(msp), len(layers), len(items), len(dims)))
    print("判定范围：图框内 %d 条文字 / 原图区 %d 条文字（原图区不判）"
          % (len(in_frame_texts), len(orig_texts)))
    print("字高统计（E1 已于 v2.4.1 停用，仅诊断参考）：图框文字 %d 条，非图框 %d 条"
          % (len(frame_texts), len(non_frame)))
    print("联系方式（图框内，参与 R2）：客户方 %d 处、我方/放行 %d 处、无法判定栏位 %d 处"
          % (len(cust), len(ours), len(unk)))
    for c in contacts[:8]:
        print("   %-12s 栏位=%-6s 归属=%-13s%s %s"
              % (c["value"], c["field"] or "?", c["field_owner"],
                 " 放行" if c["allowed"] else "", c["raw"][:28]))
    if contacts_orig:
        print("原图区联系方式 %d 处 → 已排除，不判 R2：" % len(contacts_orig))
        for c in contacts_orig[:4]:
            print("   %-12s 栏位=%-6s %s" % (c["value"], c["field"] or "?", c["raw"][:28]))
    for k, v in other.items():
        if k == "门店信息":
            print("图框内门店/经销商字样：%s（判 R1）" % "、".join(v[:4]))
    if other_orig.get("门店信息"):
        print("原图区门店/经销商字样：%s → 已排除，不判 R1"
              % "、".join(other_orig["门店信息"][:4]))
    for k, v in key_info.items():
        print("   关键项 %-8s %s %s" % (k, "有" if v["found"] else "缺",
                                       (v["evidence"] or "")[:40]))
    hw = key_info.get("五金") or {}
    if hw:
        print("   五金判定：%s（产品库=%s，%s 项）%s"
              % (hw.get("verdict"),
                 "已加载" if (hw.get("library") or {}).get("loaded") else "未加载",
                 (hw.get("library") or {}).get("rows") or "-",
                 hw.get("spec_tip") or ""))
    print("图框信息栏配对 %d 项" % len(facts["title_block"]))
    on = facts["order_no"]
    print("订单编号：%s %s" % ("通过" if on["ok"] else "不通过",
                              "、".join(on["values"]) if on["values"] else "(空)"))
    if not on["ok"]:
        print("   → %s" % on["reason"])
    for r in facts["title_block"][:10]:
        print("   %-8s = %s" % (r["field"], (r["value"] or "(空)")[:30]))
    print("→ %s" % outpath)
    print("→ %s（精简汇总，供审图读取）" % summary_path)
    return facts


def main():
    args = sys.argv[1:]
    if len(args) < 2:
        raise SystemExit(
            "用法: python audit.py <dxf> <facts.json> [pages.json] [--hw 产品库.json] "
            "[--overrides-dir <dir>] [--no-overrides] [--as-of YYYY-MM-DD]"
        )
    path, outpath = args[0], args[1]
    pages_json, hw_arg, rest = None, None, args[2:]
    overrides_dir, no_overrides, as_of, file_label = None, False, None, None
    i = 0
    while i < len(rest):
        if rest[i] == "--hw" and i + 1 < len(rest):
            hw_arg = rest[i + 1]
            i += 2
        elif rest[i] == "--overrides-dir" and i + 1 < len(rest):
            overrides_dir = rest[i + 1]
            i += 2
        elif rest[i] == "--no-overrides":
            no_overrides = True
            i += 1
        elif rest[i] == "--as-of" and i + 1 < len(rest):
            as_of = rest[i + 1]
            i += 2
        elif rest[i] == "--file-label" and i + 1 < len(rest):
            file_label = rest[i + 1]
            i += 2
        elif pages_json is None and not rest[i].startswith("--"):
            pages_json = rest[i]
            i += 1
        else:
            i += 1

    doc = ezdxf.readfile(path)
    analyze(
        doc, path, outpath,
        pages_json=pages_json,
        hw_arg=hw_arg,
        file_label=file_label,
        overrides_dir=overrides_dir,
        no_overrides=no_overrides,
        as_of=as_of,
    )


if __name__ == "__main__":
    main()
