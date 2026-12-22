# -*- coding: utf-8 -*-
"""审核模型标签与换模型旧报告拦截回归。

用法:
    python tests/test_report_model.py

覆盖：
  - 旧 report.json 无任何模型记录 → 顶部显示「审核模型：未记录」（不得标成纯规则/生成器模型）
  - 明确 rule_only → 「纯规则」；命令行互斥与保留名报错
  - report.json.meta.review_models 多模型/版本声明，来源「调用方声明」
  - 外部审图结果 JSON 实际返回字段 → 来源「外部返回」，与调用方声明分开标注
  - --review-provenance 文件入口、来源冲突提示
  - 特殊字符（<script>、引号、&）安全转义，不产生可执行注入
  - 换模型但 report.json 未重新判定：report.py / build_html.py 默认拒绝，旧 HTML 不被改标
  - --allow-stale-report 显式放行；report.json 更新后正常重建
  - 普通多文件与 --single 离线单文件都显示同一来源标签
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
BUILD_HTML = os.path.join(TOOLS, "build_html.py")
REPORT_PY = os.path.join(ROOT, "workflow", "report.py")
PY = sys.executable
RESULTS = []
TMPDIRS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def case(fn):
    try:
        fn()
    except Exception as exc:
        import traceback
        RESULTS.append((False, "用例 %s 抛异常" % fn.__name__, traceback.format_exc(limit=4)))
    return fn


def workdir(name):
    d = tempfile.mkdtemp(prefix="dwg-audit-model-%s-" % name)
    TMPDIRS.append(d)
    return d


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    return path


SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
       '<path d="M10 10 L90 90" stroke="#ffffff" stroke-width="1"/></svg>')


def make_report(**over):
    rep = {
        "meta": {"file": "合成样例.dxf", "pages": 1, "format": "AC1024",
                 "entities": 10, "layers": 3, "dims": 2,
                 "date": "2026-12-17", "source": "合成测试依据"},
        "score": 88, "verdict": "合格", "action": "进拆单",
        "line": "合成测试报告",
        "scores": [
            {"name": "A 图框与页面", "get": 24, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 33, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 14, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": [], "issues": [],
    }
    rep.update(over)
    return rep


def make_html_fixture(name, report=None, report_py_ready=False):
    d = workdir(name)
    img = os.path.join(d, "img")
    os.makedirs(img, exist_ok=True)
    for fn in ("page1.svg", "page1_night.svg", "page1_blue.svg"):
        with open(os.path.join(img, fn), "w", encoding="utf-8") as fh:
            fh.write(SVG)
    if report_py_ready:
        write_json(os.path.join(img, "pages.json"), {
            "anchor": "合成锚点",
            "pages": [{
                "index": 1, "img": "page1.svg",
                "variants": {"day": "page1.svg", "night": "page1_night.svg",
                             "blue": "page1_blue.svg"},
                "bbox": [0, 0, 6000, 4300], "title": "合成页",
            }],
        })
        write_json(os.path.join(d, "voids.json"), {"voids": [], "pages": {}})
    write_json(os.path.join(d, "pages_analysis.json"), [{
        "idx": 1, "title": "合成页", "cabinet": "合成柜", "cabinet_pages": [1],
        "cabinet_missing": [], "cabinet_has_door": True, "cabinet_kind": "cabinet",
        "views": ["俯视图", "立面图", "侧视图", "结构图", "剖视图"],
        "img": "img/page1.svg",
        "variants": {"day": "img/page1.svg", "night": "img/page1_night.svg",
                     "blue": "img/page1_blue.svg"},
        "phones": [], "phones_allowed": [], "small_count": 0, "small_heights": [],
    }])
    write_json(os.path.join(d, "facts.json"), {
        "scope": {"frame_pages": 1}, "texts": [], "contact_hits": [],
        "title_block": [], "frames": [], "entity_total": 10, "layer_count": 3,
        "dim_count": 2, "small_text": [],
    })
    rep_path = write_json(os.path.join(d, "report.json"), report or make_report())
    return d, rep_path


def run(cmd, cwd=None):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=cwd)


def model_block(html_text):
    m = re.search(r'<div class="review-model".*?</div>', html_text, re.S)
    return m.group(0) if m else ""


def model_visible(block):
    """去掉 title 提示文本，只保留标签上实际可见的文案。"""
    return re.sub(r'\s+title="[^"]*"', "", block)


@case
def test_old_report_unrecorded_both_outputs():
    d, rep = make_html_fixture("old")
    html1 = os.path.join(d, "report_single.html")
    cp = run([PY, BUILD_HTML, d, rep, html1, "--single"])
    check(cp.returncode == 0 and os.path.isfile(html1),
          "旧 report.json 无模型记录：build_html --single 成功", cp.stderr[-400:])
    if cp.returncode == 0:
        src = open(html1, encoding="utf-8").read()
        blk = model_block(src)
        check('data-review-status="unrecorded"' in blk and "审核模型" in blk and "未记录" in blk,
              "旧报告顶部显示「审核模型 未记录」", blk[:300])
        check("纯规则" not in model_visible(blk),
              "无记录时不得误标为「纯规则」", blk[:300])
        check("report.html" not in blk and "generate" not in blk.lower(),
              "标签不夹带报告生成器信息", blk[:300])
        check(os.path.isfile(os.path.join(d, "report_stamp.json")),
              "出报告后写出 report_stamp.json 供后续换模型校验")
    html2 = os.path.join(d, "report_multi.html")
    cp2 = run([PY, BUILD_HTML, d, rep, html2])
    check(cp2.returncode == 0 and os.path.isfile(html2),
          "旧 report.json 无模型记录：普通多文件输出成功", cp2.stderr[-400:])
    if cp2.returncode == 0:
        blk = model_block(open(html2, encoding="utf-8").read())
        check("未记录" in blk and 'data-review-status="unrecorded"' in blk,
              "多文件输出同样显示「未记录」", blk[:300])


@case
def test_rule_only_and_cli_validation():
    rep = make_report()
    rep["meta"]["review_mode"] = "rule_only"
    d, rp = make_html_fixture("ruleonly", report=rep)
    out = os.path.join(d, "r.html")
    cp = run([PY, BUILD_HTML, d, rp, out, "--single"])
    check(cp.returncode == 0, "report.json 声明 rule_only 可生成报告", cp.stderr[-300:])
    if cp.returncode == 0:
        blk = model_block(open(out, encoding="utf-8").read())
        check('data-review-status="rule_only"' in blk and "纯规则" in blk
              and "已声明未调用模型" in blk,
              "明确 rule_only 才显示「纯规则」", blk[:300])
        check("未记录" not in blk, "纯规则场景不显示未记录", blk[:300])

    # 命令行 --review-rule-only
    d2, rp2 = make_html_fixture("ruleonly-cli")
    out2 = os.path.join(d2, "r.html")
    cp2 = run([PY, BUILD_HTML, d2, rp2, out2, "--single", "--review-rule-only"])
    check(cp2.returncode == 0 and "纯规则" in open(out2, encoding="utf-8").read(),
          "命令行 --review-rule-only 生成「纯规则」标签", cp2.stderr[-300:])

    # 互斥与保留名/控制字符校验
    bad_cases = [
        (["--review-rule-only", "--review-model", "X"], "互斥"),
        (["--review-model", "未记录"], "保留值"),
        (["--review-model", "纯规则"], "保留值"),
        (["--review-model", "A\nB"], "控制字符"),
        (["--review-model"], "缺少参数值"),
        (["--review-model", "--review-version", "1.0"], "缺少参数值"),
        (["--review-model="], "缺少参数值"),
        (["--review-version", "1.0"], "必须跟在"),
    ]
    d3, rp3 = make_html_fixture("bad-cli")
    for extra, label in bad_cases:
        cp3 = run([PY, BUILD_HTML, d3, rp3, os.path.join(d3, "x.html"), "--single", *extra])
        check(cp3.returncode == 2 and ("参数错误" in (cp3.stderr + cp3.stdout)),
              "非法审核模型参数被拦下（%s）" % label,
              "rc=%r out=%r err=%r" % (cp3.returncode, cp3.stdout[-200:], cp3.stderr[-200:]))


@case
def test_report_json_declared_multiple_models():
    rep = make_report()
    rep["meta"]["review_models"] = [
        {"name": "合成审图模型甲", "version": "1.4"},
        "合成审图模型乙",
    ]
    d, rp = make_html_fixture("declared", report=rep)
    out = os.path.join(d, "r.html")
    cp = run([PY, BUILD_HTML, d, rp, out, "--single"])
    check(cp.returncode == 0, "report.json.meta.review_models 多模型生成成功", cp.stderr[-300:])
    if cp.returncode == 0:
        src = open(out, encoding="utf-8").read()
        blk = model_block(src)
        vis = model_visible(blk)
        check('data-review-status="models"' in blk, "模型标签状态为 models", blk[:300])
        check("合成审图模型甲 1.4" in blk and "合成审图模型乙" in blk,
              "多个模型逐一列名并带版本", blk[:400])
        check(vis.count("调用方声明") == 2,
              "report.json 声明来源标为「调用方声明」", vis[:400])
        check("外部返回" not in vis, "未出现外部返回标记", vis[:400])
        # 确认没有把生成器/开发助手模型写进去
        check("build_html" not in blk and "Python" not in blk and "DeepSeek" not in blk,
              "不夹带报告生成器/开发助手模型", blk[:300])


@case
def test_external_result_and_provenance_file():
    d, rp = make_html_fixture("external")
    res1 = write_json(os.path.join(d, "result1.json"), {
        "response": {"model": "外部视觉模型-X", "model_version": "3.1"},
    })
    res2 = write_json(os.path.join(d, "result2.json"), {
        "models": [{"model": "外部模型-Y", "version": "2.0"}],
    })
    out = os.path.join(d, "r.html")
    cp = run([PY, BUILD_HTML, d, rp, out, "--single",
              "--review-model", "声明审图模型-Z", "--review-version", "9.9",
              "--review-result", res1, "--review-result", res2])
    check(cp.returncode == 0, "声明模型 + 外部结果文件生成成功", cp.stderr[-300:])
    if cp.returncode == 0:
        blk = model_block(open(out, encoding="utf-8").read())
        vis = model_visible(blk)
        check("声明审图模型-Z 9.9" in blk and "调用方声明" in vis,
              "调用方声明模型带版本显示", blk[:500])
        check("外部视觉模型-X 3.1" in blk and "外部模型-Y 2.0" in blk,
              "外部结果返回的模型名/版本如实列出", blk[:500])
        check(vis.count("外部返回") == 2 and vis.count("调用方声明") == 1,
              "调用方声明与外部返回分开标注", vis[:500])
        check("技能版本 2.5.2" in blk, "展示已有技能版本信息", blk[:500])

    # 外部结果没有可核实 model 字段 → 报错，不猜（用新工作目录，避免触发换模型守卫）
    d_bad, rp_bad = make_html_fixture("external-bad")
    bad = write_json(os.path.join(d_bad, "bad_result.json"), {"foo": "bar", "note": "model missing"})
    cp_bad = run([PY, BUILD_HTML, d_bad, rp_bad, os.path.join(d_bad, "bad.html"), "--single",
                  "--review-result", bad])
    check(cp_bad.returncode == 2 and "未包含可核实的模型字段" in (cp_bad.stderr + cp_bad.stdout),
          "外部结果缺少模型字段被拒绝", cp_bad.stderr[-300:])

    # --review-provenance 文件入口（declared + returned），独立工作目录
    d_prov, rp_prov = make_html_fixture("provenance-file")
    prov = write_json(os.path.join(d_prov, "prov.json"), {
        "schema": 1, "mode": "model_review",
        "models": [
            {"name": "来源文件模型A", "version": "a1", "origin": "declared", "source": "cli"},
            {"name": "来源文件模型B", "version": "b2", "origin": "returned", "source": "external"},
        ],
        "skill_version": "2.5.0",
    })
    out2 = os.path.join(d_prov, "r2.html")
    cp2 = run([PY, BUILD_HTML, d_prov, rp_prov, out2, "--single", "--review-provenance", prov])
    check(cp2.returncode == 0 and os.path.isfile(out2), "--review-provenance 文件入口可用",
          (cp2.stdout[-300:] + cp2.stderr[-300:]))
    if cp2.returncode == 0:
        blk = model_block(open(out2, encoding="utf-8").read())
        check("来源文件模型A a1" in blk and "来源文件模型B b2" in blk
              and "调用方声明" in blk and "外部返回" in blk,
              "来源文件中的 declared/returned 分别显示", blk[:500])

    # 非法来源文件：rule_only 却带模型
    bad_prov = write_json(os.path.join(d_prov, "bad_prov.json"), {
        "schema": 1, "mode": "rule_only",
        "models": [{"name": "X", "origin": "declared"}],
    })
    cp3 = run([PY, BUILD_HTML, d_prov, rp_prov, os.path.join(d_prov, "x.html"), "--single",
               "--review-provenance", bad_prov])
    check(cp3.returncode == 2 and "不能同时列出模型" in (cp3.stderr + cp3.stdout),
          "非法来源文件（rule_only 带模型）被拒绝", cp3.stderr[-300:])

    # report.py 入口实际落盘 review_provenance.json（declared + returned 与文件哈希）
    d_rp, _ = make_html_fixture("report-py-external", report_py_ready=True)
    res = write_json(os.path.join(d_rp, "external_result.json"),
                     {"model": "外部模型乙", "model_version": "v5"})
    cp4 = run([PY, REPORT_PY, d_rp, "--review-model", "声明模型甲",
               "--review-version", "r1", "--review-result", res])
    check(cp4.returncode == 0, "report.py 支持 --review-model + --review-result", cp4.stderr[-300:])
    if cp4.returncode == 0:
        src = open(os.path.join(d_rp, "report.html"), encoding="utf-8").read()
        blk = model_block(src)
        vis = model_visible(blk)
        check("声明模型甲 r1" in blk and "外部模型乙 v5" in blk
              and vis.count("调用方声明") == 1 and vis.count("外部返回") == 1,
              "report.py 生成的报告同时展示声明与外部返回两个来源", blk[:500])
        saved = json.load(open(os.path.join(d_rp, "review_provenance.json"), encoding="utf-8"))
        origins = [m["origin"] for m in saved["models"]]
        check(origins == ["declared", "returned"]
              and saved["models"][1]["source"].startswith("external_result:")
              and len(saved.get("external_results") or []) == 1
              and len(saved["external_results"][0].get("sha256", "")) == 64,
              "review_provenance.json 落盘区分 declared/returned 并记录外部结果哈希",
              str(saved)[:500])


@case
def test_workdir_provenance_and_conflict_warning():
    rep = make_report()
    rep["meta"]["review_models"] = [{"name": "报告内声明模型", "version": "0.1"}]
    d, rp = make_html_fixture("conflict", report=rep)
    write_json(os.path.join(d, "review_provenance.json"), {
        "schema": 1, "mode": "model_review",
        "models": [{"name": "运行记录模型", "version": "2.0",
                    "origin": "declared", "source": "cli"}],
        "skill_version": "2.5.0", "recorded_at": "2026-12-17T00:00:00+00:00",
    })
    out = os.path.join(d, "r.html")
    cp = run([PY, BUILD_HTML, d, rp, out, "--single"])
    check(cp.returncode == 0, "存在来源冲突时仍可生成报告", cp.stderr[-300:])
    if cp.returncode == 0:
        src = open(out, encoding="utf-8").read()
        blk = model_block(src)
        vis = model_visible(blk)
        check("运行记录模型 2.0" in vis and "报告内声明模型" not in vis,
              "运行记录优先作为审核模型显示", vis[:500])
        check("与 report.json 声明不一致" in vis,
              "来源冲突在标签上明确提示", vis[:500])
        check("不一致" in cp.stdout and "以运行记录为准" in cp.stdout,
              "来源冲突写入控制台提示", cp.stdout[-300:])


@case
def test_special_chars_escaped():
    evil_name = '<script>alert("x&y")</script>\''
    evil_ver = '<b>v1</b>'
    rep = make_report()
    rep["meta"]["review_models"] = [{"name": evil_name, "version": evil_ver}]
    d, rp = make_html_fixture("escape", report=rep)
    out = os.path.join(d, "r.html")
    cp = run([PY, BUILD_HTML, d, rp, out, "--single"])
    check(cp.returncode == 0, "含特殊字符的模型名可正常出报告", cp.stderr[-300:])
    if cp.returncode == 0:
        src = open(out, encoding="utf-8").read()
        blk = model_block(src)
        check('<script>alert("x&y")</script>' not in src,
              "原始 <script> 注入串不出现在 HTML 中")
        check("&lt;script&gt;alert(&quot;x&amp;y&quot;)&lt;/script&gt;&#x27;" in blk,
              "模型名特殊字符被 HTML 转义", blk[:400])
        check("&lt;b&gt;v1&lt;/b&gt;" in blk and "<b>v1</b>" not in blk,
              "版本特殊字符被 HTML 转义", blk[:400])


@case
def test_stale_model_guard_report_py_and_build_html():
    d, rp = make_html_fixture("stale-report", report_py_ready=True)
    cp = run([PY, REPORT_PY, d, "--review-model", "Model-A", "--review-version", "1.0"])
    check(cp.returncode == 0 and os.path.isfile(os.path.join(d, "report.html")),
          "report.py 带模型声明可成功出报告", cp.stdout[-300:] + cp.stderr[-300:])
    html_path = os.path.join(d, "report.html")
    if cp.returncode != 0:
        return
    src_a = open(html_path, encoding="utf-8").read()
    check("Model-A 1.0" in src_a and "调用方声明" in src_a,
          "首次报告顶部显示 Model-A 1.0（调用方声明）")

    # 换模型但 report.json 未变化：必须拒绝，旧 HTML 不能被改标
    cp2 = run([PY, REPORT_PY, d, "--review-model", "Model-B", "--review-version", "2.0"])
    check(cp2.returncode == 2,
          "换模型且 report.json 未变：report.py 拒绝出报告", "rc=%r err=%r" % (cp2.returncode, cp2.stderr[-300:]))
    check("未发生变化" in (cp2.stderr + cp2.stdout) and "Model-A" in (cp2.stderr + cp2.stdout)
          and "Model-B" in (cp2.stderr + cp2.stdout) and "--allow-stale-report" in (cp2.stderr + cp2.stdout),
          "拒绝信息说明旧模型→新模型与放行方式", cp2.stderr[-500:])
    src_after = open(html_path, encoding="utf-8").read()
    check(src_after == src_a and "Model-B" not in src_after,
          "被拒绝后旧 report.html 原样保留，未被标成 Model-B")

    # 显式允许：仅确认补录/更正标签时可放行
    cp3 = run([PY, REPORT_PY, d, "--review-model", "Model-B", "--review-version", "2.0",
               "--allow-stale-report"])
    check(cp3.returncode == 0, "显式 --allow-stale-report 放行重建", cp3.stderr[-300:])
    if cp3.returncode == 0:
        src_b = open(html_path, encoding="utf-8").read()
        check("Model-B 2.0" in src_b and "Model-A" not in src_b,
              "放行后报告显示新模型 Model-B，不再残留 Model-A")
        stamp = json.load(open(os.path.join(d, "report_stamp.json"), encoding="utf-8"))
        check("Model-B" in (stamp.get("provenance_text") or ""),
              "放行后 report_stamp.json 更新为 Model-B", str(stamp)[:300])

    # report.json 真正更新后无需放行即可重建
    rep = json.load(open(rp, encoding="utf-8"))
    rep["line"] = "合成测试报告（Model-C 重新判定）"
    write_json(rp, rep)
    cp4 = run([PY, REPORT_PY, d, "--review-model", "Model-C", "--review-version", "3.0"])
    check(cp4.returncode == 0, "report.json 内容更新后换模型正常出报告", cp4.stderr[-300:])
    if cp4.returncode == 0:
        src_c = open(html_path, encoding="utf-8").read()
        check("Model-C 3.0" in src_c and "Model-B" not in src_c,
              "新判定报告显示 Model-C")

    # 直接调用 build_html.py（含离线单文件）同样拦截换模型复用旧判定
    d2, rp2 = make_html_fixture("stale-html")
    out_html = os.path.join(d2, "direct.html")
    cp5 = run([PY, BUILD_HTML, d2, rp2, out_html, "--single",
               "--review-model", "Direct-A", "--review-version", "1.0"])
    check(cp5.returncode == 0 and "Direct-A 1.0" in open(out_html, encoding="utf-8").read(),
          "build_html.py --single 直接声明模型成功", cp5.stderr[-300:])
    cp6 = run([PY, BUILD_HTML, d2, rp2, out_html, "--single",
               "--review-model", "Direct-B", "--review-version", "2.0"])
    check(cp6.returncode == 2 and "未发生变化" in (cp6.stderr + cp6.stdout),
          "build_html.py 直接调用也拦截换模型复用旧 report.json", cp6.stderr[-300:])
    check("Direct-B" not in open(out_html, encoding="utf-8").read(),
          "build_html.py 拦截后旧 HTML 未被改标")
    cp7 = run([PY, BUILD_HTML, d2, rp2, out_html, "--single",
               "--review-model", "Direct-B", "--review-version", "2.0", "--allow-stale-report"])
    check(cp7.returncode == 0 and "Direct-B 2.0" in open(out_html, encoding="utf-8").read(),
          "build_html.py --allow-stale-report 显式放行成功", cp7.stderr[-300:])


def main():
    try:
        for d in TMPDIRS:
            pass
        failed = 0
        for ok, msg, detail in RESULTS:
            print(("  [PASS] " if ok else "  [FAIL] ") + msg + ((" :: " + str(detail)) if (not ok and detail) else ""))
            if not ok:
                failed += 1
        print("\n审核模型标签测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
        sys.exit(1 if failed else 0)
    finally:
        for d in TMPDIRS:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
