# -*- coding: utf-8 -*-
"""在分页矢量图上叠加问题点精准框（红线/扣分项），并生成带标注的验收报告。

用法: python markup_issues.py <工作目录>

坐标换算：页框 bbox (x0,y0,x1,y1) → SVG viewBox (0,0,1000000,H)
    vx = (x - x0) / (x1 - x0) * 1000000
    vy = (y1 - y) / (y1 - y0) * H
框用 px 单位（non-scaling-stroke 不受缩放影响），标签字号固定，框随图缩放。
"""
import sys, os, json, re, shutil

BASE = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
IMG = os.path.join(BASE, "img")
OUT = os.path.join(IMG, "marked")
os.makedirs(OUT, exist_ok=True)

pages = json.load(open(os.path.join(IMG, "pages.json"), encoding="utf-8"))["pages"]
report = json.load(open(os.path.join(BASE, "report.json"), encoding="utf-8"))

# 问题框来源：<工作目录>/marks.json（推荐，由 auto_marks.py 产出）
# 每条标注：{"no":"P3-1","bbox":[x0,y0,x1,y1],"title":"...","desc":"...","sev":"致命"}
#   bbox            精确框（模型坐标），直接画，不再匹配文字
#   xy / point     精确点 [x, y]：落在文字旁就框那条文字，否则给一个小方框
#   tid            facts.json texts[] 的下标，精确到某条文字
#   anchor         图上原文（子串匹配；可配 exact / max_h）—— 手写 marks.json 时用。
#                  同一页命中多处：相邻的合成一个，分开的拆成独立小框，超过 MAX_SPLIT 处不画。
# 缺失类/空页类问题没有文字可锚，用 bbox 圈区域（如空图框）。
SEV_COLOR_ORDER = None
ISSUES = {}
marks_path = os.path.join(BASE, "marks.json")
facts_path = os.path.join(BASE, "facts.json")
facts = json.load(open(facts_path, encoding="utf-8")) if os.path.exists(facts_path) else {"texts": []}

MAX_SPLIT = 6          # 同一锚点命中超过 6 处视为通用词，不画（避免一页十几个框）
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from auto_marks import text_box, text_width, anchor_corner, Locator, match_line_boxes   # 与 auto_marks 同一套外框与行定位算法
except Exception:        # 单独拷贝本脚本时退回本地实现
    text_box = text_width = anchor_corner = Locator = match_line_boxes = None


def _text_w(s, h):
    """按字符类型估宽：CJK 约 1.0×字高，数字/字母约 0.58，空格 0.35。"""
    if text_width:
        return text_width(s, h)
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


def _anchor_to_corner(t, w, h):
    """把「对齐点」换算成文字外框的左上角（模型坐标，y 向上）。

    TEXT 的 insert 是对齐点：halign 0/1/2 = 左/中/右，valign 0/1/2/3 = 基线/底/中/顶。
    信息栏的值多为水平居中，x 就是中心，按左端算会整体右偏 w/2。
    """
    x, y = t.get("x", 0), t.get("y", 0)
    ha = int(t.get("halign") or 0)
    va = int(t.get("valign") or 0)
    if ha in (1, 4):
        x0 = x - w / 2.0
    elif ha == 2:
        x0 = x - w
    else:
        x0 = x
    if va == 3:            # 顶对齐：y 是文字上沿
        y0 = y - h
    elif va == 2:          # 中对齐：y 是文字中心
        y0 = y - h / 2.0
    else:                  # 基线 / 底对齐
        y0 = y
    return x0, y0


def _clip(b, page_box):
    """夹在本页范围内，避免框跑到图外；完全出界或退化时返回 None。"""
    x0, y0, x1, y1 = page_box
    out = [max(b[0], x0), max(b[1], y0), min(b[2], x1), min(b[3], y1)]
    if out[2] <= out[0] or out[3] <= out[1]:
        return None
    return out


def _point_box(pt, pg, page_box):
    """精确点 → 框：落在某条文字旁（1.5 倍字高内）就框那条文字，否则给一个小方框。"""
    if Locator:
        return Locator(facts, {pg: page_box}).point_box(pg, pt[0], pt[1])[0]
    best, bd = None, None
    for t in facts.get("texts", []):
        bb = t.get("bbox")
        if t.get("page") != pg or not bb:
            continue
        cx, cy = (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0
        th = max(t.get("h") or 0, bb[3] - bb[1], 1.0)
        d = ((cx - pt[0]) ** 2 + (cy - pt[1]) ** 2) ** 0.5
        if d <= th * 1.5 and (bd is None or d < bd):
            best, bd = t, d
    if best is not None:
        return _box_of(best, 10)
    s = (page_box[3] - page_box[1]) * 0.012
    return [pt[0] - s, pt[1] - s * 0.6, pt[0] + s, pt[1] + s * 0.6]


def _resolve_boxes(item, pg, page_box):
    """一条标注在本页的框列表（模型坐标，已夹到页内）。定位不到返回 []。

    bbox / xy / tid 直接给；anchor 按原文找，命中多处时：
      - 彼此相邻（同一行且整体不比单个框宽 3 倍）→ 合成一个
      - 分散在页内各处 → 拆成独立小框（≤ MAX_SPLIT）
      - 超过 MAX_SPLIT → 通用词，不画
    """
    no = item.get("no", "")
    if item.get("bbox"):
        b = _clip([float(v) for v in item["bbox"]], page_box)
        return [b] if b else []
    pt = item.get("xy") or item.get("point")
    if isinstance(pt, (list, tuple)) and len(pt) == 2:
        b = _clip(_point_box(pt, pg, page_box), page_box)
        return [b] if b else []
    if isinstance(item.get("tid"), int):
        ts = facts.get("texts", [])
        if 0 <= item["tid"] < len(ts) and ts[item["tid"]].get("page") == pg:
            b = _clip(_box_of(ts[item["tid"]], item.get("pad", 10)), page_box)
            return [b] if b else []
        print("  警告：第%d页 tid=%s 不是本页文字，跳过 %s" % (pg, item["tid"], no))
        return []

    a = (item.get("anchor") or "").strip()
    if not a:
        return []
    if Locator:
        loc = Locator(facts, {pg: page_box})
        cands = [loc.texts[i] for i, _score in loc.hits(
            pg, a, exact=bool(item.get("exact")), max_h=item.get("max_h"))]
        if not cands:
            print("  警告：第%d页找不到锚点「%s」（或只命中图框栏名/固定模板），跳过 %s" % (pg, a, no))
            return []
    else:
        cands = [t for t in facts.get("texts", []) if t.get("page") == pg and a in t.get("t", "")]
        if item.get("exact"):
            cands = [t for t in cands if t["t"].strip() == a]
        if item.get("max_h"):
            cands = [t for t in cands if 0 < t.get("h", 0) <= item["max_h"]]
        if not cands:
            print("  警告：第%d页找不到锚点「%s」，跳过 %s" % (pg, a, no))
            return []
    pad = item.get("pad", 10)
    # 多行 MTEXT 优先按行定位（锚点命中哪一行就框哪一行；多行命中全部保留）
    line_boxes = []
    for t in cands:
        line_boxes.extend(box for box, _label in _line_boxes_of(t, a, pad))
    if line_boxes:
        boxes = []
        for b in line_boxes:
            if not any(_iou(b, k) > 0.8 for k in boxes):
                boxes.append(b)
        if len(boxes) > MAX_SPLIT:
            print("  警告：第%d页锚点「%s」命中 %d 行，太分散，不画 %s" % (pg, a, len(boxes), no))
            return []
        return [b for b in (_clip(x, page_box) for x in boxes) if b]
    boxes = _merge_overlaps([_box_of(t, pad) for t in cands])   # 「A立面图」「立面图」叠在一处只算一个
    if len(boxes) == 1 or _compact(boxes):
        b = _clip(_union(boxes), page_box)
        return [b] if b else []
    if len(boxes) > MAX_SPLIT:
        print("  警告：第%d页锚点「%s」命中 %d 处，太分散，不画 %s" % (pg, a, len(boxes), no))
        return []
    print("  第%d页锚点「%s」命中 %d 处，拆成独立小框 %s" % (pg, a, len(boxes), no))
    return [b for b in (_clip(x, page_box) for x in boxes) if b]


def _merge_overlaps(boxes):
    """互相重叠的框先合成一个（同一位置的多条文字）。"""
    out = []
    for b in boxes:
        for k in out:
            if _iou(b, k) > 0.2 or (_contains(k, b) or _contains(b, k)):
                k[0], k[1], k[2], k[3] = _union([b, k])
                break
        else:
            out.append(list(b))
    return out


def _contains(a, b):
    return a[0] <= b[0] and a[1] <= b[1] and a[2] >= b[2] and a[3] >= b[3]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _compact(boxes):
    """多处命中是否确实连成同一段：同一行且相邻框的间隙不超过约一个字高。

    旧实现只看「合起来不超过单个框宽 3 倍」，会把同一行相距两三个字高的两个独立目标
    并成一个长框。标签+值、同一行被拆成两段文字时二者间隙很小，仍会合并。
    """
    if len(boxes) < 2:
        return False
    u = _union(boxes)
    if not all(_same_line(b, u) for b in boxes):
        return False
    ordered = sorted(boxes, key=lambda b: b[0])
    for left, right in zip(ordered, ordered[1:]):
        gap = right[0] - left[2]
        max_h = max(left[3] - left[1], right[3] - right[1], 1.0)
        if gap > max_h * 1.15:
            return False
    maxw = max(b[2] - b[0] for b in boxes)
    return (u[2] - u[0]) <= maxw * 3.0 + 1e-9


def _same_line(a, b, tol=0.75):
    """两个框是否落在同一行（信息栏同一栏）。"""
    ha, hb = a[3]-a[1], b[3]-b[1]
    if min(ha, hb) <= 0:
        return False
    ca, cb = (a[1]+a[3])/2, (b[1]+b[3])/2
    return abs(ca-cb) < max(ha, hb) * tol


def _iou(a, b):
    """两个 bbox 的交并比，用来判定是不是同一处。"""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    ua = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def _same_target(a, b):
    """是否为同一处标注目标：大面积重叠或一个基本包含另一个。仅同一行不算。"""
    if _iou(a, b) > 0.55:
        return True
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return False
    inter = w * h
    sa = max(a[2] - a[0], 0.0) * max(a[3] - a[1], 0.0)
    sb = max(b[2] - b[0], 0.0) * max(b[3] - b[1], 0.0)
    min_a = min(sa, sb)
    return min_a > 0 and inter / min_a >= 0.8


def _line_boxes_of(t, anchor, pad):
    """多行 MTEXT：锚点命中的所有行各自返回行框（避免整块 bbox 罩住整栏）。"""
    if match_line_boxes:
        return match_line_boxes(t, anchor, pad)
    lines = t.get("mt_lines") or []
    na = re.sub(r"\s+", "", anchor or "")
    if not lines or len(na) < 2:
        return []
    out = []
    for ln in lines:
        nt = re.sub(r"\s+", "", ln.get("t") or "")
        if nt and na in nt:
            bb = ln.get("bbox") or []
            if len(bb) == 4:
                out.append(([bb[0] - pad * 0.35, bb[1] - pad * 0.15,
                             bb[2] + pad * 0.35, bb[3] + pad * 0.15], ln.get("t")))
    return out


def _line_box_of(t, anchor, pad):
    """兼容旧调用：只返回第一条命中的行框。"""
    out = _line_boxes_of(t, anchor, pad)
    return out[0][0] if out else None


def _too_big(b, page_box, max_area=0.06, max_side=0.35):
    """框大到这个程度就不是「精准标注」而是定位失败：典型是多行 MTEXT 整块当锚点，
    画出来罩住整栏/整页。宁可不画（问题文字仍在页脚列出），也别画一个误导人的大框。"""
    pw, ph = page_box[2] - page_box[0], page_box[3] - page_box[1]
    if pw <= 0 or ph <= 0:
        return False
    bw, bh = b[2] - b[0], b[3] - b[1]
    if bw * bh > pw * ph * max_area:
        return True
    return bw > pw * max_side or bh > ph * max_side


def _box_of(t, pad):
    """一条文字的外框（模型坐标）。与 auto_marks.text_box 同一套：可信 bbox 原样使用。"""
    if text_box:
        return text_box(t, pad)
    bb = t.get("bbox")
    if bb and len(bb) == 4:
        return [bb[0] - pad * 0.35, bb[1] - pad * 0.15, bb[2] + pad * 0.35, bb[3] + pad * 0.15]
    h = t.get("h") or 0
    w = _text_w(t["t"], h) if h else max(len(t["t"]) * 120, 240)
    x0, y0 = _anchor_to_corner(t, w, h)
    py = h * 0.18
    return [x0 - pad, y0 - py, x0 + w + pad, y0 + h + py]


if os.path.exists(marks_path):
    marks = json.load(open(marks_path, encoding="utf-8"))
    boxes_by_page = {p["index"]: p["bbox"] for p in pages}
    for k, items in marks.items():
        pg = int(k)
        arr = []
        for it in items:
            pgbox = boxes_by_page.get(pg, [0, 0, 1, 1])
            for b in _resolve_boxes(it, pg, pgbox):
                # P1 尺寸护栏：框太大说明定位失败（如整块多行 MTEXT 当锚点罩住整栏），
                # 宁可不画也不画错 —— 该问题仍会由 build_html 渲染到页脚文字里。
                if _too_big(b, pgbox):
                    print("  第%d页 %s 的框过大（占页 %.0f%% / 宽 %.0f%%），判定定位失败，不画框"
                          % (pg, it.get("no") or "?", 
                             (b[2]-b[0])*(b[3]-b[1])/max((pgbox[2]-pgbox[0])*(pgbox[3]-pgbox[1]), 1)*100,
                             (b[2]-b[0])/max(pgbox[2]-pgbox[0], 1)*100))
                    continue
                arr.append((it.get("no") or ("P%d-%d" % (pg, len(arr) + 1)), b,
                            it.get("title", ""), it.get("desc", ""), it.get("sev", "一般"),
                            (it.get("no") or "")))
        # 同一段文字可能被两个问题同时锚中（如「客户」与「客户甲 …」），只留一个；
        # 但同一条问题拆出来的几个小框各算各的，不互相吞掉
        dedup, drop = [], 0
        for item in arr:
            if any(_same_target(item[1], k[1]) for k in dedup if k[5] != item[5]):
                drop += 1
                continue
            dedup.append(item)
        if drop:
            print("  第%d页去重 %d 个重叠框" % (pg, drop))
        ISSUES[pg] = dedup
    print("marks.json：%d 页 / %d 处问题框" % (len(ISSUES), sum(len(v) for v in ISSUES.values())))
else:
    print("未找到 marks.json → 本次不叠加问题框（SKILL 默认要求标注，见「问题点精准标注」）")

SEV_COLOR = {"致命": "#ef4444", "严重": "#f59e0b", "一般": "#38bdf8"}
DEFAULT_COLOR = "#38bdf8"

def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

def _rect_overlap_area(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _place_badge(geom, occupied, W, H, r, gap, order):
    """在框外给编号圆标找不压字、不压框、不出画布的位置。"""
    x0, y0, x1, y1 = geom
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    cands = [
        (x0 - r - gap, cy), (x1 + r + gap, cy),
        (x0 - r - gap, y0), (x0 - r - gap, y1),
        (x1 + r + gap, y0), (x1 + r + gap, y1),
        (cx, y0 - r - gap), (cx, y1 + r + gap),
        (x0, y0 - r - gap), (x1, y0 - r - gap),
        (x0, y1 + r + gap), (x1, y1 + r + gap),
        (x0 - r - gap, y0 - r - gap), (x1 + r + gap, y0 - r - gap),
        (x0 - r - gap, y1 + r + gap), (x1 + r + gap, y1 + r + gap),
    ]
    best, best_cost = None, None
    for ci, (px, py) in enumerate(cands):
        box = [px - r, py - r, px + r, py + r]
        out = 0.0
        if box[0] < 0:
            out += -box[0]
        if box[1] < 0:
            out += -box[1]
        if box[2] > W:
            out += box[2] - W
        if box[3] > H:
            out += box[3] - H
        overlap = sum(_rect_overlap_area(box, o) for o in occupied)
        cost = out * 1e9 + overlap * 1e6 + ci * 1e-3 + order * 1e-9
        if best_cost is None or cost < best_cost:
            best, best_cost = (px, py, box), cost
    return best


def overlay_svg(svg_path, issues, page, box, key="day"):
    x0, y0, x1, y1 = box
    with open(svg_path, encoding="utf-8") as fh:
        s = fh.read()
    m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"', s[:800])
    W, H = (1000000, 707070)
    if m:
        W, H = float(m.group(1)), float(m.group(2))
    sx, sy = W / max(x1 - x0, 1e-9), H / max(y1 - y0, 1e-9)

    # 框的像素尺寸按 viewBox 的 1/1000 计，保证各页观感一致
    u = W / 1000.0
    pad = 3 * u
    r = 11 * u
    gap = 2 * u
    # 两遍布局：先算所有框矩形与页内文字字形占位，再把编号圆标放到不遮字的位置。
    geoms = []
    occupied = []
    for pid, b, title, desc, sev, _no in issues:
        bx0 = (b[0] - x0) * sx
        by0 = (y1 - b[3]) * sy
        bw = max((b[2] - b[0]) * sx, 8 * u)
        bh = max((b[3] - b[1]) * sy, 6 * u)
        rect = [bx0 - pad, by0 - pad, bx0 - pad + bw + 2 * pad, by0 - pad + bh + 2 * pad]
        geoms.append((pid, b, title, desc, sev, _no, rect, bw, bh))
        occupied.append(rect)
    # 页内所有已知文字的字形外框也算占位，编号圆标不得压字（facts 不提供页号时保守全部算上）
    for t in (facts.get("texts") or []):
        tb = t.get("bbox")
        if not tb or len(tb) != 4:
            continue
        if t.get("page") not in (None, page):
            continue
        occupied.append([(tb[0] - x0) * sx, (y1 - tb[3]) * sy,
                         (tb[2] - x0) * sx, (y1 - tb[1]) * sy])

    parts = []
    for idx, (pid, b, title, desc, sev, _no, rect, bw, bh) in enumerate(geoms):
        color = SEV_COLOR.get(sev, DEFAULT_COLOR)
        parts.append(
            f'<rect x="{rect[0]:.1f}" y="{rect[1]:.1f}" width="{rect[2]-rect[0]:.1f}" '
            f'height="{rect[3]-rect[1]:.1f}" '
            f'fill="none" stroke="{color}" stroke-width="2.2" stroke-dasharray="9 5" '
            f'rx="4" vector-effect="non-scaling-stroke" opacity="0.95"/>')
        # 半透明填充
        parts.append(
            f'<rect x="{rect[0]:.1f}" y="{rect[1]:.1f}" width="{rect[2]-rect[0]:.1f}" '
            f'height="{rect[3]-rect[1]:.1f}" '
            f'fill="{color}" fill-opacity="0.09" stroke="none" rx="4"/>')
        # 编号圆标：放在框外且避开本页所有文字与其它框/编号，避免压字。
        cx, cy, badge_box = _place_badge(rect, occupied, W, H, r, gap, idx)
        occupied.append(badge_box)
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{color}" stroke="#fff" stroke-width="1.5" vector-effect="non-scaling-stroke"/>')
        parts.append(
            f'<text x="{cx:.1f}" y="{cy + 5*u:.1f}" text-anchor="middle" font-size="{13*u:.0f}" '
            f'font-family="Arial,sans-serif" font-weight="bold" fill="#0b0e13">{idx+1}</text>')
    # 关闭 svg 前插入
    pos = s.rfind("</svg>")
    if pos < 0:
        raise RuntimeError("SVG 缺少 </svg> 结束标签：%s" % svg_path)
    s = s[:pos] + "\n".join(parts) + "\n" + s[pos:]
    fname = "page%d.svg" % page if key == "day" else "page%d_%s.svg" % (page, key)
    out_path = os.path.join(OUT, fname)
    open(out_path, "w", encoding="utf-8").write(s)
    return out_path

# 生成标注版 SVG：三套配色各一份，报告切主题时框始终在
marked = {}
for p in pages:
    n = p["index"]
    variants = p.get("variants") or {}
    box = p["bbox"]
    made = {}
    for key in ("day", "night", "blue"):
        rel = variants.get(key) or ("page%d%s.svg" % (n, "" if key == "day" else "_" + key))
        src = os.path.join(IMG, os.path.basename(rel))
        if not os.path.exists(src):
            continue
        # pages_analysis.json 的路径相对工作目录（其他变体形如 img/pageN.svg）
        made[key] = "img/" + os.path.relpath(
            overlay_svg(src, ISSUES.get(n, []), n, box, key), IMG).replace("\\", "/")
    made["day"] = made.get("day") or ("img/marked/page%d.svg" % n)
    made["night"] = made.get("night") or made["day"]
    made["blue"] = made.get("blue") or made["night"]
    marked[n] = made

# 写回 pages_analysis.json：标注图作为额外变体，build_html 会自动优先采用
pa_path = os.path.join(BASE, "pages_analysis.json")
pa = json.load(open(pa_path, encoding="utf-8"))
for pg in pa:
    n = pg["idx"]
    if n in marked:
        pg["marked_variants"] = marked[n]
        pg["marked_count"] = len(ISSUES.get(n, []))
        # 问题原因随分页写进 facts，报告直接在本页图纸下方渲染，不再单开清单页
        pg["marked_issues"] = [
            {"no": i, "title": title, "desc": desc, "sev": sev}
            for i, (pid, b, title, desc, sev, _no) in enumerate(ISSUES.get(n, []), 1)
        ]
json.dump(pa, open(pa_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

print("标注 SVG:", len(marked), "页 →", OUT)
print("问题原因已写入 pages_analysis.json（共", sum(len(v) for v in ISSUES.values()), "处），由 build_html.py 渲染到各页图纸下方")
