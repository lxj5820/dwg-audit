# -*- coding: utf-8 -*-
"""局部口径覆盖引擎（standards/overrides/*.json）。

设计原则（Fail-Closed / 单文件隔离 / 铁律不可突破 / 双轨留痕）：
  1. 默认扫描 <skill_root>/standards/overrides/*.json（忽略 `_` 开头文件）；
     目录不存在、为空或关闭覆盖时静默走主标准，不报错。
  2. 单个 JSON 语法错误、缺治理字段、重名 id、命中黑名单或参数越界仅拒载该文件
     （duplicate_id 冲突文件全部拒载），绝不阻断其余文件或主审图。
  3. 严禁覆盖三条铁律范围边界（原图区 page==0 / 作废页）、R1–R4/R15、
     以及评分权重与一票否决闸门。
  4. 有效期严格 Fail-Closed：as_of > expires_at 自动失效、绝不静默生效，
     并记录 scope_matched_if_active 提醒。
  5. scope 匹配严格隔离：只读 page>=1 非作废页的 title_block / order_no / 图纸名称
     与原始文件名，严禁读取 page==0 原图区或作废页。
"""
import datetime
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OVERRIDES_DIR = os.path.join(ROOT, "standards", "overrides")

SCHEMA_VERSION = "dwg-audit/override/1"
MAX_TTL_WARNING_DAYS = 180
MAX_REGEX_LEN = 120

SCOPE_WEIGHTS = {
    "order_no": 100,
    "customer": 40,
    "project": 40,
    "order_prefix": 20,
    "cabinet_keywords": 10,
}
ALLOWED_SCOPE_KEYS = set(SCOPE_WEIGHTS.keys())

ALLOWED_TOP_KEYS = {
    "schema",
    "id",
    "title",
    "enabled",
    "priority",
    "scope",
    "rules",
    "reason",
    "approver",
    "ticket",
    "effective_from",
    "expires_at",
    "$comment",
    "$schema",
}

ALLOWED_RULE_KEYS = {
    "R9", "R13", "R16", "R6", "R10", "A1", "notes_for_reviewer",
}

# A1 图框插入缩放上限特批范围（可放宽至 30~60 倍；不得放宽非等比缩放/无图框块）
A1_MAX_FRAME_SCALE_MIN = 30.0
A1_MAX_FRAME_SCALE_MAX = 60.0

# 已于 v2.4.1 正式停用的覆盖规则键：配置 JSON 中仍保留时不判整文件 invalid，
# 自动忽略并输出 warning 级诊断（status: "deprecated_rule" / "deprecated_only"）。
DEPRECATED_OVERRIDE_RULES = {"R14", "E1"}

# 不可突破黑名单（大小写不敏感匹配）：
#   1) 三条铁律范围边界（原图区 page==0 / 打叉作废页）
#   2) R1 / R2 / R3 / R4 / R15
#   3) 评分权重与一票否决闸门
FORBIDDEN_RULE_KEYS_LOWER = {
    # 铁律边界
    "page_zero", "allow_page_zero", "include_page_zero", "page0",
    "check_page_zero", "original_area", "allow_original_area",
    "void_pages", "allow_void_pages", "include_void_pages",
    "ignore_void_pages", "disable_voids", "skip_voids", "voids",
    "scope_boundary", "iron_rules", "iron_rule",
    # 不可覆盖红线
    "r1", "r2", "r3", "r4", "r15",
    # 评分权重与一票否决闸门
    "scoring", "weights", "score_weights", "score", "scores",
    "verdict", "veto", "pass_threshold", "grade", "grades",
    "action", "redline_veto", "one_vote_veto", "score_threshold",
}

# 各白名单规则内部禁止出现的越权子键（大小写不敏感）
FORBIDDEN_SUBKEYS_LOWER = {
    "R9": {"allow_none", "allow_no_frame", "allow_empty_frame", "disable", "disabled", "skip", "enabled"},
    "R13": {"allow_empty", "allow_blank", "allow_missing", "skip_customer", "skip_address",
            "skip_title", "disable", "disabled", "skip", "enabled"},
    "R16": {"disable", "disabled", "skip", "enabled", "allow_no_items", "ignore_no_items"},
    "R6": {"disable", "disabled", "skip", "enabled"},
    "R10": {"disable", "disabled", "skip", "enabled"},
    "A1": {"disable", "disabled", "skip", "enabled", "allow_none",
           "allow_no_frame", "allow_non_uniform", "relax_non_uniform"},
}

ALLOWED_R6_EXEMPT_VIEWS = {"结构图", "剖面图", "侧视图"}
R6_EXEMPT_REQUIRED_SCOPE = {"cabinet_keywords", "order_no", "project"}

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TPL_VER_RE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})$")

# 用于识别潜在 ReDoS 重复通配符并列（如 .*.* / .+.+ / \w+\w+ / \d+\d+）
_ADJACENT_REPEAT_RE = re.compile(
    r"(?<!\\)(?:\.\*|\.\+|\\w\+|\\w\*|\\d\+|\\d\*|\\s\+|\\s\*)"
    r"\s*(?:\.\*|\.\+|\\w\+|\\w\*|\\d\+|\\d\*|\\s\+|\\s\*)"
)


def parse_iso_date(value):
    """严格解析 YYYY-MM-DD，返回 datetime.date；非法抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError("日期必须是 YYYY-MM-DD 字符串")
    m = _ISO_DATE_RE.match(value.strip())
    if not m:
        raise ValueError("日期格式必须严格为 YYYY-MM-DD：%r" % (value,))
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return datetime.date(y, mo, d)


def parse_template_version(value):
    """严格校验 YYYY.MM.DD 模板版本号。"""
    if not isinstance(value, str):
        raise ValueError("min_template_version 必须是 YYYY.MM.DD 字符串")
    m = _TPL_VER_RE.match(value.strip())
    if not m:
        raise ValueError("min_template_version 格式必须为 YYYY.MM.DD：%r" % (value,))
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    datetime.date(y, mo, d)
    return value.strip()


def parse_as_of(as_of=None):
    """解析基准日期，默认今天。"""
    if as_of is None or as_of == "":
        return datetime.date.today()
    if isinstance(as_of, datetime.datetime):
        return as_of.date()
    if isinstance(as_of, datetime.date):
        return as_of
    return parse_iso_date(str(as_of))


def _is_nonempty_str(v):
    return isinstance(v, str) and bool(v.strip())


def _is_nonempty_str_list(v):
    return isinstance(v, list) and len(v) > 0 and all(_is_nonempty_str(x) for x in v)


def _read_quantifier(pat, pos):
    """若 pat[pos:] 以量词开头，返回 (next_pos, max_repeats_gt_1, is_unbounded)。
    否则返回 (pos, False, False)。
    """
    n = len(pat)
    if pos >= n:
        return pos, False, False
    ch = pat[pos]
    if ch in ("+", "*"):
        nxt = pos + 1
        if nxt < n and pat[nxt] in ("?", "+"):
            nxt += 1
        return nxt, True, True
    if ch == "?":
        nxt = pos + 1
        if nxt < n and pat[nxt] in ("?", "+"):
            nxt += 1
        return nxt, False, False
    if ch == "{":
        m = re.match(r"\{(\d+)(?:,(\d*))?\}", pat[pos:])
        if m:
            nxt = pos + m.end()
            if nxt < n and pat[nxt] in ("?", "+"):
                nxt += 1
            lo = int(m.group(1))
            hi_s = m.group(2)
            if hi_s is None:
                # 固定次数 {m}
                return nxt, lo > 1, False
            if hi_s == "":
                # 无上限 {m,}
                return nxt, True, True
            hi = int(hi_s)
            return nxt, hi > 1, False
    return pos, False, False


def _has_ambiguous_alternation(branches):
    """检测重复分组内的交替分支是否存在明显重叠风险（如 (a|aa)+ / (a|a)+ / (.|a)+）。"""
    if len(branches) < 2:
        return False
    norm_branches = [b.strip() for b in branches]
    # 存在空分支或完全相同分支
    if any(b == "" for b in norm_branches) or len(set(norm_branches)) < len(norm_branches):
        return True
    # 任一分支是另一分支前缀，或出现通配点/宽字符类
    for i, b1 in enumerate(norm_branches):
        for j, b2 in enumerate(norm_branches):
            if i == j:
                continue
            if b1.startswith(b2) or b2.startswith(b1):
                return True
            if b1[0] == "." or b2[0] == "." or b1[0] == b2[0]:
                return True
    return False


def check_regex_safe(pattern):
    """校验 R13 扩展正则：长度、合法性、静态 ReDoS 防护、禁止匹配空串/纯空白。

    返回 (ok: bool, error_msg: str)。
    """
    if not _is_nonempty_str(pattern):
        return False, "regex 必须为非空字符串"
    if len(pattern) > MAX_REGEX_LEN:
        return False, "regex 长度 %d 超过上限 %d" % (len(pattern), MAX_REGEX_LEN)

    try:
        rx = re.compile(pattern)
    except re.error as ex:
        return False, "regex 编译失败：%s" % ex

    # 禁止匹配空字符串或纯空白
    if rx.match("") or rx.fullmatch("") or rx.match("   ") or rx.fullmatch("   "):
        return False, "regex 禁止匹配空字符串或纯空白"

    # 静态 ReDoS 扫描：禁止嵌套量词、重复组内反向引用、重复重叠交替、并列通配重复
    if _ADJACENT_REPEAT_RE.search(pattern):
        return False, "regex 含并列重复通配符（ReDoS 风险）"

    # 栈帧：{has_repeat: bool, has_backref: bool, branches: [str], cur_branch: list[str]}
    stack = [{"has_repeat": False, "has_backref": False, "branches": [], "cur": []}]
    i = 0
    n = len(pattern)
    in_char_class = False

    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < n:
                nxt_ch = pattern[i + 1]
                tok = pattern[i:i + 2]
                if not in_char_class and nxt_ch.isdigit() and nxt_ch != "0":
                    stack[-1]["has_backref"] = True
                stack[-1]["cur"].append(tok)
                i += 2
                if not in_char_class:
                    q_end, gt1, _ = _read_quantifier(pattern, i)
                    if q_end > i:
                        if gt1:
                            stack[-1]["has_repeat"] = True
                        stack[-1]["cur"].append(pattern[i:q_end])
                        i = q_end
                continue
            i += 1
            continue

        if in_char_class:
            stack[-1]["cur"].append(ch)
            if ch == "]":
                in_char_class = False
                i += 1
                q_end, gt1, _ = _read_quantifier(pattern, i)
                if q_end > i:
                    if gt1:
                        stack[-1]["has_repeat"] = True
                    stack[-1]["cur"].append(pattern[i:q_end])
                    i = q_end
                continue
            i += 1
            continue

        if ch == "[":
            in_char_class = True
            stack[-1]["cur"].append(ch)
            i += 1
            if i < n and pattern[i] == "^":
                stack[-1]["cur"].append("^")
                i += 1
            if i < n and pattern[i] == "]":
                stack[-1]["cur"].append("]")
                i += 1
            continue

        if ch == "(":
            i += 1
            # 跳过分组前缀（(?: / (?P<...> / (?=... 等）
            if i < n and pattern[i] == "?":
                if pattern[i:i + 2] in ("?:", "?=", "?!", "?>"):
                    i += 2
                elif pattern[i:i + 3] in ("?<=", "?<!"):
                    i += 3
                elif pattern[i:i + 2] == "?P":
                    gt = pattern.find(">", i + 2)
                    if gt > 0:
                        i = gt + 1
                else:
                    # (?i) / (?aiLmsux:...) 等标志
                    m_flag = re.match(r"\?[a-zA-Z\-]+:", pattern[i:])
                    if m_flag:
                        i += m_flag.end()
            stack.append({"has_repeat": False, "has_backref": False, "branches": [], "cur": []})
            continue

        if ch == "|":
            top = stack[-1]
            top["branches"].append("".join(top["cur"]))
            top["cur"] = []
            i += 1
            continue

        if ch == ")":
            if len(stack) > 1:
                grp = stack.pop()
                grp["branches"].append("".join(grp["cur"]))
                i += 1
                q_end, gt1, _ = _read_quantifier(pattern, i)
                if q_end > i:
                    if gt1:
                        if grp["has_repeat"]:
                            return False, "regex 含嵌套量词（ReDoS 风险）"
                        if grp["has_backref"]:
                            return False, "regex 重复分组内含反向引用（ReDoS 风险）"
                        if len(grp["branches"]) >= 2 and _has_ambiguous_alternation(grp["branches"]):
                            return False, "regex 重复分组内含重叠交替分支（ReDoS 风险）"
                        stack[-1]["has_repeat"] = True
                    i = q_end
                else:
                    if grp["has_repeat"]:
                        stack[-1]["has_repeat"] = True
                    if grp["has_backref"]:
                        stack[-1]["has_backref"] = True
                stack[-1]["cur"].append("(" + "|".join(grp["branches"]) + ")")
                continue
            i += 1
            continue

        # 普通字符 / 原子
        stack[-1]["cur"].append(ch)
        i += 1
        q_end, gt1, _ = _read_quantifier(pattern, i)
        if q_end > i:
            if gt1:
                stack[-1]["has_repeat"] = True
            stack[-1]["cur"].append(pattern[i:q_end])
            i = q_end

    return True, ""


def _validate_rule_object(obj, filename):
    """校验单个覆盖规则对象。

    返回 (ok: bool, normalized_rule_or_None, error_code, error_message, ttl_days)。
    """
    if not isinstance(obj, dict):
        return False, None, "not_object", "JSON 根节点必须是对象", 0

    # 0. 顶层允许键白名单校验（Fail-Closed：防止误拼如 "enable": false 静默按默认 enabled=true 生效）
    unknown_top = sorted(str(k) for k in obj if k not in ALLOWED_TOP_KEYS)
    if unknown_top:
        return False, None, "unknown_top_key", (
            "顶层含未知键 %s，仅允许 %s" % (unknown_top, sorted(ALLOWED_TOP_KEYS))
        ), 0

    # 1. 必填治理字段
    if obj.get("schema") != SCHEMA_VERSION:
        return False, None, "invalid_schema", (
            "schema 必须为 %r，当前为 %r" % (SCHEMA_VERSION, obj.get("schema"))
        ), 0

    for field in ("id", "title", "approver"):
        if not _is_nonempty_str(obj.get(field)):
            return False, None, "missing_field", "缺少必填非空字符串字段：%s" % field, 0

    reason = obj.get("reason")
    if not _is_nonempty_str(reason) or len(reason.strip()) < 6:
        return False, None, "invalid_reason", "reason 必须为长度 >= 6 的非空字符串", 0

    # enabled / priority 可选字段
    enabled = obj.get("enabled", True)
    if not isinstance(enabled, bool):
        return False, None, "invalid_enabled", "enabled 必须为布尔值", 0

    priority = obj.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, (int, float)):
        return False, None, "invalid_priority", "priority 必须为数值（非布尔）", 0

    # 可选元数据字段基本类型兼容性校验（允许字符串或 null）
    for opt_field in ("ticket", "$comment", "$schema"):
        if opt_field in obj and obj[opt_field] is not None and not isinstance(obj[opt_field], str):
            return False, None, "invalid_optional_field", (
                "可选字段 %s 必须为字符串或 null" % opt_field
            ), 0

    # 有效期严格校验（禁止缺失 / null / 空串 / "never"）
    raw_eff = obj.get("effective_from")
    raw_exp = obj.get("expires_at")
    try:
        eff_date = parse_iso_date(raw_eff)
    except ValueError as ex:
        return False, None, "invalid_effective_from", "effective_from 非法：%s" % ex, 0
    try:
        exp_date = parse_iso_date(raw_exp)
    except ValueError as ex:
        return False, None, "invalid_expires_at", "expires_at 非法：%s" % ex, 0
    if exp_date < eff_date:
        return False, None, "invalid_date_range", (
            "expires_at (%s) 早于 effective_from (%s)" % (exp_date.isoformat(), eff_date.isoformat())
        ), 0
    ttl_days = (exp_date - eff_date).days

    # 2. scope 校验
    scope = obj.get("scope")
    if not isinstance(scope, dict) or not scope:
        return False, None, "invalid_scope", "scope 必须为非空对象（严禁全局通配）", 0
    norm_scope = {}
    for sk, sv in scope.items():
        if sk not in ALLOWED_SCOPE_KEYS:
            return False, None, "invalid_scope_key", (
                "scope 含未知维度 %r，仅允许 %s" % (sk, sorted(ALLOWED_SCOPE_KEYS))
            ), 0
        if not _is_nonempty_str_list(sv):
            return False, None, "invalid_scope_value", (
                "scope.%s 必须为非空字符串列表" % sk
            ), 0
        norm_scope[sk] = [x.strip() for x in sv]
    if not norm_scope:
        return False, None, "invalid_scope", "scope 至少须包含 1 个有效维度", 0

    # 3. rules 校验：先检黑名单，再检未知键，再逐条检参数约束
    rules = obj.get("rules")
    if not isinstance(rules, dict) or not rules:
        return False, None, "invalid_rules", "rules 必须为非空对象", 0

    for rk in rules:
        if not isinstance(rk, str):
            return False, None, "invalid_rule_key", "rules 键名必须为字符串", 0
        if rk.strip().lower() in FORBIDDEN_RULE_KEYS_LOWER:
            return False, None, "forbidden_rule", "禁止覆盖不可突破黑名单项：%s" % rk, 0

    for rk in rules:
        if rk not in ALLOWED_RULE_KEYS and rk not in DEPRECATED_OVERRIDE_RULES:
            return False, None, "unknown_rule_key", (
                "rules 含未知规则键 %r，允许范围：%s" % (rk, sorted(ALLOWED_RULE_KEYS))
            ), 0

    deprecated_keys = sorted(rk for rk in rules if rk in DEPRECATED_OVERRIDE_RULES)
    norm_rules = {}

    # 逐项校验白名单规则（已停用的 R14/E1 自动跳过，不校验不执行）
    if "R9" in rules:
        r9 = rules["R9"]
        if not isinstance(r9, dict) or not r9:
            return False, None, "invalid_r9", "rules.R9 必须为非空对象", 0
        for subk in r9:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["R9"]:
                return False, None, "forbidden_rule", "rules.R9 禁止设置 %s" % subk, 0
            if subk not in {"allow_frame_blocks"}:
                return False, None, "invalid_r9", "rules.R9 含未知参数：%s" % subk, 0
        if not _is_nonempty_str_list(r9.get("allow_frame_blocks")):
            return False, None, "invalid_r9", "rules.R9.allow_frame_blocks 必须为非空字符串列表", 0
        norm_rules["R9"] = {"allow_frame_blocks": [x.strip() for x in r9["allow_frame_blocks"]]}

    if "R13" in rules:
        r13 = rules["R13"]
        if not isinstance(r13, dict) or not r13:
            return False, None, "invalid_r13", "rules.R13 必须为非空对象", 0
        for subk in r13:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["R13"]:
                return False, None, "forbidden_rule", "rules.R13 禁止设置 %s" % subk, 0
            if subk not in {"extra_order_patterns"}:
                return False, None, "invalid_r13", "rules.R13 含未知参数：%s" % subk, 0
        pats = r13.get("extra_order_patterns")
        if not isinstance(pats, list) or not pats:
            return False, None, "invalid_r13", "rules.R13.extra_order_patterns 必须为非空数组", 0
        norm_pats = []
        for idx, p in enumerate(pats):
            if not isinstance(p, dict):
                return False, None, "invalid_r13", "extra_order_patterns[%d] 必须为对象" % idx, 0
            unknown_pk = set(p.keys()) - {"regex", "label"}
            if unknown_pk:
                return False, None, "invalid_r13", (
                    "extra_order_patterns[%d] 含未知键：%s" % (idx, sorted(unknown_pk))
                ), 0
            if not _is_nonempty_str(p.get("label")):
                return False, None, "invalid_r13", "extra_order_patterns[%d] 缺少非空 label" % idx, 0
            ok_rx, rx_err = check_regex_safe(p.get("regex"))
            if not ok_rx:
                return False, None, "invalid_r13_regex", (
                    "extra_order_patterns[%d] %s" % (idx, rx_err)
                ), 0
            norm_pats.append({"regex": p["regex"], "label": p["label"].strip()})
        norm_rules["R13"] = {"extra_order_patterns": norm_pats}

    if "R16" in rules:
        r16 = rules["R16"]
        if r16 is False or r16 is None:
            return False, None, "forbidden_rule", "禁止关闭整个 R16", 0
        if not isinstance(r16, dict) or not r16:
            return False, None, "invalid_r16", "rules.R16 必须为非空对象", 0
        for subk in r16:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["R16"]:
                return False, None, "forbidden_rule", "rules.R16 禁止设置 %s" % subk, 0
            if subk not in {"extra_brands", "extra_products", "hint_categories"}:
                return False, None, "invalid_r16", "rules.R16 含未知参数：%s" % subk, 0
        nr16 = {}
        for map_key in ("extra_brands", "extra_products"):
            if map_key in r16:
                mp = r16[map_key]
                if not isinstance(mp, dict) or not mp:
                    return False, None, "invalid_r16", "rules.R16.%s 必须为非空对象" % map_key, 0
                clean_mp = {}
                for cat, vals in mp.items():
                    if not _is_nonempty_str(cat) or not _is_nonempty_str_list(vals):
                        return False, None, "invalid_r16", (
                            "rules.R16.%s[%r] 必须为非空字符串列表" % (map_key, cat)
                        ), 0
                    clean_mp[cat.strip()] = [x.strip() for x in vals]
                nr16[map_key] = clean_mp
        if "hint_categories" in r16:
            if not _is_nonempty_str_list(r16["hint_categories"]):
                return False, None, "invalid_r16", "rules.R16.hint_categories 必须为非空字符串列表", 0
            nr16["hint_categories"] = [x.strip() for x in r16["hint_categories"]]
        norm_rules["R16"] = nr16

    if "R6" in rules:
        r6 = rules["R6"]
        if not isinstance(r6, dict) or not r6:
            return False, None, "invalid_r6", "rules.R6 必须为非空对象", 0
        for subk in r6:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["R6"]:
                return False, None, "forbidden_rule", "rules.R6 禁止设置 %s" % subk, 0
            if subk not in {"exempt_views", "force_no_door_keywords", "section_substitutes_side"}:
                return False, None, "invalid_r6", "rules.R6 含未知参数：%s" % subk, 0
        nr6 = {}
        if "exempt_views" in r6:
            ev = r6["exempt_views"]
            if not _is_nonempty_str_list(ev):
                return False, None, "invalid_r6", "rules.R6.exempt_views 必须为非空字符串列表", 0
            clean_ev = [x.strip() for x in ev]
            bad_ev = [x for x in clean_ev if x not in ALLOWED_R6_EXEMPT_VIEWS]
            if bad_ev:
                return False, None, "invalid_r6_exempt_views", (
                    "rules.R6.exempt_views 仅允许 %s 子集，非法项：%s（严禁免除俯视图/立面图）"
                    % (sorted(ALLOWED_R6_EXEMPT_VIEWS), bad_ev)
                ), 0
            if not (set(norm_scope.keys()) & R6_EXEMPT_REQUIRED_SCOPE):
                return False, None, "invalid_r6_scope", (
                    "rules.R6.exempt_views 要求 scope 至少包含 cabinet_keywords / order_no / project 之一"
                ), 0
            nr6["exempt_views"] = clean_ev
        if "force_no_door_keywords" in r6:
            if not _is_nonempty_str_list(r6["force_no_door_keywords"]):
                return False, None, "invalid_r6", "rules.R6.force_no_door_keywords 必须为非空字符串列表", 0
            nr6["force_no_door_keywords"] = [x.strip() for x in r6["force_no_door_keywords"]]
        if "section_substitutes_side" in r6:
            if not isinstance(r6["section_substitutes_side"], bool):
                return False, None, "invalid_r6", "rules.R6.section_substitutes_side 必须为布尔值", 0
            nr6["section_substitutes_side"] = r6["section_substitutes_side"]
        norm_rules["R6"] = nr6

    if "R10" in rules:
        r10 = rules["R10"]
        if not isinstance(r10, dict) or not r10:
            return False, None, "invalid_r10", "rules.R10 必须为非空对象", 0
        for subk in r10:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["R10"]:
                return False, None, "forbidden_rule", "rules.R10 禁止设置 %s" % subk, 0
            if subk not in {"extra_allowed_dim_layers"}:
                return False, None, "invalid_r10", "rules.R10 含未知参数：%s" % subk, 0
        if not _is_nonempty_str_list(r10.get("extra_allowed_dim_layers")):
            return False, None, "invalid_r10", "rules.R10.extra_allowed_dim_layers 必须为非空字符串列表", 0
        norm_rules["R10"] = {
            "extra_allowed_dim_layers": [x.strip() for x in r10["extra_allowed_dim_layers"]]
        }

    if "A1" in rules:
        a1 = rules["A1"]
        if not isinstance(a1, dict) or not a1:
            return False, None, "invalid_a1", "rules.A1 必须为非空对象", 0
        for subk in a1:
            if str(subk).lower() in FORBIDDEN_SUBKEYS_LOWER["A1"]:
                return False, None, "forbidden_rule", "rules.A1 禁止设置 %s" % subk, 0
            if subk != "max_frame_scale":
                return False, None, "invalid_a1", "rules.A1 含未知参数：%s" % subk, 0
        val = a1.get("max_frame_scale")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return False, None, "invalid_a1", "rules.A1.max_frame_scale 必须为数值（非布尔）", 0
        if not (A1_MAX_FRAME_SCALE_MIN <= float(val) <= A1_MAX_FRAME_SCALE_MAX):
            return False, None, "invalid_a1_range", (
                "rules.A1.max_frame_scale 必须在 [%s, %s]：%r"
                % (A1_MAX_FRAME_SCALE_MIN, A1_MAX_FRAME_SCALE_MAX, val)
            ), 0
        norm_rules["A1"] = {"max_frame_scale": float(val)}

    if "notes_for_reviewer" in rules:
        nfr = rules["notes_for_reviewer"]
        if not _is_nonempty_str_list(nfr):
            return False, None, "invalid_notes", "rules.notes_for_reviewer 必须为非空字符串列表", 0
        norm_rules["notes_for_reviewer"] = [x.strip() for x in nfr]

    normalized = {
        "schema": SCHEMA_VERSION,
        "id": obj["id"].strip(),
        "title": obj["title"].strip(),
        "file": filename,
        "scope": norm_scope,
        "rules": norm_rules,
        "reason": reason.strip(),
        "approver": obj["approver"].strip(),
        "effective_from": eff_date.isoformat(),
        "expires_at": exp_date.isoformat(),
        "_effective_date": eff_date,
        "_expires_date": exp_date,
        "enabled": enabled,
        "priority": priority,
        "_ttl_days": ttl_days,
        "_deprecated_rules": deprecated_keys,
    }
    return True, normalized, "", "", ttl_days


def _norm_field(s):
    return re.sub(r"[\s:：_\-]+", "", str(s or ""))


def build_match_context(file_name="", title_block=None, order_no=None,
                        frames=None, page_boxes=None, void_pages=None):
    """构建 scope 5 维匹配上下文（严格铁律隔离）。

    严格只读 page >= 1 非作废页的 title_block / order_no / 图纸名称 与原始文件名；
    严禁读取 page == 0 原图区或作废页！
    """
    void_set = {int(p) for p in (void_pages or ()) if isinstance(p, int) or str(p).isdigit()}

    order_nos = []
    customers = []
    projects = []
    drawing_titles = []

    def _add_unique(lst, val):
        s = str(val or "").strip()
        if s and s not in lst:
            lst.append(s)

    # 1. order_no.per_page（仅 page >= 1 且非作废页）
    if isinstance(order_no, dict):
        per_page = order_no.get("per_page") or {}
        if isinstance(per_page, dict) and per_page:
            for pk, rec in sorted(per_page.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
                if not str(pk).isdigit():
                    continue
                pno = int(pk)
                if pno < 1 or pno in void_set:
                    continue
                if isinstance(rec, dict):
                    _add_unique(order_nos, rec.get("value"))
        elif not title_block:
            # 兼容仅传 values 且未传 per_page 的最小上下文调用
            for v in (order_no.get("values") or []):
                _add_unique(order_nos, v)

    # 2. title_block（严格过滤 page >= 1 且非作废页）
    for r in (title_block or []):
        if not isinstance(r, dict):
            continue
        pno = r.get("page", 0)
        if not isinstance(pno, int) or pno < 1 or pno in void_set:
            continue
        fld = _norm_field(r.get("field", ""))
        val = str(r.get("value") or "").strip()
        if not fld or not val:
            continue
        if "订单编号" in fld or "订单号" in fld:
            _add_unique(order_nos, val)
        elif fld == "图纸名称":
            if val != "图纸名称":
                _add_unique(drawing_titles, val)
        elif any(k in fld for k in ("地址", "项目", "楼盘")):
            _add_unique(projects, val)
        elif any(k in fld for k in ("客户", "业主", "甲方")) and not any(
            k in fld for k in ("电话", "手机", "联系", "地址")
        ):
            _add_unique(customers, val)

    # 3. frames 块属性「图纸名称」（仅映射到 page >= 1 且非作废页的图框）
    if frames and page_boxes:
        for fr in frames:
            if not isinstance(fr, dict):
                continue
            nm = str((fr.get("attribs") or {}).get("图纸名称") or "").strip()
            b = fr.get("bbox")
            if not nm or nm == "图纸名称" or not b or len(b) != 4:
                continue
            cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
            for pno, pb in enumerate(page_boxes, 1):
                if pno in void_set:
                    continue
                x0, y0, x1, y1 = pb
                if x0 <= cx <= x1 and y0 <= cy <= y1:
                    _add_unique(drawing_titles, nm)
                    break

    return {
        "file_name": str(file_name or "").strip(),
        "order_nos": order_nos,
        "customers": customers,
        "projects": projects,
        "drawing_titles": drawing_titles,
    }


def match_scope(scope, ctx):
    """按 5 维规则判断单条规则是否命中当前图纸上下文。

    单规则内跨维度 AND、同维度数组内 OR。
    返回 (matched: bool, matched_dims: list[str], specificity_weight: int)。
    """
    if not isinstance(scope, dict) or not scope:
        return False, [], 0
    ctx = ctx or {}
    order_nos = [str(x).strip() for x in (ctx.get("order_nos") or []) if str(x).strip()]
    customers = [str(x).strip() for x in (ctx.get("customers") or []) if str(x).strip()]
    projects = [str(x).strip() for x in (ctx.get("projects") or []) if str(x).strip()]
    titles = [str(x).strip() for x in (ctx.get("drawing_titles") or []) if str(x).strip()]
    fname = str(ctx.get("file_name") or "").strip()

    cust_targets = customers + ([fname] if fname else [])
    proj_targets = projects + ([fname] if fname else [])

    matched_dims = []
    total_weight = 0

    for dim, vals in scope.items():
        if dim not in SCOPE_WEIGHTS or not vals:
            return False, [], 0
        hit = False
        if dim == "order_no":
            low_orders = {o.lower() for o in order_nos}
            hit = any(str(v).strip().lower() in low_orders for v in vals)
        elif dim == "customer":
            low_targets = [t.lower() for t in cust_targets]
            hit = any(str(v).strip().lower() in t for v in vals for t in low_targets)
        elif dim == "project":
            low_targets = [t.lower() for t in proj_targets]
            hit = any(str(v).strip().lower() in t for v in vals for t in low_targets)
        elif dim == "order_prefix":
            low_orders = [o.lower() for o in order_nos]
            hit = any(o.startswith(str(v).strip().lower()) for v in vals for o in low_orders)
        elif dim == "cabinet_keywords":
            low_titles = [t.lower() for t in titles]
            hit = any(str(v).strip().lower() in t for v in vals for t in low_titles)

        if not hit:
            return False, [], 0
        matched_dims.append(dim)
        total_weight += SCOPE_WEIGHTS[dim]

    return True, matched_dims, total_weight


def load_overrides(overrides_dir=None, no_overrides=False, as_of=None, ctx=None, warn_stdout=True):
    """扫描、校验并筛选生效候选覆盖规则。

    返回 (candidates: list[dict], diagnostics: list[dict])。
    candidates 已通过治理字段校验、唯一 id 校验、enabled==True 及有效期校验。
    """
    if no_overrides:
        return [], []

    target_dir = overrides_dir or DEFAULT_OVERRIDES_DIR
    if not target_dir or not os.path.isdir(target_dir):
        return [], []

    as_of_date = parse_as_of(as_of)

    try:
        entries = sorted(
            f for f in os.listdir(target_dir)
            if f.lower().endswith(".json") and not f.startswith("_")
            and os.path.isfile(os.path.join(target_dir, f))
        )
    except OSError:
        return [], []

    if not entries:
        return [], []

    diagnostics = []
    parsed = []
    id_files = {}

    # 第一遍：JSON 解析与 duplicate_id 统计
    for fname in entries:
        fpath = os.path.join(target_dir, fname)
        try:
            with open(fpath, encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception as ex:
            diagnostics.append({
                "file": fname,
                "id": "",
                "status": "invalid",
                "level": "error",
                "code": "json_error",
                "message": "JSON 解析失败：%s" % ex,
            })
            continue
        if not isinstance(raw, dict):
            diagnostics.append({
                "file": fname,
                "id": "",
                "status": "invalid",
                "level": "error",
                "code": "not_object",
                "message": "JSON 根节点必须是对象",
            })
            continue
        rid = raw.get("id")
        if _is_nonempty_str(rid):
            id_files.setdefault(rid.strip(), []).append(fname)
        parsed.append((fname, raw))

    dup_ids = {rid for rid, fns in id_files.items() if len(fns) > 1}

    # 第二遍：逐文件隔离校验与有效期判定
    candidates = []
    for fname, raw in parsed:
        rid_str = raw.get("id").strip() if _is_nonempty_str(raw.get("id")) else ""
        if rid_str and rid_str in dup_ids:
            diagnostics.append({
                "file": fname,
                "id": rid_str,
                "title": str(raw.get("title") or "").strip(),
                "status": "duplicate_id",
                "level": "error",
                "code": "duplicate_id",
                "message": "目录内存在重复覆盖规则 id=%r（冲突文件：%s），已全部拒载"
                           % (rid_str, "、".join(id_files[rid_str])),
            })
            continue

        ok, rule, err_code, err_msg, ttl_days = _validate_rule_object(raw, fname)
        if not ok:
            diagnostics.append({
                "file": fname,
                "id": rid_str,
                "title": str(raw.get("title") or "").strip(),
                "status": "invalid",
                "level": "error",
                "code": err_code,
                "message": err_msg,
            })
            continue

        dep_keys = rule.pop("_deprecated_rules", []) or []
        if dep_keys:
            if not rule["rules"]:
                # 忽略已停用规则（R14/E1）后无任何剩余有效规则：不生效、不报错、不阻断
                msg = (
                    "覆盖规则 %s 仅包含已于 v2.4.1 停用的规则（%s），已自动忽略且不生效"
                    % (rule["id"], "、".join(dep_keys))
                )
                diagnostics.append({
                    "file": fname,
                    "id": rule["id"],
                    "title": rule["title"],
                    "approver": rule["approver"],
                    "effective_from": rule["effective_from"],
                    "expires_at": rule["expires_at"],
                    "status": "deprecated_only",
                    "level": "warning",
                    "code": "deprecated_only",
                    "deprecated_rules": dep_keys,
                    "message": msg,
                })
                if warn_stdout:
                    print("[WARN][overrides] %s" % msg)
                continue
            else:
                msg = (
                    "覆盖规则 %s 包含已于 v2.4.1 停用的规则（%s），已自动忽略，其余有效规则照常校验并生效"
                    % (rule["id"], "、".join(dep_keys))
                )
                diagnostics.append({
                    "file": fname,
                    "id": rule["id"],
                    "title": rule["title"],
                    "approver": rule["approver"],
                    "effective_from": rule["effective_from"],
                    "expires_at": rule["expires_at"],
                    "status": "deprecated_rule",
                    "level": "warning",
                    "code": "deprecated_rule",
                    "deprecated_rules": dep_keys,
                    "message": msg,
                })
                if warn_stdout:
                    print("[WARN][overrides] %s" % msg)

        # enabled 开关
        if rule["enabled"] is False:
            diagnostics.append({
                "file": fname,
                "id": rule["id"],
                "title": rule["title"],
                "approver": rule["approver"],
                "effective_from": rule["effective_from"],
                "expires_at": rule["expires_at"],
                "status": "disabled",
                "level": "info",
                "code": "disabled",
                "message": "覆盖规则 %s 已手动禁用（enabled=false），已跳过" % rule["id"],
            })
            continue

        eff_d = rule["_effective_date"]
        exp_d = rule["_expires_date"]

        # 尚未生效
        if as_of_date < eff_d:
            diagnostics.append({
                "file": fname,
                "id": rule["id"],
                "title": rule["title"],
                "approver": rule["approver"],
                "effective_from": rule["effective_from"],
                "expires_at": rule["expires_at"],
                "status": "not_yet_effective",
                "level": "info",
                "code": "not_yet_effective",
                "message": "覆盖规则 %s 尚未到生效日（effective_from=%s，as_of=%s），暂不生效"
                           % (rule["id"], rule["effective_from"], as_of_date.isoformat()),
            })
            continue

        # 已过期（Fail-Closed：绝不静默生效）
        if as_of_date > exp_d:
            would_match = False
            if ctx is not None:
                would_match, _, _ = match_scope(rule["scope"], ctx)
            msg = (
                "覆盖规则 %s（%s）已于 %s 过期失效（as_of=%s），已按主标准执行%s"
                % (
                    rule["id"], rule["title"], rule["expires_at"], as_of_date.isoformat(),
                    "；注意：该过期规则范围本会命中当前图纸" if would_match else "",
                )
            )
            diagnostics.append({
                "file": fname,
                "id": rule["id"],
                "title": rule["title"],
                "approver": rule["approver"],
                "effective_from": rule["effective_from"],
                "expires_at": rule["expires_at"],
                "status": "expired",
                "level": "warning",
                "code": "expired",
                "scope_matched_if_active": bool(would_match),
                "message": msg,
            })
            if warn_stdout:
                print("[WARN][overrides] %s" % msg)
            continue

        # 有效期超 180 天告警（允许生效，但写诊断告警）
        if ttl_days > MAX_TTL_WARNING_DAYS:
            diagnostics.append({
                "file": fname,
                "id": rule["id"],
                "title": rule["title"],
                "approver": rule["approver"],
                "effective_from": rule["effective_from"],
                "expires_at": rule["expires_at"],
                "status": "active",
                "level": "warning",
                "code": "long_ttl_warning",
                "ttl_days": ttl_days,
                "message": "覆盖规则 %s 有效期 %d 天超过建议上限 %d 天（%s ~ %s），建议缩短并定期复审"
                           % (rule["id"], ttl_days, MAX_TTL_WARNING_DAYS,
                              rule["effective_from"], rule["expires_at"]),
            })

        candidates.append(rule)

    return candidates, diagnostics


def _r6_scope_covers(winner_scope, loser_scope):
    """判断高优规则的 R6 柜范围是否完全覆盖低优规则（用于标注标量 shadowed_by）。"""
    w_ck = winner_scope.get("cabinet_keywords")
    if not w_ck:
        return True
    l_ck = loser_scope.get("cabinet_keywords")
    if not l_ck:
        return False
    w_low = {x.lower() for x in w_ck}
    l_low = {x.lower() for x in l_ck}
    return l_low.issubset(w_low)


def merge_overrides(matched_rules):
    """对已排序的命中规则执行集合并集与标量覆写合并。

    输入 matched_rules 需已按特异性权重降序 > priority 降序 > effective_from 降序 > id 升序排好。
    返回 (active_overrides: list[dict], merged: dict)。
    """
    merged = {
        # 集合追加类（带来源 override_id）
        "R9.allow_frame_blocks": [],
        "R13.extra_order_patterns": [],
        "R16.extra_brands": {},
        "R16.extra_products": {},
        "R16.hint_categories": [],
        "R6.exempt_views": [],
        "R6.force_no_door_keywords": [],
        "R10.extra_allowed_dim_layers": [],
        "notes_for_reviewer": [],
        # 标量类：{value, override_id, shadowed: [...]}
        "scalars": {},
    }

    seen_frame_blocks = set()
    seen_order_regex = set()
    seen_brands = {}
    seen_products = {}
    seen_hint_cats = set()
    seen_exempt_views = set()
    seen_no_door_kws = set()
    seen_dim_layers = set()
    seen_notes = set()

    # 记录标量胜出者：(rule_id, scope)
    scalar_winners = {}

    active_overrides = []
    for r in matched_rules:
        oid = r["id"]
        rules = r["rules"]
        shadowed_by = {}

        # R9
        if "R9" in rules:
            for blk in rules["R9"].get("allow_frame_blocks") or []:
                if blk not in seen_frame_blocks:
                    seen_frame_blocks.add(blk)
                    merged["R9.allow_frame_blocks"].append({"value": blk, "override_id": oid})

        # R13
        if "R13" in rules:
            for pat in rules["R13"].get("extra_order_patterns") or []:
                if pat["regex"] not in seen_order_regex:
                    seen_order_regex.add(pat["regex"])
                    merged["R13.extra_order_patterns"].append({
                        "regex": pat["regex"],
                        "label": pat["label"],
                        "override_id": oid,
                    })

        # R16
        if "R16" in rules:
            r16 = rules["R16"]
            for cat, vals in (r16.get("extra_brands") or {}).items():
                seen_set = seen_brands.setdefault(cat, set())
                bucket = merged["R16.extra_brands"].setdefault(cat, [])
                for b in vals:
                    if b.lower() not in seen_set:
                        seen_set.add(b.lower())
                        bucket.append({"value": b, "override_id": oid})
            for cat, vals in (r16.get("extra_products") or {}).items():
                seen_set = seen_products.setdefault(cat, set())
                bucket = merged["R16.extra_products"].setdefault(cat, [])
                for p in vals:
                    if p.lower() not in seen_set:
                        seen_set.add(p.lower())
                        bucket.append({"value": p, "override_id": oid})
            for cat in (r16.get("hint_categories") or []):
                if cat not in seen_hint_cats:
                    seen_hint_cats.add(cat)
                    merged["R16.hint_categories"].append({"value": cat, "override_id": oid})

        # R6 集合类
        if "R6" in rules:
            r6 = rules["R6"]
            for v in (r6.get("exempt_views") or []):
                if v in ALLOWED_R6_EXEMPT_VIEWS and v not in seen_exempt_views:
                    seen_exempt_views.add(v)
                    merged["R6.exempt_views"].append({"value": v, "override_id": oid})
            for kw in (r6.get("force_no_door_keywords") or []):
                if kw.lower() not in seen_no_door_kws:
                    seen_no_door_kws.add(kw.lower())
                    merged["R6.force_no_door_keywords"].append({"value": kw, "override_id": oid})

        # R10
        if "R10" in rules:
            for lyr in (rules["R10"].get("extra_allowed_dim_layers") or []):
                if lyr.lower() not in seen_dim_layers:
                    seen_dim_layers.add(lyr.lower())
                    merged["R10.extra_allowed_dim_layers"].append({"value": lyr, "override_id": oid})

        # notes_for_reviewer
        for note in (rules.get("notes_for_reviewer") or []):
            if note not in seen_notes:
                seen_notes.add(note)
                merged["notes_for_reviewer"].append({"text": note, "override_id": oid})

        # 标量类：高优胜出，低优记 shadowed_by（R14/E1 已于 v2.4.1 停用，不再参与合并）
        scalar_specs = []
        if "R6" in rules and "section_substitutes_side" in rules["R6"]:
            scalar_specs.append(("R6.section_substitutes_side", rules["R6"]["section_substitutes_side"]))
        if "A1" in rules and "max_frame_scale" in rules["A1"]:
            scalar_specs.append(("A1.max_frame_scale", rules["A1"]["max_frame_scale"]))

        for skey, sval in scalar_specs:
            if skey not in scalar_winners:
                scalar_winners[skey] = (oid, r["scope"])
                merged["scalars"][skey] = {
                    "value": sval,
                    "override_id": oid,
                    "shadowed": [],
                }
            else:
                win_id, win_scope = scalar_winners[skey]
                if skey == "R6.section_substitutes_side" and not _r6_scope_covers(win_scope, r["scope"]):
                    # 高优规则仅限部分柜，不完全遮蔽低优规则（具体柜级由 page_analysis.py 逐柜裁决）
                    continue
                shadowed_by[skey] = win_id
                merged["scalars"][skey]["shadowed"].append({
                    "override_id": oid,
                    "value": sval,
                    "shadowed_by": win_id,
                })

        entry = {
            "id": oid,
            "title": r["title"],
            "file": r["file"],
            "scope": r["scope"],
            "rules": r["rules"],
            "reason": r["reason"],
            "approver": r["approver"],
            "effective_from": r["effective_from"],
            "expires_at": r["expires_at"],
            "priority": r["priority"],
            "specificity_weight": r["_specificity_weight"],
            "matched_dimensions": r["_matched_dimensions"],
            "shadowed_by": shadowed_by,
            "applied_effects": [],
        }
        if rules.get("notes_for_reviewer"):
            entry["notes_for_reviewer"] = list(rules["notes_for_reviewer"])
        active_overrides.append(entry)

    return active_overrides, merged


def match_overrides(candidates, ctx):
    """匹配、排序并合并候选规则。

    排序：特异性权重降序 > priority 降序 > effective_from 降序 > id 字典序升序。
    返回 (active_overrides: list[dict], merged: dict)。
    """
    matched = []
    for r in candidates or []:
        ok, dims, weight = match_scope(r["scope"], ctx)
        if not ok:
            continue
        item = dict(r)
        item["_specificity_weight"] = weight
        item["_matched_dimensions"] = dims
        matched.append(item)

    matched.sort(key=lambda r: (
        -r["_specificity_weight"],
        -float(r.get("priority", 0)),
        -r["_effective_date"].toordinal(),
        r["id"],
    ))
    return merge_overrides(matched)


def resolve_overrides(ctx, overrides_dir=None, no_overrides=False, as_of=None, warn_stdout=True):
    """一站式加载、校验、匹配、排序、合并局部覆盖规则。

    返回 (active_overrides: list[dict], merged: dict, diagnostics: list[dict])。
    """
    candidates, diagnostics = load_overrides(
        overrides_dir=overrides_dir,
        no_overrides=no_overrides,
        as_of=as_of,
        ctx=ctx,
        warn_stdout=warn_stdout,
    )
    active_overrides, merged = match_overrides(candidates, ctx)
    return active_overrides, merged, diagnostics


def match_cabinet_r6_overrides(active_overrides, cabinet_name, page_titles=None):
    """按柜级过滤并合并 R6 覆盖规则（供 page_analysis.py 使用）。

    active_overrides 保持来自 facts.json 的既定优先级顺序；
    若某规则声明了 scope.cabinet_keywords，则仅在命中本柜柜名/页图纸名称时生效。
    返回:
        {
            "exempt_views": [{"value": view_cn, "override_id": oid}, ...],
            "force_no_door_keywords": [{"value": kw, "override_id": oid}, ...],
            "section_substitutes_side": {"value": bool, "override_id": oid} | None,
            "matched_ids": [oid, ...],
        }
    """
    targets = [str(cabinet_name or "").strip()]
    for t in (page_titles or []):
        s = str(t or "").strip()
        if s and s not in targets:
            targets.append(s)
    low_targets = [t.lower() for t in targets if t]

    exempt_views = []
    seen_ev = set()
    no_door_kws = []
    seen_nd = set()
    sec_sub = None
    matched_ids = []

    for ovr in (active_overrides or []):
        if not isinstance(ovr, dict):
            continue
        r6 = (ovr.get("rules") or {}).get("R6")
        if not isinstance(r6, dict) or not r6:
            continue
        scope = ovr.get("scope") or {}
        cab_kws = scope.get("cabinet_keywords") or []
        if cab_kws:
            if not any(str(kw).strip().lower() in t for kw in cab_kws for t in low_targets):
                continue

        oid = str(ovr.get("id") or "")
        if oid and oid not in matched_ids:
            matched_ids.append(oid)

        for v in (r6.get("exempt_views") or []):
            if v in ALLOWED_R6_EXEMPT_VIEWS and v not in seen_ev:
                seen_ev.add(v)
                exempt_views.append({"value": v, "override_id": oid})

        for kw in (r6.get("force_no_door_keywords") or []):
            k = str(kw).strip()
            if k and k.lower() not in seen_nd:
                seen_nd.add(k.lower())
                no_door_kws.append({"value": k, "override_id": oid})

        if "section_substitutes_side" in r6 and sec_sub is None:
            sec_sub = {
                "value": bool(r6["section_substitutes_side"]),
                "override_id": oid,
            }

    return {
        "exempt_views": exempt_views,
        "force_no_door_keywords": no_door_kws,
        "section_substitutes_side": sec_sub,
        "matched_ids": matched_ids,
    }
