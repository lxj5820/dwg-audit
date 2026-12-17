# -*- coding: utf-8 -*-
"""把 report.json 里的问题落到图面，产出 marks.json（供 markup_issues.py 画框）。

2.3.3 起的定位原则：**只认精确位置，找不到就不画**。标错的框比不标更糟。

定位来源（按优先级，命中即停）：

1. issue 自带的精确坐标（判定环节从 facts.json 里抄来的，最准）：
   - ``"marks": [{"page": 3, "bbox": [x0, y0, x1, y1]}, {"page": 3, "xy": [x, y]}]``
   - 或单个 ``"bbox": [...]`` / ``"xy": [x, y]``（作用于该条的每一页）
2. issue 自带的 ``anchor``（图上原文）
3. ``problem`` / ``evidence`` 里引号包起来的值（如「99999999」「ZD-1000」）和手机号 ——
   错的就是这个值，所以直接框它
4. 条款对应的**右侧信息栏栏位值**（R13→订单编号、R15→柜体材料颜色、C7/R16→五金…）：
   值有文字就框值本身；值为空就框标签右边那格空白（值就该填在这里）

绝不做的两件事：

- **不框图框固定模板栏名**：底部「图纸名称+地址 / 三视图尺寸 / 柜体颜色 / 柜门颜色 / 五金」
  这类表头，以及所有不在右侧信息栏的栏名（「客户姓名」「订单编号」「制图」…）。
  它们不是问题，框上去只会误导。
- **不把多处命中并成一个大框**：命中 2–6 处就拆成独立小框；超过 6 处视为通用词，不画。

用法：
    python auto_marks.py <工作目录> [--with-void]   # 默认跳过打叉作废的页

输出 ``<工作目录>/marks.json``：
    {"3": [{"no": "P3-2", "bbox": [x0, y0, x1, y1], "anchor": "DTC", "sev": "提示",
            "title": "...", "desc": "...", "via": "slot"}]}
每条都带算好的 ``bbox``，markup_issues.py 直接画，不再二次匹配。
"""
import os
import re
import sys
import json
import math

# 条款 → 右侧信息栏里的栏位名（归一化后比对；"五金-铰链" 这类复合栏位按前缀也能配上）
CLAUSE_FIELDS = {
    "R2": [],                                   # 靠号码定位，见 PHONE_RE
    "R13": ["订单编号", "订单号"],
    "R14": [],                                  # 图框本身是模板，不框
    "R15": ["柜体材料颜色", "柜体颜色", "柜体", "柜门材料颜色", "柜门颜色", "见光板"],
    "R16": ["五金", "铰链", "抽轨", "反弹器", "拉手", "衣通", "设计信息"],
    "C1": ["客户姓名", "安装地址"],
    "C2": ["图纸名称"],
    "C3": ["订单编号", "订单号"],
    "C4": ["柜体材料颜色", "柜体颜色", "柜体"],
    "C5": ["柜门材料颜色", "柜门颜色", "门板", "移门", "抽面"],
    "C7": ["五金", "铰链", "抽轨", "反弹器", "拉手", "衣通", "设计信息"],
    "C8": ["灯带", "设计信息"],
    "A1": [], "A2": [], "E3": [], "E4": [],     # 图框类，只框栏位值，没有栏位就不画
    "A4": ["图纸名称", "页码"],
    "B3": [], "B4": [],                         # 视图类靠引号值或精确坐标
    "D8": [],                                   # 标注图层靠精确坐标
    "E1": [],                                   # 小字靠引号值
}

# 图框固定模板里会出现的栏名/表头。这些词**本身永远不当锚点**；
# 只有落在右侧信息栏里的，才允许用它定位「右边的值」。
TEMPLATE_LABELS = {
    "图纸名称+地址", "图纸名称", "三视图尺寸", "柜体颜色", "柜门颜色",
    "收口/见光板颜色", "收口/见光板", "见光板颜色", "柜体/柜门岔色", "柜体/柜门合色",
    "五金", "客户姓名", "客户", "安装地址", "订单编号", "订单号", "订单",
    "制图", "审核", "日期", "图框", "设计信息", "备注",
    "柜体", "柜门", "门板", "铰链", "抽轨", "反弹器", "拉手", "衣通", "灯带",
    "材料", "柜体材料", "柜门材料", "柜体材料颜色", "柜门材料颜色", "页码", "比例",
}

PHONE_RE = re.compile(r"1[3-9]\d{9}")
QUOTED_RE = re.compile(r"[「『\"“]([^」』\"”]{2,40})[」』\"”]")

# 严重度 → 标注框配色（markup_issues.py 认这些值）
SEV_MAP = {"致命": "致命", "严重": "严重", "一般": "一般", "提示": "提示"}

MAX_SPLIT = 6            # 同一锚点命中 ≤6 处拆成独立小框，超过视为通用词不画
MAX_PER_PAGE = 12        # 一条问题在一页最多画这么多框
BOTTOM_STRIP = 0.08      # 页框底部 8% 视为固定模板条（横向图框的标题栏也在这）
RIGHT_BLOCK = 0.70       # 页框右侧 30% 视为右侧信息栏
RETIRED = {"R8"}         # 已停用判据，报告里也不显示，不用标


def norm(s):
    return re.sub(r"\s+", "", s or "").lower()


def clause_key(clause):
    """'六 / R13' → 'R13'；'三 / A2' → 'A2'"""
    for m in re.findall(r"R\d{1,2}|[ABCDEF]\d{1,2}", clause or ""):
        return m
    return ""


def text_width(s, h):
    """按字符类型估宽：CJK 约 1.0×字高，数字/字母约 0.58，空格 0.35。"""
    w = 0.0
    for ch in s:
        o = ord(ch)
        if o >= 0x2E80:
            w += h * 1.0
        elif ch == " ":
            w += h * 0.35
        else:
            w += h * 0.58
    return max(w, h * 0.9)


def anchor_corner(t, w, h):
    """把 TEXT 的对齐点换算成文字外框左上角（模型坐标，y 向上）。"""
    x, y = t.get("x", 0), t.get("y", 0)
    ha = int(t.get("halign") or 0)
    va = int(t.get("valign") or 0)
    if ha in (1, 4):
        x0 = x - w / 2.0
    elif ha == 2:
        x0 = x - w
    else:
        x0 = x
    if va == 3:
        y0 = y - h
    elif va == 2:
        y0 = y - h / 2.0
    else:
        y0 = y
    return x0, y0


def est_height(t, bb):
    """用 bbox 宽度和字符构成反推真实字高。图框块属性的 h 是块内单位（如 2.5），
    模型坐标里的字高要看 bbox。"""
    s = t.get("t") or ""
    coef = sum(1.0 if ord(c) >= 0x2E80 else (0.35 if c == " " else 0.58) for c in s)
    w = bb[2] - bb[0]
    return w / coef if coef > 0 and w > 0 else 0.0


def _rotate_box(box, ox, oy, degrees):
    """矩形绕 (ox, oy) 旋转后的轴对齐外框。"""
    x0, y0, x1, y1 = box
    rad = math.radians(float(degrees or 0.0))
    c, s = math.cos(rad), math.sin(rad)
    xs, ys = [], []
    for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1)):
        dx, dy = x - ox, y - oy
        xs.append(ox + dx * c - dy * s)
        ys.append(oy + dx * s + dy * c)
    return [min(xs), min(ys), max(xs), max(ys)]


def match_line_boxes(t, query, pad=0):
    """多行 MTEXT 命中的所有行：返回 [(行框, 行文本), ...]。

    同一锚点在一段多行文字里出现多次（例如两行设计信息都含品牌名）时，全部返回，
    不再只取第一行。query 不是某一行子串时返回空列表，由调用方退回整块外框。
    """
    lines = t.get("mt_lines") or []
    nq = norm(query or "")
    if not lines or not nq:
        return []
    out = []
    for ln in lines:
        nt = norm(ln.get("t") or "")
        if nt and len(nq) >= 2 and nq in nt:
            bb = ln.get("bbox") or []
            if len(bb) == 4:
                out.append(([bb[0] - pad * 0.35, bb[1] - pad * 0.15,
                             bb[2] + pad * 0.35, bb[3] + pad * 0.15], ln.get("t")))
    return out


def match_line_box(t, query, pad=0):
    """兼容旧接口：只返回第一条命中的行框。"""
    hits = match_line_boxes(t, query, pad)
    return hits[0] if hits else (None, None)


def text_box(t, pad=0):
    """一条文字的外框（模型坐标）。

    facts.json 的 bbox 已经是世界坐标下的精确轴对齐外框（含旋转、嵌套块矩阵、
    均匀/非均匀缩放与页边裁切前坐标），不再按字高把较高的框强行压扁；旧逻辑会把
    竖排 90°、45° 旋转块内文字和整块多行 MTEXT 截成中间一条。
    """
    bb = t.get("bbox")
    if bb and len(bb) == 4 and bb[2] > bb[0] and bb[3] > bb[1]:
        return [bb[0] - pad * 0.35, bb[1] - pad * 0.15, bb[2] + pad * 0.35, bb[3] + pad * 0.15]
    h = t.get("h") or 0
    w = text_width(t.get("t") or "", h) if h else max(len(t.get("t") or "") * 120, 240)
    x0, y0 = anchor_corner(t, w, h)
    raw = [x0, y0 - h * 0.18, x0 + w, y0 + h * 1.18]
    rot = t.get("rotation")
    if _num(rot) and abs(float(rot)) > 1e-6:
        raw = _rotate_box(raw, t.get("x", 0), t.get("y", 0), rot)
    return [raw[0] - pad, raw[1] - pad * 0.15, raw[2] + pad, raw[3] + pad * 0.15]


def clip_box(b, page_box):
    """把框夹到页框内；完全在页外或退化成零面积时返回 None，绝不产出反向框。"""
    if not b or len(b) != 4 or not page_box:
        return None
    out = [max(b[0], page_box[0]), max(b[1], page_box[1]),
           min(b[2], page_box[2]), min(b[3], page_box[3])]
    if out[2] <= out[0] or out[3] <= out[1]:
        return None
    return out


class Locator(object):
    """按 facts.json 查「某页哪条文字在哪、是不是固定模板」。"""

    def __init__(self, facts, page_boxes=None):
        self.facts = facts or {}
        self.texts = self.texts_all = self.facts.get("texts") or []
        self.by_page = {}
        for i, t in enumerate(self.texts):
            p = t.get("page")
            if isinstance(p, int):
                self.by_page.setdefault(p, []).append(i)
        self.page_boxes = dict(page_boxes or {})
        self.title_block = [e for e in (self.facts.get("title_block") or []) if isinstance(e, dict)]

    def page_box(self, p):
        b = self.page_boxes.get(p)
        if b:
            return b
        for fr in self.facts.get("frames") or []:
            if isinstance(fr, dict) and fr.get("page") == p and fr.get("bbox"):
                return fr["bbox"]
        return None

    def _center(self, i):
        """文字的定位点：优先 insert 点（facts / title_block 的 x,y 都是它），没有才用 bbox 中心。"""
        t = self.texts[i]
        x, y = t.get("x"), t.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            return (x, y)
        bb = t.get("bbox")
        if bb and len(bb) == 4:
            return ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)
        return (0, 0)

    def in_right_block(self, i, p):
        pb = self.page_box(p)
        if not pb:
            return False
        cx = self._center(i)[0]
        return cx >= pb[0] + (pb[2] - pb[0]) * RIGHT_BLOCK

    def is_template(self, i, p=None):
        """固定模板栏名：已知栏名，且落在页框底部的固定模板条里（图纸名称+地址 / 三视图尺寸 /
        柜体颜色 / 柜门颜色 / 五金 这类表头都在这一条上）。"""
        t = self.texts[i]
        if norm(t.get("t")) not in TEMPLATE_LABELS:
            return False
        p = t.get("page") if p is None else p
        pb = self.page_box(p)
        if not pb:
            return True                       # 没有页框就说不清位置，一律当模板，宁可不画
        cy = self._center(i)[1]
        return cy <= pb[1] + max(pb[3] - pb[1], 1.0) * BOTTOM_STRIP

    def is_label(self, i, p):
        """栏名：已知栏名，且不在图纸正文（在固定模板条/左侧，或在右侧信息栏当标签）。
        栏名本身永远不当锚点 —— 正文里的「反弹器」小字不算，右侧信息栏的「反弹器」标签算。"""
        if norm(self.texts[i].get("t")) not in TEMPLATE_LABELS:
            return False
        return self.is_template(i, p) or self.in_right_block(i, p)

    def hits(self, p, needle, exact=False, max_h=None, right_bias=False):
        """某页里命中 needle 的文字（排除栏名与固定模板）。返回 [(下标, 得分)]，得分高=更像目标。"""
        n = norm(needle)
        if not n:
            return []
        out = []
        for i in self.by_page.get(p, []):
            t = self.texts[i]
            s = norm(t.get("t"))
            if not s or n not in s:
                continue
            if exact and s != n:
                continue
            h = t.get("h")
            if max_h and (not h or h <= 0 or h > max_h):
                continue
            if self.is_label(i, p):
                continue
            # 只按「匹配质量 + 是否右侧信息栏」分层；字高/字号只用于展示，不参与淘汰，
            # 否则同一文字排版成两种字号时会静默丢掉较小的一处（同页重复文字只标一个）。
            score = (4 if s == n else 0) + (2 if right_bias and self.in_right_block(i, p) else 0)
            out.append((i, score))
        return out

    def nearest_text(self, p, content, x, y, radius=None):
        """某页里内容等于 content、离 (x, y) 最近的那条文字；超出 radius 返回 None。"""
        n = norm(content)
        if not n or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return None
        pb = self.page_box(p)
        if radius is None:
            radius = 0.08 * math.hypot(pb[2] - pb[0], pb[3] - pb[1]) if pb else 1500.0
        best, bd = None, radius
        for i in self.by_page.get(p, []):
            if norm(self.texts[i].get("t")) != n:
                continue
            cx, cy = self._center(i)
            d = math.hypot(cx - x, cy - y)
            if d <= bd:
                best, bd = i, d
        return best

    def point_box(self, p, x, y):
        """给一个点：落在某条文字旁边就框那条文字，否则给一个小方框。"""
        best, bd = None, None
        for i in self.by_page.get(p, []):
            bb = self.texts[i].get("bbox")
            if not bb or len(bb) != 4:
                continue
            cx, cy = (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0
            th = max(self.texts[i].get("h") or 0, bb[3] - bb[1], 1.0)
            d = math.hypot(cx - x, cy - y)
            if d <= th * 1.5 and (bd is None or d < bd):
                best, bd = i, d
        if best is not None:
            return text_box(self.texts[best], 10), best
        pb = self.page_box(p)
        s = (pb[3] - pb[1]) * 0.012 if pb else 60.0
        return [x - s, y - s * 0.6, x + s, y + s * 0.6], None

    def slot_boxes(self, p, aliases, pad):
        """右侧信息栏栏位 → [(框, 显示文字, 文字下标)]。

        值有文字：框值本身；值为空：框标签右边那格空白。
        标签找不到、或标签本身是固定模板栏名（如底部表头「五金」）：不画。
        """
        out, seen = [], set()
        for e in self.title_block:
            if e.get("page") != p:
                continue
            f = norm(e.get("field"))
            if not f or not any(_field_match(f, norm(a)) for a in aliases):
                continue
            x, y = e.get("x"), e.get("y")
            base = f.split("-")[-1]
            li = self._label_of(p, f, [a for a in aliases if _field_match(f, norm(a))], x, y)
            if li is None or self.is_template(li, p):
                continue
            val = str(e.get("value") or "").strip()
            vi = self.nearest_text(p, val, x, y) if val else None
            if vi is not None and not self.is_template(vi, p):
                if vi not in seen:
                    seen.add(vi)
                    out.append((text_box(self.texts[vi], pad), self.texts[vi].get("t"), vi))
            elif not val and li not in seen:
                lb = text_box(self.texts[li], 0)
                lh = max(lb[3] - lb[1], 1.0)
                pb = self.page_box(p)
                right = pb[2] - (pb[2] - pb[0]) * 0.005 if pb else lb[2] + lh * 8
                seen.add(li)
                out.append(([lb[2] + lh * 0.35, lb[1], max(right, lb[2] + lh * 2.5), lb[3]],
                             norm(self.texts[li].get("t")) + "（空白）", li))
        return out

    def _label_of(self, p, field, matched_aliases, x, y):
        """栏位在图上的标签文字：依次试 归一化栏名 → 匹配上的别名 → 栏名的前缀
        （「柜体材料颜色」在图上往往只写「柜体」或「柜体颜色」）。"""
        names = [field.split("-")[-1]] + [norm(a) for a in matched_aliases]
        for suf in ("材料颜色", "颜色", "材料"):
            if field.endswith(suf) and len(field) > len(suf):
                names.append(field[:-len(suf)])
        seen = set()
        for n in names:
            if not n or n in seen:
                continue
            seen.add(n)
            li = self.nearest_text(p, n, x, y)
            if li is not None:
                return li
        return None


def _field_match(field, alias):
    if not field or not alias:
        return False
    if field == alias or field.startswith(alias + "-") or alias.startswith(field + "-"):
        return True
    return min(len(field), len(alias)) >= 2 and (field in alias or alias in field)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _as_box(v):
    if isinstance(v, (list, tuple)) and len(v) == 4 and all(_num(x) for x in v):
        return [float(x) for x in v]
    return None


def _as_point(v):
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(_num(x) for x in v):
        return [float(x) for x in v]
    return None


def quote_candidates(it):
    """problem / where / evidence 里引号包起来的值 + 手机号（判定环节反推锚点用）。
    `fix` 里引用的多是「正确值」，只在前面都没引用时才用。"""
    def _q(*keys):
        blob = " ".join(str(x) for x in (it.get(k) for k in keys) if x)
        cands = [c.strip() for c in QUOTED_RE.findall(blob) if len(c.strip()) >= 2]
        cands += PHONE_RE.findall(blob)
        seen, out = set(), []
        for c in cands:
            k = norm(c)
            if k and k not in seen:
                seen.add(k)
                out.append(c)
        return out
    out = _q("problem", "where", "evidence")
    return out or _q("fix")


def issue_pages(it, total=0):
    """页码来源：显式 pages[] / page → where / problem 里的「第1–7页」「第1、3页」「全部 7 页」。"""
    out = set()
    explicit = it.get("pages")
    if isinstance(explicit, list):
        out |= {int(p) for p in explicit if isinstance(p, int)}
    if isinstance(it.get("page"), int):
        out.add(int(it["page"]))
    if out:
        return sorted(out)
    txt = " ".join(str(x) for x in (it.get("where"), it.get("problem")) if x)
    if re.search(r"全部\s*\d*\s*页", txt) and total:
        return list(range(1, total + 1))
    for grp in re.findall(r"第\s*([\d、,，\-–—\s]+?)\s*页", txt):
        for part in re.split(r"[、,，]", grp):
            part = part.strip()
            m = re.match(r"(\d+)\s*[-–—]\s*(\d+)$", part)
            if m:
                out |= set(range(int(m.group(1)), int(m.group(2)) + 1))
            elif part.isdigit():
                out.add(int(part))
    return sorted(out)


def build(facts, report, skip_pages=(), pad=28, total_pages=0, page_boxes=None):
    """返回 (marks, skipped)。marks: {"页码": [标注...]}；skipped: [(issue 序号, 原因)]。"""
    loc = Locator(facts, page_boxes)
    marks, skipped = {}, []

    for idx, it in enumerate(report.get("issues") or [], 1):
        if not isinstance(it, dict):
            continue
        ck = clause_key(it.get("clause"))
        if ck in RETIRED:
            continue
        blob = " ".join(str(x) for x in (it.get("problem"), it.get("where")) if x)
        if "空图框" in blob:
            continue
        pages = issue_pages(it, total_pages)
        if not pages:
            skipped.append((idx, "无法解析页码"))
            continue
        pages = [p for p in pages if p not in skip_pages]
        if not pages:
            continue

        base = {
            "pad": pad,
            "sev": SEV_MAP.get(it.get("sev"), "一般"),
            "title": (it.get("problem") or "")[:40],
            "desc": "；".join(x for x in (it.get("fix"),) if x)[:80],
        }
        placed = {}                      # page → [(bbox, 显示文字, via)]
        failure = None

        def append_text_hit(pg, text_index, needle, via):
            """把一条文字命中加入本页；多行 MTEXT 命中的所有行分别成框。"""
            line_hits = match_line_boxes(loc.texts[text_index], needle, pad)
            if line_hits:
                pairs = [(box, label, "line") for box, label in line_hits]
            else:
                pairs = [(text_box(loc.texts[text_index], pad), loc.texts[text_index].get("t"), via)]
            existing = placed.get(pg) or []
            if len(existing) + len(pairs) > MAX_PER_PAGE:
                return False
            if pg in placed:
                existing.extend(pairs)
            else:
                placed[pg] = list(pairs)
            return True

        # 1. 精确坐标：marks[] / bbox / xy
        for m in (it.get("marks") or []) if isinstance(it.get("marks"), list) else []:
            if not isinstance(m, dict):
                continue
            b, pt = _as_box(m.get("bbox")), _as_point(m.get("xy") or m.get("point"))
            if not b and not pt:
                continue
            pg = m.get("page") if isinstance(m.get("page"), int) else (pages[0] if len(pages) == 1 else None)
            if pg is None:
                pg = _page_of_box(b or [pt[0], pt[1], pt[0], pt[1]], loc.page_boxes)
                if pg is None:
                    failure = failure or "精确坐标框不在任何页框内"
                    continue
            if pg in skip_pages:
                continue
            pb = loc.page_box(pg)
            if b:
                box = clip_box(b, pb) if pb else b
            else:
                box = loc.point_box(pg, pt[0], pt[1])[0]
                box = clip_box(box, pb) if pb else box
            if not box:
                failure = failure or "精确坐标框完全落在第%d页之外" % pg
                continue
            placed.setdefault(pg, []).append((box, m.get("label") or "", "bbox"))
        b0, p0 = _as_box(it.get("bbox")), _as_point(it.get("xy") or it.get("point"))
        if (b0 or p0) and not placed:
            for pg in pages:
                pb = loc.page_box(pg)
                if b0:
                    if pb and not _boxes_overlap(b0, pb):
                        continue
                    box = clip_box(b0, pb) if pb else b0
                    if not box:
                        continue
                    placed.setdefault(pg, []).append((box, "", "bbox"))
                else:
                    box = loc.point_box(pg, p0[0], p0[1])[0]
                    box = clip_box(box, pb) if pb else box
                    if box:
                        placed.setdefault(pg, []).append((box, "", "xy"))

        # 2. 显式 anchor（栏名不接受：只认具体值或正文文字）
        if not placed:
            a = str(it.get("anchor") or "").strip()
            if a:
                max_h = 60 if ck == "E1" else None
                res = _match_pages(loc, pages, a, exact=bool(it.get("exact")), max_h=max_h)
                if res.get("too_many"):
                    failure = "锚点「%s」命中超过 %d 处，视为通用词，不画" % (a, MAX_SPLIT)
                elif res.get("hits"):
                    for pg, idxs in res["hits"].items():
                        for i in idxs:
                            if not append_text_hit(pg, i, a, "anchor"):
                                failure = "第%d页锚点「%s」命中行数超过 %d，不画" % (pg, a, MAX_PER_PAGE)
                                break
                else:
                    failure = "锚点「%s」在该页找不到（或只命中栏名/固定模板）" % a

        # 3. 引号值 / 手机号：problem 里举的每个错值都框（每个值各算一处锚点）
        if not placed:
            right_bias = bool(CLAUSE_FIELDS.get(ck))
            max_h = 60 if ck == "E1" else None
            for c in quote_candidates(it):
                if any(len(v) >= MAX_PER_PAGE for v in placed.values()):
                    break
                res = _match_pages(loc, pages, c, max_h=max_h, right_bias=right_bias)
                if res.get("too_many"):
                    failure = "「%s」命中超过 %d 处，视为通用词，不画" % (c, MAX_SPLIT)
                    continue
                for pg, idxs in res["hits"].items():
                    room = MAX_PER_PAGE - len(placed.get(pg, []))
                    for i in idxs[:max(room, 0)]:
                        if not append_text_hit(pg, i, c, "quote"):
                            break
            if not placed:
                failure = failure or "引号值在该页找不到"

        # 3b. 小字类（E1）没引用具体文字：把正文里字高 <60 的文字各框一个；太多就让人引用
        if not placed and ck == "E1":
            for pg in pages:
                small = small_texts(loc, pg)
                if len(small) > MAX_PER_PAGE:
                    failure = "第%d页有 %d 处小字，超过 %d 处不画框（请在 problem 里用「」引用要指出的文字）" % (pg, len(small), MAX_PER_PAGE)
                    continue
                for i in small:
                    placed.setdefault(pg, []).append((text_box(loc.texts[i], pad), loc.texts[i].get("t"), "small"))

        # 4. 右侧信息栏栏位值
        if not placed and CLAUSE_FIELDS.get(ck):
            for pg in pages:
                for box, label, _ti in loc.slot_boxes(pg, CLAUSE_FIELDS[ck], pad):
                    placed.setdefault(pg, []).append((box, label, "slot"))
            if not placed:
                failure = "右侧信息栏里找不到「%s」栏位" % "/".join(CLAUSE_FIELDS[ck][:3])

        if not placed:
            skipped.append((idx, failure or "该页找不到可定位的文字或栏位"))
            continue
        missing = [pg for pg in pages if pg not in placed]
        if missing:
            skipped.append((idx, "第%s页未找到可定位文字（其余页已标，需人工定位）"
                            % "、".join(str(p) for p in missing)))
        for pg, lst in placed.items():
            for k, (box, label, via) in enumerate(lst):
                one = dict(base)
                one["no"] = "P%d-%d" % (pg, idx) + (chr(ord("a") + k) if len(lst) > 1 else "")
                one["bbox"] = [round(v, 2) for v in box]
                one["anchor"] = label
                one["via"] = via
                marks.setdefault(str(pg), []).append(one)
    return marks, skipped


def small_texts(loc, pg, max_h=60):
    """正文里字高 < max_h 的文字：排除图框文字（facts 的 is_frame 豁免）、栏名与固定模板。"""
    out = []
    for i in loc.by_page.get(pg, []):
        t = loc.texts[i]
        h = t.get("h")
        if not h or h <= 0 or h >= max_h or t.get("is_frame"):
            continue
        if loc.is_label(i, pg):
            continue
        out.append(i)
    return out


def _page_of_box(b, page_boxes):
    """按框确定所属页：优先中心所在页，其次选与页框重叠面积最大的页；无交集返回 None。"""
    if not b or len(b) != 4:
        return None
    cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
    best, best_key = None, None
    for p, pb in page_boxes.items():
        if pb[0] <= cx <= pb[2] and pb[1] <= cy <= pb[3]:
            return int(p)
        iw = min(b[2], pb[2]) - max(b[0], pb[0])
        ih = min(b[3], pb[3]) - max(b[1], pb[1])
        inter = max(iw, 0.0) * max(ih, 0.0)
        if inter > 0 and (best_key is None or inter > best_key):
            best, best_key = p, inter
    return int(best) if best is not None else None


def _boxes_overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _match_pages(loc, pages, needle, exact=False, max_h=None, right_bias=False):
    """在各页匹配一个锚点。每页只留得分最高的一组；任一页超过 MAX_SPLIT 处就整体放弃。"""
    res = {"hits": {}, "too_many": False}
    for pg in pages:
        best = _best(loc.hits(pg, needle, exact=exact, max_h=max_h, right_bias=right_bias))
        if len(best) > MAX_SPLIT:
            res["too_many"] = True
            return res
        if best:
            res["hits"][pg] = best
    return res


def _best(hits):
    """同一锚点命中多处时，只留得分最高的一组（精确匹配 > 右侧信息栏 > 字更大）。"""
    if not hits:
        return []
    top = max(s for _, s in hits)
    return [i for i, s in hits if abs(s - top) < 1e-9]


# 兼容旧名字（markup_issues / 外部脚本可能引用）
def texts_of(facts):
    by_page = {}
    for t in facts.get("texts") or []:
        p = t.get("page")
        if isinstance(p, int):
            by_page.setdefault(p, []).append(t)
    return by_page


def load_page_boxes(outdir):
    pj = os.path.join(outdir, "img", "pages.json")
    if not os.path.isfile(pj):
        return {}
    try:
        pdata = json.load(open(pj, encoding="utf-8"))
        rows = pdata.get("pages") if isinstance(pdata, dict) else pdata
        return {int(p["index"]): [float(v) for v in p["bbox"]] for p in (rows or []) if p.get("bbox")}
    except Exception:
        return {}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    # 默认跳过打叉作废的页：那些页不进报告，标了也没处显示
    skip_void = "--with-void" not in sys.argv
    if not args:
        raise SystemExit(__doc__)
    outdir = os.path.abspath(args[0])

    facts = json.load(open(os.path.join(outdir, "facts.json"), encoding="utf-8"))
    report = json.load(open(os.path.join(outdir, "report.json"), encoding="utf-8"))

    skip = set()
    if skip_void:
        vp = os.path.join(outdir, "voids.json")
        if os.path.isfile(vp):
            v = json.load(open(vp, encoding="utf-8"))
            skip = {int(k) for k, d in (v.get("pages") or {}).items() if isinstance(d, dict) and d.get("void")}

    page_boxes = load_page_boxes(outdir)
    total_pages = ((facts.get("scope") or {}).get("frame_pages")
                   or len({t.get("page") for t in (facts.get("texts") or []) if isinstance(t.get("page"), int) and t["page"] >= 1}))
    marks, skipped = build(facts, report, skip_pages=skip, total_pages=total_pages, page_boxes=page_boxes)

    path = os.path.join(outdir, "marks.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(marks, fh, ensure_ascii=False, indent=1)

    total = sum(len(v) for v in marks.values())
    print("标注 %d 处，覆盖 %d 页 → %s" % (total, len(marks), path))
    for p in sorted(marks, key=lambda x: int(x)):
        anchors = "、".join("%s[%s]" % ((m["anchor"] or "坐标").replace(chr(10), " ")[:14], m["via"]) for m in marks[p][:6])
        print("  第%s页 %d 处：%s" % (p, len(marks[p]), anchors))
    if skipped:
        print("跳过/提示 %d 条（定位不到就不画，不猜坐标）：" % len(skipped))
        for i, why in skipped[:8]:
            print("  #%d %s" % (i, why))


if __name__ == "__main__":
    main()
