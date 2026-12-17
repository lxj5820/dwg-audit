# -*- coding: utf-8 -*-
"""由 report.json + pages_analysis.json 生成可视化验收报告 HTML。

用法:
    python build_html.py <工作目录> <report.json> <输出.html> [--single] [--redact]

页面图片路径按 pages_analysis.json 里的相对路径解析（相对工作目录），
再换算成相对 HTML 的位置，因此图片可以放在 img/ 子目录里。

`--single`：把全部矢量图与位图以 data URI 内联，产出一个**自包含单文件 HTML**——
发给别人不用带 img/ 目录，双击即看。同一张图只编码一次（存在 IMG 表里，
img 标签只存 key），否则 src 与 data-* 属性会把同一份 base64 存两三遍。

`--redact`：对外脱敏输出版（可选，默认仍是内部完整版）。省略原图矢量页、标注图、
OLE 位图与复核截图，正文替换已知敏感值/号码/单号/人员姓名，只保留审核结论、
审核模型标签和由坐标生成的空白问题位置示意；写出前会做残留自检。
可被其他模块 import，导入时不解析参数、不读写文件。
"""
import sys, os, json, html, re, base64, time

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import review_meta  # noqa: E402
import report_privacy  # noqa: E402

USAGE = ("用法: python build_html.py <工作目录> <report.json> <输出.html> [--single] "
         "[--redact] [--engine cadcraft|oda] [--review-model 名称 [--review-version 版本] | "
         "--review-provenance 来源.json | --review-result 外部结果.json | --review-rule-only] "
         "[--allow-stale-report]")


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3:
        print("缺少参数。" + USAGE)
        return 2
    workdir, report_path, out_path = args[0], args[1], args[2]
    workdir = os.path.abspath(workdir)
    if not os.path.isdir(workdir):
        print("工作目录不存在：%s" % workdir)
        print(USAGE)
        return 2
    extra_in = list(args[3:])
    pages_path = os.path.join(workdir, "pages_analysis.json")


    def _load_json(path, what, need=True):
        """读 JSON：缺文件或格式错时给出中文提示，别甩一屏堆栈。"""
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            print("%s 不存在：%s" % (what, path))
        except json.JSONDecodeError as _ex:
            print("%s 不是合法 JSON：%s（第 %d 行第 %d 列）"
                  % (what, path, _ex.lineno, _ex.colno))
        if need:
            print("先跑 workflow/run_all.py 生成缺的中间文件，再出报告。")
            sys.exit(2)
        return None


    R = _load_json(report_path, "report.json")
    P = _load_json(pages_path, "pages_analysis.json")
    out_dir = os.path.dirname(os.path.abspath(out_path))

    # OLE 嵌入对象（ole_overlay.py 产出的页面内相对位置），缺文件就当没有
    OLE_PAGES = {}
    _olejson = os.path.join(workdir, "ole_pages.json")
    if os.path.isfile(_olejson):
        try:
            for _it in json.load(open(_olejson, encoding="utf-8")).get("pages", []):
                OLE_PAGES[int(_it.get("page") or 0)] = _it.get("ole") or []
        except Exception as _ex:
            print("ole_pages.json 读取失败（忽略）：", _ex)

    # 打叉作废区域（voids.py 产出）：这些页不参与判定，报告末尾单独列出
    VOIDS = []
    VOID_PAGES = {}
    _voidjson = os.path.join(workdir, "voids.json")
    if os.path.isfile(_voidjson):
        try:
            _vd = json.load(open(_voidjson, encoding="utf-8"))
            VOIDS = _vd.get("voids") or []
            VOID_PAGES = {int(k): v for k, v in (_vd.get("pages") or {}).items()}
        except Exception as _ex:
            print("voids.json 读取失败（忽略）：", _ex)

    _extra_args = list(extra_in)
    try:
        _extra_args, REVIEW_SPEC = review_meta.consume_cli_args(_extra_args)
    except review_meta.ReviewMetaError as _ex:
        print("参数错误：%s" % _ex)
        sys.exit(2)
    ALLOW_STALE_REPORT = "--allow-stale-report" in _extra_args
    _extra_args = [a for a in _extra_args if a != "--allow-stale-report"]
    REDACT = "--redact" in _extra_args
    _extra_args = [a for a in _extra_args if a != "--redact"]

    SINGLE = any(a in ("--single", "--inline") for a in _extra_args)
    # 转换引擎可以显式传入（--engine cadcraft|oda|auto），否则按环境变量/facts 自动判断
    ENGINE_ARG = ""
    _args = list(_extra_args)
    for _i, _a in enumerate(_args):
        if _a == "--engine" and _i + 1 < len(_args):
            ENGINE_ARG = _args[_i + 1]
        elif _a.startswith("--engine="):
            ENGINE_ARG = _a.split("=", 1)[1]
    # 单文件模式下 img 的初始 src 用 1×1 透明图占位，真实地址由 JS 从 IMG 表取
    PLACEHOLDER = ("data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAA"
                   "AAAAABAAEAAAIBRAA7")
    IMG_MAP = {}
    _url_cache = {}


    def _data_uri(path):
        ext = os.path.splitext(path)[1].lower()
        mime = {".svg": "image/svg+xml", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(
                    ext, "application/octet-stream")
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as _ex:            # 图片被挪走/清理掉了也别让整份报告崩掉
            print("图片读取失败，该处留空：%s（%s）" % (path, _ex))
            return ""
        return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


    def img_url(rel):
        """pages_analysis 里的相对路径 → 相对 HTML 的 URL；单文件模式下 → IMG 表的 key。"""
        ap = rel if os.path.isabs(rel) else os.path.join(workdir, rel)
        if not SINGLE:
            u = os.path.relpath(ap, out_dir).replace("\\", "/")
            return u if u.startswith(".") else "./" + u
        if ap not in _url_cache:
            key = "i%d" % len(IMG_MAP)
            IMG_MAP[key] = _data_uri(ap)
            _url_cache[ap] = key
        return _url_cache[ap]

    e = html.escape

    # ---- 单文件模式的矢量图去重 ----
    # 同一页原本有三套配色 SVG（day/night/blue），标注后再来三份，几何完全一样，
    # 单文件报告于是把同一份底图内联 6 遍（base64 还要再胀 33%），17–52MB 大半耗在这里。
    # 现在每页只内联 1 份几何：颜色类规则搬进页面样式表、按主题分派，背景交给容器，
    # 标注框作为 SVG 内的一层叠加（dwg-mk）由 CSS 显隐，体积降到原来的 1/6 上下。
    HERE = os.path.dirname(os.path.abspath(__file__))
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from themes import lift_for_dark, deepen_for_light, BP_INK, STROKE_PX  # noqa: E402
    except Exception:                     # 单独拷走 build_html.py 时的兜底：颜色原样返回
        lift_for_dark = deepen_for_light = lambda c, *a, **k: c
        BP_INK = "#bcd9f2"
        STROKE_PX = {"night": 1.0, "blue": 1.0, "day": 1.15}

    _SVG_STYLE_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.S)
    _CSS_RULE_RE = re.compile(r"\.([A-Za-z0-9_-]+)\s*\{([^}]*)\}")
    _CSS_COLOR_RE = re.compile(r"(stroke|fill)\s*:\s*(#[0-9a-fA-F]{3,6})")
    _CSS_WIDTH_RE = re.compile(r"stroke-width\s*:\s*[^;}]+")
    _RECT_TAG_RE = re.compile(r"<rect\b[^>]*/>", re.S)


    def _drop_bg_rect(svg):
        """去掉 SVG 自带的整幅背景 rect：底色改由 .pg-img 按主题给，切主题不用改 SVG。"""
        def rep(m):
            tag = m.group(0)
            if re.search(r"\bclass=", tag):
                return tag
            if (re.search(r'\bx="0(?:\.0*)?"', tag) and re.search(r'\by="0(?:\.0*)?"', tag)
                    and "fill=" in tag):
                return ""
            return tag
        return _RECT_TAG_RE.sub(rep, svg)


    def _theme_body(body, key):
        """把一条颜色规则改成某主题下的取值。

    底图内联的是 night 变体（渲染管线已做 lift_for_dark），所以 night 主题原样用；
    day 由它压暗近似 deepen_for_light，blue 统一换蓝图色，线宽按 themes.STROKE_PX 调。
    """
        if key == "night":
            return body
        if key == "day":
            body = _CSS_COLOR_RE.sub(lambda m: "%s: %s" % (m.group(1), deepen_for_light(m.group(2))), body)
        elif key == "blue":
            body = _CSS_COLOR_RE.sub(lambda m: "%s: %s" % (m.group(1), BP_INK), body)
        if "stroke: none" not in body:       # 纯填充类不动线宽
            body = _CSS_WIDTH_RE.sub("stroke-width: %spx" % STROKE_PX.get(key, 1.0), body)
        return body


    def _svg_inline(path, prefix):
        """单页 SVG → (可内联的标记, 该页的主题 CSS)。

    类名与 id 加页前缀：同一份 HTML 里多页同名类会互相串色，同名 id 会指向别人的定义。
    """
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        rules = {}
        for sm in _SVG_STYLE_RE.finditer(src):
            for rm in _CSS_RULE_RE.finditer(sm.group(1)):
                rules[rm.group(1)] = rm.group(2).strip()
        body = _SVG_STYLE_RE.sub("", src)
        body = re.sub(r"<defs>\s*</defs>", "", body)
        body = _drop_bg_rect(body)
        body = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", body)
        if rules:
            body = re.sub(r'class="([^"]+)"',
                          lambda m: 'class="%s"' % " ".join(prefix + "-" + c for c in m.group(1).split()),
                          body)
        if re.search(r'\bid="', body):
            body = re.sub(r'\bid="([^"]+)"', lambda m: 'id="%s-%s"' % (prefix, m.group(1)), body)
            body = re.sub(r'(url\(#|xlink:href="#)([^)"]+)',
                          lambda m: m.group(1) + prefix + "-" + m.group(2), body)
        css = []
        for key in ("night", "blue", "day"):
            for cls, rule in rules.items():
                sel = 'body[data-theme="%s"] .%s-%s' % (key, prefix, cls)
                if key == "day":             # 白底线稿 = 白底彩 + 灰度滤镜，不另存一套颜色
                    sel += ',body[data-theme="mono"] .%s-%s' % (prefix, cls)
                css.append("%s{%s}" % (sel, _theme_body(rule, key)))
        body = _compact_d(body)
        body, _dup = _dedupe_paths(body, prefix)
        if _dup:
            SVG_STATS["dup_paths"] += _dup
        return body.strip(), "\n".join(css)


    def _mark_overlay(marked_path, base_path):
        """标注图 = 底图 + 插入在 </svg> 前的框/圆/编号，只取插入的那一段做叠加层。

    返回:
        str (非空): 成功提取的叠加层 SVG 片段
        "" (空串): 标注图与底图完全一致（该页无问题框，无需回退）
        None: 无法匹配或读取失败（需回退整图模式）
    """
        try:
            with open(base_path, encoding="utf-8", errors="replace") as fh:
                base = fh.read()
            with open(marked_path, encoding="utf-8", errors="replace") as fh:
                marked = fh.read()
        except OSError:
            return None
        pos = base.rfind("</svg>")
        if pos < 0:
            return None
        head = base[:pos]
        if not marked.startswith(head):
            return None
        mpos = marked.rfind("</svg>")           # 末尾换行/空白差异不算改动，只认 </svg> 之前的插入段
        if mpos < len(head):
            return None
        frag = marked[len(head):mpos].strip()
        if not frag:
            return ""
        return frag if "<" in frag else None


    _PATH_TAG_RE = re.compile(r"<path\b[^>]*/>")
    _D_ATTR_RE = re.compile(r'\bd="([^"]*)"')
    SVG_STATS = {"dup_paths": 0}


    _HV_D_RE = re.compile(r"l(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)(?=\s*[A-Za-z]|\s*$)")


    def _hv(m):
        """`l 0 Y` -> `v Y`、`l X 0` -> `h X`：轴对齐线段用单参数命令，省几个字节且完全等价。

    只在后面紧跟命令字母或字符串结束时替换，避免把隐式重复坐标误并进单参数命令。
    """
        a, b = m.group(1), m.group(2)
        if a.lstrip("-").strip("0.") == "":
            return "v" + b
        if b.lstrip("-").strip("0.") == "":
            return "h" + a
        return m.group(0)


    def _compact_d(body):
        """路径命令紧凑化：只删空白，不动任何数值。

    例：`M 353252 503673 l -119184 0` -> `M353252 503673l-119184 0`，几何完全等价。
    """
        def rep(m):
            d = m.group(1)
            d = re.sub(r"([MmLlHhVvCcSsQqTtAaZz])[\s,]+", r"\1", d)
            d = re.sub(r"(?<=[\d.])\s+-(?=[\d.])", "-", d)
            d = re.sub(r"\s{2,}", " ", d)
            d = _HV_D_RE.sub(_hv, d)          # l0 Y -> vY，lX 0 -> hX（相对坐标，等价）
            return 'd="%s"' % d.strip()
        return _D_ATTR_RE.sub(rep, body)


    def _dedupe_paths(body, prefix):
        """同页里 d 与属性完全相同的 <path> 只留一份，其余改成 <use> 引用。

    只在「没有 transform、只有一个 <g> 包裹层」时启用：这种结构下所有 path 共享同一套
    坐标，<use> 克隆出来的图形与原件一致；一旦有分组变换就整页跳过，宁可大一点也别串位。
    返回 (新 body, 被替换掉的 path 个数)。
    """
        if "transform=" in body or body.count("<g ") > 1:
            return body, 0
        tags = _PATH_TAG_RE.findall(body)
        if len(tags) < 2:
            return body, 0
        seen = {}
        for t in tags:
            seen[t] = seen.get(t, 0) + 1
        dupes = set(t for t, c in seen.items() if c > 1)
        if not dupes:
            return body, 0
        ids, n = {}, 0

        def rep(m):
            nonlocal n
            tag = m.group(0)
            if tag not in dupes:
                return tag
            if tag in ids:
                n += 1
                return '<use href="#%s"/>' % ids[tag]
            gid = "%s-p%d" % (prefix, len(ids) + 1)
            ids[tag] = gid
            return tag.replace("<path ", '<path id="%s" ' % gid, 1)

        return _PATH_TAG_RE.sub(rep, body), n


    def _rel_abs(rel):
        """pages_analysis 里的相对路径 → 工作目录下的绝对路径（裸文件名回退到 img/）。"""
        ap = rel if os.path.isabs(rel) else os.path.join(workdir, rel)
        if os.path.isfile(ap):
            return ap
        alt = os.path.join(workdir, "img", os.path.basename(rel))
        return alt if os.path.isfile(alt) else ap


    # ---- 容错：缺失字段给默认值，避免 report.json 少写一项就崩 ----
    META_DEFAULT = {"file": "未命名.dwg", "format": "-", "size": "-", "entities": "-",
                    "layers": "-", "texts": "-", "dims": "-", "pages": len(P),
                    "date": "", "source": "深化图纸输出标准（一～九）"}
    meta = {**META_DEFAULT, **{k: v for k, v in (R.get("meta") or {}).items() if v not in (None, "")}}
    R["meta"] = meta

    # ---- 审核模型来源：只认显式声明/外部返回值，不推断报告生成器的模型 ----
    try:
        REVIEW_SOURCE = review_meta.workdir_source_info(workdir, R)
        REVIEW_PROV, _review_warns = review_meta.resolve_provenance(
            workdir, R, REVIEW_SPEC, root=os.path.dirname(_THIS_DIR),
            source_info=REVIEW_SOURCE)
    except review_meta.ReviewMetaError as _ex:
        print("审核模型参数错误：%s" % _ex)
        sys.exit(2)
    for _rw in _review_warns:
        print("[审核模型] %s" % _rw)
    try:
        review_meta.check_stale_report(workdir, report_path, REVIEW_PROV,
                                       allow_stale=ALLOW_STALE_REPORT,
                                       source_info=REVIEW_SOURCE)
    except review_meta.ReviewMetaError as _ex:
        print("报告未生成：%s" % _ex)
        sys.exit(2)
    REVIEW_MODEL_HTML = review_meta.render_model_html(REVIEW_PROV)
    REVIEW_CHIP_HTML = review_meta.render_model_chip_html(REVIEW_PROV)

    _fp = os.path.join(workdir, "facts.json")
    FACTS = {}
    if os.path.isfile(_fp):
        try:
            _fx = json.load(open(_fp, encoding="utf-8"))
            FACTS = _fx if isinstance(_fx, dict) else {}
            meta["pages"] = (_fx.get("scope") or {}).get("frame_pages") or meta.get("pages")
            meta["entities"] = _fx.get("entity_total", meta.get("entities"))
            meta["layers"] = _fx.get("layer_count", meta.get("layers"))
            meta["dims"] = _fx.get("dim_count", meta.get("dims"))
            _v = _fx.get("dxfversion")
            if _v:
                # AC1027 这种码对审图人没意义，补上对应版本名
                _ac = {"AC1009": "R12", "AC1012": "R13", "AC1014": "R14", "AC1015": "2000",
                       "AC1018": "2004", "AC1021": "2007", "AC1024": "2010",
                       "AC1027": "2013", "AC1032": "2018"}.get(_v)
                meta["format"] = "%s (AutoCAD %s)" % (_v, _ac) if _ac else _v
        except Exception as _ex:
            print("facts.json 读取失败（沿用 report 快照）：", _ex)

    # ---- 工作目录敏感信息提示（含原文才写；不删除、不改写任何原始记录）----
    report_privacy.write_workdir_notice(workdir, FACTS)

    # ---- 可选对外脱敏：只在内存中的显示副本上替换，全部落盘原文件保持不变 ----
    REDACTOR = None
    REDACT_OMITTED = None
    if REDACT:
        REDACTOR = report_privacy.build_redactor(workdir, R, P, FACTS)
        if isinstance(R.get("meta"), dict):
            _orig_meta_file = R["meta"].get("file")
        else:
            _orig_meta_file = None
        R, P, FACTS, VOIDS = report_privacy.scrub_report_content(
            REDACTOR, R, P, FACTS, VOIDS)
        # 撤掉清理函数里的旧引用：meta 指向脱敏后的副本
        meta = R.get("meta") if isinstance(R.get("meta"), dict) else meta
        if _orig_meta_file is not None and isinstance(R.get("meta"), dict):
            R["meta"]["file"] = report_privacy.mask_filename(_orig_meta_file)
        REDACT_OMITTED = report_privacy.summarize_omitted(P, OLE_PAGES, R)

    GEN_TIME = time.strftime("%Y-%m-%d %H:%M")


    def _engine_label():
        """页脚引擎文案：按实际用到的转换器渲染，不再写死 ODA。

    优先级：--engine 参数 > 环境变量 DWG_AUDIT_ENGINE > facts.json 的引擎字段 > 默认（内置 cadcraft 优先）。
    """
        cand = (ENGINE_ARG or os.environ.get("DWG_AUDIT_ENGINE") or "").strip()
        if not cand:
            for _k in ("engine", "converter", "dwg_engine", "dxf_engine"):
                _v = FACTS.get(_k)
                if isinstance(_v, str) and _v.strip():
                    cand = _v.strip()
                    break
        if not cand:
            _conv = FACTS.get("conversion") or FACTS.get("dwg2dxf") or {}
            if isinstance(_conv, dict):
                for _k in ("engine", "converter"):
                    _v = _conv.get(_k)
                    if isinstance(_v, str) and _v.strip():
                        cand = _v.strip()
                        break
        low = cand.lower()
        if not low or low in ("auto", "default", "none"):
            return "cadcraft / ODA（内置 cadcraft 优先，自动回退）"
        if "cadcraft" in low:
            return "cadcraft（内置）"
        if "oda" in low:
            return "ODA File Converter（便携版）"
        return cand


    ENGINE = _engine_label()
    R.setdefault("verdict", "待判定")
    R.setdefault("action", "")
    R.setdefault("line", "")
    R.setdefault("redlines", [])
    R.setdefault("scores", [])
    R.setdefault("issues", [])
    R.setdefault("manual", [])
    # ---- 已停用判据的兼容处理 ----
    # R8（客户原图是否保留并画叉）无法可靠识别原图区，2026-11-20 停用；
    # R14（模板版本标记）已于 v2.4.1 停用；
    # A3 是同一件事的评分项，一并停用，5 分按新权重还给 A1/A2/A4。
    RETIRED_REDLINES = {"R8", "R14"}
    NEW_A_MAX = {"A1": 10, "A2": 8, "A4": 7}


    def _rl_id(x):
        """红线编号字段：report.json 用 id，老版本可能用 code，两个都认。"""
        return ((x.get("id") or x.get("code") or "") + "").strip().upper()


    _retired_rl = [x for x in (R.get("redlines") or []) if _rl_id(x) in RETIRED_REDLINES]
    if _retired_rl:
        R["redlines"] = [x for x in R["redlines"] if _rl_id(x) not in RETIRED_REDLINES]
        R["_retired_note"] = "R8 已停用（无法可靠识别客户原图区），不参与本次判定"
        # 摘要句同步：条数按过滤后重算，并抹掉与 R8 相关的措辞
        _n = len(R["redlines"])
        R["line"] = re.sub(r"命中\s*\d+\s*条红线", "命中 %d 条红线" % _n, R.get("line") or "")
        R["line"] = re.sub(r"原图(未叉|未画叉|未打叉)[、，,]?\s*", "", R["line"])
        R["line"] = re.sub(r"[（(]\s*[）)]", "", R["line"])
        # 红线证据里也常带 R8 的痕迹
        R["redlines_hit"] = _n
    for _g in (R.get("scores") or []):
        # 靠 items 里有没有 A3 判定，不依赖组名（报告里的 name 是「A 图框与页面」这种带前缀的写法）
        _raw = _g.get("items") or []
        if not any(i.get("id") == "A3" for i in _raw):
            continue
        _items = [i for i in _raw if i.get("id") != "A3"]
        for _i in _items:
            _nm = NEW_A_MAX.get(_i.get("id"))
            _om = _i.get("max") or 0
            if _nm and _om:
                _i["get"] = round((_i.get("get") or 0) / _om * _nm, 2)
                _i["max"] = _nm
        _g["items"] = _items
        _g["get"] = round(sum(i.get("get") or 0 for i in _items), 2)
        _g["max"] = 25
        R["_a3_note"] = "A3（原图叉掉）已停用，分值并入 A1/A2/A4"
    if R.get("_a3_note"):
        R["score"] = round(sum((g.get("get") or 0) for g in R["scores"]), 1)

    # 分组说明里也可能残留已停用判据的措辞（「原图未叉」「第5、6页为空图框」）
    if _retired_rl or R.get("_a3_note"):
        for _g in (R.get("scores") or []):
            _t = _g.get("note") or ""
            if not _t:
                continue
            _t = re.sub(r"原图(未叉|未画叉|未打叉)[；;，,]?\s*", "", _t)
            _t = re.sub(r"第?\s*[\d、,，]+\s*页?为空图框[；;，,]?\s*", "", _t)
            _t = re.sub(r"空图框未清理[；;，,]?\s*", "", _t)
            _g["note"] = _t.strip("；; ，,")

    R["redlines_hit"] = len(R["redlines"])
    score = R["score"]
    ring = 2 * 3.14159 * 54
    dash = ring * score / 100
    color = "#e5484d" if score < 70 else "#f5a524" if score < 80 else "#30a46c"

    REPORT_MODE = "external_redacted" if REDACT else "internal"
    PRIVACY_BANNER = report_privacy.render_privacy_banner(
        "redacted" if REDACT else "internal", omitted=REDACT_OMITTED)
    LOCATION_BOXES = report_privacy.collect_location_boxes(workdir, R) if REDACT else {}
    PAGE_BOXES = report_privacy.load_page_boxes(workdir) if REDACT else {}

    CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0d0f13;color:#e6e8eb;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
 padding:0 0 60px}
.wrap{max-width:1180px;margin:0 auto;padding:0 24px}
.hero{background:linear-gradient(160deg,#1a1d24 0%,#12141a 60%);border-bottom:1px solid #23262e;padding:38px 0 30px}
.hero-top{display:flex;align-items:center;gap:34px;flex-wrap:wrap}
.ring{position:relative;width:150px;height:150px;flex:0 0 auto}
.ring svg{transform:rotate(-90deg)}
.ring .num{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}
.ring .num b{font-size:42px;font-weight:700;line-height:1;letter-spacing:-1px}
.ring .num span{font-size:11px;color:#8b93a1;margin-top:4px}
.h-main{flex:1 1 420px;min-width:320px}
.verdict-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.verdict{display:inline-flex;align-items:center;gap:8px;background:rgba(229,72,77,.14);color:#ff6b70;
 border:1px solid rgba(229,72,77,.35);padding:5px 14px;border-radius:999px;font-size:13px;font-weight:600}
.policy-badge{display:inline-flex;align-items:center;gap:6px;background:rgba(245,165,36,.16);color:#f5b544;
 border:1px solid rgba(245,165,36,.42);padding:5px 13px;border-radius:999px;font-size:12.5px;font-weight:600}
.policy-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.policy-wrap table{min-width:760px;border-left:3px solid #f5a524}
.policy-id{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:#f5b544;font-weight:600;white-space:nowrap}
.policy-title{display:block;font-size:11px;color:#8b93a1;font-family:inherit;font-weight:400;margin-top:2px}
.policy-cl{color:#ffd27d;font-weight:600;white-space:nowrap}
.policy-exp{color:#9aa3b2;white-space:nowrap;font-variant-numeric:tabular-nums}
.exp-banner{margin-top:28px;background:rgba(245,165,36,.1);border:1px solid rgba(245,165,36,.42);
 border-left:4px solid #f5a524;border-radius:11px;padding:15px 18px}
.exp-banner-h{font-size:13.5px;font-weight:700;color:#f5b544;margin-bottom:8px;display:flex;align-items:center;gap:8px}
.exp-banner-sub{font-size:12px;color:#c9b48a;margin-bottom:10px;line-height:1.6}
.exp-list{list-style:none;margin:0;padding:0;display:grid;gap:7px}
.exp-list li{font-size:12px;color:#e6e8eb;background:rgba(20,23,29,.78);border:1px solid rgba(245,165,36,.24);
 border-radius:7px;padding:8px 12px;line-height:1.6}
.exp-list li code{color:#f5b544;font-weight:600}
.exp-list li .exp-meta{color:#9aa3b2;margin-left:6px}
.filename{font-size:19px;font-weight:600;margin:12px 0 4px;word-break:break-all;line-height:1.4}
.sub{color:#8b93a1;font-size:13px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.chip{background:#1b1e25;border:1px solid #262a33;color:#a9b1bf;padding:4px 11px;border-radius:7px;font-size:12px}
.chip-sub{font-style:normal;font-size:11px;color:#7d8796;margin-left:5px;padding-left:6px;border-left:1px solid #2b303a}
.chip b{color:#e6e8eb;font-weight:600}
.chip-model[data-review-status="models"] b{color:#9cc3ff}
.chip-model[data-review-status="rule_only"] b{color:#9fd8b0}
.chip-model[data-review-status="unrecorded"] b{color:#c0a878}
.review-model{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:9px;font-size:13px;color:#c5d4e8;line-height:1.5}
.review-model[data-review-status="models"]{color:#9cc3ff}
.review-model[data-review-status="rule_only"]{color:#9fd8b0}
.review-model[data-review-status="unrecorded"]{color:#c0a878}
.review-model .rm-label{color:#a9b1bf;font-size:12px;letter-spacing:.5px}
.review-model .rm-val{color:#eef2f8;font-weight:700;word-break:break-all}
.review-model .rm-tag{display:inline-flex;align-items:center;font-size:11px;padding:1px 8px;border-radius:999px;
 border:1px solid #2f3a4a;background:#18202c;color:#9fb3cc}
.review-model .rm-tag.rm-returned{border-color:rgba(48,164,108,.45);background:rgba(48,164,108,.14);color:#7fd6a4}
.review-model .rm-tag.rm-declared{border-color:rgba(76,141,255,.45);background:rgba(76,141,255,.14);color:#9cc3ff}
.review-model .rm-tag.rm-muted{border-color:#33363f;background:#1b1e25;color:#8b93a1}
.review-model .rm-warn{font-size:11px;color:#f5b544;border:1px solid rgba(245,165,36,.45);
 background:rgba(245,165,36,.12);border-radius:999px;padding:1px 8px}
.review-model .rm-skill{font-size:11px;color:#7d8796;padding-left:7px;border-left:1px solid #2b303a}
.privacy-banner{margin:22px 0 4px;padding:12px 16px;border-radius:10px;font-size:12.5px;line-height:1.75;border:1px solid #333a46;background:#151922;color:#b6c2d4}
.privacy-banner b{font-weight:700;margin-right:4px}
.privacy-banner code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11.5px;color:#dbe7ff}
.privacy-banner.privacy-internal{border-color:rgba(245,165,36,.45);background:rgba(245,165,36,.10);color:#e0c894}
.privacy-banner.privacy-internal b{color:#f5b544}
.privacy-banner.privacy-redacted{border-color:rgba(48,164,108,.45);background:rgba(48,164,108,.10);color:#b9dcc5}
.privacy-banner.privacy-redacted b{color:#7fd6a4}
.privacy-retention{display:block;margin-top:5px;font-size:11.5px;color:#8fa3ba}
.dwg-schematic .loc-label{fill:#9cc3ff}
.dwg-schematic .loc-outline{stroke:#64748b}
body[data-theme="day"] .dwg-schematic .loc-label,body[data-theme="mono"] .dwg-schematic .loc-label{fill:#334155}
body[data-theme="day"] .dwg-schematic .loc-outline,body[data-theme="mono"] .dwg-schematic .loc-outline{stroke:#475569}
.loc-missing{padding:18px 12px;font-size:12px;color:#8b93a1;border:1px dashed #394150;border-radius:8px}
.vc-redacted{padding:26px 10px;text-align:center;color:#8b93a1;font-size:12px;border:1px dashed #394150;border-radius:8px}
h2{font-size:15px;font-weight:600;margin:38px 0 14px;display:flex;align-items:center;gap:9px}
h2::before{content:"";width:3px;height:15px;border-radius:2px;background:#4a5568}
h2 .cnt{color:#6b7381;font-weight:400;font-size:12px}
.grid{display:grid;gap:12px}
.rl{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.card{background:#14171d;border:1px solid #23262e;border-radius:11px;padding:15px 16px}
.card.rl{border-left:3px solid #e5484d}
.card .tag{font-size:11px;color:#ff6b70;font-weight:700;letter-spacing:.4px}
.card .nm{font-size:13.5px;font-weight:600;margin:5px 0 7px}
.card .ev{font-size:12px;color:#8b93a1;line-height:1.55}
.card .pg-src{font-size:11px;color:#5f6775;margin-top:8px}
.bars{background:#14171d;border:1px solid #23262e;border-radius:11px;padding:20px 22px}
.bar-block{padding:11px 0;border-bottom:1px solid #1c1f26}
.bar-block:last-child{border-bottom:0}
.bar-row{display:grid;grid-template-columns:150px 1fr 62px;gap:14px;align-items:center}
.bar-note{font-size:11.5px;color:#7a8290;margin:7px 0 0 164px;line-height:1.65}
.bar-items{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0 0 164px}
.bi{font-size:10.5px;padding:2px 8px;border-radius:5px;border:1px solid;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.bi b{font-weight:700}
.bi.ok{color:#68c996;border-color:rgba(48,163,108,.3);background:rgba(48,163,108,.1)}
.bi.part{color:#f5b544;border-color:rgba(245,165,36,.3);background:rgba(245,165,36,.1)}
.bi.zero{color:#ff8085;border-color:rgba(229,72,77,.3);background:rgba(229,72,77,.1)}
.bar-row .nm{font-size:12.5px;color:#c6ccd6}
.bar-track{height:7px;background:#1e222a;border-radius:4px;overflow:hidden}
.bar-fill{height:100%;border-radius:4px}
.bar-row .vl{font-size:12.5px;text-align:right;color:#8b93a1;font-variant-numeric:tabular-nums}
.bar-row .vl b{color:#e6e8eb}
.pages{display:grid;gap:20px}
.pg{background:#14171d;border:1px solid #23262e;border-radius:13px;overflow:hidden}
.pg-h{display:flex;align-items:center;gap:12px;padding:13px 18px;border-bottom:1px solid #23262e;flex-wrap:wrap}
.pg-no{background:#22262f;color:#a9b1bf;font-size:12px;font-weight:700;padding:3px 9px;border-radius:6px}
.pg-raw{font-size:11px;color:#5f6875;margin-left:-4px}
.pg.is-void .pg-no{background:#4a1d1d;color:#ffb4b4}
.void-tag{font-size:11px;font-weight:700;color:#ff8f8f;background:rgba(229,72,77,.16);
 border:1px solid rgba(229,72,77,.45);padding:2px 8px;border-radius:5px;letter-spacing:.5px}
.pg.is-void .stage{opacity:.5}
.pg.is-void .pg-img{position:relative}
.pg.is-void .pg-img::after{content:"";position:absolute;inset:0;pointer-events:none;
 background:repeating-linear-gradient(45deg,rgba(229,72,77,.05) 0 10px,transparent 10px 20px)}
.void-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px}
.void-card{background:#14171d;border:1px solid #3a2226;border-radius:11px;overflow:hidden}
.void-card .vc-img{position:relative;background:#0b0e13;line-height:0}
.void-card .vc-img>img{width:100%;display:block;opacity:.55}
.void-card .vc-img img.vc-ole{position:absolute;width:auto;height:auto;opacity:.8;z-index:1}
.void-card .vc-img .vc-mark{position:absolute;inset:0;z-index:2;display:flex;align-items:center;justify-content:center;
 font-size:13px;font-weight:700;color:#ff9b9b;letter-spacing:2px;
 background:repeating-linear-gradient(45deg,rgba(229,72,77,.06) 0 12px,transparent 12px 24px)}
.void-card .vc-meta{padding:10px 14px;font-size:12px;color:#8b93a1;line-height:1.7}
.void-card .vc-meta b{color:#d4dae6;font-weight:600}
.pg-t{font-size:15px;font-weight:600}
.pg-v{display:flex;gap:6px;margin-left:auto;flex-wrap:wrap}
.pg-v span{font-size:11px;color:#7fd1a8;background:rgba(48,163,108,.12);border:1px solid rgba(48,163,108,.3);
 padding:2px 8px;border-radius:5px}
.pg-img{background:#0b0e13;padding:0;line-height:0;transition:background .2s}
.pg-img img{width:100%;height:auto;display:block;transition:filter .2s}
body[data-theme="blue"] .pg-img{background:#0d2b45}
body[data-theme="day"] .pg-img,body[data-theme="mono"] .pg-img{background:#fff}
body[data-theme="mono"] .pg-img img{filter:grayscale(1) contrast(1.06)}
.h2-row{display:flex;align-items:center;gap:12px;margin:38px 0 14px;flex-wrap:wrap}
.h2-row h2{margin:0}
.seg{margin-left:auto;display:inline-flex;gap:2px;background:#14171d;border:1px solid #2b303a;
 border-radius:11px;padding:3px}
.seg button{display:inline-flex;align-items:center;gap:7px;background:transparent;border:0;color:#8b93a1;
 border-radius:8px;padding:6px 12px;font:600 12.5px/1 inherit;font-family:inherit;cursor:pointer;transition:.16s}
.seg button:hover{color:#d7dbe2;background:#1c2029}
.seg button[aria-pressed="true"]{background:#2b3140;color:#f2f4f8;box-shadow:0 1px 2px rgba(0,0,0,.4)}
.seg .sw{width:12px;height:12px;border-radius:50%;box-shadow:inset 0 0 0 1px rgba(255,255,255,.22)}
/* 只看有问题页 + 键盘翻页 + 复核差异留痕 */
.pg-filter{margin-left:10px;display:inline-flex;align-items:center;gap:7px;background:#14171d;
 border:1px solid #2b303a;color:#8b93a1;border-radius:11px;padding:8px 13px;font:600 12.5px/1 inherit;
 font-family:inherit;cursor:pointer;transition:.16s}
.pg-filter:hover{color:#d7dbe2;background:#1c2029}
.pg-filter[aria-pressed="true"]{background:#1d2b3a;border-color:#3f6c95;color:#bcd9f2}
.pg-filter b{color:#f2f4f8}
body.only-issues .pg:not([data-has-marked]){display:none}
.pg-focus{outline:2px solid #3f6c95;outline-offset:3px}
.ovr-shot img{max-height:132px;max-width:132px;border-radius:7px;border:1px solid #2b303a;display:block}
.ovr-wrap th:nth-child(4),.ovr-wrap td:nth-child(4){min-width:240px}
.ovr-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.ovr-wrap table{min-width:760px}
.ovr-miss{color:#8b93a1;font-size:12px}
td.ovr-from{color:#ffb4b4}
td.ovr-to{color:#9fe0a6}
.pg-w{display:flex;gap:8px;flex-wrap:wrap;padding:12px 18px;border-top:1px solid #23262e}
.pg-w i{font-style:normal;font-size:11.5px;padding:3px 10px;border-radius:6px}
.w-bad{background:rgba(229,72,77,.12);color:#ff8085;border:1px solid rgba(229,72,77,.28)}
.w-ok{background:rgba(48,163,108,.1);color:#68c996;border:1px solid rgba(48,163,108,.25)}
table{width:100%;border-collapse:collapse;background:#14171d;border:1px solid #23262e;border-radius:11px;overflow:hidden}
th{text-align:left;font-size:11.5px;color:#7a8290;font-weight:600;padding:11px 14px;background:#171a21;
 border-bottom:1px solid #23262e;letter-spacing:.3px}
td{padding:12px 14px;border-bottom:1px solid #1c1f26;font-size:12.5px;vertical-align:top}
tr:last-child td{border-bottom:0}
.sev{display:inline-block;font-size:11px;font-weight:700;padding:2px 8px;border-radius:5px;white-space:nowrap}
.s0{background:#e5484d;color:#fff}
.s1{background:rgba(229,72,77,.16);color:#ff8085;border:1px solid rgba(229,72,77,.3)}
.s2{background:rgba(245,165,36,.14);color:#f5b544;border:1px solid rgba(245,165,36,.3)}
.s3{background:#22262f;color:#8b93a1}
.td-p{color:#d7dbe2}
.td-f{color:#7fd1a8}
.cl{font-size:11px;color:#6b7381;white-space:nowrap}
.man{background:#14171d;border:1px solid #23262e;border-radius:11px;padding:6px 20px}
.man li{list-style:none;padding:10px 0 10px 26px;border-bottom:1px solid #1c1f26;font-size:12.5px;
 color:#b8bfc9;position:relative}
.man li:last-child{border-bottom:0}
.man li::before{content:"○";position:absolute;left:2px;color:#4a5568}
.foot{margin-top:36px;color:#5f6775;font-size:11.5px;line-height:1.8;border-top:1px solid #1c1f26;padding-top:16px}

/* ---- 图纸缩放画布 ---- */
.pg-img{position:relative;overflow:hidden;touch-action:pan-y}
.stage{position:relative;transform-origin:0 0}
.stage>img:not(.ole){width:100%;height:auto;display:block;pointer-events:none;user-select:none;-webkit-user-drag:none}
/* 单文件模式：每页一份内联矢量底图 + 一层标注叠加，主题靠 CSS 换色 */
.stage>svg.dwg{width:100%;height:auto;display:block;pointer-events:none;user-select:none;-webkit-user-drag:none;background:transparent}
.stage .dwg-mk{opacity:0;transition:opacity .15s;pointer-events:none}
.pg.mk-on .dwg-mk{opacity:1}
body[data-theme="mono"] .stage>svg.dwg{filter:grayscale(1) contrast(1.06)}
.stage .ole{position:absolute;z-index:1;width:auto;height:auto;display:block;pointer-events:none;user-select:none;-webkit-user-drag:none}
body[data-theme="mono"] .stage .ole{filter:grayscale(1) contrast(1.06)}
.pg-img.zoomed{cursor:grab;touch-action:none}
.pg-img.dragging{cursor:grabbing}
.zb{display:inline-flex;align-items:center;gap:1px;margin-left:8px;
 background:#1b1e25;border:1px solid #2b303a;border-radius:9px;padding:2px}
.zb button{width:24px;height:24px;display:grid;place-items:center;background:transparent;border:0;
 color:#c6ccd6;border-radius:6px;cursor:pointer;font:600 14px/1 inherit;font-family:inherit;transition:.14s}
.zb button:hover{background:#2b3140;color:#fff}
.zb button.mk{width:auto;padding:0 8px;font-size:11px;font-weight:600;gap:4px;
 color:#7d8796;border:1px solid transparent}
.zb button.mk.on{color:#0b0e13;background:#ef4444;border-color:#ef4444}
.zb button.mk:hover{color:#fff}
.zb button.mk.on:hover{background:#dc2626;color:#fff}
.mk-section{margin-top:14px;border-top:1px solid var(--line);padding-top:12px}
.mk-head{font-size:12px;color:var(--muted);margin-bottom:10px;letter-spacing:.3px}
.man-list{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.man-list li{font-size:12.5px;color:#b8c0cd;line-height:1.6;padding:9px 13px;border-radius:8px;
 background:#14171d;border:1px solid #23262e;border-left:3px solid #6b7381}
.mk-list{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:9px}
.mk-card{display:flex;gap:10px;padding:10px 12px;border-radius:8px;background:#0e141d;
 border:1px solid var(--line);align-items:flex-start}
.mk-card .mk-num{flex:0 0 22px;height:22px;border-radius:50%;display:grid;place-items:center;
 font-size:12px;font-weight:700;color:#0b0e13;background:#38bdf8}
.mk-ft .mk-num{background:#ef4444}.mk-sv .mk-num{background:#f59e0b}
.mk-body{min-width:0}.mk-body b{font-size:13px;color:var(--ink)}
.mk-body .mk-sev{font-size:11px;margin-left:6px;font-weight:600;color:#38bdf8}
.mk-ft .mk-sev{color:#ef4444}.mk-sv .mk-sev{color:#f59e0b}
.mk-body p{margin:3px 0 0;font-size:12px;line-height:1.55;color:var(--muted)}
.mk-other{margin-top:10px;padding-top:9px;border-top:1px dashed var(--line);
 display:flex;flex-wrap:wrap;gap:6px 10px;align-items:baseline}
.mk-other span{font-size:11px;color:var(--muted);margin-right:2px}
.mk-other i{font-size:11px;font-style:normal;color:#9aa3b2;
 background:#0e141d;border:1px solid var(--line);border-radius:5px;padding:3px 8px}
.zb .pct{min-width:46px;text-align:center;font-size:11.5px;color:#9aa3b2;cursor:pointer;
 font-variant-numeric:tabular-nums;user-select:none}
.zb .pct:hover{color:#fff}
.zb .sep{width:1px;height:14px;background:#2b303a;margin:0 2px}
.pg-hint{position:absolute;left:12px;bottom:12px;z-index:3;pointer-events:none;
 font-size:11px;color:#95a0b1;background:rgba(10,12,16,.74);border:1px solid rgba(255,255,255,.12);
 border-radius:7px;padding:3px 9px;opacity:0;transition:opacity .2s}
.pg-img:hover .pg-hint{opacity:1}
"""

    def sev_cls(s):
        return {"致命": "s0", "严重": "s1", "一般": "s2"}.get(s, "s3")

    rl = "\n".join(
        f'<div class="card rl"><div class="tag">{e(x["id"])}</div><div class="nm">{e(x["name"])}</div>'
        f'<div class="ev">{e(x["evidence"])}</div><div class="pg-src">{e(x["pages"])}</div></div>'
        for x in R["redlines"])

    def _pct(s):
        return s["get"] / s["max"] if s["max"] else 0


    def _tone(p):
        if p >= 0.995:
            return "ok", "#30a46c"
        if p <= 0.005:
            return "zero", "#e5484d"
        return "part", "#f5a524"


    def _bar_block(s):
        p = _pct(s)
        cls, color = _tone(p)
        note = (s.get("note") or "").strip()
        html_parts = [
            '<div class="bar-block">',
            f'<div class="bar-row"><div class="nm">{e(s["name"])}</div>',
            f'<div class="bar-track"><div class="bar-fill" style="width:{p*100:.0f}%;background:{color}"></div></div>',
            f'<div class="vl"><b>{s["get"]:g}</b>/{s["max"]:g}</div></div>',
        ]
        if note:
            html_parts.append(f'<div class="bar-note">{e(note)}</div>')
        items = s.get("items") or []
        if items:
            chips = []
            for it in items:
                ip = it["get"] / it["max"] if it.get("max") else 0
                icls, _ = _tone(ip)
                label = f'{it.get("id", "")} {it["name"]} {it["get"]:g}/{it["max"]:g}'.strip()
                chips.append(f'<span class="bi {icls}">{e(label)}</span>')
            html_parts.append('<div class="bar-items">' + "".join(chips) + '</div>')
        html_parts.append('</div>')
        return "".join(html_parts)


    bars = "\n".join(_bar_block(s) for s in R["scores"])

    # 「空图框」误判清理：OLE 剥离后矢量部分只剩信息栏，机检会当成空页，
    # 但图已经被叠回去了。凡问题只涉及有 OLE 的页，这条不成立。
    if OLE_PAGES:
        def _pages_in(it):
            # 「第5、6页」这种合并写法要整体解析，逐个数字拆出来
            t = ((it.get("where") or "") + " " + (it.get("problem") or ""))
            out = []
            for grp in re.findall(r"第\s*([\d、,，\s]+?)\s*页", t):
                out += [int(x) for x in re.findall(r"\d+", grp)]
            return out

        _kept = []
        for _it in (R.get("issues") or []):
            # 已停用判据对应的整改项一并剔除（issues 用 clause 字段标条款，如「二 / R8」）
            _cl = (_it.get("clause") or "").upper()
            if any(_r in _cl for _r in RETIRED_REDLINES):
                continue
            _bad = "空图框" in ((_it.get("problem") or "") + (_it.get("where") or ""))
            _ps = _pages_in(_it)
            if _bad and _ps and all(x in OLE_PAGES for x in _ps):
                continue
            _kept.append(_it)
        if len(_kept) != len(R.get("issues") or []):
            R["issues"] = _kept
            R["_empty_note"] = "含 OLE 的页不判空图框"

    rows = "\n".join(
        f'<tr><td><span class="sev {sev_cls(i["sev"])}">{e(i["sev"])}</span></td>'
        f'<td class="cl">{e(i["clause"])}</td><td class="cl">{e(i["where"])}</td>'
        f'<td class="td-p">{e(i["problem"])}</td><td class="td-f">{e(i["fix"])}</td></tr>'
        for i in R["issues"])

    def _covered_by_cards(note, cards):
        """页注是否已被问题卡讲过：4 字窗口命中即视为重复（中文短句匹配够用）。"""
        text = "".join((c.get("title", "") + c.get("desc", "")) for c in cards)
        text = re.sub(r"\s+", "", text)
        n = re.sub(r"\s+", "", note)
        if len(n) < 4:
            return n in text
        return any(text.find(n[i:i + 4]) >= 0 for i in range(len(n) - 3))


    def render_marked(items, notes=None):
        """分页图纸上的编号框 → 本页问题原因卡，编号与框一一对应。

    report.json 的 page_notes 若已被问题卡覆盖，不再重复渲染；
    未覆盖的（如亮点提示、图上无框的细节）作为「其他观察」淡色列出。
    """
        if not items:
            return ""
        sev_cls = {"致命": "mk-ft", "严重": "mk-sv", "一般": "mk-no"}
        cards = []
        for it in items:
            no = it.get("no", "")
            sev = it.get("sev") or "一般"
            cls = sev_cls.get(sev, "mk-no")
            cards.append(
                f'<li class="mk-card {cls}" data-mk-no="{e(str(no))}">'
                f'<span class="mk-num">{e(str(no))}</span>'
                f'<div class="mk-body"><b>{e(it.get("title", ""))}</b>'
                f'<span class="mk-sev">{e(sev)}</span>'
                f'<p>{e(it.get("desc", ""))}</p></div></li>')
        rest = [t for t in (notes or []) if not _covered_by_cards(t, items)]
        extra = ""
        if rest:
            extra = ('<div class="mk-other"><span>其他观察</span>'
                     + "".join(f'<i>{e(t)}</i>' for t in rest) + '</div>')
        if not cards:
            # 问题卡已取消（改为页脚序号标签），没有卡片时连标题都不渲染，只留其他观察
            return extra
        return ('<div class="mk-section"><div class="mk-head">其他观察</div>'
                + "".join(cards) + extra + '</div>')


    def _expand_pages(txt):
        """从「第1–7页」「第1、3页」这类文字里展开出页码集合。"""
        out = set()
        for grp in re.findall(r"第\s*([\d、,，\-–—\s]+?)\s*页", txt or ""):
            for part in re.split(r"[、,，]", grp):
                part = part.strip()
                m = re.match(r"(\d+)\s*[-–—]\s*(\d+)$", part)
                if m:
                    out |= set(range(int(m.group(1)), int(m.group(2)) + 1))
                elif part.isdigit():
                    out.add(int(part))
        return out


    # 全局 issues 按页分发：每页下方只列本页的问题（订单编号、材料颜色这类都在这里）
    ISSUES_BY_PAGE = {}
    _RL_NAME = {_rl_id(x): (x.get("name") or "") for x in (R.get("redlines") or [])}
    for _it in (R.get("issues") or []):
        for _p in _expand_pages((_it.get("where") or "") + " " + (_it.get("problem") or "")):
            ISSUES_BY_PAGE.setdefault(_p, []).append(_it)

    pg_html = []
    MARKED_PAGES = 0           # 有机检问题框的页数：用于「只看有问题页」按钮的徽标
    PAGE_SVG_CSS = []          # 单文件模式：每页内联底图的颜色规则（按主题分派）
    void_page_idx = []          # 打叉作废的页号，不进分页图纸，只在文末「不复核区域」显示
    page_notes = R.get("page_notes") or {}
    review_seq = 0              # 复核页的显示序号：作废页不占号，从 1 连续编
    for p in P:
        warns = []
        is_void = bool((VOID_PAGES.get(p.get("idx")) or {}).get("void"))
        if is_void:
            # 作废页不显示在分页图纸里：已经声明作废，不和真正要审的页混在一起
            void_page_idx.append(p["idx"])
            continue
        review_seq += 1
        has_cards = bool(p.get("marked_issues"))
        if p.get("phones"):
            warns.append(f'<i class="w-bad">含手机号 {e(",".join(p["phones"]))}</i>')
        if p.get("phones_allowed"):
            warns.append(f'<i class="w-ok">制图栏署名 {e(",".join(p["phones_allowed"]))}（放行）</i>')
        # v2.4.1：E1 字高审核已停用，不再渲染逐页小字告警 badge
        # 页注交给 render_marked 去重：被问题卡覆盖的不再单独渲染
        if not has_cards:
            for note in page_notes.get(str(p["idx"]), []):
                warns.append(f'<i class="w-bad">{e(note)}</i>')
        # 柜级视图完整性：同柜跨图框合并后的结论（R6 按柜判，不按页判）
        cpages = p.get("cabinet_pages") or []
        cmiss = p.get("cabinet_missing") or []
        if p.get("cabinet") and cpages and p.get("cabinet_kind") != "cover":
            if len(cpages) > 1 and p["idx"] in cpages:
                warns.append(f'<i class="w-ok">同柜 {cpages.index(p["idx"]) + 1}/{len(cpages)} · {e(p["cabinet"])}</i>')
            if cmiss:
                warns.append(f'<i class="w-bad">本柜视图缺 {e("、".join(cmiss))}</i>')
            elif p.get("cabinet_has_door") is False:
                warns.append('<i class="w-ok">本柜视图齐备 · 无柜门，不要求结构图/剖面图</i>')
            else:
                warns.append('<i class="w-ok">本柜视图齐备（门图按立面图计入）</i>')
        elif p.get("views"):
            warns.append(f'<i class="w-ok">已含 {len(p["views"])} 视图</i>')
        vs = "".join(f"<span>{e(v)}</span>" for v in p.get("views", []))
        var = p.get("variants") or {}
        marked = p.get("marked_variants") or {}
        day_f = var.get("day") or p["img"]
        night_f = var.get("night") or p.get("img_dark") or day_f
        blue_f = var.get("blue") or night_f
        url = lambda f: img_url(f)
        # OLE 嵌入对象叠在矢量图之上（绝对定位，百分比跟随缩放）
        if REDACT:
            ole_imgs = ""
        else:
            ole_imgs = "".join(
                '<img class="ole" src="%s" alt="OLE 嵌入对象 #%s" '
                'style="left:%.3f%%;top:%.3f%%;width:%.3f%%;height:%.3f%%">'
                % (url("ole/" + o["png"]), e(str(o.get("no", ""))),
                   o["rect"]["left"], o["rect"]["top"],
                   o["rect"]["width"], o["rect"]["height"])
                for o in OLE_PAGES.get(p["idx"], [])
                if o.get("rect") and o.get("png")
                and os.path.isfile(os.path.join(workdir, "ole", o["png"])))
        # 单文件模式：每页只内联 1 份几何（night 底图），颜色交给页面样式、标注做成叠加层
        prefix = "p%d" % p["idx"]
        stage_svg = ""
        mk_overlay = ""
        _css = ""
        if REDACT:
            stage_svg = report_privacy.render_location_schematic(
                p["idx"], PAGE_BOXES.get(p["idx"]),
                LOCATION_BOXES.get(p["idx"]) or [])
        elif SINGLE:
            bpath = ""
            for _cand in (var.get("night"), p.get("img_dark"), day_f, blue_f):
                # 只内联矢量底图；位图兜底页走原来的整图模式
                if _cand and _cand.lower().endswith(".svg") and os.path.isfile(_rel_abs(_cand)):
                    bpath = _rel_abs(_cand)
                    break
            if bpath:
                try:
                    stage_svg, _css = _svg_inline(bpath, prefix)
                    stage_svg = stage_svg.replace("<svg ", '<svg class="dwg" ', 1)
                except Exception as _ex:
                    print("第%d页矢量内联失败，回退整图模式：" % p["idx"], _ex)
                    stage_svg = ""
            if stage_svg and marked:
                _mabs = ""
                for _mk in ("day", "night", "blue"):
                    if marked.get(_mk) and os.path.isfile(_rel_abs(marked[_mk])):
                        _mabs = _rel_abs(marked[_mk])
                        break
                _matched_empty = False      # 先给默认值：marked 有记录但文件缺失时不能未定义
                if _mabs:
                    # 标注图可能由任一主题变体产出，逐个试：坐标同一套，抽出任一能对上的插入层即可
                    _bases = []
                    for _bk in ("day", "night", "blue"):
                        _v = var.get(_bk) or (p.get("img") if _bk == "day" else "")
                        _a = _rel_abs(_v) if _v else ""
                        if _a and os.path.isfile(_a) and _a not in _bases:
                            _bases.append(_a)
                    if bpath not in _bases:
                        _bases.append(bpath)
                    for _a in _bases:
                        _ov = _mark_overlay(_mabs, _a)
                        if _ov:
                            mk_overlay = _ov
                            break
                        if _ov == "":
                            _matched_empty = True
                if mk_overlay:
                    _pos = stage_svg.rfind("</svg>")
                    if _pos > 0:
                        stage_svg = (stage_svg[:_pos] + '<g class="dwg-mk">' + mk_overlay
                                     + "</g>" + stage_svg[_pos:])
                    else:
                        mk_overlay = ""
                elif not _matched_empty:
                    # 叠加层取不出来就退回整图模式，宁可大一点也不丢掉图上标注
                    print("第%d页标注层提取失败，该页回退整图模式" % p["idx"])
                    stage_svg = ""
        if REDACT:
            inlined = False
            base = {}
            imgs_attr = ""
            toggle = ""
        else:
            inlined = bool(stage_svg)
            if inlined and _css:
                PAGE_SVG_CSS.append(_css)      # 只有页面真的内联了底图，才把它的主题样式表带上
            # 单文件模式下底图已经是内联文本，不能再走 img_url 注册成 base64 副本
            base = {} if inlined else {"day": url(day_f), "night": url(night_f), "blue": url(blue_f)}
            if inlined:
                imgs_attr = ""
                toggle = (f'<button type="button" class="mk on" data-mk title="显示/隐藏问题框">'
                          f'标注 {p.get("marked_count", "")}</button>') if mk_overlay else ""
            elif marked:
                mark = {k: url(marked[k]) for k in ("day", "night", "blue") if marked.get(k)}
                imgs_attr = " ".join(
                    'data-%s="%s" data-%s-marked="%s"' % (k, base[k], k, mark.get(k, base[k]))
                    for k in ("day", "night", "blue"))
                toggle = (f'<button type="button" class="mk" data-mk title="显示/隐藏问题框">'
                          f'标注 {p.get("marked_count", "")}</button>')
            else:
                imgs_attr = " ".join('data-%s="%s"' % (k, base[k]) for k in ("day", "night", "blue"))
                toggle = ""
        # 页脚标签 = 图上标注的问题，序号与图上圆圈一一对应（① ② ③…）
        CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"
        _mks = p.get("marked_issues") or []
        _new_warns = []
        for _m in _mks:
            _n = int(_m.get("no") or 0)
            _sym = CIRCLED[_n - 1] if 1 <= _n <= 10 else "%d." % _n
            _tip = (_m.get("desc") or "").strip()
            _new_warns.append(
                '<i class="w-bad" title="%s">%s %s</i>'
                % (e(_tip), _sym, e((_m.get("title") or "")[:46])))
        if not _mks:
            # 没有标注时退回全局 issues 的分发结果，至少让问题在页面上可见
            for _it in ISSUES_BY_PAGE.get(p.get("idx"), []):
                _cl = (_it.get("clause") or "").strip()
                _key = ""
                for _r in re.findall(r"R\d+|\b[ABCDE]\d+\b", _cl):
                    _key = _r
                    break
                _nm = _RL_NAME.get(_key) or (_it.get("problem") or "")[:42]
                _txt = ("%s %s" % (_key, _nm)).strip()
                if _txt and not any(_txt in w for w in warns + _new_warns):
                    _new_warns.append('<i class="w-bad">%s</i>' % e(_txt))
        warns = _new_warns + warns

        warns = [w for w in warns if "w-bad" in w]     # 只展示问题项，放行/通过类不显示
        # OLE 剥离后页面上只剩信息栏，机检会判「空图框」；但图已经叠回去了，这条不成立
        if OLE_PAGES.get(p.get("idx")):
            warns = [w for w in warns if "空图框" not in w]
        warn_html = ('<div class="pg-w">%s</div>' % "".join(warns)) if warns else ""
        if REDACT:
            stage_html = stage_svg
        elif inlined:
            stage_html = stage_svg + ole_imgs
        else:
            stage_html = ('<img src="%s" %s alt="第%d页" loading="lazy" draggable="false">%s'
                          % (PLACEHOLDER if SINGLE else base["night"], imgs_attr, p["idx"], ole_imgs))
        if REDACT:
            _has_marks = bool(LOCATION_BOXES.get(p["idx"]))
        else:
            _has_marks = int(p.get("marked_count") or 0) > 0 or bool(mk_overlay)
        if _has_marks:
            MARKED_PAGES += 1
        pg_html.append(
            f'<div class="pg{" is-void" if is_void else ""}{" mk-on" if mk_overlay else ""}" '
            f'{"data-has-marked=1" if _has_marks else ""}>'
            f'<div class="pg-h"><div class="pg-no">第 {review_seq} 页</div>'
            f'<span class="pg-raw" title="图纸原始页序，报告正文按此引用">原第 {p["idx"]} 页</span>'
            f'{"<span class=\"void-tag\">不复核</span>" if is_void else ""}'
            f'<div class="pg-t">{e(p["title"])}</div><div class="pg-v">{vs}</div>'
            f'<div class="zb">'
            f'{toggle}'
            f'<button type="button" data-z="out" title="缩小">−</button>'
            f'<span class="pct" data-zpct title="点击复位到适应窗口">100%</span>'
            f'<button type="button" data-z="in" title="放大">+</button>'
            f'<i class="sep"></i>'
            f'<button type="button" data-z="reset" title="复位到适应窗口">⤢</button>'
            f'</div></div>'
            f'<div class="pg-img"><div class="stage">{stage_html}</div>'
            f'<div class="pg-hint">双击放大 · Ctrl+滚轮缩放 · 拖拽平移</div></div>'
            f'{warn_html}'
            f'{render_marked([], page_notes.get(str(p["idx"]), [])) if page_notes.get(str(p["idx"])) else ""}'
            f'</div>')

    FILTER_BTN = ("" if not MARKED_PAGES else
                  '<button type="button" class="pg-filter" id="pgsolo" aria-pressed="false" '
                  'title="只显示有机检问题框的页面（快捷键 F）">只看有问题页 <b>%d</b></button>' % MARKED_PAGES)

    PAGES_HTML = "".join(pg_html) or (
        '<p class="cnt" style="padding:22px 4px">所有页面均打叉作废，'
        '没有需要复核的页面。见文末「不复核区域」。</p>')

    man = "".join(f"<li>{e(m)}</li>" for m in R["manual"])
    MAN_BLOCK = ""
    if R["manual"]:
        MAN_BLOCK = ('<h2>需人工复核 <span class="cnt">机检覆盖不到，交付前逐项确认</span></h2>'
                     '<ul class="man-list">%s</ul>' % man)

    # 不复核区域（打叉作废）—— 放报告最后，让审图人清楚哪些页没被判定
    def _range_text(nums):
        """[1,2,3,4] → '1–4'；[2,4] → '2、4'"""
        nums = sorted(nums)
        out, i = [], 0
        while i < len(nums):
            j = i
            while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
                j += 1
            out.append(str(nums[i]) if i == j else "%d–%d" % (nums[i], nums[j]))
            i = j + 1
        return "、".join(out)


    VOID_HINT = ""
    if void_page_idx:
        VOID_HINT = ('<span class="cnt" style="color:#ff8f8f">其中第 %s 页打叉作废，'
                     '不参与判定（见文末）</span>' % _range_text(void_page_idx))

    VOID_BLOCK = ""
    if VOIDS:
        _cards = []
        # 同一页可能被多个叉覆盖，去重避免重复出卡
        _strong_pages = set()
        for v in VOIDS:
            if v.get("level") == "strong":
                _cov = v.get("coverage") or {}
                _strong_pages |= {x for x in (v.get("pages") or []) if _cov.get(str(x), 0) >= 0.5}
        for v in VOIDS:
            if v.get("level") == "noise":
                continue          # 图形里的斜线，不是作废标记
            pages = v.get("pages") or []
            cov = v.get("coverage") or {}
            whole = [x for x in pages if cov.get(str(x), 0) >= 0.5]
            level = v.get("level")
            # 整页作废的，每页出一张缩略图
            if level != "strong":
                continue                      # 只有整页作废，其余不展示
            targets = [t for t in whole if t not in _strong_pages] or whole
            if not targets:
                continue
            ratio = v.get("area_ratio")
            for k, pno in enumerate(targets):
                thumb, label = "", ("第 %d 页" % pno) if pno else "图框外"
                if REDACT:
                    thumb = '<div class="vc-redacted">原图缩略图已省略</div>'
                elif pno and 0 < pno <= len(P):
                    _var = P[pno - 1].get("variants") or {}
                    _f = _var.get("night") or P[pno - 1].get("img_dark") or P[pno - 1].get("img")
                    if _f:
                        # 作废页虽然不判，页里的 OLE 嵌入图仍要显示——否则"少一张图"，
                        # 审图人无从判断叉掉的那块原本是什么
                        _oles = "".join(
                            '<img class="vc-ole" src="%s" alt="" '
                            'style="left:%.3f%%;top:%.3f%%;width:%.3f%%;height:%.3f%%">'
                            % (img_url("ole/" + o["png"]),
                               o["rect"]["left"], o["rect"]["top"],
                               o["rect"]["width"], o["rect"]["height"])
                            for o in OLE_PAGES.get(pno, [])
                            if o.get("rect") and o.get("png")
                            and os.path.isfile(os.path.join(workdir, "ole", o["png"])))
                        thumb = ('<div class="vc-img"><img src="%s" alt="">%s'
                                 '<span class="vc-mark">%s · 不复核</span></div>'
                                 % (img_url(_f), _oles, label))
                # 业务上只有整页作废，不存在「局部作废」
                head = "<b>#%d</b> 整页作废" % (v.get("no") or 0)
                if k == 0:
                    head += ("<br>范围 %.0f×%.0f mm · 图层 %s%s"
                             % (v["mm"][0], v["mm"][1], e(str(v.get("layer") or "-")),
                                " · 占全图 %.0f%%" % (ratio * 100) if ratio else ""))
                _cards.append('<div class="void-card">%s<div class="vc-meta">%s</div></div>'
                              % (thumb, head))
        if _cards:
            VOID_BLOCK = (
                '<h2>不复核区域 <span class="cnt">打叉作废 · 不参与红线与打分</span></h2>'
                '<div class="void-grid">%s</div>'
                '<p class="cnt" style="padding:6px 4px 0">以上页面仍完整列在「分页图纸」中，'
                '带红色「不复核」角标、图面压暗并叠斜纹。叉号覆盖过半的页整页不判；'
                '覆盖不足半页的只跳过该块内容。区域内的文字、字号、信息栏、视图齐全性均不判定，'
                '也不因该区域内容扣分。若打叉范围与实际作废范围不符，人工修正后重跑。'
                '</p>'
                % "".join(_cards))

    THEME_JS = """
(function(){
  var KEY='dwgReportTheme', DEF='night';
  var btns=[].slice.call(document.querySelectorAll('#seg button'));
  var imgs=[].slice.call(document.querySelectorAll('.pg-img img:not(.ole)'));
  var theme=DEF;
  // 单文件模式：凡 src 是 IMG 表 key 的图，一律换成真地址（主图由 apply() 管，src 是占位图不在表里）
  if(window.IMG){
    [].slice.call(document.querySelectorAll('img')).forEach(function(im){
      var k=im.getAttribute('src');
      if(IMG[k]) im.setAttribute('src',IMG[k]);
    });
  }
  function srcFor(im, t){
    var on=!!im.closest('.pg').dataset.mkOn;
    var k=(on && im.dataset[t+'Marked']) || im.dataset[t] || im.dataset.day;
    return (window.IMG && IMG[k]) || k;
  }
  function apply(t){
    if(!t) t=theme;
    theme=t;
    document.body.setAttribute('data-theme',t);
    btns.forEach(function(b){ b.setAttribute('aria-pressed', b.dataset.t===t?'true':'false'); });
    imgs.forEach(function(im){
      var s=srcFor(im,t);
      if(s && im.getAttribute('src')!==s) im.setAttribute('src',s);
    });
    try{localStorage.setItem(KEY,t);}catch(e){}
  }
  // 标注开关：仅作用于所在页，默认开。单文件模式下标注是 SVG 内的一层（dwg-mk），只切显隐
  document.querySelectorAll('.pg[data-has-marked]').forEach(function(card){
    var btn=card.querySelector('[data-mk]');
    if(!btn) return;
    var im=card.querySelector('.pg-img img:not(.ole)');
    card.dataset.mkOn='1';
    card.classList.add('mk-on');
    btn.classList.add('on');
    btn.addEventListener('click',function(){
      var on = card.dataset.mkOn!=='1';
      card.dataset.mkOn = on ? '1' : '';
      card.classList.toggle('mk-on', on);
      btn.classList.toggle('on', on);
      if(!im) return;
      var s=srcFor(im,theme);
      if(s) im.setAttribute('src',s);
    });
    });
  var saved=DEF;
  try{saved=localStorage.getItem(KEY)||DEF;}catch(e){}
  apply(saved);
  btns.forEach(function(b){ b.addEventListener('click',function(){ apply(b.dataset.t); }); });
  document.addEventListener('keydown',function(ev){
    if(ev.altKey||ev.ctrlKey||ev.metaKey) return;
    var t=ev.target;
    if(t && (t.tagName==='INPUT'||t.tagName==='TEXTAREA')) return;
    var m={'1':'night','2':'blue','3':'day','4':'mono'}[ev.key];
    if(m) apply(m);
  });
})();
"""

    ZOOM_JS = """
(function(){
  var MAX=8, STEP=1.2;
  var OVER=0.10;        // 越界阻尼：几乎拖不动（10%），只留一点阻力感，不会露出大片空白
  var SPRING=190;       // 松手回弹时长 ms

  function bind(card){
    var vp=card.querySelector('.pg-img');
    var stage=vp && vp.querySelector('.stage');
    var img=stage && stage.querySelector('svg.dwg, img:not(.ole)');
    var pct=card.querySelector('[data-zpct]');
    if(!vp||!stage||!img) return;
    var s=1, tx=0, ty=0, anim=0, drag=null, baseW=0, baseH=0;

    function measureBase(){
      baseW=stage.offsetWidth||vp.clientWidth||0;
      baseH=stage.offsetHeight||0;
      if(baseH>0) vp.style.height=baseH+'px';   // 固定视口高度，放大后画布在框内平移而不是把页面撑高
    }
    measureBase();

    function paint(){
      // 放大时改布局尺寸让浏览器按矢量重新栅格化，不再用 CSS scale() 缩放整层位图
      var bw=baseW||vp.clientWidth||1, bh=baseH||bw;
      if(s>1.001){
        stage.style.width=(bw*s).toFixed(2)+'px';
        stage.style.height=(bh*s).toFixed(2)+'px';
      }else{
        stage.style.width='';
        stage.style.height='';
      }
      stage.style.transform='translate3d('+tx.toFixed(2)+'px,'+ty.toFixed(2)+'px,0)';
      if(pct) pct.textContent=Math.round(s*100)+'%';
      vp.classList.toggle('zoomed', s>1.001);
    }

    function bounds(){
      var w=vp.clientWidth, h=vp.clientHeight;
      var sw=baseW, sh=baseH;
      if(!w||!h||!sw||!sh) return null;
      var cw=sw*s, ch=sh*s;
      return {
        fitX: cw<=w+0.5, fitY: ch<=h+0.5,
        minX: Math.min(0, w-cw), maxX: Math.max(0, w-cw),
        minY: Math.min(0, h-ch), maxY: Math.max(0, h-ch),
        cx: (w-cw)/2, cy: (h-ch)/2
      };
    }

    function clampHard(){
      var b=bounds(); if(!b) return;
      tx = b.fitX ? b.cx : Math.min(b.maxX, Math.max(b.minX, tx));
      ty = b.fitY ? b.cy : Math.min(b.maxY, Math.max(b.minY, ty));
    }

    function clampSoft(){
      var b=bounds(); if(!b) return;
      if(b.fitX) tx=b.cx;
      else if(tx>b.maxX) tx=b.maxX+(tx-b.maxX)*OVER;
      else if(tx<b.minX) tx=b.minX+(tx-b.minX)*OVER;
      if(b.fitY) ty=b.cy;
      else if(ty>b.maxY) ty=b.maxY+(ty-b.maxY)*OVER;
      else if(ty<b.minY) ty=b.minY+(ty-b.minY)*OVER;
    }

    function settle(){
      var b=bounds(); if(!b) return;
      var nx = b.fitX ? b.cx : Math.min(b.maxX, Math.max(b.minX, tx));
      var ny = b.fitY ? b.cy : Math.min(b.maxY, Math.max(b.minY, ty));
      if(Math.abs(nx-tx)<0.5 && Math.abs(ny-ty)<0.5){ tx=nx; ty=ny; paint(); return; }
      cancelAnimationFrame(anim);
      var sx=tx, sy=ty, t0=performance.now();
      function step(t){
        var k=Math.min(1,(t-t0)/SPRING), e=1-Math.pow(1-k,3);
        tx=sx+(nx-sx)*e; ty=sy+(ny-sy)*e;
        paint();
        if(k<1) anim=requestAnimationFrame(step);
      }
      anim=requestAnimationFrame(step);
    }

    function sync(){ cancelAnimationFrame(anim); clampHard(); paint(); }

    function zoomTo(mx,my,ns){
      ns=Math.max(1, Math.min(MAX, ns));
      if(Math.abs(ns-s)<1e-4) return;
      cancelAnimationFrame(anim);
      var k=ns/s;
      tx=mx-(mx-tx)*k; ty=my-(my-ty)*k; s=ns;
      sync();
    }

    function reset(){
      cancelAnimationFrame(anim);
      s=1; tx=0; ty=0;
      stage.style.transition='transform .2s ease-out';
      paint();
      setTimeout(function(){ stage.style.transition=''; }, 220);
    }

    // 滚轮：未放大时不接管；Ctrl+滚轮或已放大时缩放
    vp.addEventListener('wheel', function(ev){
      var down=ev.deltaY>0;
      if(s<=1.001 && (!ev.ctrlKey || down)) return;
      ev.preventDefault();
      var r=vp.getBoundingClientRect();
      zoomTo(ev.clientX-r.left, ev.clientY-r.top, s*(down?1/STEP:STEP));
    }, {passive:false});

    // 拖拽：越界带阻尼，松手回弹到边界
    vp.addEventListener('pointerdown', function(ev){
      if(ev.button!==0 || s<=1.001) return;
      ev.preventDefault();                      // 防止原生图片拖拽与文字选中
      cancelAnimationFrame(anim);
      drag={x:ev.clientX, y:ev.clientY, tx:tx, ty:ty, id:ev.pointerId};
      vp.classList.add('dragging');
      try{ vp.setPointerCapture(ev.pointerId); }catch(e){}
    });
    vp.addEventListener('pointermove', function(ev){
      if(!drag) return;
      ev.preventDefault();
      tx=drag.tx+(ev.clientX-drag.x);
      ty=drag.ty+(ev.clientY-drag.y);
      clampSoft();
      paint();
    }, {passive:false});
    function up(){
      if(!drag) return;
      try{ vp.releasePointerCapture(drag.id); }catch(e){}
      drag=null; vp.classList.remove('dragging');
      settle();
    }
    vp.addEventListener('pointerup', up);
    vp.addEventListener('pointercancel', up);

    // 双击：放大 / 复位
    vp.addEventListener('dblclick', function(ev){
      if(s>1.001){ reset(); return; }
      var r=vp.getBoundingClientRect();
      zoomTo(ev.clientX-r.left, ev.clientY-r.top, 2.6);
    });

    card.querySelectorAll('.zb [data-z]').forEach(function(b){
      b.addEventListener('click', function(ev){
        ev.stopPropagation();
        var act=b.getAttribute('data-z');
        if(act==='reset'){ reset(); return; }
        var r=vp.getBoundingClientRect();
        zoomTo(r.width/2, r.height/2, s*(act==='in'?1.35:1/1.35));
      });
    });
    if(pct) pct.addEventListener('click', reset);

    // 图片尺寸确定后校正边界（SVG 常已加载完，load 不触发，所以用 ResizeObserver 兜底）
    if(img && img.tagName==='IMG') img.addEventListener('load', function(){
      if(s<=1.001){ measureBase(); }
      sync();
    });
    if(window.ResizeObserver){
      new ResizeObserver(function(){
        if(!drag){
          if(s<=1.001){ measureBase(); }
          sync();
        }
      }).observe(vp);
    }
    window.addEventListener('resize', function(){
      if(s<=1.001){ measureBase(); }
      sync();
    });
    sync();
  }
  document.querySelectorAll('.pages > .pg').forEach(bind);
})();
"""

    # 注意：这里只输出赋值语句，不能再套 <script> —— 外层已有 <script> 块，
    # 内层出现 </script> 会让解析器提前收尾，整段 JS 变成语法错误，全站图片不显示。

    _review_cnt = sum(1 for _p in P if not (VOID_PAGES.get(_p.get("idx")) or {}).get("void"))

    # 局部口径覆盖（特批放宽）说明 —— 独立于视觉复核 overrides[]
    POLICY_BADGE = ""
    POLICY_BLOCK = ""
    _povr = R.get("policy_overrides") or []
    if isinstance(_povr, list):
        _prows = []
        for _po in _povr:
            if not isinstance(_po, dict):
                continue
            _pid = str(_po.get("id") or "-").strip()
            _ptitle = str(_po.get("title") or "").strip()
            _pcl = _po.get("clauses")
            if isinstance(_pcl, list):
                _cl_txt = "、".join(str(x).strip() for x in _pcl if str(x).strip()) or "-"
            else:
                _cl_txt = str(_pcl or "-").strip() or "-"
            _id_cell = (f'<span class="policy-id">{e(_pid)}</span>'
                        + (f'<span class="policy-title">{e(_ptitle)}</span>' if _ptitle else ""))
            _prows.append(
                f'<tr><td>{_id_cell}</td>'
                f'<td class="policy-cl">{e(_cl_txt)}</td>'
                f'<td class="td-p">{e(str(_po.get("impact") or "-"))}</td>'
                f'<td>{e(str(_po.get("reason") or "-"))}</td>'
                f'<td class="cl">{e(str(_po.get("approver") or "-"))}</td>'
                f'<td class="policy-exp">{e(str(_po.get("expires_at") or "-"))}</td></tr>'
            )
        if _prows:
            POLICY_BADGE = f'<span class="policy-badge">特批口径生效（{len(_prows)} 项）</span>'
            POLICY_BLOCK = (
                f'<h2>局部口径覆盖（特批放宽）说明 <span class="cnt">共 {len(_prows)} 项 · 与视觉复核差异分节列示</span></h2>'
                '<div class="policy-wrap"><table><thead><tr>'
                '<th style="width:160px">规则 ID</th><th style="width:110px">涉及条款</th>'
                '<th>放宽说明</th><th>原因</th><th style="width:100px">审批人</th>'
                '<th style="width:108px">到期日</th></tr></thead>'
                f'<tbody>{"".join(_prows)}</tbody></table></div>'
            )

    # 已过期且原本会命中当前图纸的局部覆盖提醒（读取同目录 facts.json.override_diagnostics[]）
    EXPIRED_OVERRIDE_BLOCK = ""
    _ovr_diags = FACTS.get("override_diagnostics") or []
    if isinstance(_ovr_diags, list):
        _exp_hits = [
            _d for _d in _ovr_diags
            if isinstance(_d, dict) and _d.get("status") == "expired"
            and _d.get("scope_matched_if_active") is True
        ]
        if _exp_hits:
            _eitems = []
            for _d in _exp_hits:
                _eid = str(_d.get("id") or "-").strip()
                _etit = str(_d.get("title") or "").strip()
                _eexp = str(_d.get("expires_at") or "-").strip()
                _eapp = str(_d.get("approver") or "-").strip()
                _eitems.append(
                    f'<li><code>{e(_eid)}</code>'
                    + (f' · <b>{e(_etit)}</b>' if _etit else '')
                    + f'<span class="exp-meta">到期日：{e(_eexp)} · 审批人：{e(_eapp)}</span></li>'
                )
            EXPIRED_OVERRIDE_BLOCK = (
                '<div class="exp-banner">'
                f'<div class="exp-banner-h">⚠ 过期局部口径规则提示（{len(_exp_hits)} 项已失效，本次已按主标准执行）</div>'
                '<div class="exp-banner-sub">以下局部口径覆盖规则的范围原本会命中本图纸，但均已超过到期日自动失效，本次验收未予放行、已严格按主标准判定。如需继续沿用，请重新发起审批并更新有效期。</div>'
                f'<ul class="exp-list">{"".join(_eitems)}</ul></div>'
            )

    OVR_BLOCK = ""
    _ovr = R.get("overrides") or []
    if isinstance(_ovr, list):
        _orows = []
        for _o in _ovr:
            if not isinstance(_o, dict):
                continue
            _shot = ""
            if REDACT:
                _shot = '<span class="ovr-miss">（对外脱敏版已省略复核截图附件）</span>'
            else:
                _ip = str(_o.get("image") or "").strip()
                if _ip:
                    _ap = _ip if os.path.isabs(_ip) else os.path.join(workdir, _ip)
                    if os.path.isfile(_ap):
                        _u = img_url(_ip)
                        _shot = ('<span class="ovr-shot"><img src="%s" alt="复核留痕"></span>' % _u
                                 if SINGLE else
                                 '<a class="ovr-shot" href="%s" target="_blank" rel="noopener">'
                                 '<img src="%s" alt="复核留痕"></a>' % (_u, _u))
                    else:
                        _shot = '<span class="ovr-miss">%s（文件缺失）</span>' % e(_ip)
            _orows.append(
                '<tr><td><code>%s</code></td><td class="ovr-from">%s</td><td class="ovr-to">%s</td>'
                '<td>%s</td><td>%s</td></tr>'
                % (e(str(_o.get("clause") or "-")), e(str(_o.get("from") or "-")),
                   e(str(_o.get("to") or "-")), e(str(_o.get("reason") or "-")), _shot))
        if _orows:
            OVR_BLOCK = (
                '<h2>机检 vs 复核差异 <span class="cnt">视觉复核推翻或修正的机检结论，共 %d 项</span></h2>'
                '<div class="ovr-wrap"><table><thead><tr><th style="width:92px">条款</th>'
                '<th style="width:190px">机检结论</th><th style="width:190px">复核结论</th>'
                '<th>理由</th><th style="width:150px">留痕</th></tr></thead>'
                '<tbody>%s</tbody></table></div>' % (len(_orows), "".join(_orows)))

    REVIEW_HINT = ('<i class="chip-sub">复核 %d</i>' % _review_cnt) if VOID_PAGES else ""

    NAV_JS = """
(function(){
  var cards=[].slice.call(document.querySelectorAll('.pg'));
  var btn=document.getElementById('pgsolo'), KEY='dwgReportOnlyIssues';
  function goTo(el){
    if(!el) return;
    var y=el.getBoundingClientRect().top+window.scrollY-12;
    window.scrollTo(0, y);      // 直接跳：smooth 在部分环境（无头/旧内核）不生效，翻页必须可靠
  }
  function setOnly(on){
    document.body.classList.toggle('only-issues', on);
    if(btn) btn.setAttribute('aria-pressed', on?'true':'false');
  }
  if(btn){
    btn.addEventListener('click', function(){
      var on=!document.body.classList.contains('only-issues');
      setOnly(on);
      try{localStorage.setItem(KEY, on?'1':'');}catch(e){}
      if(on){ goTo(document.querySelector('.pg[data-has-marked]')); }
    });
    try{ if(localStorage.getItem(KEY)==='1') setOnly(true); }catch(e){}
  }
  document.addEventListener('keydown', function(ev){
    if(ev.defaultPrevented||ev.ctrlKey||ev.metaKey||ev.altKey) return;
    var t=ev.target||{};
    if(/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName||'')||t.isContentEditable) return;
    if(ev.key==='f'||ev.key==='F'){ if(btn){ ev.preventDefault(); btn.click(); } return; }
    if(ev.key!=='ArrowLeft'&&ev.key!=='ArrowRight') return;
    var vis=cards.filter(function(c){ return c.offsetParent!==null; });
    if(!vis.length) return;
    var cur=0, best=1e9;      // 取离视口顶部最近的那一页当「当前页」，避免 12px 偏移导致来回跳同一页
    vis.forEach(function(c,i){ var d=Math.abs(c.getBoundingClientRect().top); if(d<best){ best=d; cur=i; } });
    var nx=ev.key==='ArrowRight'?Math.min(vis.length-1,cur+1):Math.max(0,cur-1);
    if(nx===cur) return;
    ev.preventDefault();
    goTo(vis[nx]);
    vis[nx].classList.add('pg-focus');
    setTimeout(function(){ vis[nx].classList.remove('pg-focus'); },900);
  });
})();
"""

    IMG_JS = ("var IMG=%s;" % json.dumps(IMG_MAP, separators=(",", ":"))) if (SINGLE and not REDACT) else ""
    # 单文件模式：所有页的颜色规则拼成一段样式，避免每页重复内联几何
    PAGE_CSS = ("\n".join(PAGE_SVG_CSS) if SINGLE else "") if not REDACT else ""
    TITLE_SUFFIX = "（对外脱敏版）" if REDACT else ""
    PAGES_CNT_SUFFIX = "· 原图已省略，仅位置示意" if REDACT else "· 矢量"
    if REDACT:
        FOOTER_PIPELINE = (
            "机检链路：DWG → %s → DXF → 事实抽取与问题定位；对外脱敏版不内联、不外链任何原图页、标注图或附件。"
            % ENGINE)
    else:
        FOOTER_PIPELINE = (
            "机检链路：DWG → %s → DXF → ezdxf 解析 → 逐页矢量 SVG"
            "（单文件模式每页只内联 1 份底图，主题与标注按层切换）。" % ENGINE)

    HTML = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="report-mode" content="{REPORT_MODE}">
<title>深化图纸验收报告{TITLE_SUFFIX} · {e(R["meta"]["file"])}</title>
<style>{CSS}
{PAGE_CSS}</style></head>
<body data-theme="night" data-report-mode="{REPORT_MODE}">
<div class="hero"><div class="wrap"><div class="hero-top">
 <div class="ring">
  <svg width="150" height="150" viewBox="0 0 120 120">
   <circle cx="60" cy="60" r="54" fill="none" stroke="#23262e" stroke-width="9"/>
   <circle cx="60" cy="60" r="54" fill="none" stroke="{color}" stroke-width="9" stroke-linecap="round"
    stroke-dasharray="{dash:.1f} {ring:.1f}"/>
  </svg>
  <div class="num"><b style="color:{color}">{score}</b><span>/ 100 分</span></div>
 </div>
 <div class="h-main">
  <div class="verdict-row">
   <div class="verdict">● {e(R["verdict"])} · {e(R["action"])}</div>
   {POLICY_BADGE}
  </div>
  <div class="filename">{e(R["meta"]["file"])}</div>
  <div class="sub">{e(R["line"])}</div>
  {REVIEW_MODEL_HTML}
  <div class="chips">
   <span class="chip">格式 <b>{e(R["meta"]["format"])}</b></span>
   <span class="chip">页数 <b>{R["meta"]["pages"]}</b>{REVIEW_HINT}</span>
   <span class="chip">实体 <b>{R["meta"]["entities"]}</b></span>
   <span class="chip">图层 <b>{R["meta"]["layers"]}</b></span>
   <span class="chip">标注 <b>{R["meta"]["dims"]}</b></span>
   <span class="chip">红线 <b style="color:#ff6b70">{R["redlines_hit"]}</b></span>
   <span class="chip">生成 <b>{GEN_TIME}</b></span>
   {REVIEW_CHIP_HTML}
  </div>
 </div>
</div></div></div>

<div class="wrap">
{PRIVACY_BANNER}
<h2>红线命中 <span class="cnt">一票否决，命中即退回</span></h2>
<div class="grid rl">{rl}</div>
{POLICY_BLOCK}

<h2>分项得分</h2>
<div class="bars">{bars}</div>

<div class="h2-row" id="pages"><h2>分页图纸</h2>
 <span class="cnt">按图框切分 · 需复核 {len(P) - len(void_page_idx)} 页（原图共 {len(P)} 页）· {PAGES_CNT_SUFFIX}</span>
 {VOID_HINT}
 <div class="seg" id="seg">
  <button type="button" data-t="night" aria-pressed="true">
   <i class="sw" style="background:linear-gradient(135deg,#0b0e13 50%,#eef2f8 50%)"></i>暗夜彩</button>
  <button type="button" data-t="blue" aria-pressed="false">
   <i class="sw" style="background:linear-gradient(135deg,#0d2b45 50%,#bcd9f2 50%)"></i>蓝图</button>
  <button type="button" data-t="day" aria-pressed="false">
   <i class="sw" style="background:linear-gradient(135deg,#fff 50%,#111 50%)"></i>白底彩</button>
  <button type="button" data-t="mono" aria-pressed="false">
   <i class="sw" style="background:linear-gradient(135deg,#fff 50%,#8a8a8a 50%)"></i>白底线稿</button>
 </div>
 {FILTER_BTN}
</div>
<div class="pages">{PAGES_HTML}</div>

<h2>问题明细与修改意见 <span class="cnt">共 {len(R["issues"])} 项</span></h2>
<table><thead><tr><th style="width:56px">级别</th><th style="width:92px">条款</th>
<th style="width:150px">位置</th><th>问题</th><th>修改意见</th></tr></thead>
    <tbody>{rows}</tbody></table>

    {OVR_BLOCK}
    {MAN_BLOCK}
    {VOID_BLOCK}
    {EXPIRED_OVERRIDE_BLOCK}
<div class="foot">
 {FOOTER_PIPELINE}<br>
 置信度高的判定：文字/图层/标注数量/联系方式与栏位归属/图框识别。置信度中：信息栏字段配对、视图齐全性。<br>
 判定依据：{e(R["meta"]["source"])} · 生成时间 {e(R["meta"]["date"])}
</div>
</div>
<script>
{IMG_JS}
{THEME_JS}
{ZOOM_JS}\n{NAV_JS}
</script>
</body></html>"""

    if REDACT:
        _residual = report_privacy.verify_redacted_html(HTML, REDACTOR, P)
        if _residual:
            print("对外脱敏检查未通过，报告未写出：仍检测到 "
                  + "、".join("%s %d 处" % (k, n) for k, n in _residual))
            return 2

    _od = os.path.dirname(os.path.abspath(out_path))
    if _od and not os.path.isdir(_od):
        os.makedirs(_od, exist_ok=True)   # 输出目录不存在就建，别在最后一步才崩
    try:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(HTML)
    except OSError as _ex:
        print("报告写入失败：%s（%s）" % (out_path, _ex))
        sys.exit(2)
    try:
        review_meta.write_report_stamp(workdir, report_path, REVIEW_PROV,
                                       html_path=out_path, root=os.path.dirname(HERE),
                                       source_info=REVIEW_SOURCE)
    except Exception as _ex:
        print("报告来源戳写入失败（不影响查看报告，但换模型复用校验将失效）：%s" % _ex)
    if SINGLE:
        print("written %s  %.1fMB（单文件，%d 页内联矢量底图，%d 张位图内联，路径去重 %d 条）"
              % (out_path, len(HTML.encode()) / 1048576, len(PAGE_SVG_CSS), len(IMG_MAP),
                 SVG_STATS["dup_paths"]))
    else:
        print("written", out_path, f"{len(HTML)/1024:.0f}KB")
    if REDACT:
        print("对外脱敏版：正文残留自检通过；原图页、标注图、OLE 位图与复核截图未写入报告。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
