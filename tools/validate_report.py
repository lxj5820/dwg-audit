# -*- coding: utf-8 -*-
"""校验 report.json 是否符合 standards/ 与 output/report-schema.md 的硬性规则。

用法:
    python tools/validate_report.py <工作目录> [report.json] [--strict]

除硬性规则外还给两类提示（warning）：
    - 标注定位：issue 的锚点/引号值在该页命中多处、找不到，或锚点本身是图框栏名
      （auto_marks 会拆成小框或不画；想框准就在 issue 里直接给 bbox / marks[].xy）
    - overrides[]（视觉复核改判留痕）：{clause, from, to, reason, image?, pages?}
      结构错算 error；改判对象不在 redlines/issues 里、放行了却仍留在 redlines[]、
      没附依据图，都算 warning

返回码:
    0: 通过（可能有非阻断 warning）
    1: 存在硬性错误（违反铁律、禁用红线、分数不一致等）
"""
import datetime
import json
import os
import re
import sys

VALID_REDLINE_IDS = {
    "R1", "R2", "R3", "R4", "R5", "R6", "R7",
    "R9", "R10", "R13", "R15", "R16",
}
DEPRECATED_REDLINE_IDS = {
    "R8": "R8 已停用，禁止写入 redlines[] 或 issues[]",
    "R11": "原 R11（字号）已停用（E1 字高审核已于 v2.4.1 取消），不得写入 redlines[]",
    "R12": "原 R12（ctb）已降级为打分项 E2，不得写入 redlines[]",
    "R14": "R14（模板版本标记）已于 v2.4.1 停用，禁止写入 redlines[] 或 issues[]",
}
DEPRECATED_ISSUE_CLAUSES = {
    "R8": "R8 已停用，禁止写入 issues[]",
    "R14": "R14（模板版本标记）已于 v2.4.1 停用，禁止写入 issues[]",
    "E1": "E1（字高审核）已于 v2.4.1 取消，禁止作为扣分条款写入 issues[]",
}
VALID_SEVS = {"致命", "严重", "一般", "提示"}
EXPECTED_GROUP_MAX = {"A": 25, "B": 35, "C": 15, "D": 20, "E": 5}
EXPECTED_E_SUBITEM_MAX = {"E2": 1.0, "E3": 2.0, "E4": 2.0}


# 审图模型自由撰写评分说明。只拦明确的分段求和判据，不改分，也不按差值大小豁免。
_DIM_NUMBER = r"\d{1,7}(?:\.\d{1,4})?(?:mm|毫米)?"
_DIM_ADD = rf"{_DIM_NUMBER}(?:[+＋]{_DIM_NUMBER})+"
_DIM_EQUATION = re.compile(
    rf"{_DIM_NUMBER}[=＝≠]{_DIM_ADD}|{_DIM_ADD}(?:[=＝≠]|不等于|相差|差|缺|较){_DIM_NUMBER}", re.I)
_DIM_SUM_JUDGMENT = re.compile(
    r"(?:内空|净空|分段|分格|各段|分尺寸|尺寸链)[^，,]{0,12}?(?<!不)(?:之和|相加|加总|合计|累加|求和|总和)"
    r".{0,24}?(?:总尺寸|总体尺寸|总[宽长高深]|外尺寸|不符|不一致|不等|不足|不闭合|对不上|[差缺少短]\d|≠)"
    r"|(?:尺寸链|内空链|分段链|水平链|竖向链|高度链).{0,12}?(?:不闭合|未闭合|无法闭合|不封闭|差\d|缺\d)"
    r"|(?<!\d)18(?:mm|毫米)?板(?:件尺寸|厚度?|件厚度)(?:留空|未标注?|漏标|空白)[,，]?(?:扣[分\d]|降档|需补标)",
    re.I
)


def _has_dimension_sum(text, dimension_context):
    for part in re.split(r"[。；;\n]", text):
        part = re.sub(r"\s+", "", part)
        # 允许说明规则已停用，不能把三视图直接标注的差值当作分段差额。
        if re.search(r"(?:不再|无需|不要求|取消|不检查|不核对|不校验|不验算|严禁).{0,8}(?:内空|净空|分段|尺寸链)"
                     r"|(?:求和|之和|相加|尺寸链).{0,16}已(?:取消|停用)", part):
            continue
        if _DIM_SUM_JUDGMENT.search(part):
            return True
        # 识别「625+...=1437 较1527缺90」「928=40+888」等旧写法，避开分值加法。
        if "+" not in part and "＋" not in part:
            continue
        if dimension_context or re.search(r"内空|净空|分段|尺寸|总[宽长高深]|[宽高深]链|俯视|立面|侧视|结构图|剖面", part):
            for match in _DIM_EQUATION.finditer(part):
                if (re.search(r"\d{3}|mm|毫米", match[0], re.I)
                        or re.search(r"(?:内空|净空|分段|尺寸链|总尺寸|总[宽长高深])(?:尺寸|为|[:：])?$", part[:match.start()])):
                    return True
    return False


def _check_dimension_sums(data, errors):
    """仅校验报告结论与评分依据。保留原图文字、定位锚点和历史改判记录。"""
    def scan(path, value, dimension_context=False):
        if isinstance(value, str):
            if _has_dimension_sum(value, dimension_context):
                errors.append(f"{path} 仍有内空求和或因板厚留空扣分的判定。只核对三视图对应总尺寸，"
                              "18 mm 板厚允许留空。请去除该依据并重新核算受影响的评分。")
        elif isinstance(value, list):
            for i, v in enumerate(value):
                scan(f"{path}[{i}]", v, dimension_context)
        elif isinstance(value, dict):
            for key, v in value.items():
                scan(f"{path}.{key}", v, dimension_context)

    for field in ("line", "manual", "page_notes"):
        scan(field, data.get(field))
    for section, fields in (("scores", ("note", "items")), ("redlines", ("name", "evidence", "fix")),
                            ("issues", ("clause", "problem", "fix"))):
        records = data.get(section)
        if not isinstance(records, list):
            continue
        for i, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            label = str(record.get("clause") or record.get("name") or "").strip()
            is_dim = bool(re.match(r"^(?:[BD]|R17)", label, re.I))
            for field in fields:
                scan(f"{section}[{i}].{field}", record.get(field), is_dim)


def _extract_pages(text):
    """从中文页码描述中提取页码集合，如 '第1–3页、第5页' -> {1, 2, 3, 5}。"""
    if not isinstance(text, str):
        return set()
    pages = set()
    for m in re.finditer(r"第\s*(\d+)\s*[-–—~至]\s*(\d+)\s*页", text):
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b and (b - a) <= 500:
            pages.update(range(a, b + 1))
    for m in re.finditer(r"第\s*([0-9、,，\s]+)\s*页", text):
        for num in re.findall(r"\d+", m.group(1)):
            pages.add(int(num))
    return pages


CLEAR_WORDS = ("放行", "通过", "不判", "取消", "合格", "无问题", "豁免", "不计", "不扣分")
HIT_WORDS = ("致命", "严重", "红线", "扣分", "不合格", "命中", "退回")
OVERRIDE_REQUIRED = ("clause", "from", "to", "reason")


def _clause_ids(text):
    return set(re.findall(r"R\d{1,2}|[ABCDEF]\d{1,2}", str(text or "").upper()))


def _validate_overrides(data, outdir, redlines, issues, void_pages, total_pages, errors, warnings):
    """overrides[]：视觉复核改判留痕。每条 {clause, from, to, reason, image?, pages?}。
    结构错是 error；与 redlines/issues 对不上、缺依据图是 warning。"""
    if "overrides" not in data or data["overrides"] is None:
        return
    ov = data["overrides"]
    if not isinstance(ov, list):
        errors.append("overrides 必须是数组")
        return
    rl_ids = {str(r.get("id", "")).strip().upper() for r in redlines if isinstance(r, dict)}
    issue_ids = set()
    for it in issues:
        if isinstance(it, dict):
            issue_ids |= _clause_ids(it.get("clause"))
    for i, o in enumerate(ov):
        if not isinstance(o, dict):
            errors.append(f"overrides[{i}] 必须是对象")
            continue
        tag = f"overrides[{i}]"
        for k in OVERRIDE_REQUIRED:
            if not str(o.get(k) or "").strip():
                errors.append(f"{tag} 缺少必填字段 {k}")
        frm, to = str(o.get("from") or ""), str(o.get("to") or "")
        clause = str(o.get("clause") or "")
        ids = _clause_ids(clause)
        if frm.strip() and frm.strip() == to.strip():
            warnings.append(f"{tag} from 与 to 相同（{frm!r}），改判无意义")
        pages = set()
        for key in ("pages", "page"):
            v = o.get(key)
            if isinstance(v, list):
                pages |= {p for p in v if isinstance(p, int)}
            elif isinstance(v, int):
                pages.add(v)
        if 0 in pages:
            errors.append(f"{tag} 违反铁律：引用了原图区（第0页）")
        if void_pages and pages and pages.issubset(void_pages):
            warnings.append(f"{tag} 指向打叉作废页 {sorted(pages)}，作废页本来就不判")
        if total_pages and any(p > total_pages for p in pages):
            warnings.append(f"{tag} 页码超出总页数 {total_pages}: {sorted(pages)}")
        img = str(o.get("image") or "").strip()
        if not img:
            warnings.append(f"{tag} 未附依据图 image（视觉复核应记录看的是哪张图）")
        else:
            path = img if os.path.isabs(img) else os.path.join(outdir, img)
            if not os.path.isfile(path):
                warnings.append(f"{tag} 依据图不存在: {img}")
        if ids and not (ids & (rl_ids | issue_ids)):
            warnings.append(f"{tag} 改判对象 {sorted(ids)} 在 redlines[] / issues[] 里不存在，请核对 clause")
        if any(w in to for w in CLEAR_WORDS) and (ids & rl_ids):
            warnings.append(f"{tag} 已改判放行，但 redlines[] 仍含 {sorted(ids & rl_ids)}，两者只能留一个")
        if any(w in to for w in HIT_WORDS) and ids and not (ids & (rl_ids | issue_ids)):
            warnings.append(f"{tag} 改判为命中，但 {sorted(ids)} 不在 redlines[] / issues[] 里，应补进去")


def _check_issue_position(idx, it, pages, outdir, errors, warnings):
    """标注定位预警：锚点命中多处（框会拆散或不画）、找不到、或锚点是图框栏名。
    只在有 facts.json 时做；任何异常都不阻断校验。"""
    if it.get("bbox") or it.get("xy") or it.get("point") or it.get("marks"):
        return
    fp = os.path.join(outdir, "facts.json")
    if not os.path.isfile(fp) or not pages:
        return
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import auto_marks as am
        facts = json.load(open(fp, encoding="utf-8"))
        loc = am.Locator(facts, am.load_page_boxes(outdir))
        ck = am.clause_key(it.get("clause"))
        cands = []
        a = str(it.get("anchor") or "").strip()
        if a:
            cands.append(("anchor", a))
        for c in am.quote_candidates(it):
            if am.norm(c) != am.norm(a):
                cands.append(("引号值", c))
        for kind, c in cands:
            for p in sorted(pages):
                hits = loc.hits(p, c, exact=bool(it.get("exact")), max_h=None)
                if not hits:
                    if am.norm(c) in am.TEMPLATE_LABELS:
                        warnings.append(f"issues[{idx}] {kind}「{c}」是图框栏名，不会被画框；请改为具体值或给出 bbox")
                    else:
                        warnings.append(f"issues[{idx}] {kind}「{c}」在第{p}页找不到，该条不画框")
                elif len(hits) > am.MAX_SPLIT:
                    warnings.append(f"issues[{idx}] {kind}「{c}」在第{p}页命中 {len(hits)} 处，视为通用词不画框")
                elif len(hits) > 1:
                    warnings.append(f"issues[{idx}] {kind}「{c}」在第{p}页命中 {len(hits)} 处，"
                                    f"建议在 issue 里直接给 bbox（或 marks[].xy）确保框准")
        if not cands and am.CLAUSE_FIELDS.get(ck):
            for p in sorted(pages):
                if not loc.slot_boxes(p, am.CLAUSE_FIELDS[ck], 28):
                    warnings.append(f"issues[{idx}] 第{p}页右侧信息栏找不到 {am.CLAUSE_FIELDS[ck][:2]} 栏位，该条不画框")
    except Exception as ex:  # 校验器自身不能因定位模块出错而挂掉
        warnings.append(f"issues[{idx}] 标注定位预警未执行（{ex.__class__.__name__}: {ex}）")


POLICY_OVERRIDE_STR_REQUIRED = ("id", "impact", "reason", "approver")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _valid_iso_date(val):
    if not isinstance(val, str):
        return False
    m = _ISO_DATE_RE.match(val.strip())
    if not m:
        return False
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return True
    except ValueError:
        return False


def _validate_policy_overrides(data, outdir, errors, warnings, strict=False):
    """policy_overrides[]：局部口径覆盖留痕（独立于 overrides[] 视觉复核留痕）。

    每条必填：{id, clauses, impact, reason, approver, expires_at}（可选 title）。
    并交叉核对 facts.json.active_overrides[]（及 cabinets.json[].override_ids）：
    凡实际生效（applied_effects 非空）却未写入 policy_overrides[] 的规则，
    默认报 warning，--strict 时升级为 error 阻断。
    """
    reported_ids = set()
    if "policy_overrides" in data and data["policy_overrides"] is not None:
        pov = data["policy_overrides"]
        if not isinstance(pov, list):
            errors.append("policy_overrides 必须是数组")
        else:
            for i, po in enumerate(pov):
                tag = f"policy_overrides[{i}]"
                if not isinstance(po, dict):
                    errors.append(f"{tag} 必须是对象")
                    continue
                for k in POLICY_OVERRIDE_STR_REQUIRED:
                    v = po.get(k)
                    if not isinstance(v, str) or not v.strip():
                        errors.append(f"{tag} 缺少必填非空字符串字段 {k}")
                clauses = po.get("clauses")
                clauses_ok = (
                    (isinstance(clauses, str) and bool(clauses.strip()))
                    or (isinstance(clauses, list) and len(clauses) > 0
                        and all(isinstance(x, str) and bool(x.strip()) for x in clauses))
                )
                if not clauses_ok:
                    errors.append(f"{tag} 缺少必填字段 clauses（须为非空字符串或非空字符串列表）")
                exp = po.get("expires_at")
                if not _valid_iso_date(exp):
                    errors.append(f"{tag} expires_at 必须是合法 YYYY-MM-DD 日期，当前为: {exp!r}")
                if "title" in po and po["title"] is not None and not isinstance(po["title"], str):
                    errors.append(f"{tag} 可选字段 title 必须是字符串")
                pid = po.get("id")
                if isinstance(pid, str) and pid.strip():
                    reported_ids.add(pid.strip())

    # 交叉校验 facts.json.active_overrides[]（与 cabinets.json[].override_ids）
    effective_ids = set()
    fp = os.path.join(outdir, "facts.json")
    if os.path.isfile(fp):
        try:
            fdata = json.load(open(fp, encoding="utf-8"))
            if isinstance(fdata, dict):
                for ovr in (fdata.get("active_overrides") or []):
                    if not isinstance(ovr, dict):
                        continue
                    oid = str(ovr.get("id") or "").strip()
                    if oid and ovr.get("applied_effects"):
                        effective_ids.add(oid)
        except Exception:
            pass

    cp = os.path.join(outdir, "cabinets.json")
    if os.path.isfile(cp):
        try:
            cdata = json.load(open(cp, encoding="utf-8"))
            if isinstance(cdata, dict):
                for cab in (cdata.get("cabinets") or []):
                    if not isinstance(cab, dict):
                        continue
                    for oid in (cab.get("override_ids") or []):
                        s = str(oid or "").strip()
                        if s:
                            effective_ids.add(s)
        except Exception:
            pass

    missing = sorted(effective_ids - reported_ids)
    for eid in missing:
        msg = (f"policy_overrides 遗漏了实际生效的局部口径覆盖规则 {eid}，"
               f"请在 report.json.policy_overrides[] 中如实披露")
        if strict:
            errors.append(msg)
        else:
            warnings.append(msg)


def validate(outdir, report_path=None, strict=False):
    """返回 (errors, warnings)。"""
    errors = []
    warnings = []

    if not report_path:
        report_path = os.path.join(outdir, "report.json")
    if not os.path.isfile(report_path):
        return [f"找不到报告文件: {report_path}"], []

    try:
        with open(report_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as ex:
        return [f"report.json 解析失败: {ex}"], []

    if not isinstance(data, dict):
        return ["report.json 根节点必须是 JSON 对象"], []

    # 读取可选上下文：pages.json 与 voids.json
    total_pages = None
    pages_json = os.path.join(outdir, "img", "pages.json")
    if os.path.isfile(pages_json):
        try:
            pdata = json.load(open(pages_json, encoding="utf-8"))
            if isinstance(pdata, dict) and isinstance(pdata.get("pages"), list):
                total_pages = len(pdata["pages"])
            elif isinstance(pdata, list):
                total_pages = len(pdata)
        except Exception:
            pass

    void_pages = set()
    voids_json = os.path.join(outdir, "voids.json")
    if os.path.isfile(voids_json):
        try:
            vdata = json.load(open(voids_json, encoding="utf-8"))
            vp = vdata.get("pages", {}) if isinstance(vdata, dict) else {}
            if isinstance(vp, dict):
                for k, v in vp.items():
                    if isinstance(v, dict) and v.get("void") is True and str(k).isdigit():
                        void_pages.add(int(k))
        except Exception:
            pass

    # 1. 必填顶层字段
    for key in ("score", "verdict", "action", "scores", "redlines", "issues"):
        if key not in data:
            errors.append(f"缺少必填字段: {key}")

    score = data.get("score")
    if not isinstance(score, (int, float)) or not (0 <= score <= 100):
        errors.append(f"score 必须是 0–100 的数值，当前为: {score!r}")

    _check_dimension_sums(data, errors)

    # 2. scores 五组校验
    scores = data.get("scores")
    if isinstance(scores, list):
        if len(scores) != 5:
            errors.append(f"scores 应固定为 5 组（A/B/C/D/E），当前为 {len(scores)} 组")
        sum_get = 0.0
        sum_max = 0.0
        for idx, grp in enumerate(scores):
            if not isinstance(grp, dict):
                errors.append(f"scores[{idx}] 必须是对象")
                continue
            gname = str(grp.get("name", ""))
            gget = grp.get("get")
            gmax = grp.get("max")
            if not isinstance(gget, (int, float)) or not isinstance(gmax, (int, float)):
                errors.append(f"scores[{idx}] ({gname}) 缺少数值型 get/max")
                continue
            if gget < 0 or gget > gmax + 1e-6:
                errors.append(f"scores[{idx}] ({gname}) get={gget} 超出 [0, {gmax}]")
            sum_get += float(gget)
            sum_max += float(gmax)

            prefix = gname.strip()[:1].upper()
            if prefix in EXPECTED_GROUP_MAX and abs(gmax - EXPECTED_GROUP_MAX[prefix]) > 1e-6:
                errors.append(
                    f"scores[{idx}] ({gname}) max={gmax} 与标准权重 {EXPECTED_GROUP_MAX[prefix]} 不符"
                )

            items = grp.get("items")
            if isinstance(items, list) and items:
                if prefix == "E":
                    for sub_idx, sub_it in enumerate(items):
                        if not isinstance(sub_it, dict):
                            continue
                        sub_id = str(sub_it.get("id", "")).strip().upper()
                        if sub_id == "E1":
                            errors.append(
                                f"scores[{idx}].items[{sub_idx}] ({gname}) 含已停用子项 E1（字高审核已于 v2.4.1 取消，E 组仅保留 E2=1/E3=2/E4=2）"
                            )
                        elif sub_id in EXPECTED_E_SUBITEM_MAX:
                            sub_max = sub_it.get("max")
                            if isinstance(sub_max, (int, float)) and abs(float(sub_max) - EXPECTED_E_SUBITEM_MAX[sub_id]) > 0.05:
                                errors.append(
                                    f"scores[{idx}].items[{sub_idx}] ({sub_id}) max={sub_max} 与 v2.4.1 权重 {EXPECTED_E_SUBITEM_MAX[sub_id]:g} 不符"
                                )
                item_get = sum(float(it.get("get", 0)) for it in items if isinstance(it, dict))
                item_max = sum(float(it.get("max", 0)) for it in items if isinstance(it, dict))
                if abs(item_get - gget) > 0.15:
                    errors.append(
                        f"scores[{idx}] ({gname}) 子项 get 之和({item_get:.2f}) != 组得分({gget})"
                    )
                if abs(item_max - gmax) > 0.15:
                    errors.append(
                        f"scores[{idx}] ({gname}) 子项 max 之和({item_max:.2f}) != 组满分({gmax})"
                    )

        if abs(sum_max - 100.0) > 0.1:
            errors.append(f"scores 五组 max 之和应为 100，当前为 {sum_max:.2f}")
        if isinstance(score, (int, float)) and abs(sum_get - float(score)) > 0.6:
            errors.append(f"scores 五组 get 之和({sum_get:.2f}) 与顶层 score({score}) 不一致")
    elif "scores" in data:
        errors.append("scores 必须是数组")

    # 3. redlines 校验
    redlines = data.get("redlines")
    if isinstance(redlines, list):
        for idx, rl in enumerate(redlines):
            if not isinstance(rl, dict):
                errors.append(f"redlines[{idx}] 必须是对象")
                continue
            rid = str(rl.get("id", "")).strip().upper()
            if rid in DEPRECATED_REDLINE_IDS:
                errors.append(f"redlines[{idx}] ({rid}): {DEPRECATED_REDLINE_IDS[rid]}")
            elif rid not in VALID_REDLINE_IDS:
                errors.append(f"redlines[{idx}] 含未知红线编号: {rid!r}")

            pages_str = str(rl.get("pages", ""))
            ev = str(rl.get("evidence", ""))
            p_set = _extract_pages(pages_str) | _extract_pages(ev)
            if 0 in p_set:
                errors.append(f"redlines[{idx}] ({rid}) 违反铁律：引用了原图区（第0页）")
            if total_pages and any(p > total_pages for p in p_set):
                warnings.append(f"redlines[{idx}] ({rid}) 页码超出总页数 {total_pages}: {sorted(p_set)}")
            if void_pages and p_set and p_set.issubset(void_pages):
                errors.append(f"redlines[{idx}] ({rid}) 仅指向打叉作废页 {sorted(p_set)}，应跳过不判")
            if "不符合要求" in ev and not re.search(r"\d", ev):
                warnings.append(f"redlines[{idx}] ({rid}) evidence 过于笼统，建议补充实测值与位置")
    elif "redlines" in data:
        errors.append("redlines 必须是数组")

    # 4. issues 校验
    issues = data.get("issues")
    if isinstance(issues, list):
        for idx, it in enumerate(issues):
            if not isinstance(it, dict):
                errors.append(f"issues[{idx}] 必须是对象")
                continue
            sev = it.get("sev")
            if sev not in VALID_SEVS:
                errors.append(f"issues[{idx}] sev={sev!r} 非法，允许值: {sorted(VALID_SEVS)}")
            clause = str(it.get("clause", ""))
            for dep_id, dep_msg in DEPRECATED_ISSUE_CLAUSES.items():
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(dep_id) + r"(?![0-9])", clause, re.IGNORECASE):
                    errors.append(f"issues[{idx}] clause 引用了已停用的 {dep_id}（{dep_msg}）: {clause!r}")
            where = str(it.get("where", ""))
            w_pages = _extract_pages(where)
            if isinstance(it.get("pages"), list):
                for p in it["pages"]:
                    if not isinstance(p, int):
                        errors.append(f"issues[{idx}] pages 只能是整数页码: {p!r}")
                    else:
                        w_pages.add(p)
            if isinstance(it.get("page"), int):
                w_pages.add(it["page"])
            if 0 in w_pages:
                errors.append(f"issues[{idx}] 违反铁律：where/pages 引用了原图区（第0页）: {where!r}")
            if void_pages and w_pages and w_pages.issubset(void_pages):
                errors.append(f"issues[{idx}] 仅指向打叉作废页 {sorted(w_pages)}，不应写入 issues[]")
            if not w_pages and "全部页" not in where:
                warnings.append(f"issues[{idx}] where={where!r} 未含具体页码，报告可能无法分发到对应页脚")
            for key, n in (("bbox", 4), ("xy", 2), ("point", 2)):
                v = it.get(key)
                if v is not None and not (isinstance(v, list) and len(v) == n and all(isinstance(x, (int, float)) for x in v)):
                    errors.append(f"issues[{idx}] {key} 必须是 {n} 个数字的数组（模型坐标），当前为: {v!r}")
            if isinstance(it.get("marks"), list):
                for mi, m in enumerate(it["marks"]):
                    if not isinstance(m, dict) or not (m.get("bbox") or m.get("xy") or m.get("point")):
                        errors.append(f"issues[{idx}].marks[{mi}] 必须是带 bbox 或 xy 的对象")
                        continue
                    if not isinstance(m.get("page"), int) or m.get("page", 0) < 1:
                        errors.append(f"issues[{idx}].marks[{mi}] 缺少具体页码 page（≥1）")
            if str(it.get("fix", "")).strip() == "请整改":
                warnings.append(f"issues[{idx}] fix 为泛泛的「请整改」，建议给出具体改法")
            _check_issue_position(idx, it, w_pages, outdir, errors, warnings)
    elif "issues" in data:
        errors.append("issues 必须是数组")

    # 5. overrides[]（视觉复核改判留痕，可选）
    _validate_overrides(data, outdir, redlines if isinstance(redlines, list) else [],
                        issues if isinstance(issues, list) else [], void_pages, total_pages, errors, warnings)

    # 5b. policy_overrides[]（局部口径覆盖留痕，独立于视觉复核 overrides[]）
    _validate_policy_overrides(data, outdir, errors, warnings, strict=strict)

    # 6. verdict / action 与红线、分数一致性
    verdict = str(data.get("verdict", "")).strip()
    action = str(data.get("action", "")).strip()
    rl_count = len(redlines) if isinstance(redlines, list) else 0
    if isinstance(score, (int, float)):
        if (rl_count >= 1 or score < 70) and verdict != "不合格":
            errors.append(f"命中 {rl_count} 条红线、得分 {score}，verdict 应为「不合格」，当前为 {verdict!r}")
        if (rl_count >= 3 or score < 50) and action != "退回重做":
            warnings.append(f"命中 {rl_count} 条红线、得分 {score}，按标准 action 应为「退回重做」，当前为 {action!r}")

    return errors, warnings


def main():
    args = [a for a in sys.argv[1:] if a != "--strict"]
    strict = "--strict" in sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    outdir = os.path.abspath(args[0])
    report_path = os.path.abspath(args[1]) if len(args) >= 2 else None

    errors, warnings = validate(outdir, report_path, strict=strict)
    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[ERR]  {e}", file=sys.stderr)

    if errors or (strict and warnings):
        raise SystemExit(1)
    print(f"report.json 校验通过（{len(warnings)} 条提示）。")


if __name__ == "__main__":
    main()
