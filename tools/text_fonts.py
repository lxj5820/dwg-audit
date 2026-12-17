# -*- coding: utf-8 -*-
"""图纸字体解析与渲染：尽量按 DXF 文字样式声明的原始字体出图。

- 字体文件按声明使用：TTF/TTC 直接用系统或字体目录中的原文件；SHX 用真实
  笔画字形（不是换成黑体）。
- 同时声明 font + bigfont（如 tssdeng.shx + hztxt.shx / gbcbig.shx）时，
  按 CAD 的双字节规则把中文交给 bigfont，其余字符交给主字体。ezdxf 目前
  不解析 bigfont，本模块补上只读解析（二进制格式见 AutoCAD-86 bigfont 1.0）。
- 字体目录来源：DWG_AUDIT_FONT_DIRS 环境变量、图纸所在目录及其 fonts/Fonts
  子目录、ezdxf support_dirs、本机已安装 CAD（AutoCAD/BricsCAD 等）的
  Fonts 目录（Windows 注册表 + 常见安装目录）。
- 声明字体确实不存在时才回退到黑体，并在返回的 info / warnings 中记录，
  不再静默替换。

render_pages.py（页面 SVG）与 text_metrics.py（标注框）共用这里的字体解析
与文本引擎，保证“看到的字”和“框住的字”是同一套字体度量。
"""
import glob
import hashlib
import os
import struct
import threading

import ezdxf
from ezdxf.addons.drawing.pipeline import RenderContext
from ezdxf.addons.drawing.unified_text_renderer import UnifiedTextRenderer
from ezdxf.fonts import fonts, shapefile
from ezdxf.math import Matrix44
from ezdxf.npshapes import NumpyPath2d

# 常见中文 TTF 别名（只做名称归一，不改变实际字体家族）
FONT_MAP = {
    "simsun": "simsun.ttc", "宋体": "simsun.ttc", "simsun.ttc": "simsun.ttc",
    "nsimsun": "simsun.ttc", "新宋体": "simsun.ttc",
    "simfang.ttf": "simfang.ttf", "simfang": "simfang.ttf",
    "仿宋": "simfang.ttf", "仿宋_gb2312": "simfang.ttf", "fangsong_gb2312": "simfang.ttf",
    "changfangsong": "simfang.ttf", "长仿宋体": "simfang.ttf",
    "simhei.ttf": "simhei.ttf", "黑体": "simhei.ttf",
    "microsoft yahei": "msyh.ttc", "微软雅黑": "msyh.ttc", "msyh": "msyh.ttc",
    "simkai.ttf": "simkai.ttf", "simkai": "simkai.ttf", "楷体": "simkai.ttf",
    "kaiti_gb2312": "simkai.ttf", "楷体_gb2312": "simkai.ttf", "kaiti": "simkai.ttf",
}
FALLBACK_TTF = "simhei.ttf"

_LOCK = threading.RLock()
_DIRS_SCANNED = set()
_DIR_INDEX_CACHE = {}
_SHAPE_CACHE = {}
_MIX_REGISTRY = {}
_MIX_BY_KEY = {}
_FACE_CACHE = {}
_RENDERER = None
_DISCOVERED_SHX_DIRS = None
_SYSTEM_FONT_DIRS = None


def pick_font(font):
    """兼容旧调用：只做声明字体的名称归一（找不到原字体的回退由 resolve_style 负责）。"""
    f = (font or "").strip()
    key = f.lower()
    if key in FONT_MAP:
        return FONT_MAP[key]
    if not key or f.lower().endswith(".shx"):
        return FALLBACK_TTF
    return f


# ---------------------------------------------------------------------------
# 字体目录发现
# ---------------------------------------------------------------------------
def _split_env_dirs():
    raw = os.environ.get("DWG_AUDIT_FONT_DIRS", "")
    out = []
    for part in raw.replace(";", os.pathsep).split(os.pathsep):
        part = part.strip().strip('"').strip("'")
        if part:
            out.append(part)
    return out


def _windows_registry_font_dirs():
    """从注册表读取已安装 AutoCAD 的 Fonts 目录（只读，失败不影响运行）。"""
    dirs = []
    try:
        import winreg
    except Exception:
        return dirs
    roots = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\Autodesk\AutoCAD",
                    r"SOFTWARE\WOW6432Node\Autodesk\AutoCAD",
                    r"SOFTWARE\Bricsys\BricsCAD"):
            roots.append((hive, sub))

    def walk(hive, path, depth):
        if depth > 4:
            return
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            return
        names = []
        try:
            i = 0
            while True:
                try:
                    name, value, _typ = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                if name.lower() in ("acadlocation", "location", "installfolder") and isinstance(value, str):
                    for cand in (os.path.join(value, "Fonts"), os.path.join(value, "fonts")):
                        if os.path.isdir(cand):
                            dirs.append(cand)
            idx = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, idx))
                except OSError:
                    break
                idx += 1
        finally:
            try:
                winreg.CloseKey(key)
            except Exception:
                pass
        for name in names:
            walk(hive, path + "\\" + name, depth + 1)

    for hive, sub in roots:
        walk(hive, sub, 0)
    return dirs


def _common_cad_font_dirs():
    dirs = []
    patterns = [
        r"C:\Program Files\Autodesk\AutoCAD*\Fonts",
        r"C:\Program Files\Autodesk\AutoCAD*\fonts",
        r"C:\Program Files\BricsCAD*\Fonts",
        r"C:\Program Files\Gstarsoft\*\Fonts",
        r"C:\Program Files\ZWSOFT\*\fonts",
        r"C:\Program Files (x86)\Autodesk\AutoCAD*\Fonts",
    ]
    for pat in patterns:
        try:
            dirs.extend(d for d in glob.glob(pat) if os.path.isdir(d))
        except Exception:
            pass
    return dirs


def _discover_shx_font_dirs(max_depth=3):
    """找不到声明的 SHX 时，在常见本地盘符浅层找含 .shx 的目录（缓存，不写盘）。

    只扫描固定盘根目录 3 层，跳过系统目录；实测耗时很小。找不到仍按缺失记录。
    """
    global _DISCOVERED_SHX_DIRS
    if _DISCOVERED_SHX_DIRS is not None:
        return _DISCOVERED_SHX_DIRS
    found = set()
    skip = {"windows", "program files", "program files (x86)", "programdata",
            "system volume information", "recovery", "perflogs", "$recycle.bin"}
    roots = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = letter + ":/"
        if os.path.isdir(root):
            roots.append(root)

    def walk(path, depth):
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        has_shx = False
        for e in entries:
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                low = e.name.lower()
                if low.startswith("$") or low in skip:
                    continue
                if depth < max_depth:
                    walk(e.path, depth + 1)
            elif e.name.lower().endswith((".shx", ".shp")):
                has_shx = True
        if has_shx:
            found.add(os.path.abspath(path))

    for root in roots:
        # C 盘只扫浅层，避免用户目录树过大
        walk(root, 0)
    _DISCOVERED_SHX_DIRS = sorted(found)
    return _DISCOVERED_SHX_DIRS


def collect_font_dirs(base_dir=None):
    """按优先级返回去重后的字体目录列表（不创建/修改任何文件）。"""
    dirs = []

    def add(d):
        if not d:
            return
        d = os.path.abspath(os.path.expanduser(d))
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)

    for d in _split_env_dirs():
        add(d)
    if base_dir:
        try:
            b = os.path.abspath(base_dir)
            if os.path.isfile(b):
                b = os.path.dirname(b)
            add(b)
            for sub in ("fonts", "Fonts", "FONTS"):
                add(os.path.join(b, sub))
        except Exception:
            pass
    try:
        for d in getattr(ezdxf.options, "support_dirs", []) or []:
            add(d)
    except Exception:
        pass
    global _SYSTEM_FONT_DIRS
    if _SYSTEM_FONT_DIRS is None:
        _SYSTEM_FONT_DIRS = list(_windows_registry_font_dirs()) + list(_common_cad_font_dirs())
    for d in _SYSTEM_FONT_DIRS:
        add(d)
    for d in (_DISCOVERED_SHX_DIRS or []):
        add(d)
    return dirs


def _scan_dirs(dirs):
    """把新目录注册给 ezdxf（让 TTF/SHX 的 FontFace 能解析到真实文件名）。"""
    new = []
    with _LOCK:
        for d in dirs:
            if d not in _DIRS_SCANNED:
                new.append(d)
                _DIRS_SCANNED.add(d)
    if new:
        try:
            fonts.font_manager.scan_all(new)
        except Exception:
            for d in new:
                try:
                    fonts.font_manager.scan_all([d])
                except Exception:
                    pass


def _dir_index(dirs):
    key = tuple(dirs)
    with _LOCK:
        cached = _DIR_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    index = {}
    for d in dirs:
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_file():
                    continue
            except OSError:
                continue
            ext = os.path.splitext(e.name)[1].lower()
            if ext in (".ttf", ".ttc", ".otf", ".shx", ".shp", ".lff"):
                k = e.name.lower()
                if k not in index:          # 先出现的目录优先级更高
                    index[k] = e.path
    with _LOCK:
        _DIR_INDEX_CACHE[key] = index
    return index


def find_font_file(name, dirs, kind=None):
    """在已发现目录中按文件名（大小写不敏感）查找字体文件。

    kind: "shx" / "ttf" / None。SHX 名可以不带 .shx（CAD 常写 TXT / HZTXT）。
    """
    raw = (name or "").strip().strip('"').strip("'")
    if not raw:
        return None
    base = os.path.basename(raw.replace("\\", "/"))
    low = base.lower()
    candidates = [low]
    ext = os.path.splitext(low)[1]
    if kind == "shx" or (kind is None and ext in ("", ".shx", ".shp", ".lff")):
        if ext not in (".shx", ".shp", ".lff"):
            candidates.append(low + ".shx")
            candidates.append(low + ".shp")
            candidates.append(low + ".lff")
    if kind == "ttf":
        candidates.extend([low + ".ttf", low + ".ttc", low + ".otf"])
    elif kind is None:
        candidates.extend([low + ".ttf", low + ".ttc", low + ".otf"])
    idx = _dir_index(dirs)
    for c in candidates:
        p = idx.get(c)
        if p:
            return p
    # 再查系统 Windows 字体目录（ezdxf 默认缓存里已有，但取路径仍用目录直查）
    winfonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    if os.path.isdir(winfonts):
        for c in candidates:
            p = os.path.join(winfonts, c)
            if os.path.isfile(p):
                return p
    return None


# ---------------------------------------------------------------------------
# SHX / bigfont 读取
# ---------------------------------------------------------------------------
class _LazyShapes:
    """bigfont 的惰性字形表：只解析被用到的字形记录。"""

    def __init__(self, data, index, unifont_subshape=True):
        self._data = data
        self._index = {k: v for k, v in index.items() if k != 0}
        self._unifont_subshape = unifont_subshape

    def __contains__(self, key):
        return key in self._index

    def __len__(self):
        return len(self._index)

    def __iter__(self):
        return iter(self._index)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def values(self):
        return [self[k] for k in self._index]

    def __getitem__(self, key):
        try:
            ln, fo = self._index[key]
        except KeyError:
            raise
        rec = self._data[fo:fo + ln]
        z = rec.find(b"\x00")
        if z < 0:
            name, body = b"", rec
        else:
            name, body = rec[:z], rec[z + 1:]
        try:
            codes = shapefile.parse_shape_codes(shapefile.DataReader(body),
                                                unifont=self._unifont_subshape)
        except Exception:
            try:
                codes = shapefile.parse_shape_codes(shapefile.DataReader(body),
                                                    unifont=not self._unifont_subshape)
            except Exception:
                codes = (0,)
        return shapefile.Symbol(key, len(body), name, codes)


def _parse_bigfont_metrics(rec):
    """从 code=0 的说明记录读出 above/below/mode。"""
    z = rec.find(b"\x00")
    tail = rec[z + 1:] if z >= 0 else rec
    below, mode = 0, 0
    above = 0
    if len(tail) >= 4:
        if tail[0] == 0:
            # 记录尾部为 [00][above][mode][00] 的扩展写法
            above, mode = tail[1], tail[2]
        else:
            above, below, mode = tail[0], tail[1], tail[2]
    elif len(tail) == 3:
        above, mode = tail[0], tail[1]
    elif len(tail) >= 1:
        above = tail[0]
    if above <= 0:
        above = 9
    try:
        mode_enum = shapefile.FontMode(mode)
    except Exception:
        mode_enum = shapefile.FontMode(2)
    return above, below, mode_enum


def load_shape_font(path):
    """读取 .shx/.shp/.lff 字形文件；支持 AutoCAD unifont、shapes 与 bigfont 1.0。"""
    abs_path = os.path.abspath(path)
    try:
        st = os.stat(abs_path)
        key = (abs_path, st.st_size, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    except OSError:
        key = (abs_path, None, None)
    with _LOCK:
        cached = _SHAPE_CACHE.get(key)
    if cached is not None:
        return cached

    data = open(abs_path, "rb").read()
    if data.startswith(b"AutoCAD-86 bigfont 1.0"):
        magic = b"AutoCAD-86 bigfont 1.0\r\n\x1a"
        base = len(magic)
        if data[:base] != magic:
            # 兼容只有 magic 前缀、换行不同的实现
            pos = data.find(b"\x1a")
            if pos < 0:
                raise shapefile.UnsupportedShapeFile("bigfont missing 0x1A")
            base = pos + 1
        _hsize, count, nranges = struct.unpack_from("<HHH", data, base)
        off = base + 6
        ranges = []
        for _ in range(nranges):
            a, b = struct.unpack_from("<HH", data, off)
            off += 4
            ranges.append((a, b))
        index = {}
        for i in range(count):
            try:
                code, ln, fo = struct.unpack_from("<HHI", data, off + i * 8)
            except struct.error:
                break
            if ln and code not in index:
                index[code] = (ln, fo)
        above, below, mode = 9, 2, shapefile.FontMode(2)
        if 0 in index:
            ln0, fo0 = index[0]
            try:
                above, below, mode = _parse_bigfont_metrics(data[fo0:fo0 + ln0])
            except Exception:
                pass
        sf = shapefile.ShapeFile(os.path.basename(abs_path).encode("utf-8", "replace"),
                                 above=above, below=below, mode=mode)
        # 扩展大字体（如 gbcbig.shx）把子形编号存成 1 字节，并带有 1..255 的原始子形；
        # 普通大字体（如 hztxt.shx）用 2 字节子形编号。
        single_byte_subshape = any(0 < k < 256 for k in index)
        sf.shapes = _LazyShapes(data, index, unifont_subshape=not single_byte_subshape)
        _calibrate_bigfont_above(sf)
        sf.is_bigfont = True          # 供 resolve_style 区分主字体 / 大字体
        sf.bigfont_ranges = ranges
    else:
        sf = shapefile.readfile(abs_path)
        try:
            sf.is_bigfont = False
        except Exception:
            pass
    with _LOCK:
        _SHAPE_CACHE[key] = sf
    return sf


def _load_glyph_cache(sf):
    """为 ShapeFile 建立 GlyphCache（带缓存）。"""
    cache = getattr(sf, "_glyph_cache_obj", None)
    if cache is not None:
        return cache
    cache = shapefile.GlyphCache(sf)
    try:
        sf._glyph_cache_obj = cache
    except Exception:
        pass
    return cache


def _calibrate_bigfont_above(sf):
    """个别扩展 bigfont（如 gbcbig.shx）的说明记录字高与字形单位不一致，按实际字形校准。

    只在记录值明显不合理（<=0、偏大 >1.8 倍或偏小 <0.5 倍）时，用几个常用汉字的
    真实轮廓高度修正 sf.above；正常字体（hztxt / !全能字体）保持原记录值。
    """
    try:
        if int(getattr(sf, "above", 0) or 0) <= 0:
            sf.above = 10
        cache = _load_glyph_cache(sf)
        hs = []
        for ch in "中文国字体":
            try:
                raw = ch.encode("gbk")
            except Exception:
                continue
            if len(raw) != 2:
                continue
            code = (raw[0] << 8) | raw[1]
            if code not in sf.shapes:
                continue
            glyph = cache.get_shape(code)
            ys = [float(p.y) for p in glyph.control_vertices()]
            if ys:
                hs.append(max(ys) - min(ys))
        if not hs:
            return
        raw_h = sorted(hs)[len(hs) // 2]
        if raw_h <= 0:
            return
        above = float(sf.above)
        if above > raw_h * 1.8 or above < raw_h * 0.5:
            sf.above = max(1, int(round(max(hs))))
            try:
                delattr(sf, "_glyph_cache_obj")
            except Exception:
                pass
            _load_glyph_cache(sf)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 混合字体（主 SHX + 中文 bigfont）
# ---------------------------------------------------------------------------
class MixedShxFont(fonts.AbstractFont):
    """主 SHX 字体 + bigfont（大字体）的组合字体，按 CAD 规则逐字符选字体。"""

    font_render_type = fonts.FontRenderType.STROKE

    def __init__(self, primary_path, bigfont_path):
        self.name = "%s+%s" % (os.path.basename(primary_path), os.path.basename(bigfont_path))
        self.primary_sf = load_shape_font(primary_path)
        self.bigfont_sf = load_shape_font(bigfont_path)
        self.primary_cache = _load_glyph_cache(self.primary_sf)
        self.bigfont_cache = _load_glyph_cache(self.bigfont_sf)
        self._ranges = getattr(self.bigfont_sf, "bigfont_ranges", []) or []
        # measurements 以 cap_height=1.0 为基准（与 _CachedFont 一致）
        sc = self.primary_cache.get_scaling_factor(1.0)
        super().__init__(self.primary_cache.font_measurements.scale(sc))
        self._space_width = self.primary_cache.space_width * sc

    def _pick(self, ch):
        """返回 (glyph_cache, 字形编号)。双字节 GBK 字符优先查 bigfont。"""
        cp = ord(ch)
        if cp > 127:
            try:
                raw = ch.encode("gbk")
            except Exception:
                raw = b""
            if len(raw) == 2:
                code = (raw[0] << 8) | raw[1]
                if code in self.bigfont_sf.shapes:
                    return self.bigfont_cache, code
        return self.primary_cache, cp

    def text_width(self, text):
        return self.text_width_ex(text, 1.0, 1.0)

    def text_width_ex(self, text, cap_height, width_factor=1.0):
        if not text.strip():
            return 0.0
        total = 0.0
        for ch in text:
            cache, code = self._pick(ch)
            sx = cache.get_scaling_factor(cap_height) * width_factor
            total += cache.get_advance_width(code) * sx
        return total

    def space_width(self):
        return self._space_width

    def text_path(self, text):
        return self.text_path_ex(text, 1.0, 1.0)

    def text_path_ex(self, text, cap_height, width_factor=1.0):
        paths = self.text_glyph_paths(text, cap_height, width_factor)
        if not paths:
            from ezdxf.fonts.glyphs import GlyphPath
            return GlyphPath(None)
        return NumpyPath2d.concatenate(paths)

    def text_glyph_paths(self, text, cap_height=1.0, width_factor=1.0):
        glyph_paths = []
        cursor = 0.0
        for ch in text:
            cache, code = self._pick(ch)
            sy = cache.get_scaling_factor(cap_height)
            sx = sy * width_factor
            if ord(ch) > 32:
                try:
                    glyph = cache.get_shape(code).clone()
                except Exception:
                    glyph = None
                if glyph is not None:
                    m = Matrix44.scale(sx, sy, 1.0)
                    m[3, 0] = cursor
                    glyph.transform_inplace(m)
                    glyph_paths.append(glyph)
            try:
                adv = cache.get_advance_width(code)
            except Exception:
                adv = 0.0
            cursor += adv * sx
        return glyph_paths


class _SingleShxFont(UnifiedTextRenderer):
    """普通 SHX/TTF 字体走 ezdxf 原生实现；混合字体走 MixedShxFont。"""

    def __init__(self):
        super().__init__()
        self._mix_cache = {}

    def get_font(self, font_face):
        fn = getattr(font_face, "filename", "") or ""
        if fn.startswith("dwg-mix:"):
            font = self._mix_cache.get(fn)
            if font is None:
                spec = _MIX_REGISTRY.get(fn)
                if spec is None:
                    return super().get_font(font_face)
                font = MixedShxFont(spec[0], spec[1])
                self._mix_cache[fn] = font
            return font
        return super().get_font(font_face)


def renderer():
    global _RENDERER
    with _LOCK:
        if _RENDERER is None:
            _RENDERER = _SingleShxFont()
        return _RENDERER


def _mix_face(primary_path, bigfont_path):
    p = os.path.abspath(primary_path)
    b = os.path.abspath(bigfont_path)
    key = "%s|%s" % (p, b)
    fn = _MIX_BY_KEY.get(key)
    if fn is None:
        token = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:20]
        fn = "dwg-mix:" + token
        _MIX_BY_KEY[key] = fn
        _MIX_REGISTRY[fn] = (p, b)
    return fonts.FontFace(filename=fn, family="mixed", style="", weight=400, width=5)


def _is_shx_name(name):
    low = (name or "").strip().lower()
    ext = os.path.splitext(low)[1]
    return ext in (".shx", ".shp", ".lff") or (ext == "" and low != "")


def _fallback_face(dirs, warnings, reason):
    path = find_font_file(FALLBACK_TTF, dirs, "ttf")
    if path:
        _scan_dirs([os.path.dirname(path)])
    try:
        face = fonts.resolve_font_face(os.path.basename(path) if path else FALLBACK_TTF, order="tsl")
    except Exception:
        face = fonts.FontFace()
    reason = (reason or "字体缺失").strip()
    if reason and reason not in warnings:
        warnings.append(reason)
    return face


def resolve_style(doc, style_name="Standard", base_dir=None):
    """解析一个文字样式的实际渲染字体。

    返回 dict: face(FontFace), kind, font, bigfont, resolved, resolved_bigfont,
    fallback(bool), warnings(list)。
    """
    style = None
    try:
        if doc is not None and doc.styles.has_entry(style_name or "Standard"):
            style = doc.styles.get(style_name or "Standard")
        elif doc is not None and doc.styles.has_entry("Standard"):
            style = doc.styles.get("Standard")
    except Exception:
        style = None
    raw_font = (style.dxf.get("font", "") if style is not None else "") or ""
    raw_big = (style.dxf.get("bigfont", "") if style is not None else "") or ""
    if not base_dir:
        try:
            fn = getattr(doc, "filename", None)
            if fn:
                base_dir = os.path.dirname(os.path.abspath(fn))
        except Exception:
            base_dir = None
    raw_stripped = raw_font.strip()
    mapped = FONT_MAP.get(raw_stripped.lower(), raw_stripped) if raw_stripped else ""
    dirs = collect_font_dirs(base_dir)
    # 无扩展名的字体名（SimSun / Microsoft YaHei / NSimSun 等）可能是系统 TTF/TTC，
    # 不能一律当 SHX。别名映射或本机字体目录能定位到 TTF/TTC/OTF 时优先走 TTF 分支；
    # 只有确实是 SHX（带 .shx/.shp/.lff，或找不到对应 TTF 的无扩展名字体）才按 SHX 处理。
    mapped_ext = os.path.splitext(mapped.lower())[1]
    ttf_preferred = mapped_ext in (".ttf", ".ttc", ".otf")
    if raw_stripped and not ttf_preferred and _is_shx_name(raw_font) and not mapped_ext:
        if find_font_file(mapped, dirs, "ttf") is not None:
            ttf_preferred = True
    # 声明了 SHX / bigfont 但当前目录里没有：做一次本地盘浅层发现再重算
    if raw_stripped and not ttf_preferred and _is_shx_name(raw_font):
        need_discover = not (find_font_file(raw_font, dirs, "shx")
                             or find_font_file(mapped, dirs, "shx"))
        if not need_discover and raw_big.strip():
            need_discover = find_font_file(raw_big, dirs, "shx") is None
        if need_discover:
            _discover_shx_font_dirs()
            dirs = collect_font_dirs(base_dir)
            if not mapped_ext and find_font_file(mapped, dirs, "ttf") is not None:
                ttf_preferred = True
    _scan_dirs(dirs)
    cache_key = (raw_font.strip(), raw_big.strip(), tuple(dirs))
    with _LOCK:
        cached = _FACE_CACHE.get(cache_key)
    if cached is not None:
        # 返回副本，避免调用方修改缓存中的字典/列表
        out = dict(cached)
        out["warnings"] = list(cached.get("warnings") or [])
        return out

    warnings = []
    info = {
        "style": style_name or "Standard",
        "declared_font": raw_font,
        "declared_bigfont": raw_big,
        "font": raw_font,
        "bigfont": raw_big,
        "kind": "fallback",
        "resolved": "",
        "resolved_bigfont": "",
        "fallback": False,
        "warnings": warnings,
    }
    face = None
    if not raw_font.strip():
        # 空字体是 DXF 默认样式的常态：仍用系统无衬线字体保底渲染，但不作为“声明字体缺失”告警
        face = _fallback_face(dirs, warnings, "")
        info.update(fallback=True, resolved=face.filename or FALLBACK_TTF)
    else:
        if not ttf_preferred and _is_shx_name(raw_font):
            primary_path = find_font_file(raw_font, dirs, "shx") or find_font_file(mapped, dirs, "shx")
            if primary_path:
                try:
                    sf = load_shape_font(primary_path)
                except Exception as ex:
                    sf = None
                    warnings.append("SHX 字体「%s」解析失败（%s），回退 %s" % (raw_font, ex, FALLBACK_TTF))
                if sf is not None and getattr(sf, "is_bigfont", False):
                    # 主字体位置直接给了 bigfont：按 bigfont 单独渲染
                    sf = None
                    warnings.append("主字体「%s」是 bigfont 格式，继续按缺字体处理" % raw_font)
                if sf is not None:
                    big_path = None
                    if raw_big.strip():
                        big_path = find_font_file(raw_big, dirs, "shx")
                        if not big_path:
                            warnings.append("bigfont「%s」未找到，中文将缺少字形" % raw_big)
                        else:
                            try:
                                bsf = load_shape_font(big_path)
                                if not getattr(bsf, "is_bigfont", False):
                                    warnings.append("bigfont「%s」不是 bigfont 格式，忽略" % raw_big)
                                    big_path = None
                            except Exception as ex:
                                warnings.append("bigfont「%s」解析失败（%s）" % (raw_big, ex))
                                big_path = None
                    if big_path:
                        face = _mix_face(primary_path, big_path)
                        info.update(kind="shx+bigfont", resolved=os.path.basename(primary_path),
                                    resolved_bigfont=os.path.basename(big_path))
                    else:
                        fn = os.path.basename(primary_path)
                        try:
                            face = fonts.resolve_font_face(fn, order="stl")
                        except Exception:
                            face = fonts.FontFace(filename=fn, family=os.path.splitext(fn)[0].lower(),
                                                  style=".shx", weight=400, width=5)
                        if (face.filename or "").lower() != fn.lower():
                            # 没被 font manager 登记到真实文件：直接合成 FontFace
                            face = fonts.FontFace(filename=fn, family=os.path.splitext(fn)[0].lower(),
                                                  style=".shx", weight=400, width=5)
                        info.update(kind="shx", resolved=fn)
            else:
                # 尝试 ezdxf 的 SHX→TTF 替代映射，最后才回退
                alt = fonts.map_shx_to_ttf(mapped)
                alt_path = find_font_file(alt, dirs, "ttf")
                if alt_path and alt.lower() != FALLBACK_TTF:
                    _scan_dirs([os.path.dirname(alt_path)])
                    try:
                        face = fonts.resolve_font_face(os.path.basename(alt_path), order="tsl")
                        info.update(kind="ttf-replacement", resolved=os.path.basename(alt_path), fallback=True)
                        warnings.append("SHX 字体「%s」未找到，使用其配套 TTF「%s」" % (raw_font, os.path.basename(alt_path)))
                    except Exception:
                        face = None
                if face is None:
                    face = _fallback_face(dirs, warnings, "SHX 字体「%s」未找到，回退 %s" % (raw_font, FALLBACK_TTF))
                    info.update(fallback=True, resolved=face.filename or FALLBACK_TTF)
        else:
            ttf = mapped
            path = find_font_file(ttf, dirs, "ttf")
            if path:
                _scan_dirs([os.path.dirname(path)])
                try:
                    face = fonts.resolve_font_face(os.path.basename(path), order="tsl")
                except Exception:
                    face = fonts.FontFace(filename=os.path.basename(path),
                                          family=os.path.splitext(path)[0].lower(),
                                          style="Regular", weight=400, width=5)
                if (face.filename or "").lower() != os.path.basename(path).lower():
                    face = fonts.FontFace(filename=os.path.basename(path),
                                          family=os.path.splitext(path)[0].lower(),
                                          style="Regular", weight=400, width=5)
                info.update(kind="ttf", resolved=os.path.basename(path))
            else:
                face = _fallback_face(dirs, warnings, "字体「%s」未找到，回退 %s" % (raw_font, FALLBACK_TTF))
                info.update(fallback=True, resolved=face.filename or FALLBACK_TTF)

    if face is None:
        face = _fallback_face(dirs, warnings, "字体「%s」解析失败，回退 %s" % (raw_font or "?", FALLBACK_TTF))
        info.update(fallback=True, resolved=face.filename or FALLBACK_TTF)
    info["face"] = face
    with _LOCK:
        _FACE_CACHE[cache_key] = info
    out = dict(info)
    out["warnings"] = list(warnings)
    return out


def face_for_style(doc, style_name="Standard", base_dir=None):
    return resolve_style(doc, style_name, base_dir=base_dir)["face"]


def build_render_context(doc, base_dir=None):
    """构造 RenderContext，并把每个文字样式指向解析后的真实字体 / 混合字体。

    返回 (ctx, styles_info)。不修改 doc 的任何样式字段。
    """
    ctx = RenderContext(doc)
    styles_info = []
    try:
        keys = list(ctx.fonts.keys())
    except Exception:
        keys = []
    seen = set()
    for st in doc.styles:
        name = st.dxf.get("name", "Standard") or "Standard"
        info = resolve_style(doc, name, base_dir=base_dir)
        key = str(name).lower()
        ctx.fonts[key] = info["face"]
        seen.add(key)
        styles_info.append({k: v for k, v in info.items() if k != "face"})
    # 有些文档的样式表未包含实体引用的样式名：默认项也补上解析结果
    if "standard" not in seen:
        info = resolve_style(doc, "Standard", base_dir=base_dir)
        ctx.fonts["standard"] = info["face"]
    return ctx, styles_info


def font_dirs_signature(base_dir=None):
    """返回字体目录摘要，便于写入运行记录（只含目录路径，不含字体内容）。"""
    return [os.path.abspath(d) for d in collect_font_dirs(base_dir)]
