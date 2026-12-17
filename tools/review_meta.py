# -*- coding: utf-8 -*-
"""审核模型来源记录：把可核实的模型名/版本传到报告顶部「审核模型」标签。

设计边界（不要越过）：
  - 本模块不调用任何模型，也不读取当前进程/运行环境里的开发助手模型来冒充审核模型。
  - 审核模型只能来自显式的调用方声明（CLI / report.json / provenance 文件），
    或外部审图结果 JSON 中真实返回的 model 字段；两者在报告里分开标注。
  - 旧报告没有任何记录时一律显示「未记录」；只有明确声明 rule_only 才显示「纯规则」。

三种入口（由 workflow/run_all.py、workflow/report.py、tools/build_html.py 共用）：
  1) --review-model NAME [--review-version VER]  (可重复)
  2) --review-result FILE.json                  (外部审图结果，origin=returned)
  3) --review-provenance FILE.json              (整份来源记录，schema 见下)
  或 --review-rule-only                          (明确声明未调用模型，纯规则机检)

<workdir>/review_provenance.json:
  {
    "schema": 1,
    "mode": "model_review" | "rule_only" | "unrecorded",
    "models": [{"name": "...", "version": "...", "origin": "declared"|"returned", "source": "..."}],
    "skill_version": "2.5.1",
    "recorded_at": "2026-12-17T02:00:00+00:00",
    "external_results": [{"file": "result.json", "sha256": "..."}],
    "source": {"name": "drawing.dxf", "sha256": "<原始图纸内容哈希>"}
  }

`source` 把来源记录绑定到当前图纸（名称 + 内容哈希）。同一工作目录换图后，
旧图纸的模型记录不再沿用；未声明模型时 `mode=unrecorded`，报告显示「未记录」。

外部审图结果 JSON 只认明确字段：顶层（或 response/result/data 包裹层）的
`model` / `model_name`（字符串）或 `models`（对象数组），版本取 `model_version` / `version`。
"""
import datetime
import hashlib
import html
import json
import os
import re
import tempfile

SCHEMA = 1
PROVENANCE_FILE = "review_provenance.json"
STAMP_FILE = "report_stamp.json"

UNRECORDED = "未记录"
RULE_ONLY = "纯规则"
ORIGIN_DECLARED = "declared"
ORIGIN_RETURNED = "returned"
ORIGIN_LABEL = {ORIGIN_DECLARED: "调用方声明", ORIGIN_RETURNED: "外部返回"}

MAX_MODELS = 16
MAX_NAME_LEN = 160
MAX_VERSION_LEN = 120
MAX_SOURCE_LEN = 200
MAX_RESULT_BYTES = 2 * 1024 * 1024
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_RESERVED_NAMES = {UNRECORDED, RULE_ONLY}


class ReviewMetaError(ValueError):
    """审核模型记录格式/参数错误；调用方应打印中文说明而非堆栈。"""


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_obj(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def atomic_write_json(path, obj):
    """临时文件 + os.replace，避免中断后留下半截文件。"""
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def skill_version(root=None):
    """现有可核实的技能版本：读 manifest.json，读不到返回空串，不猜。"""
    if root is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "manifest.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        v = data.get("version")
        if isinstance(v, str):
            return v.strip()
    except Exception:
        pass
    return ""


def _clean_text(value, what, max_len, required=True):
    if not isinstance(value, str):
        if value is None and not required:
            return ""
        raise ReviewMetaError("%s 必须是字符串，当前为 %r" % (what, type(value).__name__))
    v = value.strip()
    if required and not v:
        raise ReviewMetaError("%s 不能为空" % what)
    if _CTRL_RE.search(v):
        raise ReviewMetaError("%s 不能包含控制字符或换行" % what)
    if len(v) > max_len:
        raise ReviewMetaError("%s 过长（最多 %d 个字符）" % (what, max_len))
    return v


def normalize_source_info(source):
    """规范化图纸标识（名称 + 原始图纸内容哈希），供来源记录绑定当前图纸。"""
    if not source:
        return {}
    if not isinstance(source, dict):
        raise ReviewMetaError("来源记录 source 必须是对象")
    raw_name = source.get("name")
    if raw_name is None:
        raw_name = source.get("file")
    name = _clean_text(raw_name if raw_name is not None else "", "来源图纸名", 260, required=False)
    if name:
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
    sha = _clean_text(source.get("sha256") if source.get("sha256") is not None else "",
                      "来源图纸哈希", 80, required=False).lower()
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ReviewMetaError("来源图纸哈希必须是 64 位十六进制 SHA-256")
    if not name and not sha:
        return {}
    out = {}
    if name:
        out["name"] = name
    if sha:
        out["sha256"] = sha
    return out


def has_source_binding(prov):
    return isinstance(prov, dict) and bool(normalize_source_info(prov.get("source")))


def provenance_matches_source(prov, source_info):
    """来源记录是否绑定到给定图纸；未绑定 source 的旧记录一律不匹配。"""
    if not isinstance(prov, dict):
        return False
    try:
        ps = normalize_source_info(prov.get("source"))
        cur = normalize_source_info(source_info)
    except ReviewMetaError:
        return False
    if not ps or not cur:
        return False
    checked = 0
    for key in ("sha256", "name"):
        if ps.get(key) and cur.get(key):
            checked += 1
            if ps[key] != cur[key]:
                return False
    return checked > 0


def workdir_source_info(workdir, report_data=None):
    """读取当前工作目录对应图纸标识：优先 run_manifest.json，其次 facts.json / report.meta。"""
    workdir = os.path.abspath(workdir) if workdir else ""
    if not workdir:
        return {}
    mp = os.path.join(workdir, "run_manifest.json")
    if os.path.isfile(mp):
        try:
            with open(mp, encoding="utf-8") as fh:
                obj = json.load(fh)
            src = normalize_source_info((obj or {}).get("source"))
            if src:
                return src
        except Exception:
            pass
    fp = os.path.join(workdir, "facts.json")
    if os.path.isfile(fp):
        try:
            with open(fp, encoding="utf-8") as fh:
                fobj = json.load(fh)
            nm = (fobj or {}).get("file") or (fobj or {}).get("dxf")
            src = normalize_source_info({"name": nm} if isinstance(nm, str) and nm.strip() else {})
            if src:
                return src
        except Exception:
            pass
    if isinstance(report_data, dict):
        meta = report_data.get("meta") if isinstance(report_data.get("meta"), dict) else {}
        nm = meta.get("file")
        if isinstance(nm, str) and nm.strip():
            try:
                return normalize_source_info({"name": nm})
            except ReviewMetaError:
                return {}
    return {}


def _make_model(name, version="", origin=ORIGIN_DECLARED, source="cli"):
    n = _clean_text(name, "模型名", MAX_NAME_LEN)
    if n in _RESERVED_NAMES:
        raise ReviewMetaError("模型名不能写成保留值「%s」；纯规则请用 --review-rule-only 明确声明" % n)
    ver = "" if version is None else _clean_text(version, "模型版本", MAX_VERSION_LEN, required=False)
    if origin not in (ORIGIN_DECLARED, ORIGIN_RETURNED):
        raise ReviewMetaError("模型来源 origin 只能是 declared 或 returned")
    src = _clean_text(source, "模型来源说明", MAX_SOURCE_LEN, required=False)
    return {"name": n, "version": ver, "origin": origin, "source": src}


def _parse_models_value(raw, origin=ORIGIN_DECLARED, source="", what="models"):
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ReviewMetaError("%s 必须是非空数组" % what)
    out = []
    for i, item in enumerate(raw):
        if isinstance(item, str):
            out.append(_make_model(item, "", origin, source))
        elif isinstance(item, dict):
            name = item.get("name")
            if name is None:
                name = item.get("model", item.get("model_name"))
            ver = item.get("version", item.get("model_version", ""))
            item_origin = item.get("origin", origin)
            item_source = item.get("source", source)
            out.append(_make_model(name, ver, item_origin, item_source))
        else:
            raise ReviewMetaError("%s[%d] 必须是模型名或对象" % (what, i))
        if len(out) > MAX_MODELS:
            raise ReviewMetaError("模型数量过多（最多 %d 个）" % MAX_MODELS)
    return out


def _validate_provenance_obj(obj):
    if not isinstance(obj, dict):
        raise ReviewMetaError("来源记录必须是 JSON 对象")
    if obj.get("schema") != SCHEMA:
        raise ReviewMetaError("来源记录 schema 必须为 %d" % SCHEMA)
    mode = obj.get("mode")
    if mode not in ("model_review", "rule_only", "unrecorded"):
        raise ReviewMetaError("来源记录 mode 只能是 model_review / rule_only / unrecorded")
    raw_models = obj.get("models") or []
    if not isinstance(raw_models, list):
        raise ReviewMetaError("来源记录 models 必须是数组")
    models = []
    for i, m in enumerate(raw_models):
        if not isinstance(m, dict):
            raise ReviewMetaError("来源记录 models[%d] 必须是对象" % i)
        if "origin" not in m:
            raise ReviewMetaError("来源记录 models[%d] 缺少 origin（declared/returned）" % i)
        name = m.get("name")
        if name is None:
            name = m.get("model", m.get("model_name"))
        models.append(_make_model(name, m.get("version", ""), m.get("origin"), m.get("source", "provenance_file")))
    if mode == "rule_only" and models:
        raise ReviewMetaError("mode=rule_only 时不能同时列出模型")
    if mode == "unrecorded" and models:
        raise ReviewMetaError("mode=unrecorded 时不能同时列出模型")
    if mode == "model_review" and not models:
        raise ReviewMetaError("mode=model_review 时必须至少列出一个模型")
    if len(models) > MAX_MODELS:
        raise ReviewMetaError("模型数量过多（最多 %d 个）" % MAX_MODELS)
    source = normalize_source_info(obj.get("source")) if obj.get("source") is not None else {}
    ext = obj.get("external_results")
    if ext is None:
        ext = []
    if not isinstance(ext, list):
        raise ReviewMetaError("来源记录 external_results 必须是数组")
    ext_clean = []
    for item in ext[:MAX_MODELS]:
        if isinstance(item, dict):
            ext_clean.append({
                "file": _clean_text(item.get("file", ""), "外部结果文件名", MAX_SOURCE_LEN, required=False),
                "sha256": _clean_text(item.get("sha256", ""), "外部结果校验值", 128, required=False),
            })
    prov = {
        "schema": SCHEMA,
        "mode": mode,
        "models": models,
        "skill_version": _clean_text(obj.get("skill_version", ""), "技能版本", 60, required=False),
        "recorded_at": _clean_text(obj.get("recorded_at", ""), "记录时间", 80, required=False),
        "external_results": ext_clean,
    }
    if source:
        prov["source"] = source
    return prov


def load_provenance_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except FileNotFoundError:
        raise ReviewMetaError("找不到审核模型来源文件：%s" % path)
    except json.JSONDecodeError as ex:
        raise ReviewMetaError("审核模型来源文件不是合法 JSON：%s（%s）" % (path, ex))
    except OSError as ex:
        raise ReviewMetaError("读取审核模型来源文件失败：%s（%s）" % (path, ex))
    return _validate_provenance_obj(obj)


def _resolve_input_path(path, workdir=None):
    if os.path.isabs(path):
        return path
    if os.path.isfile(path):
        return os.path.abspath(path)
    if workdir:
        cand = os.path.join(workdir, path)
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    return os.path.abspath(path)


def parse_external_result(path, workdir=None):
    """解析外部审图结果 JSON，返回 (models, meta)。只认明确字段，缺失即报错不猜。"""
    real = _resolve_input_path(path, workdir)
    if not os.path.isfile(real):
        raise ReviewMetaError("找不到外部审图结果文件：%s" % path)
    try:
        if os.path.getsize(real) > MAX_RESULT_BYTES:
            raise ReviewMetaError("外部审图结果文件过大（>2MB）：%s" % path)
        with open(real, encoding="utf-8") as fh:
            obj = json.load(fh)
    except ReviewMetaError:
        raise
    except Exception as ex:
        raise ReviewMetaError("读取外部审图结果失败：%s（%s）" % (path, ex))
    if not isinstance(obj, dict):
        raise ReviewMetaError("外部审图结果必须是 JSON 对象：%s" % path)

    node = obj
    for _ in range(2):
        if any(k in node for k in ("models", "model", "model_name")):
            break
        nxt = None
        for key in ("response", "result", "data"):
            if isinstance(node.get(key), dict):
                nxt = node[key]
                break
        if nxt is None:
            break
        node = nxt

    source = "external_result:%s" % os.path.basename(real)
    if "models" in node:
        if isinstance(node["models"], list) and node["models"] and all(isinstance(x, dict) for x in node["models"]):
            # 去掉不允许的额外字段由 _make_model 处理；origin 固定是 returned，不采信文件自称 declared
            cleaned = []
            for x in node["models"]:
                nm = x.get("name", x.get("model", x.get("model_name")))
                cleaned.append({"name": nm, "version": x.get("version", x.get("model_version", ""))})
            models = _parse_models_value(cleaned, ORIGIN_RETURNED, source, "外部结果 models")
        else:
            models = _parse_models_value(node["models"], ORIGIN_RETURNED, source, "外部结果 models")
    elif "model" in node or "model_name" in node:
        spec = {"name": node.get("model", node.get("model_name")),
                "version": node.get("model_version", node.get("version", ""))}
        models = [_make_model(spec["name"], spec["version"], ORIGIN_RETURNED, source)]
    else:
        raise ReviewMetaError(
            "外部审图结果未包含可核实的模型字段（需要 model/model_name 或 models）：%s" % path)
    meta = {"file": os.path.basename(real), "sha256": sha256_file(real)}
    return models, meta


def provenance_from_report(report_data):
    """从 report.json 的可选声明字段读取（origin 固定为调用方声明）。没有声明返回 None。"""
    if not isinstance(report_data, dict):
        return None
    meta = report_data.get("meta") if isinstance(report_data.get("meta"), dict) else {}
    raw_models = meta.get("review_models")
    if raw_models is None:
        raw_models = meta.get("review_model")
    if raw_models is None:
        raw_models = report_data.get("review_models")
    mode = meta.get("review_mode", report_data.get("review_mode"))
    has_models = raw_models not in (None, "", [])
    if not has_models and mode is None:
        return None
    if mode == "rule_only":
        if has_models:
            raise ReviewMetaError("report.json 同时声明 review_mode=rule_only 与 review_models")
        return {"schema": SCHEMA, "mode": "rule_only", "models": [],
                "skill_version": "", "recorded_at": "", "external_results": []}
    if mode not in (None, "model_review"):
        raise ReviewMetaError("report.json review_mode 非法：%r" % (mode,))
    if not has_models:
        raise ReviewMetaError("report.json 声明 model_review 但缺少 review_models")
    models = _parse_models_value(raw_models, ORIGIN_DECLARED, "report.json", "report.json review_models")
    return {"schema": SCHEMA, "mode": "model_review", "models": models,
            "skill_version": "", "recorded_at": "", "external_results": []}


def _take_value(args, i, token):
    if "=" in token and token.startswith("--"):
        val = token.split("=", 1)[1]
        if not val.strip():
            raise ReviewMetaError("%s 缺少参数值" % token.split("=", 1)[0])
        return val, i + 1
    if i + 1 >= len(args) or str(args[i + 1]).startswith("--"):
        raise ReviewMetaError("%s 缺少参数值" % token)
    val = args[i + 1]
    if not str(val).strip():
        raise ReviewMetaError("%s 缺少参数值" % token)
    return val, i + 2


def consume_cli_args(args):
    """从参数列表中取出审核模型相关参数，返回 (剩余参数, spec 或 None)。"""
    rest = []
    spec = {"models": [], "rule_only": False, "provenance_file": None,
            "results": [], "seen": False}
    i = 0
    args = list(args)
    while i < len(args):
        a = args[i]
        flag = a.split("=", 1)[0]
        if flag == "--review-model":
            val, i = _take_value(args, i, a)
            spec["models"].append({"name": val, "version": "", "origin": ORIGIN_DECLARED, "source": "cli"})
            spec["seen"] = True
        elif flag == "--review-version":
            val, i = _take_value(args, i, a)
            if not spec["models"]:
                raise ReviewMetaError("--review-version 必须跟在对应的 --review-model 之后")
            if spec["models"][-1]["version"]:
                raise ReviewMetaError("同一个 --review-model 只能配一个 --review-version")
            spec["models"][-1]["version"] = val
            spec["seen"] = True
        elif a == "--review-rule-only":
            spec["rule_only"] = True
            spec["seen"] = True
            i += 1
        elif flag == "--review-provenance":
            val, i = _take_value(args, i, a)
            spec["provenance_file"] = val
            spec["seen"] = True
        elif flag == "--review-result":
            val, i = _take_value(args, i, a)
            spec["results"].append(val)
            spec["seen"] = True
        else:
            rest.append(a)
            i += 1
    if not spec["seen"]:
        return rest, None
    if spec["provenance_file"] is not None and (spec["models"] or spec["rule_only"] or spec["results"]):
        raise ReviewMetaError("--review-provenance 不能与 --review-model / --review-result / --review-rule-only 同时使用")
    if spec["rule_only"] and (spec["models"] or spec["results"]):
        raise ReviewMetaError("--review-rule-only 不能与 --review-model / --review-result 同时使用")
    if spec["rule_only"]:
        spec["models"] = []
    return rest, spec


def build_provenance_from_spec(spec, workdir=None, root=None, source_info=None):
    """按 CLI 参数构造来源记录（不写盘）。"""
    if spec is None:
        return None
    try:
        src = normalize_source_info(source_info)
    except ReviewMetaError:
        raise
    if spec.get("provenance_file"):
        prov = load_provenance_file(_resolve_input_path(spec["provenance_file"], workdir))
        prov_src = normalize_source_info(prov.get("source")) if prov.get("source") is not None else {}
        if src and prov_src and not provenance_matches_source(prov, src):
            raise ReviewMetaError(
                "来源文件绑定的图纸（%s）与当前工作目录图纸（%s）不一致，不能套用到本次审核"
                % (prov_src.get("name") or prov_src.get("sha256") or "?",
                   src.get("name") or src.get("sha256") or "?"))
        if src and not prov_src:
            prov = dict(prov)
            prov["source"] = src
        if not prov.get("skill_version"):
            prov["skill_version"] = skill_version(root)
        if not prov.get("recorded_at"):
            prov["recorded_at"] = utc_now()
        return prov
    if spec.get("rule_only"):
        prov = {"schema": SCHEMA, "mode": "rule_only", "models": [],
                "skill_version": skill_version(root), "recorded_at": utc_now(),
                "external_results": []}
        if src:
            prov["source"] = src
        return prov
    models = []
    for raw in spec.get("models") or []:
        models.append(_make_model(raw.get("name"), raw.get("version", ""),
                                  ORIGIN_DECLARED, "cli"))
    ext_meta = []
    for rpath in spec.get("results") or []:
        got, meta = parse_external_result(rpath, workdir)
        models.extend(got)
        ext_meta.append(meta)
    # 去重：完全相同的 (name, version, origin) 只留一条，保持原顺序
    seen = set()
    uniq = []
    for m in models:
        key = (m["name"], m["version"], m["origin"])
        if key not in seen:
            seen.add(key)
            uniq.append(m)
    if len(uniq) > MAX_MODELS:
        raise ReviewMetaError("模型数量过多（最多 %d 个）" % MAX_MODELS)
    if not uniq:
        raise ReviewMetaError("未解析到任何审核模型，不能生成 model_review 记录")
    prov = {"schema": SCHEMA, "mode": "model_review", "models": uniq,
            "skill_version": skill_version(root), "recorded_at": utc_now(),
            "external_results": ext_meta}
    if src:
        prov["source"] = src
    return prov


def make_unrecorded_provenance(source_info=None, root=None):
    """为当前图纸写一份显式「未记录」来源，避免旧图模型记录残留被后续步骤误用。"""
    prov = {"schema": SCHEMA, "mode": "unrecorded", "models": [],
            "skill_version": skill_version(root), "recorded_at": utc_now(),
            "external_results": []}
    src = normalize_source_info(source_info) if source_info else {}
    if src:
        prov["source"] = src
    return prov


def write_provenance(workdir, prov):
    if prov is None:
        return
    atomic_write_json(os.path.join(workdir, PROVENANCE_FILE), prov)


def read_workdir_provenance(workdir):
    path = os.path.join(workdir, PROVENANCE_FILE)
    if not os.path.isfile(path):
        return None
    return load_provenance_file(path)


def fingerprint_provenance(prov):
    if prov is None or prov.get("mode") == "unrecorded":
        canon = {"schema": SCHEMA, "mode": "unrecorded", "models": []}
    else:
        canon = {
            "schema": SCHEMA,
            "mode": prov.get("mode"),
            "models": [
                {"name": m.get("name", ""), "version": m.get("version", ""),
                 "origin": m.get("origin", ORIGIN_DECLARED)}
                for m in (prov.get("models") or [])
            ],
        }
    return sha256_obj(canon)


def _model_text(m):
    v = m.get("version") or ""
    return (m.get("name") or "") + ((" " + v) if v else "")


def describe_prov_plain(prov):
    if prov is None or prov.get("mode") == "unrecorded":
        return UNRECORDED
    if prov.get("mode") == "rule_only":
        return RULE_ONLY
    parts = []
    for m in prov.get("models") or []:
        parts.append("%s（%s）" % (_model_text(m), ORIGIN_LABEL.get(m.get("origin"), m.get("origin", ""))))
    return "、".join(parts) if parts else UNRECORDED


def resolve_provenance(workdir, report_data, cli_spec=None, root=None, source_info=None):
    """优先级：CLI 显式参数 > 绑定当前图纸的 <workdir>/review_provenance.json > report.json 声明 > 未记录。

    换图后的防护：
      - 带 source 绑定的记录必须与当前图纸（run_manifest/facts/report 的文件名与哈希）匹配；
      - 未绑定 source 的旧记录在存在 run_manifest 的工作目录中无法核实归属，按未记录处理；
      - mode=unrecorded 视为无记录，可继续读取 report.json 的本次显式声明。
    """
    warnings = []
    try:
        src = normalize_source_info(source_info) if source_info is not None else workdir_source_info(workdir, report_data)
    except ReviewMetaError:
        src = {}
    if cli_spec is not None:
        return build_provenance_from_spec(cli_spec, workdir=workdir, root=root, source_info=src), warnings

    work_prov = None
    pfile = os.path.join(workdir, PROVENANCE_FILE)
    if os.path.isfile(pfile):
        try:
            work_prov = load_provenance_file(pfile)
        except ReviewMetaError as ex:
            warnings.append("review_provenance.json 无效，已忽略：%s" % ex)
            work_prov = None
    if work_prov is not None:
        if work_prov.get("mode") == "unrecorded":
            work_prov = None
        else:
            ps = normalize_source_info(work_prov.get("source")) if work_prov.get("source") is not None else {}
            if ps:
                if not src or not provenance_matches_source(work_prov, src):
                    warnings.append("review_provenance.json 绑定的图纸与当前工作目录不一致，已忽略（按未记录处理）")
                    work_prov = None
            else:
                if os.path.isfile(os.path.join(workdir, "run_manifest.json")):
                    warnings.append("review_provenance.json 未绑定图纸来源，无法核实是否属于当前图纸，已忽略（按未记录处理）")
                    work_prov = None

    report_prov = None
    try:
        report_prov = provenance_from_report(report_data)
    except ReviewMetaError as ex:
        warnings.append("report.json 审核模型声明无效，已忽略：%s" % ex)

    if work_prov is not None:
        if report_prov is not None and fingerprint_provenance(work_prov) != fingerprint_provenance(report_prov):
            work_prov = dict(work_prov)
            work_prov["_conflict_report"] = describe_prov_plain(report_prov)
            warnings.append("report.json 的审核模型声明（%s）与 review_provenance.json（%s）不一致，报告以运行记录为准"
                            % (describe_prov_plain(report_prov), describe_prov_plain(work_prov)))
        return work_prov, warnings
    if report_prov is not None:
        return report_prov, warnings
    return None, warnings


def model_status(prov):
    if prov is None or prov.get("mode") == "unrecorded":
        return "unrecorded"
    if prov.get("mode") == "rule_only":
        return "rule_only"
    return "models"


def render_model_html(prov):
    """报告顶部「审核模型」一行的安全 HTML（所有动态文本都 html.escape）。"""
    e = html.escape
    status = model_status(prov)
    if status == "unrecorded":
        title = "本报告没有可核实的审核模型记录（旧报告或未声明），不推断为纯规则，也不使用报告生成器的模型。"
        return ('<div class="review-model" data-review-status="unrecorded" title="%s">'
                '<span class="rm-label">审核模型</span>'
                '<b class="rm-val">%s</b>'
                '<span class="rm-tag rm-muted">无可核实记录</span></div>'
                % (e(title), e(UNRECORDED)))
    if status == "rule_only":
        sv = prov.get("skill_version") or ""
        title = "审核模型来源：调用方明确声明纯规则机检（未调用模型）。"
        skill = ('<span class="rm-skill">技能版本 %s</span>' % e(sv)) if sv else ""
        return ('<div class="review-model" data-review-status="rule_only" title="%s">'
                '<span class="rm-label">审核模型</span>'
                '<b class="rm-val">%s</b>'
                '<span class="rm-tag rm-declared">已声明未调用模型</span>%s</div>'
                % (e(title), e(RULE_ONLY), skill))

    bits = []
    plain_parts = []
    for m in prov.get("models") or []:
        txt = _model_text(m)
        origin = m.get("origin") or ORIGIN_DECLARED
        olabel = ORIGIN_LABEL.get(origin, origin)
        bits.append('<b class="rm-val">%s</b><span class="rm-tag rm-%s">%s</span>'
                    % (e(txt), e(origin), e(olabel)))
        plain_parts.append("%s [%s]" % (txt, olabel))
    tip = "审核模型：%s。来源字段 origin 区分调用方声明（declared）与外部审图实际返回值（returned）。" % "；".join(plain_parts)
    conflict = prov.get("_conflict_report")
    warn = ""
    if conflict:
        warn = ('<span class="rm-warn" title="%s">与 report.json 声明不一致</span>'
                % e("report.json 声明：%s" % conflict))
        tip += " 注意：report.json 中的声明（%s）与此运行记录不一致。" % conflict
    sv = prov.get("skill_version") or ""
    skill = ('<span class="rm-skill">技能版本 %s</span>' % e(sv)) if sv else ""
    return ('<div class="review-model" data-review-status="models" title="%s">'
            '<span class="rm-label">审核模型</span>%s%s%s</div>'
            % (e(tip), "".join(bits), warn, skill))


def render_model_chip_html(prov):
    """顶部统计条上的「AI模型」chip：与「审核模型」行同源，不额外推断模型。"""
    e = html.escape
    status = model_status(prov)
    if status == "unrecorded":
        value = UNRECORDED
        tip = "本报告没有可核实的审核模型记录（旧报告或未声明），不推断为纯规则，也不使用报告生成器的模型。"
    elif status == "rule_only":
        value = RULE_ONLY
        tip = "调用方明确声明纯规则机检（未调用模型）。"
    else:
        names = [_model_text(m) for m in (prov.get("models") or []) if _model_text(m)]
        value = "、".join(names) if names else UNRECORDED
        tip = "审核模型：%s。来源字段见顶部「审核模型」标签。" % "；".join(names)
    return ('<span class="chip chip-model" data-review-status="%s" title="%s">'
            'AI模型 <b>%s</b></span>' % (e(status), e(tip), e(value)))


def _load_stamp(path):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict) and obj.get("schema") == SCHEMA:
            return obj
    except Exception:
        pass
    return None


def check_stale_report(workdir, report_path, prov, allow_stale=False, source_info=None):
    """换模型或换图后若 report.json 未重新判定，拒绝把旧判定标成新模型/新图纸。

    判定依据：上次出报告时记下的 report.json 内容哈希、来源指纹与图纸来源标识。
      - report.json 内容变了 → 视为已重新判定，允许重建。
      - 来源与图纸来源均未变 → 允许重建（重出报告）。
      - report.json 未变但来源变了（换模型）或图纸来源变了（换图）→ 拒绝；
        仅 --allow-stale-report 显式确认可放行。
    """
    stamp = _load_stamp(os.path.join(workdir, STAMP_FILE))
    if not stamp:
        return
    try:
        cur_rep = sha256_file(report_path)
    except OSError:
        return
    old_rep = stamp.get("report_json_sha256")
    old_fp = stamp.get("provenance_fingerprint")
    cur_fp = fingerprint_provenance(prov)
    if not isinstance(old_rep, str) or not isinstance(old_fp, str):
        return
    if old_rep != cur_rep:
        return
    try:
        cur_src = normalize_source_info(source_info) if source_info is not None else workdir_source_info(workdir)
    except ReviewMetaError:
        cur_src = {}
    old_src = normalize_source_info(stamp.get("source")) if stamp.get("source") is not None else {}
    src_changed = bool(old_src and cur_src and old_src != cur_src and
                       not (old_src.get("sha256") and cur_src.get("sha256")
                            and old_src.get("sha256") == cur_src.get("sha256")
                            and (not old_src.get("name") or not cur_src.get("name")
                                 or old_src.get("name") == cur_src.get("name"))))
    if src_changed and not allow_stale:
        raise ReviewMetaError(
            "report.json 未发生变化（仍是上次判定），但当前图纸来源已变化：%s → %s。\n"
            "为避免把旧图纸的判定标成新图纸，已拒绝生成报告。请让当前审核模型重新判定并更新 report.json；\n"
            "若确认旧判定仍适用，请显式加 --allow-stale-report。"
            % (old_src.get("name") or old_src.get("sha256") or "?",
               cur_src.get("name") or cur_src.get("sha256") or "?"))
    if old_fp == cur_fp:
        return
    if allow_stale:
        return
    raise ReviewMetaError(
        "report.json 未发生变化（仍是上次判定），但审核模型记录已变化：%s → %s。\n"
        "为避免把旧判定归到新模型名下，已拒绝生成报告。请让当前审核模型重新判定并更新 report.json；\n"
        "若确认判定结论仍适用、只是更正/补录审核模型记录，请显式加 --allow-stale-report。"
        % (stamp.get("provenance_text") or "未记录", describe_prov_plain(prov)))


def write_report_stamp(workdir, report_path, prov, html_path=None, root=None, source_info=None):
    """报告成功写出后落盘；只记录指纹和来源，不保存任何模型对话内容。"""
    try:
        src = normalize_source_info(source_info) if source_info is not None else workdir_source_info(workdir)
    except ReviewMetaError:
        src = {}
    stamp = {
        "schema": SCHEMA,
        "skill_version": skill_version(root),
        "built_at": utc_now(),
        "report_json_sha256": sha256_file(report_path),
        "provenance_fingerprint": fingerprint_provenance(prov),
        "provenance_status": model_status(prov),
        "provenance_text": describe_prov_plain(prov),
    }
    if src:
        stamp["source"] = src
    if html_path:
        stamp["html_file"] = os.path.basename(html_path)
        try:
            stamp["html_sha256"] = sha256_file(html_path)
        except OSError:
            pass
    atomic_write_json(os.path.join(workdir, STAMP_FILE), stamp)
