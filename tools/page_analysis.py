# -*- coding: utf-8 -*-
"""按页汇总内容：标题、视图、小字、电话，并按「图纸名称」分柜，输出 pages_analysis.json + cabinets.json。

用法:
    python page_analysis.py <facts.json> <输出根目录> <图片目录名>

读取 facts.json 的文字坐标，按 pages.json 的 bbox 分页统计，不再二次解析 DXF。

视图完整性口径（2026-12-12）：**按柜判，不按页判**；门图≡立面图，带柜门另需结构图+剖面图，橱柜不要求结构图。一个柜子放不进一个图框时，
会拆成多张图框（图纸名称相同），视图分散在各页；只要该柜任意一页画了某视图就算齐备。
分柜依据 = 信息栏「图纸名称」。
"""
import sys
import os
import re
import json

VIEW_MAP = [
    ("上柜平面", "俯视图(上柜)"), ("下柜平面", "俯视图(下柜)"), ("平面结构图", "俯视图"),
    ("平面布局图", "平面布局图"), ("平面图", "俯视图"), ("俯视图", "俯视图"),
    ("顶视图", "俯视图"), ("仰视图", "俯视图"),
    ("柜体结构图", "结构图"), ("内部结构图", "结构图"), ("柜体图", "结构图"), ("结构图", "结构图"),
    ("剖面", "剖视图"), ("剖视", "剖视图"),
    ("剖图", "剖视图"),
    # 2026-12-12 口径：门图 ≡ 立面图，统一归入立面图，不再作为独立视图类型
    ("立面门型图", "立面图"), ("门板图", "立面图"), ("门型图", "立面图"), ("门图", "立面图"),
    ("左侧视图", "侧视图"), ("右侧视图", "侧视图"), ("左视图", "侧视图"), ("右视图", "侧视图"),
    ("立面", "立面图"), ("分格", "分格图"), ("侧视", "侧视图"),
    ("台面图", "台面图"), ("大样", "大样图"),
]
CAB_KWS = ("衣柜", "鞋柜", "地柜", "收纳柜", "吊柜", "书柜", "台面板", "榻榻米", "书桌",
           "电视墙", "餐边柜", "门厅", "客厅", "卧室", "阳台", "餐厅", "厨柜", "玄关",
           "洗手台", "衣帽间", "浴室柜", "储物柜", "展示柜", "吧台", "护墙板", "墙板")
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")

# ---------------------------------------------------------------------------
# 视图完整性（R6）判定口径，2026-12-12 业务变更
#   1. 门图 ≡ 立面图：识别时归入立面图，不再单独检索、不作为独立视图类型参与判定
#   2. 每个柜体至少要有：俯视图 + 立面图 + 侧视图（左侧或右侧）
#   3. 带柜门的柜体还必须要有：结构图 + 剖面图
#   4. 橱柜可不要求结构图，其余要求不变
#   5. 视图类型依图名判断；缺任一必需视图即判「不完整」
# ---------------------------------------------------------------------------
VIEW_CN = {"top": "俯视图", "elevation": "立面图", "structure": "结构图",
           "section": "剖面图", "side": "侧视图"}
BASE_REQUIRED = ("top", "elevation", "side")
DOOR_REQUIRED = ("structure", "section")
# 2026-12-12 起取消「剖面代侧视」：剖面图已单列为必需项，两者不再互相替代。
# 若业务要退回旧口径，把这里改成 True 即可（侧视与剖面任一即可）。
SECTION_SUBSTITUTES_SIDE = False
# 橱柜类：不要求结构图（其余视图仍要）
KITCHEN_KWS = ("橱柜", "厨柜", "厨房")
# 明确没有柜门的柜类/构件：不追加结构图与剖面图
NO_DOOR_KWS = ("台面", "护墙板", "墙板", "见光板", "收口", "踢脚", "层板", "开放格",
               "灯带", "五金", "拉手", "门套", "窗套")
# 出现这些写法即认定该柜「有柜门」
DOOR_EVIDENCE = ("门图", "门板图", "门型图", "立面门型图", "柜门", "移门", "推拉门",
                 "平开门", "上翻门", "门扇", "开门")
# 非柜页（v2.4.1）：A/B 两路完整词表，命中归为 kind="cover"、judgeable=False（免 R6 视图检查与 A2 留白）
# A 类：规范化去空白后前缀/全名匹配
COVER_NAMES = (
    "封面", "图纸目录", "目录", "索引", "总说明", "设计说明", "施工说明", "工艺说明", "说明",
    "图例", "报价", "报价单", "预算", "预算表", "效果图", "渲染图",
    "平面布置", "平面布局", "户型图", "原始结构图", "原始平面图",
    "水电点位", "水电图", "电位图", "灯位图", "开关插座",
    "复尺图", "现场尺寸", "拆改图",
)
# B 类：规范化去空白后以该词结尾
COVER_SUFFIXES = (
    "花色表", "颜色表", "色卡", "材质表", "材料表", "板材表", "五金表", "门型表",
    "拉手表", "灯带表", "电器表", "台面表", "玻璃表", "汇总表", "明细表", "统计表",
    "配置表", "参数表", "工艺表", "对照表", "清单", "花色说明", "材质说明", "五金说明",
)

# 底部固定模板栏名黑名单与右侧信息栏锚点（与 audit.py 保持一致，供 door_evidence 等严格隔离非审核区）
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


def _norm_label(s):
    return re.sub(r"[\s:：_\-]+", "", s or "")

# 纯区域/房间名：户型平面布置图页（整户/整区平面，不是某个柜的深化图），不判视图完整性。
# 实测示例楼盘B图「客餐厅」户型页被当成柜、误报缺视图。含柜类实体词的不算纯区域名。
ROOM_NAMES = ("客餐厅", "客厅", "餐厅", "主卧", "次卧", "厨房", "卫生间", "阳台",
              "书房", "玄关", "衣帽间", "卧室", "过道", "走廊", "入户")
_ROOM_ENTITY = ("柜", "桌", "台", "板", "图", "条", "架", "篮", "门")


def is_room_page(name):
    """纯区域/房间名，或「区域名+平面图」→ 户型平面布置页，不判视图完整性。

    只认完全等于房间名、或区域名+平面图后缀；「主卧室床头背景墙」这类
    墙板/柜体名不含平面图后缀、不完全是房间名，不误判为区域图。
    """
    n = re.sub(r"\s+", "", name or "")
    if not n:
        return False
    if any(k in n for k in _ROOM_ENTITY):
        return False
    if n in ROOM_NAMES:
        return True
    for suf in ("平面布置图", "平面图", "布置图", "户型图"):
        if n.endswith(suf) and n[:-len(suf)] in ROOM_NAMES:
            return True
    return False


def is_cover(name):
    """非柜体/汇总表/花色表页判定（A/B 两路 + 纯区域户型页），命中则免 R6 与 A2 留白。"""
    n = re.sub(r"\s+", "", name or "")
    if not n:
        return False
    if is_room_page(n):
        return True
    if any(n == k or n.startswith(k) for k in COVER_NAMES):
        return True
    if any(n.endswith(s) for s in COVER_SUFFIXES):
        return True
    return False


def views_of(texts):
    """视图归类：每个文字只取最长匹配，避免「下柜平面图」同时算成俯视图和俯视图(下柜)。"""
    found = []
    ordered = sorted(VIEW_MAP, key=lambda kv: -len(kv[0]))
    for t in texts:
        s = re.sub(r"\s+", "", t)
        for key, name in ordered:
            if key in s:
                if name not in found:
                    found.append(name)
                break
    return sorted(set(found))


def view_hits(texts, page_box=None):
    """逐条视图标题的命中记录：视图类型、原文、页码、坐标、是否落在页框外。

    与 views_of 的区别：views_of 只给「有哪些视图」，这里给「每个视图出现在哪一页、哪个位置」，
    用于跨页汇总、重复检测与位置异常检测（2026-12-12）。
    """
    out = {}
    ordered = sorted(VIEW_MAP, key=lambda kv: -len(kv[0]))
    for t in texts:
        raw = (t.get("t") or "").strip()
        s = re.sub(r"\s+", "", raw)
        if not s:
            continue
        for key, name in ordered:
            if key in s:
                rec = {"view": name, "text": raw[:40], "page": t.get("page"),
                       "x": round(t.get("x") or 0), "y": round(t.get("y") or 0),
                       "h": t.get("h")}
                if page_box:
                    x0, y0, x1, y1 = page_box
                    rec["outside"] = not (x0 <= (t.get("x") or 0) <= x1
                                          and y0 <= (t.get("y") or 0) <= y1)
                out.setdefault(name, []).append(rec)
                break
    return out


def view_flags(views):
    """视图集合 → 各视图是否具备。

    2026-12-12 口径：门图已归入立面图（见 VIEW_MAP），结构图与剖面图各自独立，
    剖面图不再替代侧视图（由 SECTION_SUBSTITUTES_SIDE 控制，默认 False）。
    """
    v = set(views)
    side = "侧视图" in v
    section = "剖视图" in v
    if SECTION_SUBSTITUTES_SIDE:
        side = side or section
    return {
        "top": any(x.startswith("俯视图") for x in v),
        "elevation": "立面图" in v,
        "structure": "结构图" in v,
        "section": section,
        "side": side,
    }


def is_kitchen_cabinet(name):
    """橱柜类：结构图可不要求（其余视图仍按通用口径）。"""
    n = re.sub(r"\s+", "", name or "")
    return any(k in n for k in KITCHEN_KWS)


def cabinet_has_door(name, texts):
    """判断该柜是否带柜门，决定是否追加「结构图 + 剖面图」。

    判定顺序：
      1. 柜名或图内文字出现门类证据（门图/门板图/柜门/移门…）→ 有门
      2. 柜名命中明确无门的构件词（台面/护墙板/见光板…）→ 无门
      3. 都没有 → 按「有门」从严处理，并标记 door_assumed 供人工复核
    """
    blob = re.sub(r"\s+", "", (name or "")) + "|" + "|".join(
        re.sub(r"\s+", "", t or "") for t in texts)
    if any(k in blob for k in DOOR_EVIDENCE):
        return True, False
    plain = re.sub(r"\s+", "", name or "")
    if any(k in plain for k in NO_DOOR_KWS):
        return False, False
    return True, True


def required_views(name, has_door):
    """该柜的必需视图键序列（按 R6 口径）。"""
    req = list(BASE_REQUIRED)
    if has_door:
        req.extend(DOOR_REQUIRED)
    if is_kitchen_cabinet(name):
        req = [k for k in req if k != "structure"]      # 橱柜不要求结构图
    return req


# 视图类型后缀：归柜前先剥掉，剩下的才是柜名主体。
# 否则「餐厅餐边柜门板图」与「餐厅餐边柜柜体图」会被当成两个柜，跨页视图无法合并。
_VIEW_SUFFIX = (
    "立面门型图", "柜体结构图", "平面结构图", "平面布局图", "门板图", "柜体图", "门型图",
    "结构图", "平面图", "俯视图", "顶视图", "仰视图", "立面图", "侧视图", "剖面图",
    "剖视图", "门图", "大样图", "台面图", "分格图", "展开图", "正面图", "背面图", "透视图",
)


def _strip_view_suffix(s):
    """反复剥掉尾部视图类型词（最长优先），保留柜名主体；整名就是视图词时不剥。"""
    changed = True
    while changed and s:
        changed = False
        for suf in sorted(_VIEW_SUFFIX, key=len, reverse=True):
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                changed = True
                break
    return s


_FACE_LETTER = r"[A-Za-zＡ-Ｚ]{1,2}[0-9]?"
_FACE_DIGIT = r"[0-9]{1,2}"
_FACE_CN = r"[一二三四五六七八九十]{1,2}"
_FACE_SEP = r"[/／、,+＋&＆\-—·和与及]"
_FACE_VIEW_WORD = r"(?:立面图?|结构图?|剖面图?|剖视图?|侧视图?|门板图?|门型图?|门图)"


def _mian_pat(tok):
    return r"(?:" + tok + r"(?:面图?)?" + _FACE_SEP + r")*" + tok + r"面图?"


# 单面与同页多面后缀（如 A面 / A面图 / A/B面 / A、B面 / A面+B面 / 1面 / 一面）
_FACE_MIAN_RE = re.compile(
    r"[-_—·]?(?:" + _mian_pat(_FACE_LETTER) + r"|"
    + _mian_pat(_FACE_DIGIT) + r"|" + _mian_pat(_FACE_CN) + r")$"
)
# 字母面 + 视图组合后缀（如 A立面+B立面 / A/B立面 / A/B立面图 / A立面图+B立面图 / A立面）
# 仅认字母面号，避免把「鞋柜1立面图」「鞋柜2门板图」中的柜编号 1/2 误当面号剥掉
_FACE_VIEW_RE = re.compile(
    r"[-_—·]?(?:" + _FACE_LETTER + r"(?:" + _FACE_VIEW_WORD + r")?" + _FACE_SEP + r")*"
    + _FACE_LETTER + _FACE_VIEW_WORD + r"$"
)
# 括注多面后缀（如 （含D面） / (含D/E面) / （含D立面） / （A/B面））
_PAREN_FACE_RE = re.compile(
    r"[（(【\[]\s*(?:含|带|兼|加|及|和|与|另含)?\s*"
    r"(?:" + _mian_pat(_FACE_LETTER) + r"|" + _mian_pat(_FACE_DIGIT) + r"|"
    + _mian_pat(_FACE_CN) + r"|"
    + r"(?:" + _FACE_LETTER + r"(?:" + _FACE_VIEW_WORD + r")?" + _FACE_SEP + r")*"
    + _FACE_LETTER + _FACE_VIEW_WORD + r")"
    r"\s*[）)】\]]$"
)


def _strip_face_and_view_suffix(s):
    """反复剥掉尾部视图类型、同页多面（A/B面、C面（含D面）、A立面+B立面…）与单面后缀。

    保留至少 2 字的柜名主体，且不误剥「鞋柜1 / 鞋柜2」等裸编号。
    """
    changed = True
    while changed and s:
        changed = False
        for rx in (_PAREN_FACE_RE, _FACE_MIAN_RE, _FACE_VIEW_RE):
            t = rx.sub("", s)
            if t != s and len(t) >= 2:
                s = t
                changed = True
                break
        if changed:
            continue
        t = _strip_view_suffix(s)
        if t != s:
            s = t
            changed = True
    return s


def name_base(n):
    """单元名的「基名」：剥掉视图类型后缀与单面/同页多面标记，用于判断命名是否真的不一致。

    基名相同、只是带了面/视图后缀的（橱柜A面图 / 橱柜A/B面 / 衣帽间C面（含D面） /
    橱柜A立面+B立面），属「同一柜多面出图」，不是命名冲突；
    基名不同（如「橱柜」vs「餐边柜」被归到一组）才是真不一致。
    """
    s = re.sub(r"\s+", "", n or "")
    return _strip_face_and_view_suffix(s)


def cab_key(name):
    """「图纸名称」归一化：同一柜的多张图框要并到一组。

    只认**显式续页标记**：「（2）」「(续)」「-2」「_2」「续 / 接上页」。
    裸尾数字要求前面还有≥2字修饰（「主卧衣柜2」→「主卧衣柜」），
    这样「鞋柜1 / 鞋柜2」不会被并成同一个柜 —— 那是两个柜，不是续页。
    剥离视图类型后缀与单面/同页多面后缀（A/B面、C面（含D面）、A立面+B立面…），
    落实「同柜多面允许、跨柜同框不合并」。
    """
    s = re.sub(r"\s+", "", name or "")
    if not s:
        return ""
    s = re.sub(r"[（(【\[]\s*(续|接上页|接前页|第?\d+[张页]?)\s*[）)】\]]$", "", s)
    s = re.sub(r"(续|接上页|接前页)$", "", s)
    s = re.sub(r"[-_—·]\d+$", "", s)
    if len(s) > 3:
        t = re.sub(r"\d+$", "", s)
        if len(t) >= 3:
            s = t
    return _strip_face_and_view_suffix(s)


def main():
    if len(sys.argv) < 4:
        raise SystemExit("用法: python page_analysis.py <facts.json> <输出根目录> <图片目录名>")
    facts_path, outdir, imgname = sys.argv[1], sys.argv[2], sys.argv[3]
    imgdir = os.path.join(outdir, imgname)

    facts = json.load(open(facts_path, encoding="utf-8"))
    meta = json.load(open(os.path.join(imgdir, "pages.json"), encoding="utf-8"))
    items = facts["texts"]

    # 整页作废（voids.json 里 void == true）不参与视图完整性判定：
    # 该页的视图不计入所属柜，也不因它缺视图就判 R6（见 redlines.md「不复核区域」）。
    # 实测示例楼盘D ZD-100004：作废的第 1 页没有图纸名称，曾被单独当成一个柜报缺三项视图。
    void_pages = set()
    _vp = os.path.join(outdir, "voids.json")
    if os.path.isfile(_vp):
        try:
            _vd = json.load(open(_vp, encoding="utf-8"))
            for _k, _v in (_vd.get("pages") or {}).items():
                if isinstance(_v, dict) and _v.get("void") is True and str(_k).isdigit():
                    void_pages.add(int(_k))
        except Exception:
            pass

    # 制图栏署名电话是放行项，不进「含手机号」告警
    allowed_phone = {}
    for c in facts.get("contact_hits") or []:
        if c.get("allowed"):
            allowed_phone.setdefault(c.get("page"), set()).add(c["value"])

    # 信息栏「图纸名称」就是该页标题，也是分柜依据，优先于任何启发式
    tb_title = {}
    for r in facts.get("title_block") or []:
        fld = re.sub(r"\s+", "", r["field"])
        if fld != "图纸名称":              # 精确匹配，排除「图纸名称+地址」等同前缀栏
            continue
        v = (r.get("value") or "").strip()
        if not v:
            continue
        if v == fld or v == "图纸名称":
            continue                      # 栏名被当值，不是柜名
        # 错配防护：值是地址/水印长串、或另一个栏名时，不当柜名，回退启发式标题
        # v2.4.1：命中 is_cover() 的非柜体汇总表名（如一楼五金汇总表/全屋颜色表/现场尺寸图）先放行，
        # 底部固定模板栏名均不命中 is_cover()，仍被过滤
        if len(v) > 20 or "@" in v or "【" in v:
            continue
        if not is_cover(v) and (
            _norm_label(v) in BOTTOM_FIXED_LABELS
            or any(k in v for k in ("三视图", "尺寸", "颜色", "五金", "收口", "岔色"))
        ):
            continue
        tb_title.setdefault(r.get("page", 0), v)

    # 图框块属性里的「图纸名称」最可靠（无需坐标配对），按图框 bbox 落到页码。
    # 坐标配对在护墙板页会把图纸名称错配成地址长串或配空，块属性则始终准确。
    attr_title = {}
    for fr in facts.get("frames") or []:
        nm = ((fr.get("attribs") or {}).get("图纸名称") or "").strip()
        b = fr.get("bbox")
        if not nm or not b or nm == "图纸名称":
            continue                      # 栏名被填进属性值，不是柜名
        cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
        for pg in meta["pages"]:
            x0, y0, x1, y1 = pg["bbox"]
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                attr_title[pg["index"]] = nm
                break
    page_title = dict(tb_title)
    page_title.update(attr_title)        # 块属性图纸名称优先于坐标配对

    # OLE 嵌入对象归属：这些页即使矢量内容只剩信息栏，也不算「空图框」——
    # OLE 在抽取时已剥出、报告里再由 HTML 层叠回去，DXF 里当然看不到它的图形
    ole_by_page = {}
    _olep = os.path.join(outdir, "ole", "manifest.json")
    if os.path.isfile(_olep):
        try:
            _om = json.load(open(_olep, encoding="utf-8"))
            _frames = [f for f in (_om.get("frames") or []) if f.get("bbox")]
            for _pg in meta["pages"]:
                _x0, _y0, _x1, _y1 = _pg["bbox"]
                _n = 0
                for _f in _frames:
                    _b = _f["bbox"]
                    _cx = (min(_b[0], _b[2]) + max(_b[0], _b[2])) / 2.0
                    _cy = (min(_b[1], _b[3]) + max(_b[1], _b[3])) / 2.0
                    if _x0 <= _cx <= _x1 and _y0 <= _cy <= _y1:
                        _n += 1
                if _n:
                    ole_by_page[_pg["index"]] = _n
        except Exception as _ex:
            print("OLE 归属计算失败（忽略）：%s" % _ex)

    out = []
    items_by_page = {}
    for it in items:
        items_by_page.setdefault(it.get("page"), []).append(it)
    for pg in meta["pages"]:
        x0, y0, x1, y1 = pg["bbox"]
        inside = [i for i in items if x0 <= i["x"] <= x1 and y0 <= i["y"] <= y1]
        body = [i["t"] for i in inside]

        titles = [i for i in inside
                  if i["h"] >= 85 and len(i["t"]) <= 20
                  and any(k in i["t"] for k in CAB_KWS)
                  and not PHONE.search(i["t"])
                  and not any(k in re.sub(r"\s+", "", i["t"]) for k, _ in VIEW_MAP)]
        titles.sort(key=lambda i: -i["y"])
        if page_title.get(pg["index"]):
            title = page_title[pg["index"]]
        elif titles:
            title = titles[0]["t"].strip()
        else:
            # 没有柜名标题时，用本页的大号视图名拼出页标题（如「下柜平面图 · C面门板图」）
            raw = [re.sub(r"\s+", "", i["t"]) for i in inside
                   if i["h"] >= 85 and len(i["t"]) <= 12 and i["t"].strip().endswith("图")]
            uniq = list(dict.fromkeys(raw))
            title = pg.get("title") or " · ".join(uniq[:3]) or "第%d页" % pg["index"]

        # 图框文字识别（与 audit.py 的 is_frame 标记对齐）
        def is_frame_text(i):
            if "is_frame" in i:
                return bool(i["is_frame"])
            src = i.get("src") or ""
            return "图框" in src or "图框" in (i.get("layer") or "")

        pw, ph = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
        anchor_xs = [
            i["x"] for i in inside
            if _norm_label(i.get("t", "")) in RIGHT_PANEL_ANCHORS
            and i.get("x", x0) >= x0 + 0.72 * pw
        ]
        bottom_right_x = max(x0 + 0.78 * pw, min(anchor_xs) - 0.03 * pw) if anchor_xs else (x0 + 0.78 * pw)

        def is_non_audit_for_door(i):
            if is_frame_text(i):
                return True
            nt = _norm_label(i.get("t", ""))
            if nt in BOTTOM_FIXED_LABELS or "三合一孔位朝外" in nt:
                return True
            ix, iy = i.get("x", 0.0), i.get("y", 0.0)
            if ix <= x0 + 0.05 * pw:
                return True
            if iy <= y0 + 0.08 * ph and ix < bottom_right_x:
                return True
            if nt == "五金" and iy <= y0 + 0.08 * ph and ix < x0 + 0.84 * pw:
                return True
            return False

        # 过滤左侧边缘动态 Filename FIELD 与底部固定栏名，避免污染视图标题与门类证据
        def is_left_or_bottom_frame(i):
            nt = _norm_label(i.get("t", ""))
            if nt in BOTTOM_FIXED_LABELS or "三合一孔位朝外" in nt:
                return True
            ix, iy = i.get("x", 0.0), i.get("y", 0.0)
            if is_frame_text(i) and ix <= x0 + 0.05 * pw:
                return True
            if iy <= y0 + 0.08 * ph and ix < bottom_right_x and is_frame_text(i):
                return True
            return False

        scoped_inside = [i for i in inside if not is_left_or_bottom_frame(i)]
        scoped_body = [i["t"] for i in scoped_inside]
        door_pool = [i["t"] for i in inside if not is_non_audit_for_door(i)]

        phones_all = sorted({PHONE.search(t).group() for t in scoped_body if PHONE.search(t)})
        allow = allowed_phone.get(pg["index"], set())
        phones = [x for x in phones_all if x not in allow]
        phones_allowed = [x for x in phones_all if x in allow]
        notes = [re.sub(r"\s+", " ", t)[:60] for t in scoped_body
                 if any(k in t for k in ("铰链", "灯带", "注：", "台面", "五金"))][:4]

        v = views_of(scoped_body)
        # 尊重 SECTION_SUBSTITUTES_SIDE 开关（默认 False：剖面图不再替代侧视图）
        has_side = "侧视图" in v
        has_section = "剖视图" in v
        side_ok = has_side or (SECTION_SUBSTITUTES_SIDE and has_section)
        side_source = ("侧视图" if has_side
                       else ("剖视图" if (SECTION_SUBSTITUTES_SIDE and has_section) else ""))
        variants = pg.get("variants") or {}
        mk = lambda k, d: "%s/%s" % (imgname, os.path.basename(variants.get(k, d)))
        out.append({
            "idx": pg["index"],
            "ole_count": ole_by_page.get(pg["index"], 0),
            "img": mk("day", pg["img"]),
            "variants": {"night": mk("night", pg["img"]),
                         "blue": mk("blue", pg["img"]),
                         "day": mk("day", pg["img"])},
            "title": title,
            "views": v,
            # 「图纸名称」栏值本身可能含「平面图/立面图」字样（如「橱柜石材平面图」），
            # 它是单元名不是视图标题，收集视图命中时要排除，否则会污染「多种写法」。
            "view_hits": view_hits(
                [i for i in (items_by_page.get(pg["index"]) or inside)
                 if not is_left_or_bottom_frame(i)
                 and (i.get("t") or "").strip() != (page_title.get(pg["index"]) or "").strip()],
                (x0, y0, x1, y1)),
            # v2.4.1：严格排除 is_frame 与底部固定栏名/底部非审核区/左侧边缘，避免把「柜门颜色」「柜体/柜门岔色」当门类证据
            "door_evidence": sorted({re.sub(r"\s+", "", t) for t in door_pool
                                     if any(k in re.sub(r"\s+", "", t) for k in DOOR_EVIDENCE)})[:6],
            "has_side": has_side,
            "has_section": has_section,
            "side_ok": side_ok,
            "side_source": side_source,
            # v2.4.1：E1 字高审核已停用，不再输出逐页小字告警
            "small_text_deprecated": True,
            "small_count": 0,
            "small_body_count": 0,
            "small_samples": [],
            "small_heights": [],
            "phones": phones,
            "phones_allowed": phones_allowed,
            "notes": notes,
        })

    # ---------- 以「图纸名称」为唯一分组依据，跨页合并为检查单元（2026-12-12 口径） ----------
    # 不按单页判、不假设视图同页：同一图纸名称的所有页（可分散在多张图框）合成一个检查单元。
    # 没有图纸名称的页不单独成单元（避免把无标题页误当柜报缺视图），统一归入「未归属页」。
    groups, order, unassigned = {}, [], []
    for p in out:
        nm = (page_title.get(p["idx"]) or "").strip()
        if not nm:
            p["cabinet"] = ""
            p["cabinet_source"] = "unassigned"
            p["cabinet_kind"] = "unassigned"
            unassigned.append({"page": p["idx"], "title": p["title"],
                               "reason": "信息栏「图纸名称」为空，无法归属到任何检查单元"})
            continue
        key, src, cab = cab_key(nm), "title_block", nm
        p["cabinet"] = cab
        p["cabinet_source"] = src
        p["cabinet_kind"] = "cover" if is_cover(cab) else "cabinet"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(p)

    # 读取 facts.json 中已匹配的局部口径覆盖（R6 柜级参数）
    active_overrides = facts.get("active_overrides") or []
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import overrides as _ovr

    r6_effects_by_oid = {}
    cabinets = []
    for n, key in enumerate(sorted(order, key=lambda k: groups[k][0]["idx"]), 1):
        pages = groups[key]
        # 作废页不计视图、不参与判定
        live = [p for p in pages if p["idx"] not in void_pages]
        views = []
        for p in live:
            for v in p["views"]:
                if v not in views:
                    views.append(v)
        raw_flags = view_flags(views)
        cab_name = pages[0]["cabinet"]
        kind = "cover" if is_cover(cab_name) else "cabinet"
        judgeable = kind == "cabinet" and bool(live)
        door_texts = []
        for p in live:
            door_texts.extend(p.get("door_evidence") or [])
        raw_has_door, raw_door_assumed = cabinet_has_door(cab_name, door_texts)
        raw_req = required_views(cab_name, raw_has_door) if judgeable else []
        raw_missing = [VIEW_CN[k] for k in raw_req if not raw_flags.get(k)] if judgeable else []
        raw_complete = (not raw_missing) if judgeable else None

        # 应用 R6 柜级局部口径覆盖（严格按 cabinet_keywords 过滤，保留双轨原值）
        flags = dict(raw_flags)
        has_door, door_assumed = raw_has_door, raw_door_assumed
        req = list(raw_req)
        side_src = ("侧视图" if "侧视图" in views
                    else ("剖视图" if (SECTION_SUBSTITUTES_SIDE and "剖视图" in views) else ""))
        applied_exempt_views = []
        cab_override_ids = []

        if judgeable and active_overrides:
            live_titles = [p.get("cabinet") or p.get("title") or "" for p in live]
            r6_ovr = _ovr.match_cabinet_r6_overrides(active_overrides, cab_name, live_titles)
            low_targets = [t.lower() for t in ([cab_name] + live_titles) if t]

            # 1) force_no_door_keywords：命中柜名/图纸名称时强制 has_door = False
            if has_door and r6_ovr["force_no_door_keywords"]:
                for entry in r6_ovr["force_no_door_keywords"]:
                    kw, oid = entry["value"], entry["override_id"]
                    if any(kw.lower() in t for t in low_targets):
                        has_door = False
                        door_assumed = False
                        req = required_views(cab_name, False)
                        if oid not in cab_override_ids:
                            cab_override_ids.append(oid)
                        r6_effects_by_oid.setdefault(oid, []).append({
                            "clause": "R6",
                            "target": "cabinet:%s" % cab_name,
                            "cabinet": cab_name,
                            "pages": [q["idx"] for q in live],
                            "detail": "柜「%s」命中 force_no_door_keywords「%s」，按无柜门重算必需视图" % (cab_name, kw),
                        })
                        break

            # 2) section_substitutes_side：标量覆写当前柜及对应页剖面代侧视开关
            sec_sub = r6_ovr["section_substitutes_side"]
            if sec_sub is not None:
                eff_sec_sub = bool(sec_sub["value"])
                oid = sec_sub["override_id"]
                eff_side = ("侧视图" in views) or (eff_sec_sub and "剖视图" in views)
                flags["side"] = eff_side
                side_src = ("侧视图" if "侧视图" in views
                            else ("剖视图" if (eff_sec_sub and "剖视图" in views) else ""))
                for p in live:
                    p["side_ok"] = bool(p.get("has_side")) or (eff_sec_sub and bool(p.get("has_section")))
                    p["side_source"] = ("侧视图" if p.get("has_side")
                                        else ("剖视图" if (eff_sec_sub and p.get("has_section")) else ""))
                if eff_side != raw_flags["side"]:
                    if oid not in cab_override_ids:
                        cab_override_ids.append(oid)
                    r6_effects_by_oid.setdefault(oid, []).append({
                        "clause": "R6",
                        "target": "cabinet:%s" % cab_name,
                        "cabinet": cab_name,
                        "pages": [q["idx"] for q in live],
                        "detail": "柜「%s」启用 section_substitutes_side=%s（侧视判定 %s -> %s）"
                                  % (cab_name, eff_sec_sub, raw_flags["side"], eff_side),
                    })

            # 3) exempt_views：仅剔除允许免除的视图（结构图/剖面图/侧视图）
            for entry in r6_ovr["exempt_views"]:
                view_cn, oid = entry["value"], entry["override_id"]
                if view_cn not in _ovr.ALLOWED_R6_EXEMPT_VIEWS:
                    continue
                match_keys = [k for k in req if VIEW_CN.get(k) == view_cn]
                if match_keys:
                    req = [k for k in req if VIEW_CN.get(k) != view_cn]
                    if view_cn not in applied_exempt_views:
                        applied_exempt_views.append(view_cn)
                    if oid not in cab_override_ids:
                        cab_override_ids.append(oid)
                    r6_effects_by_oid.setdefault(oid, []).append({
                        "clause": "R6",
                        "target": "cabinet:%s" % cab_name,
                        "cabinet": cab_name,
                        "pages": [q["idx"] for q in live],
                        "detail": "柜「%s」豁免必需视图「%s」" % (cab_name, view_cn),
                    })

        missing = [VIEW_CN[k] for k in req if not flags.get(k)] if judgeable else []
        complete = (not missing) if judgeable else None

        # 跨页汇总：每个视图落在哪几页（不假设同页）、重复、标题异常、命名不一致
        view_pages = {}
        view_variants = {}
        anomalies = []
        for p in live:
            for name, recs in (p.get("view_hits") or {}).items():
                for rec in recs:
                    view_pages.setdefault(name, []).append(p["idx"])
                    view_variants.setdefault(name, []).append(rec["text"])
                # 只有「同一写法」重复出现才算可疑；「俯视图 / 上柜俯视图」是同一视图的
                # 不同写法（上柜/下柜分标），不是重复出图 —— 归到 view_variants 里提示。
                texts_norm = [re.sub(r"\s+", "", r["text"]) for r in recs]
                dup_same = {t for t in texts_norm if texts_norm.count(t) > 1}
                if dup_same:
                    anomalies.append({
                        "kind": "视图标题重复", "view": name, "page": p["idx"],
                        "detail": "同一页重复出现「%s」标题 %d 次，需确认是否重复出图或标题误写"
                                  % ("、".join(sorted(dup_same)),
                                     sum(texts_norm.count(t) for t in dup_same)),
                        "positions": [[r["x"], r["y"]] for r in recs]})
                for rec in recs:
                    if rec.get("outside"):
                        anomalies.append({
                            "kind": "视图标题在图框外", "view": name, "page": p["idx"],
                            "detail": "标题「%s」坐标落在页框外" % rec["text"],
                            "positions": [[rec["x"], rec["y"]]]})
        view_pages = {k: sorted(set(v)) for k, v in view_pages.items()}
        duplicates = [{"view": k, "pages": v, "count": len(v)}
                      for k, v in sorted(view_pages.items()) if len(v) > 1]
        # 同一视图的多种写法（俯视图 / 上柜俯视图 / 下柜平面）：只提示，不算冲突
        view_variants = {k: sorted(set(v)) for k, v in view_variants.items()
                         if len(set(v)) > 1}
        # 命名：先按「基名」（剥视图后缀 + 剥 A面/B面）比较 —— 基名不同才是真命名不一致；
        # 基名相同、只是带了面/视图后缀的，属「同一柜多面出图」，单独作为信息项。
        bases = sorted({name_base(p.get("cabinet")) for p in pages if p.get("cabinet")})
        face_names = sorted({(p.get("cabinet") or "").strip() for p in pages if p.get("cabinet")})
        naming = bases if len(bases) > 1 else []
        faceted = face_names if len(face_names) > 1 else []
        for p in pages:
            p["cabinet_no"] = n
            p["cabinet_kind"] = kind
            p["cabinet_pages"] = [q["idx"] for q in pages]
            p["cabinet_views"] = views
            p["cabinet_missing"] = missing
            p["cabinet_has_door"] = has_door
            p["cabinet_void"] = p["idx"] in void_pages
        cab_rec = {
            "no": n,
            "name": cab_name,
            "key": key,
            "kind": kind,
            "judgeable": judgeable,
            "source": pages[0]["cabinet_source"],
            "pages": [q["idx"] for q in pages],
            "judged_pages": [q["idx"] for q in live],
            "void_pages": [q["idx"] for q in pages if q["idx"] in void_pages],
            "page_count": len(pages),
            "views": views,
            "view_pages": view_pages,
            "has": flags,
            "required": [VIEW_CN[k] for k in req],
            "missing": missing,
            "complete": complete,
            "duplicates": duplicates,
            "view_variants": view_variants,
            "naming_inconsistent": naming,
            "face_pages": faceted,
            "anomalies": anomalies,
            "has_door": has_door,
            "door_assumed": door_assumed,
            "kitchen": is_kitchen_cabinet(cab_name),
            "side_ok": flags["side"],
            "side_source": side_src,
            "multi_sheet": len(pages) > 1,
            "suspect_multi_cabinet": judgeable and len(pages) > 4,
        }
        if cab_override_ids:
            cab_rec["raw_required"] = [VIEW_CN[k] for k in raw_req]
            cab_rec["raw_missing"] = raw_missing
            cab_rec["raw_complete"] = raw_complete
            cab_rec["exempt_views"] = applied_exempt_views
            cab_rec["override_ids"] = cab_override_ids
            cab_rec["overridden"] = True
        cabinets.append(cab_rec)

    path = os.path.join(outdir, "pages_analysis.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)

    # 图框外（原图区 page==0）的视图标题：不属于任何检查单元，但属「位置异常」，单独列出
    orphan_views = []
    for name, recs in view_hits(items_by_page.get(0) or []).items():
        for rec in recs:
            orphan_views.append({"kind": "视图标题在图框外（原图区）", "view": name,
                                 "page": 0, "text": rec["text"],
                                 "positions": [[rec["x"], rec["y"]]]})

    cab_path = os.path.join(outdir, "cabinets.json")
    with open(cab_path, "w", encoding="utf-8") as fh:
        json.dump({
            "rule": "以「图纸名称」为唯一分组依据，同一图纸名称的所有页（可跨多张图框）合并为一个"
                    "检查单元；不按单页判、不假设视图同页。门图≡立面图；必需：俯视图+立面图+侧视图；"
                    "带柜门的柜体另需结构图+剖面图；橱柜不要求结构图（2026-12-12）",
            "cabinets": cabinets,
            "unassigned_pages": unassigned,
            "orphan_views": orphan_views,
        }, fh, ensure_ascii=False, indent=1)

    # ---------- 视图完整性检查结果（人读 + 机读） ----------
    units = []
    for c in cabinets:
        if not c["judgeable"]:
            continue
        u = {
            "no": c["no"], "name": c["name"], "pages": c["pages"],
            "judged_pages": c["judged_pages"], "void_pages": c["void_pages"],
            "required": c["required"], "found": c["views"],
            "view_pages": c["view_pages"], "missing": c["missing"],
            "complete": c["complete"], "duplicates": c["duplicates"],
            "view_variants": c["view_variants"],
            "naming_inconsistent": c["naming_inconsistent"],
            "face_pages": c["face_pages"],
            "anomalies": c["anomalies"],
            "has_door": c["has_door"], "kitchen": c["kitchen"],
        }
        if c.get("override_ids"):
            u["raw_required"] = c["raw_required"]
            u["raw_missing"] = c["raw_missing"]
            u["raw_complete"] = c["raw_complete"]
            u["exempt_views"] = c["exempt_views"]
            u["override_ids"] = c["override_ids"]
            u["overridden"] = True
        units.append(u)
    exempt_covers = [
        {
            "no": c["no"],
            "name": c["name"],
            "pages": c["pages"],
            "void_pages": c["void_pages"],
            "reason": "非柜体/汇总表/花色表页（kind=cover），免 R6 视图检查与 A2 留白判定",
        }
        for c in cabinets
        if c.get("kind") == "cover"
    ]
    integrity = {
        "rule": "跨页检索汇总，按图纸名称立检查单元；缺任一必需视图即判不完整",
        "units": units,
        "exempt_cover_pages": exempt_covers,
        "unassigned_pages": unassigned,
        "orphan_views": orphan_views,
    }
    with open(os.path.join(outdir, "view-integrity.json"), "w", encoding="utf-8") as fh:
        json.dump(integrity, fh, ensure_ascii=False, indent=1)

    # 回写 R6 实际生效的 applied_effects 到 facts.json（及同目录 facts_summary.json）
    if active_overrides:
        changed_facts = False
        for ovr in active_overrides:
            if not isinstance(ovr, dict):
                continue
            oid = str(ovr.get("id") or "")
            old_effs = ovr.get("applied_effects") or []
            kept_effs = [eff for eff in old_effs if not (isinstance(eff, dict) and eff.get("clause") == "R6")]
            new_r6 = r6_effects_by_oid.get(oid) or []
            merged_effs = kept_effs + new_r6
            if merged_effs != old_effs:
                ovr["applied_effects"] = merged_effs
                changed_facts = True
        if changed_facts:
            facts["active_overrides"] = active_overrides
            with open(facts_path, "w", encoding="utf-8") as fh:
                json.dump(facts, fh, ensure_ascii=False, indent=1)
            summary_path = os.path.join(os.path.dirname(os.path.abspath(facts_path)), "facts_summary.json")
            if os.path.isfile(summary_path):
                try:
                    sm = json.load(open(summary_path, encoding="utf-8"))
                    if isinstance(sm, dict):
                        sm["active_overrides"] = active_overrides
                        with open(summary_path, "w", encoding="utf-8") as fh:
                            json.dump(sm, fh, ensure_ascii=False, indent=1)
                except Exception as _ex:
                    print("facts_summary.json R6 回写失败（忽略）：%s" % _ex)

    md = ["# 视图完整性检查结果", "",
          "> 以「图纸名称」为唯一分组依据；同一名称的所有页跨图框合并为一个检查单元。", ""]
    for u in integrity["units"]:
        md.append("## 单元 %d · %s" % (u["no"], u["name"]))
        md.append("")
        md.append("- 页：%s%s" % ("、".join("第%d页" % p for p in u["pages"]),
                                 ("（作废页 %s 不计）" % "、".join("第%d页" % p for p in u["void_pages"]))
                                 if u["void_pages"] else ""))
        md.append("- 必需：%s" % " + ".join(u["required"]))
        md.append("- 已找到：%s" % ("、".join(
            "%s（%s）" % (v, "、".join("第%d页" % p for p in u["view_pages"].get(v, [])))
            for v in u["found"]) or "无"))
        md.append("- 缺失：%s" % ("、".join(u["missing"]) if u["missing"] else "无 → 完整"))
        if u.get("override_ids"):
            raw_m = "、".join(u.get("raw_missing") or []) or "无"
            ex_v = "、".join(u.get("exempt_views") or [])
            extra_ex = ("；豁免视图：%s" % ex_v) if ex_v else ""
            md.append("- 局部口径覆盖（R6）：规则 %s%s（主标准原缺失：%s）"
                      % ("、".join(u["override_ids"]), extra_ex, raw_m))
        if u["duplicates"]:
            md.append("- 重复：%s" % "；".join(
                "%s 出现在 %s" % (d["view"], "、".join("第%d页" % p for p in d["pages"]))
                for d in u["duplicates"]))
        if u["view_variants"]:
            md.append("- 同一视图多种写法：%s" % "；".join(
                "%s → %s" % (k, " / ".join(v)) for k, v in u["view_variants"].items()))
        if u["face_pages"]:
            md.append("- 同一柜多面出图（各页名称）：%s" % " / ".join(u["face_pages"]))
        if u["naming_inconsistent"]:
            md.append("- 命名不一致（基名不同）：%s" % " / ".join(u["naming_inconsistent"]))
        if u["anomalies"]:
            md.append("- 位置/标题异常：")
            for a in u["anomalies"]:
                md.append("  - [%s] %s（第%s页）" % (a["kind"], a["detail"], a["page"]))
        md.append("")
    if exempt_covers:
        md.append("## 已豁免的非柜体/汇总表页")
        md.append("")
        md.append("> 以下页面命中非柜体/汇总表/花色表词表（`kind = \"cover\"`，`judgeable = false`），免 R6 视图完整性检查与 A2 留白判定。")
        md.append("")
        for ec in exempt_covers:
            pg_str = "、".join("第%d页" % p for p in ec["pages"])
            void_note = ("（其中作废页 %s）" % "、".join("第%d页" % p for p in ec["void_pages"])) if ec["void_pages"] else ""
            md.append("- 单元 %d · %s（%s%s）" % (ec["no"], ec["name"], pg_str, void_note))
        md.append("")
    if unassigned:
        md.append("## 未归属页（信息栏无图纸名称，不参与判定）")
        md.append("")
        for u in unassigned:
            md.append("- 第%d页（页标题：%s）" % (u["page"], u["title"]))
        md.append("")
    if orphan_views:
        md.append("## 图框外的视图标题（位置异常）")
        md.append("")
        for o in orphan_views:
            md.append("- %s「%s」在 %s" % (o["view"], o["text"], o["positions"]))
        md.append("")
    with open(os.path.join(outdir, "view-integrity.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))

    print("=== 视图完整性检查（按图纸名称跨页合并）===")
    for c in cabinets:
        if not c["judgeable"]:
            print("  单元%d %-16s %s → 已豁免（非柜体/汇总表或作废）" % (c["no"], c["name"][:14], c["pages"]))
            continue
        print("  单元%d %s" % (c["no"], c["name"]))
        print("     页：%s%s" % ("、".join("第%d页" % x for x in c["pages"]),
                                "｜作废页不计：%s" % "、".join("第%d页" % x for x in c["void_pages"])
                                if c["void_pages"] else ""))
        print("     已找到：%s" % ("、".join(
            "%s(第%s页)" % (v, "、".join(str(p) for p in c["view_pages"].get(v, [])))
            for v in c["views"]) or "无"))
        print("     缺失：%s" % ("、".join(c["missing"]) if c["missing"] else "无 → 完整"))
        if c["duplicates"]:
            print("     重复：%s" % "；".join("%s × 第%s页" % (d["view"], "、".join(str(p) for p in d["pages"]))
                                            for d in c["duplicates"]))
        if c["view_variants"]:
            print("     同一视图多种写法：%s" % "；".join(
                "%s → %s" % (k, " / ".join(v)) for k, v in c["view_variants"].items()))
        if c["face_pages"]:
            print("     同一柜多面出图：%s" % " / ".join(c["face_pages"]))
        if c["naming_inconsistent"]:
            print("     命名不一致（基名不同）：%s" % " / ".join(c["naming_inconsistent"]))
        for a in c["anomalies"]:
            print("     异常：[%s] %s（第%s页）" % (a["kind"], a["detail"], a["page"]))
    if unassigned:
        print("  未归属页（无图纸名称，不判）：%s"
              % "、".join("第%d页" % u["page"] for u in unassigned))
    if orphan_views:
        print("  图框外视图标题（位置异常）：%s"
              % "、".join("%s@第%s页" % (o["view"], o["page"]) for o in orphan_views))
    print("→ %s" % path)
    print("→ %s" % cab_path)
    print("→ %s" % os.path.join(outdir, "view-integrity.json"))
    print("→ %s" % os.path.join(outdir, "view-integrity.md"))


if __name__ == "__main__":
    main()
