# -*- coding: utf-8 -*-
"""审核模型来源跨图隔离与拒绝换模型不污染回归（合成数据，仅本地）。

用法:
    python tests/test_model_source_isolation.py

覆盖：
  1. 同一工作目录 图A 声明 Model-A → 换 图B 未声明（分别验证带/不带 --resume）：
     B 的来源记录更新为当前图纸的 unrecorded，报告显示「未记录」，绝不沿用 Model-A；
  2. 同图有效 --resume 仍复用事实产物并保留 Model-A；
  3. 换图后重新声明模型 / 外部结果返回（多模型）按本次来源显示，脱敏版保留标签；
  4. report.py 拒绝换模型时在写来源前拦截：来源文件、旧报告、来源戳均不变，
     下一次无参数重试成功且仍显示原模型；
  5. 旧 report.json 兼容；带 run_manifest 的目录中未绑定图纸的旧来源记录不被采信；
  6. tools/text_metrics.py 已计入渲染与事实提取步骤的续跑代码指纹。
"""
import hashlib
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
WORKFLOW = os.path.join(ROOT, "workflow")
RUN_ALL = os.path.join(WORKFLOW, "run_all.py")
REPORT_PY = os.path.join(WORKFLOW, "report.py")
BUILD_HTML = os.path.join(TOOLS, "build_html.py")
PY = sys.executable
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import run_manifest  # noqa: E402

RESULTS = []
TMPDIRS = []


def check(cond, msg, detail=""):
    RESULTS.append((bool(cond), msg, detail))
    return bool(cond)


def case(fn):
    try:
        fn()
    except Exception:
        import traceback
        RESULTS.append((False, "用例 %s 抛异常" % fn.__name__, traceback.format_exc(limit=4)))
    return fn


def tmpdir(name):
    d = tempfile.mkdtemp(prefix="dwg-audit-srciso-%s-" % name)
    TMPDIRS.append(d)
    return d


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    return path


def run(script, *args):
    return subprocess.run(
        [PY, script, *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        env=dict(os.environ, PYTHONUTF8="1"))


def make_dxf(path, marker):
    import ezdxf
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("合成图框-2026")
    blk.add_lwpolyline([(0, 0), (6000, 0), (6000, 4300), (0, 4300)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("合成图框-2026", (0, 0))
    msp.add_text(marker, height=60).set_placement((1200, 2200))
    doc.saveas(path)
    return path


def make_report(path, filename, line):
    rep = {
        "meta": {"file": filename, "pages": 1, "format": "AC1024",
                 "date": "2026-12-17", "source": "合成测试依据"},
        "score": 88, "verdict": "合格", "action": "进拆单", "line": line,
        "scores": [
            {"name": "A 图框与页面", "get": 24, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 33, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 14, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": [], "issues": [],
    }
    return write_json(path, rep)


def model_block(html_path):
    if not os.path.isfile(html_path):
        return ""
    s = open(html_path, encoding="utf-8").read()
    m = re.search(r'<div class="review-model".*?</div>', s, re.S)
    return m.group(0) if m else ""


@case
def test_switch_drawing_no_declaration_both_paths():
    for resume in (False, True):
        tag = "resume" if resume else "no-resume"
        base = tmpdir("ab-" + tag)
        work = os.path.join(base, "work")
        dxf_a = make_dxf(os.path.join(base, "drawing_A.dxf"), "图A合成正文")
        rp = os.path.join(work, "report.json")
        cp1 = run(RUN_ALL, dxf_a, work, "--review-model", "Model-A", "--review-version", "1.0")
        check(cp1.returncode == 0, "[%s] 图A run_all 成功" % tag,
              cp1.stdout[-300:] + cp1.stderr[-300:])
        if cp1.returncode != 0:
            continue
        prov_a = load_json(os.path.join(work, "review_provenance.json"))
        check(prov_a.get("source", {}).get("name") == "drawing_A.dxf"
              and prov_a.get("source", {}).get("sha256") == sha(dxf_a),
              "[%s] 来源记录绑定图A名称与内容哈希" % tag, str(prov_a.get("source")))
        make_report(rp, "drawing_A.dxf", "图A判定")
        cp_r1 = run(REPORT_PY, work)
        check(cp_r1.returncode == 0 and "Model-A 1.0" in model_block(os.path.join(work, "report.html")),
              "[%s] 图A报告显示 Model-A" % tag, cp_r1.stderr[-300:])

        dxf_b = make_dxf(os.path.join(base, "drawing_B.dxf"), "图B合成正文（换图）")
        args = [dxf_b, work] + (["--resume"] if resume else [])
        cp2 = run(RUN_ALL, *args)
        check(cp2.returncode == 0, "[%s] 图B 无模型声明 run_all 成功" % tag,
              cp2.stdout[-300:] + cp2.stderr[-300:])
        if cp2.returncode != 0:
            continue
        prov_b = load_json(os.path.join(work, "review_provenance.json"))
        src_b = prov_b.get("source") or {}
        check(prov_b.get("mode") == "unrecorded" and prov_b.get("models") == [],
              "[%s] 换图无声明后来源记录为 unrecorded 且无模型" % tag, str(prov_b)[:300])
        check(src_b.get("name") == "drawing_B.dxf" and src_b.get("sha256") == sha(dxf_b),
              "[%s] 来源记录已绑定图B而非图A" % tag, str(src_b))
        manifest = load_json(os.path.join(work, "run_manifest.json"))
        check(manifest["source"]["name"] == "drawing_B.dxf"
              and manifest["source"]["sha256"] == sha(dxf_b)
              and manifest["review"]["mode"] == "unrecorded"
              and manifest["review"]["text"] == "未记录",
              "[%s] 运行清单记录图B来源与未记录模型" % tag, str(manifest.get("review")))
        check("旧记录不再沿用" in cp2.stdout or "记录已变化" in cp2.stdout,
              "[%s] 换图时明确提示旧模型记录不沿用" % tag, cp2.stdout[-500:])

        make_report(rp, "drawing_B.dxf", "图B重新判定")
        cp3 = run(REPORT_PY, work)
        html_b = model_block(os.path.join(work, "report.html"))
        check(cp3.returncode == 0, "[%s] 图B无参数 report.py 成功" % tag,
              cp3.stdout[-400:] + cp3.stderr[-400:])
        check('data-review-status="unrecorded"' in html_b and "未记录" in html_b
              and "Model-A" not in html_b,
              "[%s] 图B报告显示「未记录」，绝不冒用 Model-A" % tag, html_b[:400])
        # 脱敏版同样不沿用 Model-A
        red = os.path.join(work, "report_redacted.html")
        cp4 = run(REPORT_PY, work, "--redact", "--out", red)
        html_r = model_block(red)
        check(cp4.returncode == 0 and 'data-review-status="unrecorded"' in html_r
              and "未记录" in html_r and "Model-A" not in html_r,
              "[%s] 图B脱敏版同样显示「未记录」" % tag, cp4.stderr[-300:])


@case
def test_same_drawing_resume_and_new_declarations():
    base = tmpdir("same-and-new")
    work = os.path.join(base, "work")
    dxf_a = make_dxf(os.path.join(base, "drawing_A.dxf"), "同图续跑正文")
    cp1 = run(RUN_ALL, dxf_a, work, "--review-model", "Model-A", "--review-version", "1.0")
    check(cp1.returncode == 0, "同图首次运行成功", cp1.stderr[-300:])
    cp2 = run(RUN_ALL, dxf_a, work, "--resume")
    check(cp2.returncode == 0 and cp2.stdout.count("校验一致") >= 6
          and "--resume 不复用" not in cp2.stdout,
          "同图有效 --resume 仍复用六步", cp2.stdout[-800:])
    prov1 = load_json(os.path.join(work, "review_provenance.json"))
    check(prov1.get("mode") == "model_review"
          and prov1["models"][0]["name"] == "Model-A"
          and prov1.get("source", {}).get("sha256") == sha(dxf_a),
          "同图续跑保留 Model-A 且绑定当前图纸", str(prov1)[:300])
    rp = os.path.join(work, "report.json")
    make_report(rp, "drawing_A.dxf", "同图续跑判定")
    cp3 = run(REPORT_PY, work)
    check(cp3.returncode == 0 and "Model-A 1.0" in model_block(os.path.join(work, "report.html")),
          "同图续跑报告仍显示 Model-A", cp3.stderr[-300:])

    # 换图B并本次显式声明 + 外部结果返回（多模型）
    dxf_b = make_dxf(os.path.join(base, "drawing_B.dxf"), "图B新声明正文")
    ext = write_json(os.path.join(base, "external_result.json"),
                     {"response": {"model": "Vision-X", "model_version": "3.1"}})
    cp4 = run(RUN_ALL, dxf_b, work, "--resume",
              "--review-model", "Model-B", "--review-version", "2.0",
              "--review-result", ext)
    check(cp4.returncode == 0, "换图B并声明模型+外部返回成功",
          cp4.stdout[-400:] + cp4.stderr[-400:])
    prov2 = load_json(os.path.join(work, "review_provenance.json"))
    entries = [(m["name"], m["version"], m["origin"]) for m in prov2.get("models", [])]
    check(entries == [("Model-B", "2.0", "declared"), ("Vision-X", "3.1", "returned")],
          "来源记录如实保存调用方声明与外部返回两个模型", str(entries))
    check(prov2.get("source", {}).get("sha256") == sha(dxf_b)
          and len(prov2.get("external_results") or []) == 1
          and len(prov2["external_results"][0].get("sha256", "")) == 64,
          "多模型来源绑定图B并记录外部结果哈希", str(prov2)[:400])
    make_report(rp, "drawing_B.dxf", "图B多模型判定")
    cp5 = run(REPORT_PY, work)
    blk = model_block(os.path.join(work, "report.html"))
    check(cp5.returncode == 0 and "Model-B 2.0" in blk and "Vision-X 3.1" in blk
          and "调用方声明" in blk and "外部返回" in blk and "Model-A" not in blk,
          "报告显示本次声明与外部返回，不残留 Model-A", blk[:500])
    red = os.path.join(work, "report_redacted.html")
    cp6 = run(REPORT_PY, work, "--redact", "--out", red)
    blk_r = model_block(red)
    check(cp6.returncode == 0 and "Model-B 2.0" in blk_r and "Vision-X 3.1" in blk_r
          and "调用方声明" in blk_r and "外部返回" in blk_r and "Model-A" not in blk_r,
          "脱敏版保留本次多模型标签（含外部返回）", blk_r[:500])


@case
def test_rejected_model_change_does_not_pollute_or_block_retry():
    base = tmpdir("reject")
    work = os.path.join(base, "work")
    dxf = make_dxf(os.path.join(base, "drawing_A.dxf"), "拒绝污染正文")
    cp1 = run(RUN_ALL, dxf, work, "--review-model", "Model-A", "--review-version", "1.0")
    check(cp1.returncode == 0, "拒绝污染场景首次运行成功", cp1.stderr[-300:])
    rp = os.path.join(work, "report.json")
    make_report(rp, "drawing_A.dxf", "Model-A 判定")
    cp2 = run(REPORT_PY, work)
    check(cp2.returncode == 0 and "Model-A 1.0" in model_block(os.path.join(work, "report.html")),
          "Model-A 报告生成成功", cp2.stderr[-300:])
    prov_path = os.path.join(work, "review_provenance.json")
    html_path = os.path.join(work, "report.html")
    stamp_path = os.path.join(work, "report_stamp.json")
    before = (open(prov_path, "rb").read(), open(html_path, "rb").read(),
              open(stamp_path, "rb").read())

    cp_rej = run(REPORT_PY, work, "--review-model", "Model-B", "--review-version", "2.0")
    check(cp_rej.returncode == 2 and "未发生变化" in (cp_rej.stdout + cp_rej.stderr)
          and "Model-B" in (cp_rej.stdout + cp_rej.stderr),
          "未重新判定时换模型被拒绝", cp_rej.stdout[-300:] + cp_rej.stderr[-300:])
    check("已记录：Model-B" not in cp_rej.stdout,
          "被拒绝的模型变更不打印已记录", cp_rej.stdout[-300:])
    after_rej = (open(prov_path, "rb").read(), open(html_path, "rb").read(),
                 open(stamp_path, "rb").read())
    check(after_rej[0] == before[0], "被拒绝后 review_provenance.json 字节不变（仍为 Model-A）")
    check(after_rej[1] == before[1], "被拒绝后旧 report.html 不变")
    check(after_rej[2] == before[2], "被拒绝后 report_stamp.json 不变")

    cp_retry = run(REPORT_PY, work)
    blk = model_block(html_path)
    check(cp_retry.returncode == 0 and "Model-A 1.0" in blk and "Model-B" not in blk,
          "被拒后下一次无参数重试成功并仍显示 Model-A",
          cp_retry.stdout[-400:] + cp_retry.stderr[-400:])
    prov_retry = load_json(prov_path)
    check(prov_retry["models"][0]["name"] == "Model-A"
          and prov_retry.get("source", {}).get("sha256") == sha(dxf),
          "重试后来源仍是 Model-A 且绑定当前图纸", str(prov_retry)[:300])

    # 被拒绝的外部结果候选同样不污染来源
    ext = write_json(os.path.join(base, "external_reject.json"),
                     {"model": "外部分支模型", "model_version": "9.0"})
    before2 = open(prov_path, "rb").read()
    cp_rej2 = run(REPORT_PY, work, "--review-result", ext)
    check(cp_rej2.returncode == 2 and open(prov_path, "rb").read() == before2,
          "被拒绝的外部结果声明不污染现有来源")
    cp_retry2 = run(REPORT_PY, work)
    check(cp_retry2.returncode == 0 and "Model-A 1.0" in model_block(html_path),
          "外部结果被拒后无参数重试仍成功显示 Model-A", cp_retry2.stderr[-300:])

    # 显式 --allow-stale-report 确认补录时才更新来源与报告
    cp_allow = run(REPORT_PY, work, "--review-model", "Model-B", "--review-version", "2.0",
                   "--allow-stale-report")
    check(cp_allow.returncode == 0
          and load_json(prov_path)["models"][0]["name"] == "Model-B"
          and "Model-B 2.0" in model_block(html_path),
          "显式 --allow-stale-report 才更新为 Model-B", cp_allow.stderr[-300:])


@case
def test_legacy_and_unbound_provenance_safety():
    # 旧 report.json（无模型/隐私字段）兼容；带 run_manifest 的目录忽略未绑定图纸的旧来源
    d = tmpdir("legacy")
    os.makedirs(os.path.join(d, "img"), exist_ok=True)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
           '<path d="M10 10 L90 90" stroke="#ffffff"/></svg>')
    for fn in ("page1.svg", "page1_night.svg", "page1_blue.svg"):
        with open(os.path.join(d, "img", fn), "w", encoding="utf-8") as fh:
            fh.write(svg)
    write_json(os.path.join(d, "pages_analysis.json"), [{
        "idx": 1, "title": "旧记录页", "img": "img/page1.svg",
        "variants": {"day": "img/page1.svg", "night": "img/page1_night.svg",
                     "blue": "img/page1_blue.svg"},
        "phones": [], "phones_allowed": [],
    }])
    write_json(os.path.join(d, "facts.json"), {"scope": {"frame_pages": 1}, "texts": []})
    old_rep = {
        "meta": {"file": "旧记录.dxf", "pages": 1, "format": "AC1024",
                 "date": "2025-01-01", "source": "旧版依据"},
        "score": 90, "verdict": "优秀", "action": "进拆单", "line": "旧版记录",
        "scores": [
            {"name": "A 图框与页面", "get": 25, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 34, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 15, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 14, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": [], "issues": [],
    }
    rp = write_json(os.path.join(d, "report.json"), old_rep)
    old_hash = sha(rp)
    out = os.path.join(d, "old.html")
    cp = run(BUILD_HTML, d, rp, out, "--single")
    check(cp.returncode == 0 and "未记录" in model_block(out)
          and 'data-review-status="unrecorded"' in model_block(out),
          "旧 report.json 无来源记录仍兼容并显示未记录", cp.stderr[-300:])
    check(sha(rp) == old_hash, "旧 report.json 未被改写")

    # 加 manifest 后，未绑定图纸的旧来源记录（可能是图A遗留）必须按未记录忽略
    write_json(os.path.join(d, "run_manifest.json"), {
        "schema": 1, "skill_version": "2.5.1",
        "source": {"name": "drawing_B.dxf", "sha256": "b" * 64},
        "steps": {}, "review": {},
    })
    write_json(os.path.join(d, "review_provenance.json"), {
        "schema": 1, "mode": "model_review",
        "models": [{"name": "Legacy-A", "version": "1.0",
                    "origin": "declared", "source": "cli"}],
        "skill_version": "2.5.1", "recorded_at": "2026-12-17T00:00:00+00:00",
        "external_results": [],
    })
    stamp_p = os.path.join(d, "report_stamp.json")
    if os.path.isfile(stamp_p):
        os.remove(stamp_p)
    out2 = os.path.join(d, "unbound.html")
    cp2 = run(BUILD_HTML, d, rp, out2, "--single")
    blk2 = model_block(out2)
    check(cp2.returncode == 0 and 'data-review-status="unrecorded"' in blk2
          and "Legacy-A" not in blk2 and "未绑定图纸来源" in cp2.stdout,
          "有运行清单时未绑定图纸的旧来源记录被忽略（不冒用 Legacy-A）",
          cp2.stdout[-400:] + blk2[:300])
    # 绑定到图A的来源记录放在图B工作目录同样被忽略
    write_json(os.path.join(d, "review_provenance.json"), {
        "schema": 1, "mode": "model_review",
        "models": [{"name": "Bound-A", "version": "1.0",
                    "origin": "declared", "source": "cli"}],
        "source": {"name": "drawing_A.dxf", "sha256": "a" * 64},
        "skill_version": "2.5.1", "recorded_at": "2026-12-17T00:00:00+00:00",
        "external_results": [],
    })
    out3 = os.path.join(d, "bound_mismatch.html")
    cp3 = run(BUILD_HTML, d, rp, out3, "--single", "--allow-stale-report")
    blk3 = model_block(out3)
    check(cp3.returncode == 0 and "Bound-A" not in blk3 and "未记录" in blk3
          and "绑定的图纸与当前工作目录不一致" in cp3.stdout,
          "绑定到其他图纸的来源记录被忽略（不冒用 Bound-A）",
          cp3.stdout[-400:] + blk3[:300])


@case
def test_text_metrics_in_resume_code_fingerprints():
    if WORKFLOW not in sys.path:
        sys.path.insert(0, WORKFLOW)
    import run_all
    check("tools/text_metrics.py" in run_all.CODE_RENDER,
          "CODE_RENDER 已列入 tools/text_metrics.py", str(run_all.CODE_RENDER))
    check("tools/text_metrics.py" in run_all.CODE_AUDIT,
          "CODE_AUDIT 已列入 tools/text_metrics.py", str(run_all.CODE_AUDIT))
    root = tmpdir("code-root")
    work = tmpdir("code-work")
    write_json(os.path.join(root, "manifest.json"), {"version": "test"})
    for rel in set(run_all.CODE_RENDER + run_all.CODE_AUDIT):
        full = os.path.join(root, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write("VALUE = 1\n")
    before_r = run_manifest.build_step(root, work, {"dxf": "h"}, {}, run_all.CODE_RENDER, [])
    before_a = run_manifest.build_step(root, work, {"dxf": "h"}, {}, run_all.CODE_AUDIT, [])
    tm = os.path.join(root, "tools", "text_metrics.py")
    with open(tm, "w", encoding="utf-8") as fh:
        fh.write("VALUE = 2\n")
    after_r = run_manifest.build_step(root, work, {"dxf": "h"}, {}, run_all.CODE_RENDER, [])
    after_a = run_manifest.build_step(root, work, {"dxf": "h"}, {}, run_all.CODE_AUDIT, [])
    check(before_r["fingerprint"] != after_r["fingerprint"],
          "text_metrics.py 变化会使 render_pages 步骤指纹失效")
    check(before_a["fingerprint"] != after_a["fingerprint"],
          "text_metrics.py 变化会使 audit 步骤指纹失效")


def main():
    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg
              + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n来源隔离与跨图续跑专项测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
