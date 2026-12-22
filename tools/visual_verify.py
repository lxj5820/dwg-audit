# -*- coding: utf-8 -*-
"""视觉复核辅助工具：自动筛选存疑页并导出高清 PNG（整页 + 信息栏局部裁图），供多模态模型二次核验。

用法:
    # 自动检测存疑页（信息栏配对为 0、视图缺失或「有门」靠从严兜底、未定性联系方式等）并导出 PNG
    python tools/visual_verify.py <工作目录> --auto

    # 手工指定页号（1 起）与裁剪模式
    python tools/visual_verify.py <工作目录> --pages 3 --crop full,title_block --dpi 200

输出:
    <工作目录>/visual/page<N>_full.png
    <工作目录>/visual/page<N>_titleblock.png
    <工作目录>/visual/visual_checks.json   （含图片路径、触发原因、建议核验问题）
"""
import json
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

import ezdxf
from ezdxf.addons.drawing import RenderContext, Frontend
from ezdxf.addons.drawing.config import Configuration, BackgroundPolicy, ColorPolicy


def _require_matplotlib():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        return plt, MatplotlibBackend
    except ImportError:
        check_script = os.path.join(SKILL_ROOT, "tools", "check_env.py")
        raise SystemExit(
            "缺少可选依赖 matplotlib，视觉复核导出 PNG 需要安装它。\n"
            "请任选其一安装后重试：\n"
            '  1) 一键安装：python "%s" --install --with-visual\n'
            "  2) 手动安装：pip install matplotlib" % check_script
        )


def _load_json(path, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _find_dxf(outdir):
    fs = _load_json(os.path.join(outdir, "facts_summary.json"), {})
    dxf_name = fs.get("dxf")
    if dxf_name:
        cand = os.path.join(outdir, dxf_name)
        if os.path.isfile(cand):
            return cand
    for f in sorted(os.listdir(outdir)):
        if f.lower().endswith(".dxf"):
            return os.path.join(outdir, f)
    return None


def _get_page_bboxes(outdir):
    """返回 {page_no(int): [x0, y0, x1, y1]}。"""
    pdata = _load_json(os.path.join(outdir, "img", "pages.json"), {})
    pages = pdata.get("pages", pdata) if isinstance(pdata, dict) else pdata
    out = {}
    if isinstance(pages, list):
        for i, p in enumerate(pages, 1):
            if not isinstance(p, dict):
                continue
            idx = int(p.get("idx") or p.get("page") or i)
            bb = p.get("bbox")
            if isinstance(bb, list) and len(bb) == 4:
                out[idx] = [float(v) for v in bb]
    return out


def _detect_suspect_pages(outdir, page_bboxes):
    """根据 facts_summary / cabinets / pages_analysis / voids 自动筛选需要视觉复核的非作废、非豁免页。"""
    fs = _load_json(os.path.join(outdir, "facts_summary.json"), {})
    cabs = _load_json(os.path.join(outdir, "cabinets.json"), {}).get("cabinets", [])
    pa_pages = _load_json(os.path.join(outdir, "pages_analysis.json"), [])
    voids_p = _load_json(os.path.join(outdir, "voids.json"), {}).get("pages", {})

    void_set = {int(k) for k, v in voids_p.items()
                if isinstance(v, dict) and v.get("void") is True and str(k).isdigit()}
    # v2.4.1：跳过 kind == "cover" / judgeable == false 的非柜体/汇总表/花色表豁免页
    exempt_pages = set()
    for cab in cabs:
        if not isinstance(cab, dict):
            continue
        if cab.get("kind") == "cover" or cab.get("judgeable") is False:
            for x in (cab.get("pages") or []):
                if isinstance(x, int) or str(x).isdigit():
                    exempt_pages.add(int(x))
    if isinstance(pa_pages, list):
        for pitem in pa_pages:
            if isinstance(pitem, dict) and pitem.get("cabinet_kind") == "cover":
                idx = pitem.get("idx")
                if isinstance(idx, int) or str(idx).isdigit():
                    exempt_pages.add(int(idx))

    review_pages = [
        p for p in sorted(page_bboxes.keys())
        if p not in void_set and p not in exempt_pages
    ]

    reasons = {p: [] for p in review_pages}
    crops = {p: {"full"} for p in review_pages}

    # 1. 信息栏配对缺失 / 订单号缺失 / 材料颜色缺失 / 五金缺失
    tb_by_page = fs.get("title_block_by_page") or {}
    order_bad = set(int(x) for x in (fs.get("order_no") or {}).get("bad_pages") or [] if str(x).isdigit())
    order_ok = bool((fs.get("order_no") or {}).get("ok"))
    mat_found = bool(((fs.get("key_info") or {}).get("柜体材料颜色") or {}).get("found"))
    hw_found = bool(((fs.get("key_info") or {}).get("五金") or {}).get("found"))

    for p in review_pages:
        if not tb_by_page.get(str(p)):
            reasons[p].append("信息栏字段配对为空，需视觉核对图框内是否实际填写了订单编号、材料颜色与五金")
            crops[p].add("title_block")
        elif p in order_bad or not order_ok:
            reasons[p].append("订单编号异常或缺失，需视觉核对图框信息栏")
            crops[p].add("title_block")
        if not mat_found:
            reasons[p].append("未抽取到柜体材料颜色，需视觉核对设计信息栏")
            crops[p].add("title_block")
        if not hw_found:
            reasons[p].append("未抽取到五金项，需视觉核对信息栏五金区域")
            crops[p].add("title_block")

    # 2. 视图完整性缺失，或「有门」判定靠从严兜底（柜名无门类证据）
    for cab in cabs:
        if not isinstance(cab, dict):
            continue
        if cab.get("kind") == "cover" or cab.get("judgeable") is False:
            continue
        c_pages = [int(x) for x in (cab.get("pages") or []) if int(x) in reasons]
        if not c_pages:
            continue
        missing = cab.get("missing") or []
        if missing:
            for p in c_pages:
                reasons[p].append(f"柜体「{cab.get('name', '')}」机检缺视图（{'/'.join(missing)}），需视觉确认")
        if cab.get("door_assumed"):
            for p in c_pages:
                reasons[p].append(
                    f"柜体「{cab.get('name', '')}」未找到门类图名，已按「有柜门」从严要求结构图+剖面图，"
                    f"需视觉确认是否真的带门")

    # 3. 无法判定栏位的联系方式
    for hit in (fs.get("contacts") or {}).get("in_frame") or []:
        if isinstance(hit, dict) and not hit.get("allowed"):
            p = int(hit.get("page") or 0)
            if p in reasons:
                reasons[p].append(f"图框内检出联系方式「{hit.get('value', '')}」（栏位={hit.get('field', '?')}），需视觉确认归属")
                crops[p].add("title_block")

    return {p: {"reasons": rs, "crops": sorted(crops[p])} for p, rs in reasons.items() if rs}


def _invert_light_color(color, lum_threshold=0.85, dark_hex="#1a1a1a"):
    """白底 PNG 渲染反色：拦截 TrueColor 纯白或近白色（相对亮度 > 0.85），转为深色保证可读。"""
    if not isinstance(color, str) or not color.startswith("#"):
        return color
    h = color[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) not in (6, 8):
        return color
    try:
        r = int(h[0:2], 16) / 255.0
        g = int(h[2:4], 16) / 255.0
        b = int(h[4:6], 16) / 255.0
    except ValueError:
        return color
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum > lum_threshold:
        alpha = h[6:8] if len(h) == 8 else ""
        return dark_hex + alpha
    return color


def _make_high_contrast_backend(base_cls, doc):
    """构造白底反色版 MatplotlibBackend：关闭 adjust_figure 并对近白实体/文字自动反色。"""
    entitydb = getattr(doc, "entitydb", None)

    class _HighContrastMatplotlibBackend(base_cls):
        def __init__(self, ax):
            super().__init__(ax, adjust_figure=False)

        @staticmethod
        def _fix_props(properties):
            new_color = _invert_light_color(getattr(properties, "color", ""))
            if new_color != getattr(properties, "color", ""):
                return properties._replace(color=new_color)
            return properties

        @staticmethod
        def _is_wipeout(properties):
            if entitydb is None:
                return False
            handle = getattr(properties, "handle", "")
            if not handle:
                return False
            try:
                ent = entitydb.get(handle)
                return ent is not None and ent.dxftype() == "WIPEOUT"
            except Exception:
                return False

        def draw_point(self, pos, properties):
            return super().draw_point(pos, self._fix_props(properties))

        def draw_line(self, start, end, properties):
            return super().draw_line(start, end, self._fix_props(properties))

        def draw_solid_lines(self, lines, properties):
            return super().draw_solid_lines(lines, self._fix_props(properties))

        def draw_path(self, path, properties):
            return super().draw_path(path, self._fix_props(properties))

        def draw_filled_paths(self, paths, properties):
            return super().draw_filled_paths(paths, self._fix_props(properties))

        def draw_filled_polygon(self, points, properties):
            if self._is_wipeout(properties):
                return super().draw_filled_polygon(points, properties)
            return super().draw_filled_polygon(points, self._fix_props(properties))

    return _HighContrastMatplotlibBackend


def _render_bbox_png(doc, bbox, out_png, dpi=200):
    """使用 ezdxf + matplotlib 将指定 DXF 世界坐标 bbox 精确裁切并渲染为高对比度白底 PNG。"""
    plt, MatplotlibBackend = _require_matplotlib()

    x0, y0, x1, y1 = bbox
    w = max(x1 - x0, 1.0)
    h = max(y1 - y0, 1.0)
    pad_x = w * 0.02
    pad_y = h * 0.02

    xlim = (x0 - pad_x, x1 + pad_x)
    ylim = (y0 - pad_y, y1 + pad_y)
    pw = max(xlim[1] - xlim[0], 1.0)
    ph = max(ylim[1] - ylim[0], 1.0)

    # 按含 padding 的准确宽高比计算画布尺寸（英寸），避免触发 Ignoring fixed y limits 导致跨页串图
    aspect = pw / ph
    max_in = 12.0
    if aspect >= 1.0:
        fig_w, fig_h = max_in, max(1.5, max_in / aspect)
    else:
        fig_h, fig_w = max_in, max(1.5, max_in * aspect)

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi, facecolor="#ffffff")
    ax = fig.add_axes([0, 0, 1, 1], facecolor="#ffffff")
    ctx = RenderContext(doc)
    cfg = Configuration(
        background_policy=BackgroundPolicy.WHITE,
        color_policy=ColorPolicy.COLOR,
    )
    backend_cls = _make_high_contrast_backend(MatplotlibBackend, doc)
    backend = backend_cls(ax)
    Frontend(ctx, backend, config=cfg).draw_layout(doc.modelspace(), finalize=True)
    ax.set_autoscale_on(False)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlim(*xlim)
    ax.set_ylim(*ylim)
    ax.axis("off")

    os.makedirs(os.path.dirname(out_png), exist_ok=True)
    fig.savefig(out_png, dpi=dpi, facecolor="#ffffff")
    plt.close(fig)


def _crop_bbox(bbox, mode):
    """将页面 bbox 按预设区域裁剪：full / title_block（泛微图框右侧竖排信息栏）。"""
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    if mode == "full":
        return bbox
    if mode == "title_block":
        # v2.4.1：图框只审核右侧信息栏（右 25%、全高，含右侧 7 项固定栏与右侧设计信息正文）
        return [x0 + w * 0.75, y0, x1, y1]
    # 支持自定义归一化坐标 "u0,v0,u1,v1" (0..1)
    parts = [float(p) for p in mode.split(",")]
    if len(parts) == 4:
        u0, v0, u1, v1 = parts
        return [x0 + w * u0, y0 + h * v0, x0 + w * u1, y0 + h * v1]
    return bbox


def run(doc, outdir, auto=True, pages=None, crop_modes=None, dpi=200):
    """可复用入口：允许上层传入已加载的 ezdxf doc 对象，避免重复 readfile。"""
    outdir = os.path.abspath(outdir)
    dxf_path = _find_dxf(outdir)
    if doc is None and not dxf_path:
        raise SystemExit(f"工作目录中未找到 DXF：{outdir}")
    page_bboxes = _get_page_bboxes(outdir)
    if not page_bboxes:
        raise SystemExit(f"未找到有效分页数据：{os.path.join(outdir, 'img', 'pages.json')}")

    if auto or not pages:
        plan = _detect_suspect_pages(outdir, page_bboxes)
    else:
        modes = crop_modes or ["full"]
        plan = {p: {"reasons": ["手工指定视觉复核"], "crops": modes}
                for p in pages if p in page_bboxes}

    vis_dir = os.path.join(outdir, "visual")
    os.makedirs(vis_dir, exist_ok=True)
    checks_path = os.path.join(vis_dir, "visual_checks.json")
    dxf_name = os.path.basename(dxf_path) if dxf_path else ""

    if not plan:
        result = {"dxf": dxf_name, "items": [], "note": "未发现需要视觉复核的存疑页"}
        with open(checks_path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print("无需视觉复核：未检出存疑页。")
        return result

    _require_matplotlib()
    if doc is None:
        doc = ezdxf.readfile(dxf_path)
    if __package__:
        from .paginate import prepare_blank_dimensions
    else:
        from paginate import prepare_blank_dimensions
    prepare_blank_dimensions(doc)
    items = []
    for pno, info in sorted(plan.items()):
        bb = page_bboxes[pno]
        images = []
        for mode in info["crops"]:
            tag = "titleblock" if mode == "title_block" else mode.replace(",", "_")
            png_name = f"page{pno}_{tag}.png"
            png_path = os.path.join(vis_dir, png_name)
            _render_bbox_png(doc, _crop_bbox(bb, mode), png_path, dpi=dpi)
            images.append({"mode": mode, "path": png_path, "size_kb": round(os.path.getsize(png_path) / 1024, 1)})
            print(f"  导出第 {pno} 页 ({mode}) → {png_path} ({images[-1]['size_kb']} KB)")
        items.append({
            "page": pno,
            "reasons": info["reasons"],
            "images": images,
        })

    result = {
        "dxf": dxf_name,
        "dpi": dpi,
        "count": len(items),
        "items": items,
    }
    with open(checks_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print(f"视觉复核清单已写入：{checks_path}（共 {len(items)} 页）")
    return result


def main():
    args = list(sys.argv[1:])
    if not args:
        raise SystemExit(__doc__)
    outdir = os.path.abspath(args.pop(0))
    auto = False
    pages_arg = None
    crop_modes = ["full"]
    dpi = 200

    i = 0
    while i < len(args):
        if args[i] == "--auto":
            auto = True
            i += 1
        elif args[i] == "--pages" and i + 1 < len(args):
            pages_arg = [int(x) for x in args[i + 1].split(",") if x.strip().isdigit()]
            i += 2
        elif args[i] == "--crop" and i + 1 < len(args):
            crop_modes = [x.strip() for x in args[i + 1].split(",") if x.strip()]
            i += 2
        elif args[i] == "--dpi" and i + 1 < len(args):
            dpi = int(args[i + 1])
            i += 2
        else:
            i += 1

    run(None, outdir, auto=auto or not pages_arg, pages=pages_arg, crop_modes=crop_modes, dpi=dpi)


if __name__ == "__main__":
    main()
