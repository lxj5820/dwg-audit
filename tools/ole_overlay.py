# -*- coding: utf-8 -*-
"""把 OLE 嵌入对象叠加到分页图纸上。

两种模式：

**默认（外置叠加，推荐）**——只算归属与位置，写 `ole_pages.json`，由 build_html 在
`.stage` 里用绝对定位的 `<img>` 叠上去。位图不进 SVG，好处有三：
  · 位图只存一份，不随 day/night/blue 三套配色各存一遍
  · 报告可以是**单文件**：SVG 用 data URI 内联，位图另存 IMG 表，互不嵌套
  · 绕开 Chromium 的限制——SVG 作为 `<img>` 载入时处于静态图像模式，
    内部任何 `<image href="data:...">` 都会被静默丢弃（实测 PNG/JPEG 都不行）

**--embed（旧行为）**——把 base64 位图塞进 SVG 内部。只有本地直接打开 SVG 文件时才用得上；
用于 HTML 报告会看不到图，别用。

坐标换算与 markup_issues.py 一致：
    vx = (x - x0) / (x1 - x0) * W
    vy = (y1 - y) / (y1 - y0) * H

用法：
    python ole_overlay.py <工作目录> [--embed] [--link] [--min-overlap 0.5]
"""
import os
import sys
import json
import base64
import re

WHITE_RECT = re.compile(r'<rect fill="#ffffff"[^>]*/>')
VIEWBOX = re.compile(r'viewBox="0 0 ([\d.]+) ([\d.]+)"')
OLE_LAYER = re.compile(r'<g id="ole-layer">.*?</g>', re.S)


def load_pages(outdir):
    p = os.path.join(outdir, "img", "pages.json")
    if not os.path.isfile(p):
        raise SystemExit("缺 img/pages.json，先跑 render_pages.py")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)["pages"]


def load_ole(outdir):
    p = os.path.join(outdir, "ole", "manifest.json")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return [f for f in json.load(fh)["frames"] if f.get("ok") and f.get("bbox")]


def norm(b):
    """统一成 (x0,y0,x1,y1) 且 x0<x1、y0<y1。

    两边的 y 顺序是相反的，必须归一化：
      pages.json  bbox = [x0, y_bottom, x1, y_top]   （如 -41590, -33190）
      OLE2FRAME   bbox = [x0, y_top,    x1, y_bottom]（如 -117265, -119316）
    """
    return [min(b[0], b[2]), min(b[1], b[3]),
            max(b[0], b[2]), max(b[1], b[3])]


def overlap_area(a, b):
    a, b = norm(a), norm(b)
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def area(b):
    b = norm(b)
    return (b[2] - b[0]) * (b[3] - b[1])


def assign(ole_frames, page_boxes, min_overlap=0.5):
    """把每个 OLE 分配到重叠面积最大的页；不足阈值则归「页外」。"""
    out = {i: [] for i in range(len(page_boxes))}
    outside = []
    for f in ole_frames:
        b = f["bbox"]
        best, best_ratio = None, 0.0
        for i, box in enumerate(page_boxes):
            ov = overlap_area(b, box)
            if ov <= 0:
                continue
            ratio = ov / area(b) if area(b) else 0
            if ratio > best_ratio:
                best, best_ratio = i, ratio
        if best is not None and best_ratio >= min_overlap:
            out[best].append((f, best_ratio))
        else:
            outside.append(f)
    return out, outside


def _thumb_bytes(png_path, max_px, jpeg, quality=86):
    """按显示尺寸压成缩略图。报告里位图最大只占半页宽，塞原图纯属浪费。

    返回 (mime, bytes)。max_px=0 表示不缩放、保持原格式。
    """
    with open(png_path, "rb") as fh:
        raw = fh.read()
    if not max_px:
        return "image/png", raw
    try:
        from PIL import Image
    except ImportError:
        return "image/png", raw
    import io as _io
    with Image.open(_io.BytesIO(raw)) as im:
        im.load()
        w, h = im.size
        if max(w, h) > max_px:
            k = max_px / float(max(w, h))
            im = im.resize((max(1, int(round(w * k))), max(1, int(round(h * k)))),
                           Image.LANCZOS)
        if not jpeg:
            buf = _io.BytesIO()
            im.save(buf, "PNG", optimize=True)
            return "image/png", buf.getvalue()
        buf = _io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
        return "image/jpeg", buf.getvalue()


def image_tag(f, box, vb_w, vb_h, outdir, use_link, max_px=1200, jpeg=True, cache=None):
    x0, y0, x1, y1 = box
    b = f["bbox"]
    bx0, bx1 = min(b[0], b[2]), max(b[0], b[2])
    by0, by1 = min(b[1], b[3]), max(b[1], b[3])

    vx = (bx0 - x0) / (x1 - x0) * vb_w
    vy = (y1 - by1) / (y1 - y0) * vb_h
    vw = (bx1 - bx0) / (x1 - x0) * vb_w
    vh = (by1 - by0) / (y1 - y0) * vb_h

    if use_link:
        href = "../ole/%s" % f["png"]
    else:
        cache = cache if cache is not None else {}
        key = (f["png"], max_px, jpeg)
        if key not in cache:
            mime, data = _thumb_bytes(os.path.join(outdir, "ole", f["png"]),
                                      max_px, jpeg)
            cache[key] = "data:%s;base64,%s" % (
                mime, base64.b64encode(data).decode("ascii"))
        href = cache[key]

    title = "OLE 嵌入对象 #%d（%s，%.0f×%.0f mm）" % (
        f["no"], f.get("kind") or "?", f["mm"][0] if f.get("mm") else 0,
        f["mm"][1] if f.get("mm") else 0)
    return ('<image x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
            'preserveAspectRatio="none" href="%s"><title>%s</title></image>'
            % (vx, vy, vw, vh, href, title))


def rect_pct(f, box):
    """OLE 的页面内相对位置，百分比（0–100）。供 HTML 绝对定位直接使用。"""
    x0, y0, x1, y1 = box
    b = norm(f["bbox"])
    bx0, by0, bx1, by1 = b
    return {
        "left": round((bx0 - x0) / (x1 - x0) * 100, 3),
        "top": round((y1 - by1) / (y1 - y0) * 100, 3),
        "width": round((bx1 - bx0) / (x1 - x0) * 100, 3),
        "height": round((by1 - by0) / (y1 - y0) * 100, 3),
    }


def clear_layer(svg_path):
    """摘掉历史上嵌入的 OLE 图层（切到外置模式时必须清干净）。"""
    if not os.path.isfile(svg_path):
        return
    with open(svg_path, encoding="utf-8") as fh:
        svg = fh.read()
    new = OLE_LAYER.sub("", svg)
    if new != svg:
        with open(svg_path, "w", encoding="utf-8") as fh:
            fh.write(new)


def patch_svg(svg_path, tags):
    if not tags:
        return 0
    with open(svg_path, encoding="utf-8") as fh:
        svg = fh.read()
    m = VIEWBOX.search(svg[:800])
    if not m:
        return 0
    vb_w, vb_h = float(m.group(1)), float(m.group(2))

    # 幂等：先摘掉上一轮插入的图层，重复执行不会叠加
    svg = re.sub(r'<g id="ole-layer">.*?</g>', "", svg, flags=re.S)

    marker = "</defs>"
    pos = svg.find(marker)
    if pos < 0:
        return 0
    # 插在白色背景 rect 之后、实体 g 之前：先贴图后画线，避免遮住标注
    tail = svg[pos + len(marker):]
    rm = WHITE_RECT.search(tail)
    insert_at = pos + len(marker) + (rm.end() if rm else 0)

    payload = '<g id="ole-layer">%s</g>' % "".join(tags)
    svg = svg[:insert_at] + payload + svg[insert_at:]
    with open(svg_path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return 1


def main():
    args = list(sys.argv[1:])
    embed = "--embed" in args
    if embed:
        args.remove("--embed")
    use_link = "--link" in args
    if use_link:
        args.remove("--link")
    min_overlap = 0.5
    if "--min-overlap" in args:
        i = args.index("--min-overlap")
        min_overlap = float(args[i + 1])
        del args[i:i + 2]
    # 缩略图：报告只要看个大概，没必要把原图塞进 SVG。0 = 保持原图
    max_px = 1200
    if "--thumb-px" in args:
        i = args.index("--thumb-px")
        max_px = int(args[i + 1])
        del args[i:i + 2]
    jpeg = "--thumb-png" not in args
    if "--thumb-png" in args:
        args.remove("--thumb-png")
    if not args:
        raise SystemExit(__doc__)
    outdir = os.path.abspath(args[0])

    pages = load_pages(outdir)
    frames = load_ole(outdir)
    if not frames:
        print("无 OLE 可回贴（ole/manifest.json 为空或全部失败）")
        return

    boxes = [p["bbox"] for p in pages]
    assigned, outside = assign(frames, boxes, min_overlap)

    total = 0
    report = []
    uri_cache = {}
    VARIANTS = ("", "_night", "_blue", "_line")
    for i, pg in enumerate(pages):
        items = assigned.get(i, [])
        svg_name = pg.get("file") or ("page%d.svg" % (i + 1))
        svg_path = os.path.join(outdir, "img", svg_name)
        if not os.path.isfile(svg_path):
            continue
        # 切到外置模式时，先把历史版本嵌进 SVG 的图层清干净
        if not embed:
            for suf in VARIANTS:
                clear_layer(svg_path[:-4] + suf + ".svg")
        if not items:
            continue

        entry = {
            "page": i + 1, "title": pg.get("title") or "",
            "ole": [{"no": f["no"], "png": f["png"], "mm": f.get("mm"),
                     "coverage": round(ratio, 3), "err_pct": f.get("ratio_err_pct"),
                     "rect": rect_pct(f, pg["bbox"])} for f, ratio in items],
        }
        report.append(entry)

        if embed:
            with open(svg_path, encoding="utf-8") as fh:
                head = fh.read(800)
            vm = VIEWBOX.search(head)
            if not vm:
                continue
            vb_w, vb_h = float(vm.group(1)), float(vm.group(2))
            tags = [image_tag(f, pg["bbox"], vb_w, vb_h, outdir, use_link,
                              max_px=max_px, jpeg=jpeg, cache=uri_cache)
                    for f, _ in items]
            if patch_svg(svg_path, tags):
                total += len(tags)
                for suf in VARIANTS[1:]:
                    alt = svg_path[:-4] + suf + ".svg"
                    if os.path.isfile(alt):
                        patch_svg(alt, tags)
                print("第%d页 %s：内嵌 %d 个 OLE"
                      % (i + 1, pg.get("title") or "", len(items)))
        else:
            total += len(items)
            print("第%d页 %s：外置叠加 %d 个 OLE"
                  % (i + 1, pg.get("title") or "", len(items)))

    print("\n%s %d 处；页外 OLE %d 个（属原图区/图外，不进页面）"
          % ("内嵌" if embed else "外置叠加", total, len(outside)))
    for f in outside:
        print("  #%d %s bbox=%s" % (f["no"], f["handle"],
                                    [round(v) for v in f["bbox"]]))

    with open(os.path.join(outdir, "ole_pages.json"), "w", encoding="utf-8") as fh:
        json.dump({"pages": report,
                   "outside": [{"no": f["no"], "handle": f["handle"], "png": f["png"],
                                "mm": f.get("mm"), "bbox": f["bbox"]} for f in outside]},
                  fh, ensure_ascii=False, indent=1)
    print("→ %s" % os.path.join(outdir, "ole_pages.json"))


if __name__ == "__main__":
    main()
