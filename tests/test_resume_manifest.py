# -*- coding: utf-8 -*-
"""运行记录与 --resume 指纹校验回归（合成小 DXF，不涉及真实图纸）。

用法:
    python tests/test_resume_manifest.py

验证：
  - 相同输入/参数/模型/版本下 --resume 六步均复用，产物哈希不变
  - 旧产物被改动（哈希不符）时对应步骤重跑
  - 更换源图纸内容：转换及其下游重跑，facts 反映新内容
  - 更换 --as-of（有效参数）：audit 重跑，上游未受影响步骤仍复用
  - 更换审核模型：事实步骤可复用，provenance 更新并警告；旧 report.json 不得被标成新模型
  - 无运行清单的旧工作目录：即使带 --resume 也不复用旧产物，全部重跑
  - 版本指纹：技能版本或工具代码变更会使步骤指纹变化
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
RUN_ALL = os.path.join(ROOT, "workflow", "run_all.py")
REPORT_PY = os.path.join(ROOT, "workflow", "report.py")
PY = sys.executable
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import run_manifest  # noqa: E402
import review_meta   # noqa: E402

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
    d = tempfile.mkdtemp(prefix="dwg-audit-resume-%s-" % name)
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


def make_dxf(path, marker="第一版合成文字"):
    import ezdxf
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("合成图框-2026")
    blk.add_lwpolyline([(0, 0), (6000, 0), (6000, 4300), (0, 4300)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("合成图框-2026", (0, 0))
    msp.add_text(marker, height=60).set_placement((1000, 2000))
    doc.saveas(path)
    return path


def run_all(dxf, workdir, *extra):
    return subprocess.run(
        [PY, RUN_ALL, dxf, workdir, *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace")


def write_min_report(workdir, line="合成测试报告"):
    rep = {
        "meta": {"file": "sample.dxf", "pages": 1, "format": "AC1024",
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
    return write_json(os.path.join(workdir, "report.json"), rep)


@case
def test_unit_manifest_fingerprints_and_version():
    root = tmpdir("unit-root")
    os.makedirs(os.path.join(root, "tools"), exist_ok=True)
    write_json(os.path.join(root, "manifest.json"), {"version": "1.0.0"})
    for fn in ("a.py", "b.py"):
        with open(os.path.join(root, "tools", fn), "w", encoding="utf-8") as fh:
            fh.write("VALUE = 1\n")
    w = tmpdir("unit-work")
    out = os.path.join(w, "out.json")
    write_json(out, {"ok": True})
    st1 = run_manifest.build_step(root, w, {"in": "x"}, {"p": 1}, ["tools/a.py"], ["out.json"])
    st2 = run_manifest.build_step(root, w, {"in": "x"}, {"p": 1}, ["tools/a.py"], ["out.json"])
    check(st1["fingerprint"] == st2["fingerprint"], "相同输入/参数/版本指纹一致")
    st_param = run_manifest.build_step(root, w, {"in": "x"}, {"p": 2}, ["tools/a.py"], ["out.json"])
    check(st_param["fingerprint"] != st1["fingerprint"], "有效参数变化会使步骤指纹变化")
    with open(os.path.join(root, "tools", "a.py"), "w", encoding="utf-8") as fh:
        fh.write("VALUE = 2\n")
    st_code = run_manifest.build_step(root, w, {"in": "x"}, {"p": 1}, ["tools/a.py"], ["out.json"])
    check(st_code["fingerprint"] != st1["fingerprint"], "工具代码版本变化会使步骤指纹变化")
    write_json(os.path.join(root, "manifest.json"), {"version": "1.0.1"})
    st_skill = run_manifest.build_step(root, w, {"in": "x"}, {"p": 1}, ["tools/a.py"], ["out.json"])
    check(st_skill["fingerprint"] != st_code["fingerprint"], "技能版本变化会使步骤指纹变化")
    check(run_manifest.outputs_valid(w, st_skill), "输出哈希一致时 outputs_valid 为真")
    write_json(out, {"ok": False})
    check(not run_manifest.outputs_valid(w, st_skill), "旧产物内容被改动时 outputs_valid 为假")


@case
def test_resume_end_to_end_manifest_and_model_change():
    base = tmpdir("e2e")
    dxf = make_dxf(os.path.join(base, "sample.dxf"), "第一版合成文字")
    work = os.path.join(base, "work")
    common = ["--review-model", "Audit-Alpha", "--review-version", "1.0",
              "--as-of", "2026-03-15"]

    cp1 = run_all(dxf, work, *common)
    check(cp1.returncode == 0, "首次 run_all 成功", cp1.stdout[-300:] + cp1.stderr[-300:])
    if cp1.returncode != 0:
        return
    manifest_path = os.path.join(work, "run_manifest.json")
    check(os.path.isfile(manifest_path), "首次运行写出 run_manifest.json")
    m1 = load_json(manifest_path)
    check(set(m1.get("steps", {})) == {"convert", "render_pages", "voids", "audit",
                                       "page_analysis", "ole_overlay"},
          "运行清单记录六步", str(list(m1.get("steps", {}))))
    check(m1["source"]["sha256"] == sha(dxf), "清单记录源图纸哈希")
    check(m1["skill_version"] == "2.5.1", "清单记录技能版本", str(m1.get("skill_version")))
    for sname, st in m1["steps"].items():
        check(bool(st.get("fingerprint")) and isinstance(st.get("inputs"), dict)
              and isinstance(st.get("params"), dict) and isinstance(st.get("versions"), dict)
              and isinstance(st.get("outputs"), dict),
              "步骤 %s 记录输入/参数/版本/输出" % sname)
        for rel, h in st["outputs"].items():
            if h is not None:
                fp = os.path.join(work, rel.replace("/", os.sep))
                check(os.path.isfile(fp) and sha(fp) == h,
                      "步骤 %s 输出 %s 哈希与清单一致" % (sname, rel))

    prov = load_json(os.path.join(work, "review_provenance.json"))
    check(prov["mode"] == "model_review" and prov["models"][0]["name"] == "Audit-Alpha"
          and prov["models"][0]["version"] == "1.0"
          and prov["models"][0]["origin"] == "declared",
          "run_all --review-model 写入 review_provenance.json（调用方声明）", str(prov)[:300])
    check(m1["review"]["models"][0]["name"] == "Audit-Alpha"
          and m1["review"]["changed_since_last_run"] is False,
          "清单记录审核模型，首次无变化")
    facts_hash1 = sha(os.path.join(work, "facts.json"))
    pages_hash1 = sha(os.path.join(work, "img", "pages.json"))
    fp1 = {k: v["fingerprint"] for k, v in m1["steps"].items()}

    # 第二次：完全相同参数 + --resume → 六步全部复用
    cp2 = run_all(dxf, work, *common, "--resume")
    check(cp2.returncode == 0, "相同参数 --resume 成功", cp2.stdout[-300:])
    check(cp2.stdout.count("校验一致") >= 6 and "--resume 不复用" not in cp2.stdout,
          "相同输入/参数/模型/版本时六步全部复用", cp2.stdout[-1200:])
    check(sha(os.path.join(work, "facts.json")) == facts_hash1
          and sha(os.path.join(work, "img", "pages.json")) == pages_hash1,
          "复用后 facts.json 与 pages.json 内容哈希不变")
    m2 = load_json(manifest_path)
    check(all(m2["steps"][k]["fingerprint"] == fp1[k] for k in fp1),
          "复用后清单指纹保持不变")

    # 篡改旧产物（voids.json）→ 指纹一致但产物哈希不符，应重跑 voids
    with open(os.path.join(work, "voids.json"), "a", encoding="utf-8") as fh:
        fh.write("\n ")
    cp3 = run_all(dxf, work, *common, "--resume")
    check(cp3.returncode == 0, "旧产物被改动后 --resume 可重跑修复", cp3.stdout[-300:])
    check("--resume 不复用 voids" in cp3.stdout and "旧产物缺失或哈希不符" in cp3.stdout,
          "旧产物哈希不符时拒绝复用对应步骤", cp3.stdout[-1000:])
    check("[1/6] 已是 DXF：复用" in cp3.stdout and "[4/6] 抽取图纸要素：复用" in cp3.stdout,
          "voids 重跑不影响与其无关的上游/下游复用", cp3.stdout[-1200:])

    # 更换源图纸内容 → convert 及下游重跑，facts 反映新内容
    make_dxf(dxf, "第二版改图标记-2026")
    cp4 = run_all(dxf, work, *common, "--resume")
    check(cp4.returncode == 0, "换图后 --resume 成功", cp4.stdout[-300:])
    check("[1/6] 已是 DXF：抽取" in cp4.stdout and "[1/6] 已是 DXF：复用" not in cp4.stdout,
          "换图后转换步骤重跑而非复用旧 DXF", cp4.stdout[-1200:])
    facts4 = load_json(os.path.join(work, "facts.json"))
    all_texts = [t.get("t", "") for t in facts4.get("texts") or []]
    check(any("第二版改图标记-2026" in x for x in all_texts),
          "换图后 facts.json 反映新图纸文字（未沿用旧事实）", str(all_texts)[:300])
    m4 = load_json(manifest_path)
    check(m4["source"]["sha256"] == sha(dxf) and m4["review"]["changed_since_last_run"] is False,
          "换图后清单源哈希更新")
    check(sha(os.path.join(work, "facts.json")) != facts_hash1,
          "换图后 facts.json 哈希变化")

    # 换口径（--as-of）→ audit 重跑；转换/分页/叉号检测仍复用
    common_asof2 = ["--review-model", "Audit-Alpha", "--review-version", "1.0",
                    "--as-of", "2026-06-01"]
    cp5 = run_all(dxf, work, *common_asof2, "--resume")
    check(cp5.returncode == 0, "换 --as-of 后 --resume 成功", cp5.stdout[-300:])
    check("--resume 不复用 audit" in cp5.stdout and "[4/6] 抽取图纸要素…" in cp5.stdout,
          "有效参数 --as-of 变化时 audit 重跑", cp5.stdout[-1200:])
    check("[1/6] 已是 DXF：复用" in cp5.stdout and "[2/6]" in cp5.stdout
          and "[3/6]" in cp5.stdout
          and "[2/6] 识别图框并生成矢量分页图：复用" in cp5.stdout
          and "[3/6] 检测打叉作废区域：复用" in cp5.stdout,
          "换 --as-of 不影响上游转换/分页/叉号检测复用", cp5.stdout[-1400:])
    m5 = load_json(manifest_path)
    check(m5["steps"]["audit"]["params"]["as_of"] == "2026-06-01",
          "清单记录更新后的 as_of 有效参数", str(m5["steps"]["audit"]["params"]))

    # 换口径（--no-overrides）→ audit 重跑，事实步骤按最终指纹
    common_noov = ["--review-model", "Audit-Alpha", "--review-version", "1.0",
                   "--as-of", "2026-06-01", "--no-overrides"]
    cp5b = run_all(dxf, work, *common_noov, "--resume")
    check(cp5b.returncode == 0, "换 --no-overrides 后 --resume 成功", cp5b.stdout[-300:])
    check("--resume 不复用 audit" in cp5b.stdout and "[4/6] 抽取图纸要素…" in cp5b.stdout,
          "局部覆盖口径开关变化时 audit 重跑", cp5b.stdout[-1000:])
    check("[1/6] 已是 DXF：复用" in cp5b.stdout
          and "[2/6] 识别图框并生成矢量分页图：复用" in cp5b.stdout,
          "换 --no-overrides 不影响转换/分页复用", cp5b.stdout[-1200:])
    m5 = load_json(manifest_path)
    check(m5["steps"]["audit"]["params"]["no_overrides"] is True
          and m5["steps"]["audit"]["inputs"]["overrides_sha256"] is None,
          "清单记录 no_overrides 口径与覆盖哈希变化", str(m5["steps"]["audit"]["inputs"])[:300])
    facts_hash5 = sha(os.path.join(work, "facts.json"))

    # 旧 report.json 在 Audit-Alpha 下出一份报告；随后换模型跑 --resume
    report_path = write_min_report(work, "Audit-Alpha 判定报告")
    cp_rep = subprocess.run([PY, REPORT_PY, work, "--review-model", "Audit-Alpha",
                             "--review-version", "1.0"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    html_path = os.path.join(work, "report.html")
    check(cp_rep.returncode == 0 and os.path.isfile(html_path)
          and "Audit-Alpha 1.0" in open(html_path, encoding="utf-8").read(),
          "Audit-Alpha 先生成一份可追溯报告", cp_rep.stdout[-300:] + cp_rep.stderr[-300:])
    old_html = open(html_path, encoding="utf-8").read() if os.path.isfile(html_path) else ""

    cp6 = run_all(dxf, work, "--review-model", "Audit-Beta", "--review-version", "2.0",
                  "--as-of", "2026-06-01", "--no-overrides", "--resume")
    check(cp6.returncode == 0, "换审核模型 --resume 成功", cp6.stdout[-300:])
    check("[审核模型] 记录已变化" in cp6.stdout and "旧 report.json / report.html 不得直接沿用" in cp6.stdout,
          "换模型时输出旧报告不得沿用警告", cp6.stdout[-1200:])
    check("[4/6] 抽取图纸要素：复用" in cp6.stdout and "[2/6] 识别图框并生成矢量分页图：复用" in cp6.stdout,
          "仅换模型时事实流水线按指纹复用", cp6.stdout[-1400:])
    m6 = load_json(manifest_path)
    check(m6["review"]["changed_since_last_run"] is True
          and "Audit-Beta" in (m6["review"]["text"] or ""),
          "清单记录审核模型变化", str(m6["review"])[:300])
    prov6 = load_json(os.path.join(work, "review_provenance.json"))
    check(prov6["models"][0]["name"] == "Audit-Beta" and prov6["models"][0]["version"] == "2.0",
          "review_provenance.json 更新为 Audit-Beta 2.0")
    check(sha(os.path.join(work, "facts.json")) == facts_hash5,
          "换模型时事实产物内容保持不变")

    # 旧 report.json 未重新判定：report.py 读取新来源记录后拒绝重建；旧 HTML 保留旧模型标签
    cp_stale = subprocess.run([PY, REPORT_PY, work],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    check(cp_stale.returncode == 2 and "未发生变化" in (cp_stale.stderr + cp_stale.stdout)
          and "Audit-Alpha" in (cp_stale.stderr + cp_stale.stdout)
          and "Audit-Beta" in (cp_stale.stderr + cp_stale.stdout),
          "换模型后旧 report.json 被拦截，不沿用旧报告",
          "rc=%r out=%r err=%r" % (cp_stale.returncode, cp_stale.stdout[-400:], cp_stale.stderr[-400:]))
    check(os.path.isfile(html_path) and open(html_path, encoding="utf-8").read() == old_html
          and "Audit-Beta" not in old_html,
          "被拦截后旧 report.html 未被标成 Audit-Beta")

    # 新模型重新判定（report.json 变化）后重建成功并显示 Audit-Beta
    write_min_report(work, "Audit-Beta 重新判定报告")
    cp_new = subprocess.run([PY, REPORT_PY, work],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    check(cp_new.returncode == 0, "新判定更新 report.json 后 report.py 成功", cp_new.stderr[-400:])
    if cp_new.returncode == 0:
        new_html = open(html_path, encoding="utf-8").read()
        check("Audit-Beta 2.0" in new_html and "Audit-Alpha" not in new_html,
              "重建报告显示新模型 Audit-Beta，不残留旧模型")


@case
def test_legacy_workdir_without_manifest_reruns():
    base = tmpdir("legacy")
    dxf = make_dxf(os.path.join(base, "sample.dxf"), "旧目录测试")
    work = os.path.join(base, "work")
    cp1 = run_all(dxf, work, "--review-rule-only")
    check(cp1.returncode == 0 and os.path.isfile(os.path.join(work, "run_manifest.json")),
          "构造旧目录前首次运行成功", cp1.stdout[-300:])
    # 模拟旧版本目录：没有 run_manifest.json，且已有过期的旧 facts.json（仅按文件存在会被误用）
    os.remove(os.path.join(work, "run_manifest.json"))
    write_json(os.path.join(work, "facts.json"), {"stale": True, "texts": []})
    cp2 = run_all(dxf, work, "--review-rule-only", "--resume")
    check(cp2.returncode == 0, "无清单旧目录 --resume 可完成", cp2.stdout[-300:])
    check("未找到可校验的运行清单" in cp2.stdout and "全部重跑" in cp2.stdout,
          "无清单旧目录明确提示不复用旧产物", cp2.stdout[-800:])
    check("校验一致" not in cp2.stdout,
          "无清单旧目录不出现任何复用确认", cp2.stdout[-800:])
    facts = load_json(os.path.join(work, "facts.json"))
    check("stale" not in facts and any("旧目录测试" in (t.get("t") or "")
                                      for t in facts.get("texts") or []),
          "旧 facts.json 被重算覆盖，未沿用过期产物", str(facts)[:200])
    check(os.path.isfile(os.path.join(work, "run_manifest.json")),
          "重跑后生成新的运行清单")


def main():
    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n运行记录与续跑测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
