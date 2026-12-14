# -*- coding: utf-8 -*-
"""检测图纸上画的叉号「☒」——作废标记。

判的是**形状**，不是长度或角度：一个叉 = 两条线段，满足
  ① 长度相近（比值 0.85–1.18）
  ② 中点重合（间距 < 均长 8%）—— 交点在中间，不是交叉成十字
  ③ 四个端点构成矩形，两条线各连一组对角
满足这三条就是「X」，与它画多大、什么角度无关。扁长矩形画出来夹角只有 20°，
正方形是 90°，都不能拿角度去卡。也不再设长度下限：小图上打的叉同样有效。

实测样本（示例楼盘A ZD-100001）：两条 54009 长的线，图层「柜体柜门」，
四端点 (116686,-23348) (167096,-42733) (116686,-42733) (167096,-23348)，
覆盖第 1–4 页共 4 个图框，覆盖率 100%。

**叉号可能画成块**（实测 示例楼盘C ZD-100003：矩形+两对角线的符号块
`YQ0305092765`，插入时 x/y 非等比缩放 1566.4/290.1，一次叉掉 11 张图框）。
只扫 modelspace 的 LINE 会整块漏掉，所以 detect() 会把 INSERT 展平成虚拟实体
再配对，嵌套块递归展开，并设条数上限防止爆炸块拖死。

输出 `voids.json`：
    {"voids": [{"no":1, "bbox":[...], "mm":[w,h], "pages":[1,2,3,4],
                "coverage":{1:1.0,...}, "layer":"柜体柜门",
                "area_ratio": 0.42, "lines":[...]}],
     "pages": {1: {"void": true, "void_no": 1, ...}, ...}}

`area_ratio` = 叉区面积 / 全图内容盒面积，供判定层参考「这个叉盖了多大一块」，
但**不据此自动判作废**——判不判由调用方按 standards 定。
"""
import os
import sys
import json
import math


def _seg_of(e):
    """取实体的直线段。LINE 一段，LWPOLYLINE 拆段。"""
    t = e.dxftype()
    if t == "LINE":
        s, p = e.dxf.start, e.dxf.end
        return [((float(s.x), float(s.y)), (float(p.x), float(p.y)))]
    if t == "LWPOLYLINE":
        pts = [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
        if len(pts) < 2:
            return []
        segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        if e.closed and len(pts) > 2:
            segs.append((pts[-1], pts[0]))
        return segs
    return []


def _len(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _mid(s):
    return ((s[0][0] + s[1][0]) / 2.0, (s[0][1] + s[1][1]) / 2.0)


def _ang(s):
    return math.atan2(s[1][1] - s[0][1], s[1][0] - s[0][0])


def _ang_diff(a, b):
    d = abs(a - b) % math.pi
    return min(d, math.pi - d)


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


def _is_diagonal_pair(s1, s2, tol_ratio=0.03):
    """两条线是否是同一矩形的两条对角线（即构成 X）。"""
    p = [s1[0], s1[1], s2[0], s2[1]]
    bb = _bbox(p)
    w, h = bb[2] - bb[0], bb[3] - bb[1]
    if w <= 0 or h <= 0:
        return None
    tol = max(w, h) * tol_ratio
    corners = [(bb[0], bb[1]), (bb[2], bb[1]), (bb[0], bb[3]), (bb[2], bb[3])]

    def near_corner(pt):
        return min(math.hypot(pt[0] - c[0], pt[1] - c[1]) for c in corners) <= tol

    if not all(near_corner(q) for q in p):
        return None
    # 每条线的两端必须落在**对角**的两个角上（不是同一条边）
    for s in (s1, s2):
        c1 = min(corners, key=lambda c: math.hypot(s[0][0] - c[0], s[0][1] - c[1]))
        c2 = min(corners, key=lambda c: math.hypot(s[1][0] - c[0], s[1][1] - c[1]))
        if abs(c1[0] - c2[0]) < tol or abs(c1[1] - c2[1]) < tol:
            return None      # 两端在同一行/列 = 边，不是对角线
    # 两条线必须交叉（一条是 ↗，一条是 ↘）
    if _ang(s1) * _ang(s2) > 0 and abs(abs(_ang(s1)) - abs(_ang(s2))) < 0.05:
        return None
    return bb


# 叉号只由这两类实体构成
_GEO_TYPES = ("LINE", "LWPOLYLINE")

# 复制策略的依赖在首次展开时探测，ezdxf 版本不带 copy_strategy 参数时保持 None
_FAST_EXPLODE = None          # None = 未探测；True = 走捷径；False = 退回原生 virtual_entities()
_VIRTUAL_REF = None
_BLANK = None                # 共用的零长线：代替无关实体，长度为 0，detect() 里直接跳过
_LEAN_COPY = None            # 只带几何的精简复制：不复制 xdata / appdata / 扩展字典 / 代理图形


class _GeometryOnlyCopy:
    """块展开的复制策略：只为 LINE / LWPOLYLINE / INSERT 做复制，其余实体换成一条零长线。

    1. `virtual_entities()` 会把块里每个实体（椭圆、圆弧、样条、标注…）deepcopy 一遍，
       而 detect() 拿到手就按类型丢掉。实测示例楼盘B展开 13 万个实体，线段只占 53%。
       零长线长度为 0，`detect()` 里直接被跳过，配对结果不变。
    2. 线段本身也只复制几何：真实图纸的实体大多挂着动态块的扩展数据
       （ACDB_BLOCKREPRESENTATION_DATA），连带 xdata / appdata 一起 deepcopy 要 ~60µs/个，
       而叉号检测只读起点、终点、图层。精简复制后 ~4µs/个。
    INSERT 仍走完整复制：嵌套块要交给 ezdxf 原生展开，不能少东西。
    """

    def copy(self, entity):
        kind = entity.dxftype()
        if kind == "INSERT":
            return entity.copy()
        if kind in _GEO_TYPES:
            return _LEAN_COPY.copy(entity)
        return _BLANK


_GEO_COPY = _GeometryOnlyCopy()


def _explode(ins):
    """展开块引用。优先走「只复制线段」的捷径，ezdxf 不支持时退回原生展开。"""
    global _FAST_EXPLODE, _VIRTUAL_REF, _BLANK, _LEAN_COPY
    if _FAST_EXPLODE is None:
        try:
            import inspect
            from ezdxf.entities import factory
            from ezdxf.entities.copy import CopySettings, CopyStrategy
            from ezdxf.explode import virtual_block_reference_entities

            if "copy_strategy" not in inspect.signature(virtual_block_reference_entities).parameters:
                raise AttributeError("virtual_block_reference_entities 没有 copy_strategy 参数")
        except (ImportError, AttributeError, TypeError, ValueError):
            # 老版本 / 精简安装：退回原生展开，只是慢一些。
            # 只接这几类「确实不支持」的异常，别的一律让它抛出来——静默降级等于悄悄漏检。
            _FAST_EXPLODE = False
        else:
            _VIRTUAL_REF = virtual_block_reference_entities
            _BLANK = factory.new("LINE", dxfattribs={"start": (0, 0, 0), "end": (0, 0, 0)})
            _LEAN_COPY = CopyStrategy(CopySettings(
                copy_extension_dict=False, copy_xdata=False, copy_appdata=False,
                copy_proxy_graphic=False, set_source_of_copy=False))
            _FAST_EXPLODE = True
    if _FAST_EXPLODE:
        return _VIRTUAL_REF(ins, copy_strategy=_GEO_COPY)
    return ins.virtual_entities()


def _iter_flat(entities, depth=0, budget=None):
    """把 INSERT 展平成虚拟实体（含嵌套块），其余实体原样产出。

    叉号常被做成「矩形+对角线」的符号块再非等比缩放插入，只看 modelspace 的
    LINE 会把整块漏掉（实测一次漏掉 11 张图框）。展平时保留原图层，供报告标注。
    """
    if budget is None:
        budget = [200000]
    for e in entities:
        budget[0] -= 1
        if budget[0] < 0:
            return
        if e.dxftype() == "INSERT" and depth < 6:
            try:
                for v in _explode(e):
                    if not v.dxf.hasattr("layer"):
                        try:
                            v.dxf.layer = e.dxf.layer
                        except Exception:
                            pass
                    yield from _iter_flat([v], depth + 1, budget)
                continue
            except Exception:
                pass
        yield e


_BAND = 1.2                   # 长度分带比：候选线段的长度最多比当前线段长 18%，跨不过两条带
_CELL_K = 1.18 * 0.08        # 中点重合容差的上界（长度比上限 × 8%），也是带内网格边长的系数


def _likely_x(s1, s2, tol_ratio=0.03):
    """_is_diagonal_pair 的快速预筛：只放行它可能接受的线对，配对结果不变。

    构成 X 的四个端点都贴着外接框的角（离角 ≤ tol），且每条线的两个端点一左一右、
    一上一下。中点重合的候选里绝大多数是十字、丁字、星形之类的线对（实测示例楼盘B
    29.5 万候选里叉不到 0.3%），先用这两条必要条件筛掉，省掉逐端点开方找最近角。
    细长框（tol 超过短边一半）时角与角分不开，不筛，交给原函数判。
    """
    a, b, c, d = s1[0], s1[1], s2[0], s2[1]
    x0, x1 = min(a[0], b[0], c[0], d[0]), max(a[0], b[0], c[0], d[0])
    y0, y1 = min(a[1], b[1], c[1], d[1]), max(a[1], b[1], c[1], d[1])
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return False                        # 原函数同样判否
    tol = max(w, h) * tol_ratio * (1 + 1e-9)    # 留一点余量：只许漏筛，不许误筛
    if tol * 2 >= min(w, h):
        return True
    for p in (a, b, c, d):
        if p[0] - x0 > tol and x1 - p[0] > tol:
            return False                    # 有端点落在左右边之间
        if p[1] - y0 > tol and y1 - p[1] > tol:
            return False                    # 有端点落在上下边之间
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    for s in (s1, s2):
        if (s[0][0] < cx) == (s[1][0] < cx) or (s[0][1] < cy) == (s[1][1] < cy):
            return False                    # 同一条线的两端在中线同侧 = 落在同一条边上
    return True


def _band_of(length):
    """长度落在第几条带：[..., _BAND^n, _BAND^(n+1), ...)。"""
    try:
        return int(math.floor(math.log(length) / math.log(_BAND)))
    except (OverflowError, ValueError):    # inf / 0：不会出现，兜底不崩
        return 0


def _pair(segs):
    """两两配对找 X。返回 [(bbox, layer, [s1, s2]), ...]，与「按长度排序后逐个向后扫」
    的结果逐条相同（同样取排序后序号最小的可配对线段）。

    原实现每条线段都要向后扫所有长度相差 ≤18% 的线段，等长线段一多就退化成 O(n²)：
    实测示例楼盘B 10 万条线段跑了 3.1 亿次比较、耗时 225s。叉号的两条线中点必须几乎重合
    （间距 < 均长 8%），所以按「长度分带 + 中点网格」建索引：先全部登记，再按原顺序
    （从短到长）逐条去查更长的相邻线段。候选线段长度 ∈ [l, 1.18l]，最多跨到下一条带，
    网格边长 ≥ 搜索半径，邻域 ±1 格足够（浮点边界的那条带用 ±2）。
    """
    order = sorted(range(len(segs)), key=lambda i: segs[i][1])    # 稳定排序，等长保持原顺序
    n = len(order)
    if n < 2:
        return []
    lens = [segs[i][1] for i in order]
    mids = [_mid(segs[i][0]) for i in order]
    bands = [_band_of(l) for l in lens]
    grids = {}                # 带 → {(格x, 格y): [(排序位, mx, my, 长度)]}
    found, used = [], set()
    isfinite = math.isfinite
    cells = {}                # 带 → 网格边长

    def _cell(band):
        if band not in cells:
            cells[band] = _CELL_K * (_BAND ** (band + 1))
        return cells[band]

    for k in range(n):                        # 全部登记进索引
        mx, my = mids[k]
        if isfinite(lens[k]) and isfinite(mx) and isfinite(my):
            c = _cell(bands[k])
            grids.setdefault(bands[k], {}).setdefault(
                (math.floor(mx / c), math.floor(my / c)), []).append((k, mx, my, lens[k]))

    # 处理顺序必须与原实现一致（从短到长）：线段被更短的线段配走后不再处理，
    # 顺序反了会多配出重复的叉
    for k in range(n):
        i, l1 = order[k], lens[k]
        if i in used:
            continue
        mx, my = mids[k]
        if not (isfinite(l1) and isfinite(mx) and isfinite(my)):
            continue                         # 坐标或长度为 inf/NaN，构不成有效的叉
        s1, _, lay1 = segs[i]
        a, hi, lo = bands[k], l1 * 1.18, l1 * 0.85
        best, best_bb, best_lay = None, None, ""
        for band, reach in ((a - 1, 2), (a, 1), (a + 1, 1)):
            grid = grids.get(band)
            if not grid:
                continue
            c = _cell(band)
            cx, cy = math.floor(mx / c), math.floor(my / c)
            for gx in range(cx - reach, cx + reach + 1):
                for gy in range(cy - reach, cy + reach + 1):
                    for k2, nx, ny, l2 in grid.get((gx, gy), ()):
                        if k2 <= k:
                            continue                     # 只看排序后排在后面的
                        if l2 > hi or l2 < lo:
                            continue                     # 原实现：超出长度窗口
                        thr = (l1 + l2) / 2 * 0.08
                        if abs(nx - mx) > thr or abs(ny - my) > thr:
                            continue                     # 单轴已超，开方必然也超
                        if _len((mx, my), (nx, ny)) > thr:
                            continue                     # 中点不重合（与原实现同一式子）
                        j = order[k2]
                        if not _likely_x(s1, segs[j][0]):
                            continue                     # 中点重合但四个端点贴不上四个角
                        bb = _is_diagonal_pair(s1, segs[j][0])
                        if bb and (best is None or k2 < best):
                            best, best_bb, best_lay = k2, bb, segs[j][2]
        if best is not None:
            found.append((best_bb, lay1 if lay1 == best_lay else "%s/%s" % (lay1, best_lay),
                          [s1, segs[order[best]][0]]))
            used.add(i)
            used.add(order[best])
    return found


def detect(msp):
    """找出图里所有「☒」。返回 [(bbox, layer, [s1, s2]), ...]。

    不设长度门槛、不设角度门槛——只看形状。配对见 `_pair()`。
    """
    segs = []
    for e in _iter_flat(msp):
        if e.dxftype() not in _GEO_TYPES:
            continue
        layer = e.dxf.layer
        for s in _seg_of(e):
            L = _len(*s)
            if L > 0:
                segs.append((s, L, layer))
    return _pair(segs)


def _overlap(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def _area(b):
    return abs((b[2] - b[0]) * (b[3] - b[1]))


def annotate(found, page_boxes):
    """叉号分级：看它**盖住了什么**，而不是看它多大。

    strong —— 覆盖某页 ≥50%，整页作废，不参与判定
    noise  —— 其余一律忽略（不在页框内，或覆盖不足半页）

    业务上只有「整页作废」，没有局部作废。这样「家具内」图层那批 400mm 见方的符号
    会被判 noise，不用设尺寸阈值。
    """
    total = 0.0
    if page_boxes:
        pts = []
        for b in page_boxes:
            pts += [(b[0], b[1]), (b[2], b[3])]
        total = _area(_bbox(pts))

    voids = []
    pages = {}
    for bb, layer, lines in found:
        cov = {}
        for pno, pbox in enumerate(page_boxes, 1):
            ov = _overlap(bb, pbox)
            if ov > 0:
                cov[pno] = round(ov / _area(pbox), 3) if _area(pbox) else 0
        if cov and max(cov.values()) >= 0.5:
            level = "strong"
        else:
            # 业务上只有「整页作废」，没有局部作废。覆盖不足半页的叉是图形里的斜线
            # （柜门对角线、板材标记），一律忽略，不要报成标记
            level = "noise"
        voids.append({
            "level": level,
            "bbox": [round(v, 1) for v in bb],
            "mm": [round(bb[2] - bb[0], 1), round(bb[3] - bb[1], 1)],
            "layer": layer,
            "pages": sorted(cov),
            "coverage": cov,
            "area_ratio": round(_area(bb) / total, 3) if total else None,
            "lines": [[[round(p[0], 1), round(p[1], 1)] for p in s] for s in lines],
        })
        for pno, r in cov.items():
            prev = pages.get(pno)
            if not prev or r > prev["coverage"]:
                pages[pno] = {"void": bool(r >= 0.5), "coverage": float(r),
                              "level": "strong" if r >= 0.5 else "weak",
                              "void_pages": sorted(cov)}

    # 有效的（strong/weak）排前面、大的在前；noise 另计不编号
    eff = [v for v in voids if v["level"] != "noise"]
    noise = [v for v in voids if v["level"] == "noise"]
    eff.sort(key=lambda v: (-(v["level"] == "strong"), -(v["mm"][0] * v["mm"][1])))
    for k, v in enumerate(eff, 1):
        v["no"] = k
    for v in noise:
        v["no"] = None
    return eff + noise, pages


def run(doc, dxf_path, outdir):
    """从已加载的 doc 检测叉号并写 voids.json；返回结果字典。

    run_all.py 复用同一份 doc；独立 CLI 由 main() 读 DXF 后调用。
    """
    outdir = os.path.abspath(outdir)
    pages_path = os.path.join(outdir, "img", "pages.json")
    page_boxes = []
    if os.path.isfile(pages_path):
        with open(pages_path, encoding="utf-8") as fh:
            page_boxes = [p["bbox"] for p in json.load(fh)["pages"]]

    found = detect(doc.modelspace())
    voids, pages = annotate(found, page_boxes)

    out = {"source": os.path.basename(dxf_path),
           "count": len(voids), "voids": voids, "pages": pages}
    with open(os.path.join(outdir, "voids.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)

    if not voids:
        print("未检出叉号（图中没有构成 X 的成对线段）")
        return out
    eff = [v for v in voids if v["level"] != "noise"]
    noise = [v for v in voids if v["level"] == "noise"]
    if eff:
        print("检出作废叉号 %d 处：" % len(eff))
        for v in eff:
            pg = v["pages"]
            where = ("覆盖第 %s 页" % "、".join(str(p) for p in pg)) if pg else "不在页框内"
            tag = "整页作废"
            ratio = v.get("area_ratio")
            print("  #%d [%s] %s  %.0f×%.0fmm  图层=%s  %s%s"
                  % (v["no"], tag, [round(x) for x in v["bbox"]],
                     v["mm"][0], v["mm"][1], v["layer"], where,
                     "  占全图 %.0f%%" % (ratio * 100) if ratio else ""))
    if noise:
        print("另有 %d 处 X 形线条未覆盖过半页（图形符号，已忽略）" % len(noise))
    whole = [p for p, d in sorted(pages.items()) if d["void"]]
    if whole:
        print("整页不参与判定：第 %s 页" % "、".join(str(p) for p in whole))
    return out


def main():
    if len(sys.argv) < 3:
        raise SystemExit("用法: python voids.py <drawing.dxf> <工作目录>")
    import ezdxf
    dxf_path, outdir = sys.argv[1], os.path.abspath(sys.argv[2])
    doc = ezdxf.readfile(dxf_path)
    run(doc, dxf_path, outdir)


if __name__ == "__main__":
    main()
