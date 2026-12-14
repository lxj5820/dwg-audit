# -*- coding: utf-8 -*-
"""图纸配色主题：定义 4 套观感 + 颜色变换工具。

物理文件只有 3 套（night / blue / day），第 4 套「白底线稿」由 day 经 CSS 灰度滤镜实时合成，
不额外占用体积。

    night  暗夜彩   近黑底 + 原图彩色（暗色线自动提亮）—— 默认
    blue   蓝图     深蓝底 + 淡蓝线，工程图经典观感
    day    白底彩   白底 + 原图彩色
    mono   白底线稿 白底 + 灰度（打印校对）
"""
import re
import colorsys

# key -> (按钮文案, 画布底色, 是否需要灰度滤镜)
THEMES = [
    ("night", "暗夜彩", "#0b0e13", False),
    ("blue", "蓝图", "#0d2b45", False),
    ("day", "白底彩", "#ffffff", False),
    ("mono", "白底线稿", "#ffffff", True),
]
DEFAULT_THEME = "night"

BP_BG = "#0d2b45"       # 蓝图底色
BP_INK = "#bcd9f2"      # 蓝图线条


def _to_rgb(hx):
    h = hx.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _to_hex(r, g, b):
    f = lambda v: max(0, min(255, round(v * 255)))
    return "#%02x%02x%02x" % (f(r), f(g), f(b))


def lift_for_dark(hx, min_v=0.68, gray_floor=0.78):
    """在深色底上提亮颜色：保持色相与饱和度，抬明度；近灰的暗线单独抬到可读灰。"""
    try:
        r, g, b = _to_rgb(hx)
    except Exception:
        return hx
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.06:                       # 灰阶线条：#656565 之类
        if v < gray_floor:
            v = gray_floor
    elif v < min_v:                    # 彩色线条：抬明度、不动色相
        v = min(1.0, min_v + (1 - min_v) * 0.35)
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return _to_hex(r, g, b)


def deepen_for_light(hx, max_v=0.60, gray_v=0.42):
    """在白底上压暗颜色。CAD 的青色(4)/黄色(2)线条在纯白底上几乎不可见，必须降明度。"""
    try:
        r, g, b = _to_rgb(hx)
    except Exception:
        return hx
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.20:                       # 灰阶：过亮的压到中深灰
        if v > 0.60:
            v = gray_v
    elif v > max_v:                    # 彩色：保色相，降到可打印的明度
        v = max_v
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return _to_hex(r, g, b)


COLOR_RE = re.compile(r"(stroke|fill):\s*(#[0-9a-fA-F]{3,6})")
WIDTH_RE = re.compile(r"stroke-width:\s*([\d.]+)")
RULE_RE = re.compile(r"\.(C[0-9A-Fa-f]+)\s*\{(.*?)\}", re.S)

# 各主题的屏幕线宽（CSS px）。ezdxf 的 viewBox 宽约 100 万单位，原始 stroke-width
# 换算到 1720px 画布上只有 0.09px —— 全部是亚像素线，抗锯齿后发灰看不清。
# 用 non-scaling-stroke 锁成固定 px，缩放时线宽不再变形。
STROKE_PX = {"night": 1.0, "blue": 1.0, "day": 1.15}


def normalize_stroke(svg, px=1.0):
    def rep(m):
        body = m.group(2)
        if "stroke: none" in body or "stroke-width:" not in body:
            return m.group(0)          # 纯填充类，不动
        body = WIDTH_RE.sub(f"stroke-width: {px}px", body)
        if "vector-effect" not in body:
            body = body.rstrip() + " vector-effect: non-scaling-stroke;"
        return f".{m.group(1)} {{{body}}}"
    return RULE_RE.sub(rep, svg)


def restyle(svg, mode, bg_from):
    """按主题改写 SVG 内的颜色声明（背景 rect 用的是属性写法，不受影响）。"""
    if mode == "night":
        svg = COLOR_RE.sub(lambda m: f"{m.group(1)}: {lift_for_dark(m.group(2))}", svg)
    elif mode == "day":
        svg = COLOR_RE.sub(lambda m: f"{m.group(1)}: {deepen_for_light(m.group(2))}", svg)
    elif mode == "blue":
        svg = svg.replace(f'fill="{bg_from}"', f'fill="{BP_BG}"')
        svg = COLOR_RE.sub(lambda m: f"{m.group(1)}: {BP_INK}", svg)
    return normalize_stroke(svg, STROKE_PX.get(mode, 1.0))


def fix_size(svg, target_w=1720):
    """ezdxf 输出的 width/height 是 mm 单位，会撑爆浏览器画布，按 viewBox 比例重写为 px。"""
    m = re.search(r'viewBox="([-\d.]+) ([-\d.]+) ([\d.]+) ([\d.]+)"', svg)
    if not m:
        return svg
    vw, vh = float(m.group(3)), float(m.group(4))
    th = round(target_w * vh / max(vw, 1))
    return re.sub(r'(<svg[^>]*?)width="[^"]*"\s+height="[^"]*"',
                  lambda mm: f'{mm.group(1)}width="{target_w}" height="{th}"', svg, count=1)
