# -*- coding: utf-8 -*-
"""报告隐私：可选对外脱敏文案处理、完整/对外版提示、工作目录敏感提示与最终检查。

边界：
  - 纯格式化/检查逻辑，不读取或改写原图，不删除任何原始文件。
  - 对外版只保留审核结论、可核实的审核模型标签和由坐标生成的空白问题位置示意；
    原始矢量图页（文字已转路径）、标注图、OLE 位图、复核截图无法可靠脱敏，一律省略并提示。
  - 正文脱敏覆盖已知敏感字段值、联系方式、订单/证件号码、邮箱、文件标识与人员姓名；
    无法保证识别所有自由文本中的可识别信息，对外前需人工复核。
"""
import html
import json
import math
import os
import re
import tempfile

MASK = "[已脱敏]"
MASK_PHONE = "[手机号已脱敏]"
MASK_TEL = "[电话已脱敏]"
MASK_CONTACT = "[联系方式已脱敏]"
MASK_EMAIL = "[邮箱已脱敏]"
MASK_ORDER = "[订单号已脱敏]"
MASK_CODE = "[编号已脱敏]"
MASK_ID = "[证件号已脱敏]"
MASK_FILE = "[图纸文件已脱敏]"
MASK_ADDR = "[地址已脱敏]"
MASK_CUSTOMER = "[客户信息已脱敏]"
MASK_PERSON = "[人员姓名已脱敏]"
MASK_APPROVER = "[审批人已脱敏]"
MASK_RAW = "[原文已脱敏]"

NOTICE_FILE = "SENSITIVE_NOTICE.txt"

_RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_TEL = re.compile(r"(?<!\d)0\d{2,3}-?\d{7,8}(?!\d)")
_RE_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])")
_RE_ORDER = re.compile(
    r"(?<![A-Za-z0-9])(?:ZD|BJ)-[A-Za-z0-9][A-Za-z0-9-]*[A-Za-z0-9](?![A-Za-z0-9])", re.I)
_RE_IDCARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

_CHECK_PATTERNS = (
    ("手机号", _RE_PHONE),
    ("座机号", _RE_TEL),
    ("邮箱", _RE_EMAIL),
    ("订单编号", _RE_ORDER),
    ("证件号", _RE_IDCARD),
)
_REPLACE_PATTERNS = (
    (_RE_IDCARD, MASK_ID),
    (_RE_EMAIL, MASK_EMAIL),
    (_RE_ORDER, MASK_ORDER),
    (_RE_PHONE, MASK_PHONE),
    (_RE_TEL, MASK_TEL),
)

_SENSITIVE_FIELD_RE = re.compile(
    r"(客户|业主|甲方|姓名|联系人|联系电话|电话|手机|联系方式|地址|订单|合同|编号|单号|"
    r"微信|邮箱|设计|制图|审核|测量|业务|楼盘|小区|项目)")
_SKIP_VALUES = {
    "", "-", "--", "—", "——", "/", "无", "空", "未填", "未填写", "未知", "同上",
    "**-**", "***", "N/A", "n/a", "na", "null", "None",
}
# 图纸通用栏名/视图/五金等非个人化词：不作为原文敏感词整词替换，避免把审核正文搅乱
_RAW_SKIP_VALUES = _SKIP_VALUES | {
    "客户", "客户方", "客户姓名", "姓名", "电话", "手机", "联系电话", "联系方式", "安装地址", "地址",
    "订单", "订单数", "订单编号", "订单号", "设计", "设计信息", "制图", "审核", "日期", "页码", "比例",
    "图框", "图纸", "图纸名称", "图纸名称+地址", "五金", "柜体", "柜门", "门板", "材料", "备注",
    "说明", "图例", "单位", "见光板", "收口", "颜色", "尺寸", "视图", "俯视图", "立面图", "侧视图",
    "结构图", "剖面图", "大样图", "节点图", "抽轨", "铰链", "反弹器", "拉手", "衣通", "灯带",
    "三视图尺寸", "柜体颜色", "柜门颜色", "柜体材料颜色", "柜门材料颜色", "安装", "包装", "定制",
}
_SEV_COLOR = {"致命": "#ef4444", "严重": "#f59e0b", "一般": "#38bdf8", "提示": "#9ca3af"}


def _valid_bbox(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        nums = [float(v) for v in value]
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(v) for v in nums):
        return None
    if nums[2] <= nums[0] or nums[3] <= nums[1]:
        return None
    return nums


def _label_for_field(field, value):
    f = field or ""
    if re.search(r"电话|手机|联系", f):
        if _RE_PHONE.search(value):
            return MASK_PHONE
        if _RE_TEL.search(value):
            return MASK_TEL
        return MASK_CONTACT
    if "邮箱" in f:
        return MASK_EMAIL
    if "微信" in f:
        return MASK_CONTACT
    if re.search(r"订单|合同", f):
        return MASK_ORDER
    if re.search(r"编号|单号", f):
        return MASK_CODE
    if "地址" in f:
        return MASK_ADDR
    if re.search(r"设计|制图|审核|测量|业务", f):
        return MASK_PERSON
    return MASK_CUSTOMER


def _add_derived_terms(red, value, label):
    """含数字/分隔符的敏感值（地址、文件名、项目名）额外提取其中的中文/英文片段，
    避免只替换整串而把项目名片段（如地址中的小区名）留在正文里。"""
    if not isinstance(value, str) or not re.search(r"[\d_\-/\\\s]", value):
        return
    for chunk in re.findall(r"[\u4e00-\u9fffA-Za-z]{2,}", value):
        if chunk == value or chunk in _RAW_SKIP_VALUES:
            continue
        if re.search(r"[\u4e00-\u9fff]", chunk) or len(chunk) >= 3:
            red.add_term(chunk, label)


class SensitiveRedactor(object):
    """已知敏感值 + 号码/单号等模式替换；保留模型标签原文不参与替换。"""

    def __init__(self):
        self._map = {}
        self._ordered = []
        self._finalized = False

    def add_term(self, value, label=MASK):
        if not isinstance(value, str):
            return
        v = value.strip()
        if len(v) < 2 or v in _SKIP_VALUES or v == label:
            return
        if v not in self._map:
            self._map[v] = label
        self._finalized = False

    def finalize(self):
        self._ordered = sorted(self._map.items(), key=lambda kv: (-len(kv[0]), kv[0]))
        self._finalized = True
        return self

    def scrub_text(self, text):
        if not isinstance(text, str) or not text:
            return text
        if not self._finalized:
            self.finalize()
        out = text
        for term, label in self._ordered:
            if term in out:
                out = out.replace(term, label)
        for rx, label in _REPLACE_PATTERNS:
            out = rx.sub(label, out)
        return out

    def scrub_obj(self, obj):
        if isinstance(obj, dict):
            out = {}
            for key, val in obj.items():
                if key == "approver" and isinstance(val, str) and val.strip():
                    out[key] = MASK_APPROVER
                else:
                    out[key] = self.scrub_obj(val)
            return out
        if isinstance(obj, list):
            return [self.scrub_obj(v) for v in obj]
        if isinstance(obj, str):
            return self.scrub_text(obj)
        return obj

    def terms(self):
        if not self._finalized:
            self.finalize()
        return list(self._ordered)


def mask_filename(name):
    s = str(name or "")
    ext = os.path.splitext(s.replace("\\", "/").rsplit("/", 1)[-1])[1]
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,8}", ext or ""):
        ext = ""
    return MASK_FILE + ext


def build_redactor(workdir, report_data, pages_data, facts_data):
    red = SensitiveRedactor()
    facts = facts_data if isinstance(facts_data, dict) else {}
    report = report_data if isinstance(report_data, dict) else {}

    file_names = []
    for src in (facts, report.get("meta") if isinstance(report.get("meta"), dict) else {}):
        if isinstance(src, dict):
            fn = src.get("file")
            if isinstance(fn, str) and fn.strip():
                file_names.append(fn.strip())
    for fn in file_names:
        base = os.path.basename(fn.replace("\\", "/"))
        red.add_term(fn, MASK_FILE)
        red.add_term(base, MASK_FILE)
        stem = os.path.splitext(base)[0]
        if len(stem) >= 3:
            red.add_term(stem, MASK_FILE)
            _add_derived_terms(red, stem, MASK_FILE)

    for item in facts.get("title_block") or []:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "")
        val = str(item.get("value") or "").strip()
        if not val or val in _SKIP_VALUES or val == field:
            continue
        if _SENSITIVE_FIELD_RE.search(field):
            label = _label_for_field(field, val)
            red.add_term(val, label)
            _add_derived_terms(red, val, label)

    for c in facts.get("contact_hits") or []:
        if not isinstance(c, dict):
            continue
        val = str(c.get("value") or "").strip()
        raw = str(c.get("raw") or "").strip()
        kind = str(c.get("kind") or "")
        for x in (val, raw):
            if not x:
                continue
            if "手机" in kind or _RE_PHONE.search(x):
                lbl = MASK_PHONE
            elif "邮箱" in kind or _RE_EMAIL.search(x):
                lbl = MASK_EMAIL
            elif "固话" in kind or "座机" in kind or "电话" in kind or _RE_TEL.search(x):
                lbl = MASK_TEL
            else:
                lbl = MASK_CONTACT
            red.add_term(x, lbl)

    ono = facts.get("order_no")
    if isinstance(ono, dict):
        vals = list(ono.get("values") or [])
        per = ono.get("per_page")
        if isinstance(per, dict):
            for pp in per.values():
                if isinstance(pp, dict):
                    vals.append(pp.get("value"))
        for v in vals:
            if isinstance(v, str) and v.strip():
                red.add_term(v.strip(), MASK_ORDER)

    for t in facts.get("texts") or []:
        if not isinstance(t, dict):
            continue
        tx = str(t.get("t") or "").strip()
        if not tx:
            continue
        if _RE_EMAIL.search(tx):
            red.add_term(tx, MASK_EMAIL)
        elif _RE_ORDER.search(tx):
            red.add_term(tx, MASK_ORDER)
        elif _RE_PHONE.search(tx):
            red.add_term(tx, MASK_PHONE)
        elif _RE_TEL.search(tx):
            red.add_term(tx, MASK_TEL)
        elif _RE_IDCARD.search(tx):
            red.add_term(tx, MASK_ID)
        else:
            # 其余图纸原文（客户/项目/备注等自由文本）作为原文词替换；
            # 跳过短编号、纯数字与通用栏名/视图词，避免破坏结构与条款编号。
            if (len(tx) >= 2 and tx not in _RAW_SKIP_VALUES
                    and not re.fullmatch(r"[\d\s.,:/\\~%()\-]+", tx)
                    and not (len(tx) <= 4 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]*", tx))):
                red.add_term(tx, MASK_RAW)

    for src in (report.get("policy_overrides") or [], facts.get("active_overrides") or [],
                facts.get("override_diagnostics") or []):
        if not isinstance(src, list):
            continue
        for it in src:
            if isinstance(it, dict):
                val = it.get("approver")
                if isinstance(val, str) and val.strip():
                    red.add_term(val.strip(), MASK_APPROVER)

    # 页面分析中的放行/命中联系方式（若有）
    if isinstance(pages_data, list):
        for pg in pages_data:
            if not isinstance(pg, dict):
                continue
            for key in ("phones", "phones_allowed"):
                vals = pg.get(key)
                if isinstance(vals, list):
                    for v in vals:
                        if isinstance(v, str) and v.strip():
                            lbl = MASK_PHONE if _RE_PHONE.search(v) else MASK_CONTACT
                            red.add_term(v.strip(), lbl)
    return red.finalize()


def scrub_report_content(redactor, report_data, pages_data, facts_data, voids):
    """在内存中返回脱敏后的副本，不改写工作目录原文件。"""
    rep = redactor.scrub_obj(report_data)
    if isinstance(rep, dict):
        meta = rep.get("meta")
        if isinstance(meta, dict) and isinstance(meta.get("file"), str):
            meta["file"] = mask_filename(meta["file"])
    return (rep, redactor.scrub_obj(pages_data),
            redactor.scrub_obj(facts_data), redactor.scrub_obj(voids))


def load_page_boxes(workdir):
    """读取 img/pages.json 的页框 bbox（纯数值几何，用于位置示意）。"""
    path = os.path.join(workdir, "img", "pages.json")
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        pages = data.get("pages") if isinstance(data, dict) else data
    except Exception:
        return out
    if not isinstance(pages, list):
        return out
    for i, pg in enumerate(pages):
        if not isinstance(pg, dict):
            continue
        try:
            idx = int(pg.get("index") or i + 1)
        except (TypeError, ValueError):
            continue
        bb = _valid_bbox(pg.get("bbox"))
        if bb:
            out[idx] = bb
    return out


def collect_location_boxes(workdir, report_data):
    """从 marks.json（若有）或 issues[].bbox 提取页号 -> 框列表，仅保留 bbox/序号/级别。"""
    out = {}
    mpath = os.path.join(workdir, "marks.json")
    if os.path.isfile(mpath):
        try:
            with open(mpath, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = None
        if isinstance(data, dict):
            for k, items in data.items():
                if not str(k).isdigit() or not isinstance(items, list):
                    continue
                pg = int(k)
                arr = []
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    bb = _valid_bbox(it.get("bbox"))
                    if not bb:
                        continue
                    arr.append({"no": it.get("no") or (len(arr) + 1),
                                "bbox": bb,
                                "sev": str(it.get("sev") or "一般")})
                if arr:
                    out[pg] = arr
    if not out and isinstance(report_data, dict):
        for idx, it in enumerate(report_data.get("issues") or []):
            if not isinstance(it, dict):
                continue
            bb = _valid_bbox(it.get("bbox"))
            if not bb:
                continue
            pg = None
            if isinstance(it.get("page"), int) and it.get("page") > 0:
                pg = it["page"]
            else:
                m = re.search(r"第\s*(\d+)", str(it.get("where") or ""))
                if m:
                    pg = int(m.group(1))
            if not pg:
                continue
            out.setdefault(pg, []).append(
                {"no": it.get("no") or (idx + 1), "bbox": bb,
                 "sev": str(it.get("sev") or "一般")})
    return out


def render_location_schematic(page_idx, page_box, boxes):
    """生成不含原图路径/文字的空白页框与问题框位置示意图（SVG）。"""
    try:
        pidx = int(page_idx)
    except (TypeError, ValueError):
        pidx = 0
    bb = _valid_bbox(page_box)
    if not bb:
        return ('<div class="loc-missing">缺页框坐标，未绘制位置示意；问题位置见「问题明细」表。</div>')
    x0, y0, x1, y1 = bb
    W = 1000.0
    try:
        H = W * (y1 - y0) / (x1 - x0)
    except ZeroDivisionError:
        H = 700.0
    if not math.isfinite(H) or H <= 0:
        H = 700.0
    H = round(max(200.0, min(1800.0, H)), 1)
    parts = [
        '<svg class="dwg dwg-schematic" xmlns="http://www.w3.org/2000/svg" '
        'viewBox="0 0 1000 %.1f" role="img" aria-label="第%d页问题位置示意（原图已省略）" '
        'data-loc-page="%d">' % (H, pidx, pidx),
        '<rect class="loc-outline" x="0.5" y="0.5" width="999" height="%.1f" fill="none" '
        'stroke="#64748b" stroke-width="2" stroke-dasharray="8 6" '
        'vector-effect="non-scaling-stroke"/>' % max(1.0, H - 1.0),
        '<text class="loc-label" x="18" y="34" font-size="26" fill="#9cc3ff" '
        'font-family="sans-serif">第 %d 页 · 问题位置示意（原图已省略）</text>' % pidx,
    ]
    drawn = 0
    for i, box in enumerate(boxes or []):
        if not isinstance(box, dict):
            continue
        mb = _valid_bbox(box.get("bbox"))
        if not mb:
            continue
        bx0 = max(0.0, min(W, (mb[0] - x0) / (x1 - x0) * W))
        bx1 = max(0.0, min(W, (mb[2] - x0) / (x1 - x0) * W))
        by0 = max(0.0, min(H, (y1 - mb[3]) / (y1 - y0) * H))
        by1 = max(0.0, min(H, (y1 - mb[1]) / (y1 - y0) * H))
        if bx1 < bx0:
            bx0, bx1 = bx1, bx0
        if by1 < by0:
            by0, by1 = by1, by0
        # 最小可见尺寸围绕中心对称扩展：框再小也保持中心对准问题位置，
        # 不能从角点单向撑大（窄框会因此偏移 >0.5，导致定位断言失败）。
        bw = bx1 - bx0
        bh = by1 - by0
        if bw < 10.0:
            cx = (bx0 + bx1) / 2.0
            bw = 10.0
            bx0, bx1 = cx - bw / 2.0, cx + bw / 2.0
        if bh < 10.0:
            cy = (by0 + by1) / 2.0
            bh = 10.0
            by0, by1 = cy - bh / 2.0, cy + bh / 2.0
        # 越界时整体平移（保持中心相对位置），不再只改单一角点。
        if bx1 > W:
            bx0 -= bx1 - W
            bx1 = W
        if by1 > H:
            by0 -= by1 - H
            by1 = H
        bx0 = max(0.0, bx0)
        by0 = max(0.0, by0)
        bw, bh = bx1 - bx0, by1 - by0
        sev = str(box.get("sev") or "一般")
        color = _SEV_COLOR.get(sev, "#38bdf8")
        no = box.get("no") or (i + 1)
        try:
            no = int(no)
        except (TypeError, ValueError):
            no = i + 1
        parts.append(
            '<g class="loc-box" data-box-no="%d" data-sev="%s">'
            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.14" '
            'stroke="%s" stroke-width="2" stroke-dasharray="9 5" rx="4" '
            'vector-effect="non-scaling-stroke"/>'
            '<circle cx="%.1f" cy="%.1f" r="13" fill="%s" stroke="#ffffff" stroke-width="1.5" '
            'vector-effect="non-scaling-stroke"/>'
            '<text x="%.1f" y="%.1f" text-anchor="middle" font-size="16" font-weight="bold" '
            'font-family="Arial,sans-serif" fill="#0b0e13">%d</text></g>'
            % (no, html.escape(sev), bx0, by0, bw, bh, color, color,
               max(16.0, bx0 - 14.0), by0 + bh / 2.0, color,
               max(16.0, bx0 - 14.0), by0 + bh / 2.0 + 5.0, no))
        drawn += 1
    if not drawn:
        parts.append(
            '<text class="loc-label" x="18" y="%.1f" font-size="24" fill="#8b93a1" '
            'font-family="sans-serif">本页无自动定位框；问题位置以问题明细表为准。</text>'
            % (H - 24.0))
    parts.append('</svg>')
    return "".join(parts)


def summarize_omitted(pages_data, ole_pages, report_data):
    pages = len(pages_data) if isinstance(pages_data, list) else 0
    ole = 0
    if isinstance(ole_pages, dict):
        for val in ole_pages.values():
            if isinstance(val, list):
                ole += len(val)
    shots = 0
    if isinstance(report_data, dict):
        for o in report_data.get("overrides") or []:
            if isinstance(o, dict) and str(o.get("image") or "").strip():
                shots += 1
    return {"pages": pages, "ole_images": ole, "override_images": shots}


def render_privacy_banner(mode, omitted=None):
    if mode == "redacted":
        o = omitted if isinstance(omitted, dict) else {}
        bits = []
        if o.get("pages"):
            bits.append("%d 页原始图页" % int(o["pages"]))
        if o.get("ole_images"):
            bits.append("%d 个 OLE 位图" % int(o["ole_images"]))
        if o.get("override_images"):
            bits.append("%d 项复核截图" % int(o["override_images"]))
        if not bits:
            bits.append("原始图页与附件")
        return (
            '<div class="privacy-banner privacy-redacted" role="note">'
            '<b>对外脱敏版</b> 已省略 %s：原图矢量页的文字已转为轮廓，位图/截图含原图像素，无法可靠去除原文，'
            '因此不内联也不外链任何原图或附件，仅保留问题位置示意。正文已替换已知敏感字段值、联系方式、'
            '订单/证件号码、文件标识与人员姓名；脱敏不能保证识别所有自由文本中的可识别信息，'
            '对外发送前请人工复核。'
            '<span class="privacy-retention">留存边界：原始数据仍只保留在内部工作目录，本工具不会自动删除原始记录。</span>'
            '</div>' % html.escape("、".join(bits))
        )
    return (
        '<div class="privacy-banner privacy-internal" role="note">'
        '<b>敏感信息提示</b> 本报告为内部完整版，含图纸原文与联系方式、客户/项目标识及完整图页/嵌入附件；'
        '仅限内部受控留存与审阅，请勿直接对外转发或上传到不受控位置。'
        '对外分享请使用 <code>workflow/report.py --redact</code> 生成脱敏版；'
        '工作目录内的 <code>SENSITIVE_NOTICE.txt</code> 说明留存边界，本工具不会自动删除任何原始记录。'
        '</div>'
    )


def _atomic_write_text(path, text):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".txt", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _count_files(root, exts):
    if not os.path.isdir(root):
        return 0
    n = 0
    for _base, _dirs, files in os.walk(root):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in exts:
                n += 1
    return n


def summarize_workdir(workdir, facts=None):
    if facts is None:
        fp = os.path.join(workdir, "facts.json")
        if os.path.isfile(fp):
            try:
                with open(fp, encoding="utf-8") as fh:
                    facts = json.load(fh)
            except Exception:
                facts = {}
        else:
            facts = {}
    facts = facts if isinstance(facts, dict) else {}
    texts = facts.get("texts") if isinstance(facts.get("texts"), list) else []
    contacts = facts.get("contact_hits") if isinstance(facts.get("contact_hits"), list) else []
    tbs = facts.get("title_block") if isinstance(facts.get("title_block"), list) else []
    img_n = _count_files(os.path.join(workdir, "img"), {".svg", ".png", ".jpg", ".jpeg"})
    ole_n = _count_files(os.path.join(workdir, "ole"), {".png", ".jpg", ".jpeg"})
    dxf_n = len([f for f in os.listdir(workdir)
                 if os.path.isfile(os.path.join(workdir, f)) and f.lower().endswith(".dxf")]) \
        if os.path.isdir(workdir) else 0
    notices = {
        "raw_texts": len(texts),
        "contacts": len(contacts),
        "title_block": len(tbs),
        "page_images": img_n,
        "ole_images": ole_n,
        "dxf_files": dxf_n,
    }
    notices["has_raw"] = any(notices[k] > 0 for k in
                             ("raw_texts", "contacts", "title_block", "page_images",
                              "ole_images", "dxf_files"))
    return notices


def notice_text(summary):
    return (
        "【敏感信息提示 / 留存边界】\n"
        "本工作目录含原始图纸相关内容：原始文字 %d 条，联系方式命中 %d 条，信息栏字段 %d 项，"
        "页面/矢量图片文件 %d 个，OLE 位图 %d 个，DXF 文件 %d 个。\n\n"
        "适用范围与留存边界：\n"
        "1. facts.json / facts_summary.json、转换后的 DXF、矢量页面 SVG、标注图、OLE 位图、"
        "复核截图与本提示文件仅限内部受控留存与审阅，不得随对外材料转发或上传到不受控位置。\n"
        "2. 对外分享请使用脱敏入口：python workflow/report.py \"<工作目录>\" --redact --out <输出.html>"
        "（未指定 --out 时默认写 report_redacted.html）。\n"
        "   对外脱敏版会省略原图页、标注图、OLE 位图与复核截图，并替换正文中已知敏感值/号码/单号/人员姓名；"
        "其正文仍可能保留非敏感审核描述，发送前仍需人工确认。\n"
        "3. 本工具不会自动删除、移动或改写原图与原始记录；清理或归档须按本单位留存制度，"
        "由责任人确认后人工操作。\n"
        % (summary["raw_texts"], summary["contacts"], summary["title_block"],
           summary["page_images"], summary["ole_images"], summary["dxf_files"])
    )


def write_workdir_notice(workdir, facts=None):
    """含原文的工作目录写入 SENSITIVE_NOTICE.txt（不删除/不改写其他文件）。"""
    workdir = os.path.abspath(workdir)
    if not os.path.isdir(workdir):
        return None
    summary = summarize_workdir(workdir, facts)
    if not summary["has_raw"]:
        return None
    text = notice_text(summary)
    path = os.path.join(workdir, NOTICE_FILE)
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                if fh.read() == text:
                    return path
        _atomic_write_text(path, text)
    except OSError as ex:
        print("敏感信息提示写入失败（不影响报告查看）：%s" % ex)
        return None
    return path


def verify_redacted_html(html_text, redactor, pages_data=None, workdir=None):
    """最终对外版自检：返回 [(类别, 命中数)]；任何非空都应拒绝写出。"""
    residual = []
    scan = re.sub(r'<div class="review-model".*?</div>', '', html_text, flags=re.S)
    # 只检查可见正文/属性；CSS/JS 常量里不含报告数据（图片内嵌单独检查）
    scan = re.sub(r"<style\b[^>]*>.*?</style>", "", scan, flags=re.S | re.I)
    scan = re.sub(r"<script\b[^>]*>.*?</script>", "", scan, flags=re.S | re.I)
    low = scan.lower()

    term_hits = 0
    for term, _label in redactor.terms():
        if term in scan or html.escape(term) in scan:
            term_hits += 1
    if term_hits:
        residual.append(("原始敏感词", term_hits))

    for name, rx in _CHECK_PATTERNS:
        hits = rx.findall(scan)
        if hits:
            residual.append((name, len(hits)))

    full_low = html_text.lower()
    if re.search(r"<img\b", html_text, re.I):
        residual.append(("图片标签", 1))
    if "data:image/" in full_low:
        residual.append(("内嵌图片数据", 1))
    if "base64," in full_low:
        residual.append(("base64 内嵌数据", 1))
    if "<path" in full_low:
        residual.append(("原始矢量路径", 1))

    if isinstance(pages_data, list):
        asset_names = set()
        for pg in pages_data:
            if not isinstance(pg, dict):
                continue
            vals = [pg.get("img")]
            for key in ("variants", "marked_variants"):
                v = pg.get(key)
                if isinstance(v, dict):
                    vals.extend(v.values())
            for val in vals:
                if isinstance(val, str) and val.strip():
                    base = val.replace("\\", "/").rsplit("/", 1)[-1]
                    if len(base) >= 5:
                        asset_names.add(base)
        if any(name in scan for name in asset_names):
            residual.append(("原图文件名", 1))
    return residual
