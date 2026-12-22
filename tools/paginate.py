# -*- coding: utf-8 -*-
"""分页识别：用重复出现的图框字段文字做锚点，按 2D 最近邻分页。

适用于三种版式：
- 图框是块（块名任意）→ 也可回退到块检测
- 图框是线条+散落文字（字段标签重复）
- 多页横向或纵向排布
"""
import collections
import math


def prepare_blank_dimensions(doc):
    """仅为渲染补齐空白标注缺失的文字定位点，不填文字、不改源文件。

    ezdxf 复制标注和计算包围盒时会读取 text_midpoint.z。文字被空格隐藏时
    该点可能缺失，按标注定义点的对象坐标提供相同标高，保留原尺寸线。
    """
    for dim in doc.query("DIMENSION"):
        dxf = dim.dxf
        if dxf.text_midpoint is None and (dxf.text or "").isspace() and dxf.defpoint is not None:
            dxf.text_midpoint = dim.ocs().from_wcs(dxf.defpoint)


def _txt(e):
    if e.dxftype() == "TEXT":
        return e.dxf.text.strip()
    if e.dxftype() == "MTEXT":
        return e.plain_text().strip()
    return ""


def _max_run(vals, tol=600):
    """同一行/列上最多有多少个点（图框字段通常按页对齐）。"""
    best = 0
    for v in vals:
        best = max(best, sum(1 for u in vals if abs(u - v) <= tol))
    return best


def find_anchors(msp, min_rep=2, max_rep=40, force=None, texts=None):
    """返回 (锚点文字, [(x, y)] 页面锚点)。force 可直接指定锚点文字。

    选取准则：优先「按页对齐」的文字（同一行或同一列重复），
    这类文字几乎必是图框字段（客户名/项目名/页码），可稳定定位每页；
    图内的加工说明虽然也会重复，但位置散乱，得分低。

    texts: 可选的 {文字: [(x, y), ...]}（按实体出现顺序）。调用方已经扫过文字时
    传进来，省掉一次 msp.query；不传则现扫。
    """
    if texts is None:
        occ = collections.defaultdict(list)
        if msp is None:
            return None, []
        for e in msp.query("TEXT MTEXT"):
            t = _txt(e)
            if not t or len(t) > 40:
                continue
            try:
                occ[t].append((e.dxf.insert.x, e.dxf.insert.y))
            except Exception:
                continue
    else:
        occ = texts

    if force:
        pts = occ.get(force, [])
        uniq = []
        for p in pts:
            if all(math.dist(p, q) > 3000 for q in uniq):
                uniq.append(p)
        return (force, uniq) if uniq else (None, [])

    best, best_key = None, None
    for t, pts in occ.items():
        if not (min_rep <= len(pts) <= max_rep):
            continue
        uniq = []
        for p in pts:
            if all(math.dist(p, q) > 3000 for q in uniq):
                uniq.append(p)
        if len(uniq) < min_rep:
            continue
        align = max(_max_run([p[0] for p in uniq]), _max_run([p[1] for p in uniq]))
        key = (align, len(uniq))
        if best_key is None or key > best_key:
            best, best_key = (t, uniq), key
    return best if best else (None, [])


def _bbox(ins, cache=None):
    from ezdxf import bbox as _b
    b = _b.extents([ins], cache=cache)
    if not b.has_data:
        return None
    return (b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y)


def frames_by_layer(boxes, tol=1500, min_w=6000, min_h=4000):
    """按「图框」图层的实体聚出页框。

    适用于图框被炸开成线条、又没有稳定锚点文字的图纸（如 W-图框 层画框）。

    **先按 y 分行、再在行内按 x 聚类**。只按 x 聚类会把上下两排页框粘成一组
    （两排 x 区间常常重叠），宽高都超限后被整组丢掉，直接导致漏页。
    """
    pts = []
    for ent, b in boxes:
        lay = (ent.dxf.get("layer", "") or "").upper()
        if "图框" not in lay:
            continue
        pts.append((b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y))
    if len(pts) < 2:
        return []

    # 分行：y 中心相差超过半页高的算另一行
    pts.sort(key=lambda p: -((p[1] + p[3]) / 2))
    rows = []
    for p in pts:
        cy = (p[1] + p[3]) / 2
        if rows and abs(cy - rows[-1]["cy"]) < min_h * 0.5:
            rows[-1]["items"].append(p)
            items = rows[-1]["items"]
            rows[-1]["cy"] = sum((q[1] + q[3]) / 2 for q in items) / len(items)
        else:
            rows.append({"cy": cy, "items": [p]})

    out = []
    for row in rows:
        groups = []
        for x0, y0, x1, y1 in sorted(row["items"]):
            if groups and x0 - groups[-1][2] < tol:
                g = groups[-1]
                g[0] = min(g[0], x0); g[1] = min(g[1], y0)
                g[2] = max(g[2], x1); g[3] = max(g[3], y1)
            else:
                groups.append([x0, y0, x1, y1])
        groups = [g for g in groups if g[2] - g[0] >= min_w and g[3] - g[1] >= min_h]
        if not groups:
            continue
        # 同一行里两帧粘连时宽度接近单帧的 2 倍，按中位宽切分
        widths = sorted(g[2] - g[0] for g in groups)
        med = widths[len(widths) // 2]
        for g in groups:
            w = g[2] - g[0]
            if med and w > med * 1.6:
                n = max(2, round(w / med))
                step = w / n
                for i in range(n):
                    out.append([g[0] + i * step, g[1], g[0] + (i + 1) * step, g[3]])
            else:
                out.append(g)

    if len(out) < 2:
        return []
    out.sort(key=lambda f: (-round((f[1] + f[3]) / 2 / 1000), round((f[0] + f[2]) / 2 / 1000)))
    return [tuple(f) for f in out]


def _overlap_ratio(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return (w * h) / small if small > 0 else 0.0


def merge_frames(frames, extras, thr=0.5):
    """把零散候选页框并进已有页框，重叠过半的视为同一页。"""
    out = [list(f) for f in frames]
    for e in extras:
        if all(_overlap_ratio(e, f) < thr for f in out):
            out.append(list(e))
    return out


def paginate(msp, boxes, margin=900, force=None, inserts=None, texts=None):
    """boxes: [(entity, bbox)]。返回 ([(x0,y0,x1,y1)], 锚点文字, 锚点列表)。

    inserts: 可选的 [(块名, (x0, y0, x1, y1) 或 None), ...]，modelspace 里全部 INSERT
        按出现顺序排好的包围盒。传了就不再逐个重算块包围盒——大图框块展开一次要几十毫秒，
        上百个块引用重算一遍就是几十秒。texts 同 find_anchors。
    """
    # 空模型空间：没有任何可归页的实体，直接返回 0 页，避免后续 min()/max() 空序列报错
    if not boxes:
        return [], force or "empty", []
    # 优先：重复插入的大尺寸块＝图框（块名常是乱码，靠尺寸和重复次数识别）
    groups = collections.defaultdict(list)
    loose = []          # 只有 1 个、但尺寸像整页的图框块（见下方合并）
    all_frame_blocks = []   # 所有疑似图框块，用于在锚点分页后紧贴裁切页框、消除多余空白
    if inserts is None:
        inserts = ((ins.dxf.name, _bbox(ins)) for ins in msp.query("INSERT")) if msp is not None else ()
    for name, b in inserts:
        if not b:
            continue
        w, h = b[2] - b[0], b[3] - b[1]
        if w > 3000 and h > 2500:
            groups[name].append(b)
            ratio = w / h if h > 0 else 0
            if ("图框" in str(name)) or (1.1 <= ratio <= 2.2):
                all_frame_blocks.append(b)
        # 单块也要收着：同一张图里有的页用图框块、有的页把图框炸开了，
        # 只认「同名块 ≥2」会漏掉块版式的那一页
        if 8000 <= w <= 20000 and 6000 <= h <= 15000:
            loose.append(b)

    if groups:
        name, frames = max(groups.items(), key=lambda kv: (len(kv[1]), max((b[2] - b[0]) * (b[3] - b[1]) for b in kv[1])))
        if len(frames) >= 2:
            frames = [(x0, y0, x1, y1) for x0, y0, x1, y1 in frames]
            # 同一张图里可能存在「多数页炸开、个别页仍是块」的混排版式：
            # 只算同名誉块会漏掉块版式的那几页，这里把尺寸合规的孤块并进来
            merged = merge_frames(frames, loose)
            merged.sort(key=lambda f: (-round((f[1] + f[3]) / 2 / 1000), round((f[0] + f[2]) / 2 / 1000)))
            tag = f"block:{name}" + ("+loose" if len(merged) > len(frames) else "")
            return merged, tag, []

    # 次选：图框被炸开成线条时，按「图框」图层聚类（比锚点稳）
    by_layer = frames_by_layer(boxes)
    merged = merge_frames(by_layer, loose) if (by_layer or loose) else []
    if len(merged) >= 2:
        order = lambda f: (-round((f[1] + f[3]) / 2 / 1000), round((f[0] + f[2]) / 2 / 1000))
        tag = "layer:图框" + ("+block" if len(merged) > len(by_layer) else "")
        return sorted(merged, key=order), tag, []

    anchor_txt, anchors = find_anchors(msp, force=force, texts=texts)
    if len(anchors) < 2:
        xs0 = min(b.extmin.x for _, b in boxes)
        ys0 = min(b.extmin.y for _, b in boxes)
        xs1 = max(b.extmax.x for _, b in boxes)
        ys1 = max(b.extmax.y for _, b in boxes)
        return [(xs0 - margin, ys0 - margin, xs1 + margin, ys1 + margin)], anchor_txt, anchors

    dmin = min(math.dist(a, b) for i, a in enumerate(anchors) for b in anchors[i + 1:]) if len(anchors) > 1 else 8000
    keep_r = max(dmin * 1.9, 9000)

    groups = {i: [] for i in range(len(anchors))}
    for e, b in boxes:
        cx, cy = (b.extmin.x + b.extmax.x) / 2, (b.extmin.y + b.extmax.y) / 2
        dists = [math.dist((cx, cy), a) for a in anchors]
        i = dists.index(min(dists))
        if dists[i] <= keep_r:
            groups[i].append(b)

    frames = []
    for i, bs in groups.items():
        if not bs:
            continue
        fx0 = min(b.extmin.x for b in bs)
        fy0 = min(b.extmin.y for b in bs)
        fx1 = max(b.extmax.x for b in bs)
        fy1 = max(b.extmax.y for b in bs)
        # 若该锚点页内包含标准图框块，直接紧贴图框块裁切（仅留 1% 极窄边距），避免多余空白与框外杂物
        snapped = None
        for fb in all_frame_blocks:
            fcx, fcy = (fb[0] + fb[2]) / 2, (fb[1] + fb[3]) / 2
            if fx0 <= fcx <= fx1 and fy0 <= fcy <= fy1:
                if snapped is None or (fb[2] - fb[0]) * (fb[3] - fb[1]) > (snapped[2] - snapped[0]) * (snapped[3] - snapped[1]):
                    snapped = fb
        if snapped is not None:
            pad = max(snapped[2] - snapped[0], snapped[3] - snapped[1]) * 0.01
            frames.append((snapped[0] - pad, snapped[1] - pad, snapped[2] + pad, snapped[3] + pad))
        else:
            frames.append((fx0 - margin, fy0 - margin, fx1 + margin, fy1 + margin))
    # 阅读顺序：先上后下（y 降序），再左到右
    frames.sort(key=lambda f: (-round((f[1] + f[3]) / 2 / 1000), round((f[0] + f[2]) / 2 / 1000)))
    return frames, anchor_txt, anchors
