# -*- coding: utf-8 -*-
"""文字实际渲染字形范围（与 render_pages.py 最终 SVG 共用同一字体与文本引擎）。

audit.py 采集 facts 时用这里的字形外框作为 texts[].bbox 与 mt_lines[].bbox：
不是按字符数估算、也不是固定倍数，而是让 ezdxf 绘图文本引擎按最终 SVG 的
字体策略、字形轮廓与实体变换实际排出 glyph paths，再取世界坐标外框。
"""
import os
import re

import ezdxf
from ezdxf.addons.drawing.pipeline import prepare_string_for_rendering
from ezdxf.addons.drawing.text import simplified_text_chunks
from ezdxf.math import BoundingBox2d

# 字体解析统一放在 text_fonts.py：与实际页面 SVG 使用同一套原始字体 / SHX bigfont / 渲染引擎
from text_fonts import FONT_MAP, pick_font, face_for_style, renderer as _shared_renderer  # noqa: F401


def _font_face(doc, style_name):
    return face_for_style(doc, style_name or "Standard")


def _bbox_of_points(pts):
    bb = BoundingBox2d(pts)
    return [round(float(bb.extmin.x), 2), round(float(bb.extmin.y), 2),
            round(float(bb.extmax.x), 2), round(float(bb.extmax.y), 2)]


def render_glyph_layout(doc, world_entity):
    """返回 (bbox, lines)。

    world_entity 必须是已应用父级块变换（或模型空间原位）的 TEXT/MTEXT/ATTRIB 副本。
    bbox 为该实体全部可见字形轮廓路径的世界坐标轴对齐外框；
    lines 为按最终排版拆出的每一行：[{"t": 行文本, "bbox": [x0,y0,x1,y1]}]。
    字体/字形与 render_pages.py 的 Frontend + UnifiedTextRenderer 一致。
    """
    if world_entity is None:
        return None, []
    kind = world_entity.dxftype()
    if kind not in ("TEXT", "MTEXT", "ATTRIB"):
        # ATTDEF 等不直接对应最终可见文本，交给调用方回退
        return None, []
    face = _font_face(doc, world_entity.dxf.get("style", "Standard"))
    engine = _shared_renderer()
    all_pts = []
    lines = []
    try:
        chunks = simplified_text_chunks(world_entity, engine, font_face=face)
        for line, transform, cap_height in chunks:
            rendered = prepare_string_for_rendering(line, kind)
            glyph_paths = engine.get_text_glyph_paths(rendered, face, cap_height)
            line_pts = []
            for path in glyph_paths:
                path.transform_inplace(transform)
                ext = path.extents()
                if ext:
                    line_pts.extend(ext)
            if not line_pts:
                continue
            lb = _bbox_of_points(line_pts)
            lines.append({"t": re.sub(r"\s+", " ", line).strip(), "bbox": lb})
            all_pts.extend(line_pts)
    except Exception:
        return None, []
    if not all_pts:
        return None, []
    return _bbox_of_points(all_pts), lines
