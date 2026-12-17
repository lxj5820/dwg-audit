# -*- coding: utf-8 -*-
"""报告隐私与对外脱敏离线回归（全部为虚构联系人/标识，不涉及真实图纸）。

用法:
    python tests/test_report_privacy.py

覆盖：
  - build_html 可安全 import（导入不解析参数、不写文件）
  - 默认内部完整版：含敏感信息提示、保留原图/原文/模型标签
  - 工作目录含原文时生成 SENSITIVE_NOTICE.txt（留存边界、不清除原记录）
  - --redact 对外版：
      * 正文/标题/附件说明不残留虚构联系人、电话、地址、订单号、人员姓名、自由原文
      * 不内联/不外链原图页、标注图、OLE 位图、复核截图；无 base64、<img>、<path>
      * 保留可核实的审核模型标签与问题位置示意（坐标按页框独立复核）
      * 写出前残留自检；原图与工作目录原始记录哈希不变
  - 旧版 report.json / facts.json（无隐私字段）两种输出仍兼容且标签正常
  - 最终检查器能拦截残留号码/图片标签
"""
import hashlib
import json
import math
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
RUN_ALL = os.path.join(ROOT, "workflow", "run_all.py")
REPORT_PY = os.path.join(ROOT, "workflow", "report.py")
PY = sys.executable
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import report_privacy  # noqa: E402

RESULTS = []
TMPDIRS = []
RAW_FICTIONAL = [
    "张三虚构", "13800138000", "ZD-123456", "示例花园1栋101室",
    "虚构客户_示例花园_1-1-101", "示例花园", "王五虚构", "审批人-测试",
    "需要复核的原文",
]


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
    d = tempfile.mkdtemp(prefix="dwg-audit-privacy-%s-" % name)
    TMPDIRS.append(d)
    return d


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    return path


def run(cmd, cwd=None):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=cwd)


def make_fictional_dxf(path):
    import ezdxf
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("合成图框-2026")
    blk.add_lwpolyline([(0, 0), (6000, 0), (6000, 4300), (0, 4300)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("合成图框-2026", (0, 0))
    fields = [
        ("客户姓名", 5200, 3700), ("张三虚构", 5600, 3700),
        ("电话", 5200, 3500), ("13800138000", 5600, 3500),
        ("安装地址", 5200, 3300), ("示例花园1栋101室", 5600, 3300),
        ("订单编号", 5200, 3100), ("ZD-123456", 5600, 3100),
        ("制图", 5200, 2900), ("王五虚构", 5600, 2900),
    ]
    for txt, x, y in fields:
        msp.add_text(txt, height=55).set_placement((x, y))
    # 图内自由原文（非标准敏感栏位）与可锚定目标
    msp.add_text("需要复核的原文", height=70).set_placement((1500, 2300))
    doc.saveas(path)
    return path


def make_report():
    return {
        "meta": {"file": "虚构客户_示例花园_1-1-101.dxf", "pages": 1,
                 "format": "AC1024", "date": "2026-12-17", "source": "合成测试依据"},
        "score": 88, "verdict": "合格", "action": "进拆单",
        "line": "虚构客户张三虚构 电话13800138000 订单ZD-123456 需核对",
        "scores": [
            {"name": "A 图框与页面", "get": 24, "max": 25, "note": "示例花园相关说明"},
            {"name": "B 视图完整性", "get": 33, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 14, "max": 15, "note": "订单 ZD-123456"},
            {"name": "D 标注规范", "get": 15, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": [],
        "issues": [{
            "sev": "一般", "clause": "E2", "where": "第1页",
            "problem": "「需要复核的原文」附近 张三虚构 电话 13800138000 地址 示例花园1栋101室 订单 ZD-123456 需核对",
            "fix": "联系 13800138000 / 修改 ZD-123456 / 通知王五虚构",
        }],
        "page_notes": {"1": ["备注：张三虚构 13800138000"]},
        "manual": ["人工复核：联系 王五虚构 13800138000"],
        "policy_overrides": [{
            "id": "OVR-DEMO-1", "title": "示例花园特批", "clauses": ["E2"],
            "impact": "示例放宽", "reason": "示例花园原因",
            "approver": "审批人-测试", "expires_at": "2027-01-01",
        }],
        "overrides": [{
            "clause": "E2", "from": "机检张三虚构", "to": "复核确认",
            "reason": "示例花园复核截图原因", "page": 1,
            "image": "img/page1.svg",
        }],
    }


@case
def test_import_is_side_effect_free():
    d = tmpdir("import")
    code = (
        "import sys; sys.path.insert(0, %r); sys.argv=['build_html.py'];"
        "import build_html; print('IMPORT_OK', callable(getattr(build_html, 'main', None)))"
        % TOOLS
    )
    cp = run([PY, "-c", code], cwd=d)
    check(cp.returncode == 0 and "IMPORT_OK True" in cp.stdout,
          "导入 build_html 不解析参数、不执行构建", cp.stdout[-300:] + cp.stderr[-300:])
    check(os.listdir(d) == [], "导入 build_html 未在 cwd 写文件", str(os.listdir(d)))


@case
def test_full_and_redacted_reports_end_to_end():
    base = tmpdir("e2e")
    dxf = make_fictional_dxf(os.path.join(base, "虚构客户_示例花园_1-1-101.dxf"))
    work = os.path.join(base, "work")
    cp = run([PY, RUN_ALL, dxf, work, "--review-model", "Example-Audit-Model",
              "--review-version", "test-v1"])
    check(cp.returncode == 0, "虚构合成图纸 run_all 成功", cp.stdout[-300:] + cp.stderr[-300:])
    if cp.returncode != 0:
        return

    notice = os.path.join(work, "SENSITIVE_NOTICE.txt")
    check(os.path.isfile(notice), "含原文的工作目录生成 SENSITIVE_NOTICE.txt")
    if os.path.isfile(notice):
        txt = open(notice, encoding="utf-8").read()
        check("敏感信息提示" in txt and "留存边界" in txt and "--redact" in txt
              and "report_redacted.html" in txt and "不会自动删除" in txt
              and "原始文字" in txt,
              "工作目录提示说明适用范围、脱敏入口与不自动删除边界", txt[:400])

    facts_path = os.path.join(work, "facts.json")
    facts_raw = read_json(facts_path)
    check(any(t.get("t") == "张三虚构" for t in facts_raw.get("texts") or []),
          "run_all 原始 facts.json 仍保留虚构客户原文")

    rp = write_json(os.path.join(work, "report.json"), make_report())
    cp_full = run([PY, REPORT_PY, work, "--review-model", "Example-Audit-Model",
                   "--review-version", "test-v1"])
    full_path = os.path.join(work, "report.html")
    check(cp_full.returncode == 0 and os.path.isfile(full_path),
          "默认内部完整版 report.html 生成成功", cp_full.stdout[-400:] + cp_full.stderr[-400:])
    if cp_full.returncode != 0:
        return
    full = open(full_path, encoding="utf-8").read()
    check('data-report-mode="internal"' in full
          and "privacy-banner privacy-internal" in full
          and "敏感信息提示" in full and "留存边界" in full
          and "SENSITIVE_NOTICE.txt" in full and "--redact" in full,
          "完整报告顶部含敏感信息提示与留存/脱敏说明")
    check(all(raw in full for raw in ("张三虚构", "13800138000", "ZD-123456",
                                      "虚构客户_示例花园_1-1-101", "示例花园1栋101室")),
          "完整报告按原样保留虚构原文与标识（内部使用）")
    check('<svg class="dwg"' in full and "<path" in full,
          "完整报告包含原始内联矢量图页")
    check("Example-Audit-Model test-v1" in full and "调用方声明" in full,
          "完整报告保留审核模型标签")

    # 记录对外输出前的工作目录原始记录
    protected = [dxf, facts_path, os.path.join(work, "facts_summary.json"),
                 rp, os.path.join(work, "pages_analysis.json"),
                 os.path.join(work, "img", "page1.svg"),
                 os.path.join(work, "img", "page1_night.svg"), full_path]
    hashes_before = {p: sha(p) for p in protected if os.path.isfile(p)}

    cp_red = run([PY, REPORT_PY, work, "--redact"])
    red_path = os.path.join(work, "report_redacted.html")
    check(cp_red.returncode == 0 and os.path.isfile(red_path),
          "report.py --redact 默认输出 report_redacted.html", cp_red.stdout[-500:] + cp_red.stderr[-500:])
    if cp_red.returncode != 0:
        return
    red = open(red_path, encoding="utf-8").read()
    check("正文残留自检通过" in cp_red.stdout,
          "对外脱敏版写出前通过残留自检", cp_red.stdout[-300:])
    check(not any(raw in red for raw in RAW_FICTIONAL),
          "对外版正文/标题/附件说明不残留任何虚构敏感原文",
          "hits=%r" % [raw for raw in RAW_FICTIONAL if raw in red])
    for mask in ("[客户信息已脱敏]", "[手机号已脱敏]", "[订单号已脱敏]",
                 "[地址已脱敏]", "[审批人已脱敏]", "[原文已脱敏]"):
        check(mask in red, "对外版包含脱敏占位 %s" % mask)
    check("需核对" in red and "问题明细与修改意见" in red,
          "脱敏后仍保留可用的审核问题描述与明细结构")

    check('data-report-mode="external_redacted"' in red
          and '<meta name="report-mode" content="external_redacted">' in red,
          "对外版带明确的 external_redacted 模式标识")
    check("privacy-banner privacy-redacted" in red and "对外脱敏版" in red
          and "无法可靠去除原文" in red and "1 页原始图页" in red
          and "1 项复核截图" in red,
          "对外版明确提示已省略原图页/附件及不可靠脱敏原因",
          red[red.find("privacy-redacted"):red.find("privacy-redacted") + 500])
    check(not re.search(r"<img\b", red, re.I) and "data:image/" not in red.lower()
          and "base64," not in red.lower() and "<path" not in red.lower(),
          "对外版无图片标签、base64 内嵌数据或原始矢量路径")
    red_body = re.sub(r"<style\b[^>]*>.*?</style>", "", red, flags=re.S | re.I)
    red_body = re.sub(r"<script\b[^>]*>.*?</script>", "", red_body, flags=re.S | re.I)
    check("page1.svg" not in red and "page1_night.svg" not in red
          and "page1_blue.svg" not in red and "dwg-mk" not in red_body
          and "vc-img" not in red_body and "img/marked" not in red,
          "对外版不含原图/标注图/附件引用")
    check("dwg dwg-schematic" in red and 'data-box-no="' in red,
          "对外版保留按问题位置生成的位置示意图")
    check("Example-Audit-Model test-v1" in red and "调用方声明" in red
          and 'data-review-status="models"' in red,
          "对外版保留可核实的审核模型标签与版本")
    check("（对外脱敏版）" in red and "report_redacted" not in red.split("privacy-redacted")[0],
          "对外版标题带脱敏版标识")

    # 位置示意坐标独立核对：marks.json bbox 中心 → 页框 → SVG 坐标
    marks = read_json(os.path.join(work, "marks.json"))
    page = read_json(os.path.join(work, "img", "pages.json"))["pages"][0]
    x0, y0, x1, y1 = [float(v) for v in page["bbox"]]
    mbox = [float(v) for v in marks["1"][0]["bbox"]]
    m_svg = re.search(r'<svg class="dwg dwg-schematic"[^>]*viewBox="0 0 1000 ([\d.]+)"', red)
    check(m_svg is not None, "对外版位置示意 SVG 可定位")
    if m_svg:
        H = float(m_svg.group(1))
        m_rect = re.search(
            r'<g class="loc-box"[^>]*data-box-no="1"[^>]*><rect x="([\d.]+)" y="([\d.]+)" '
            r'width="([\d.]+)" height="([\d.]+)"', red)
        check(m_rect is not None, "位置示意含问题框 1 矩形")
        if m_rect:
            rx, ry, rw, rh = [float(m_rect.group(i)) for i in range(1, 5)]
            exp_cx = ((mbox[0] + mbox[2]) / 2.0 - x0) / (x1 - x0) * 1000.0
            exp_cy = (y1 - (mbox[1] + mbox[3]) / 2.0) / (y1 - y0) * H
            got_cx, got_cy = rx + rw / 2.0, ry + rh / 2.0
            err = max(abs(got_cx - exp_cx), abs(got_cy - exp_cy))
            check(err <= 0.5,
                  "对外版问题框中心与 marks 模型坐标经页框换算一致（误差≤0.5）",
                  "err=%.3f got=(%.2f,%.2f) exp=(%.2f,%.2f)" % (err, got_cx, got_cy, exp_cx, exp_cy))

    # 原始记录未被改写/删除，完整版未被覆盖
    check(all(os.path.isfile(p) and sha(p) == h for p, h in hashes_before.items()),
          "对外脱敏构建未改写或删除任何原图/原始记录/完整版报告")
    check(any(t.get("t") == "张三虚构" for t in read_json(facts_path).get("texts") or []),
          "脱敏后工作目录 facts.json 仍保留原始事实供内部追溯")

    # 多文件形态的对外版同样不含任何图片/内联数据
    multi = os.path.join(work, "report_redacted_multi.html")
    cp_multi = run([PY, BUILD_HTML, work, rp, multi, "--redact"])
    check(cp_multi.returncode == 0 and os.path.isfile(multi),
          "build_html --redact 多文件输出成功", cp_multi.stdout[-300:] + cp_multi.stderr[-300:])
    if cp_multi.returncode == 0:
        msrc = open(multi, encoding="utf-8").read()
        check(not re.search(r"<img\b", msrc, re.I) and "data:image/" not in msrc.lower()
              and "Example-Audit-Model test-v1" in msrc and "dwg-schematic" in msrc,
              "多文件对外版无图片引用且保留模型标签/位置示意")

    # 旧版记录兼容：无 model/隐私字段的 report.json 与旧 facts 结构
    old = tmpdir("old")
    os.makedirs(os.path.join(old, "img"), exist_ok=True)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
           '<path d="M10 10 L90 90" stroke="#ffffff"/></svg>')
    for fn in ("page1.svg", "page1_night.svg", "page1_blue.svg"):
        with open(os.path.join(old, "img", fn), "w", encoding="utf-8") as fh:
            fh.write(svg)
    write_json(os.path.join(old, "pages_analysis.json"), [{
        "idx": 1, "title": "旧记录页", "img": "img/page1.svg",
        "variants": {"day": "img/page1.svg", "night": "img/page1_night.svg",
                     "blue": "img/page1_blue.svg"},
        "phones": ["13900139000"], "phones_allowed": [],
    }])
    write_json(os.path.join(old, "facts.json"), {
        "scope": {"frame_pages": 1},
        "texts": [{"t": "旧版虚构文字示例"}],
        "contact_hits": [{"value": "13900139000", "kind": "手机号", "raw": "13900139000"}],
        "title_block": [],
    })
    old_rep = {
        "meta": {"file": "旧版记录_虚构.dxf", "pages": 1, "format": "AC1024",
                 "date": "2025-01-01", "source": "旧版依据"},
        "score": 90, "verdict": "优秀", "action": "进拆单", "line": "旧版记录示例",
        "scores": [
            {"name": "A 图框与页面", "get": 25, "max": 25, "note": ""},
            {"name": "B 视图完整性", "get": 34, "max": 35, "note": ""},
            {"name": "C 图框信息栏", "get": 15, "max": 15, "note": ""},
            {"name": "D 标注规范", "get": 14, "max": 20, "note": ""},
            {"name": "E 输出与技术规范", "get": 2, "max": 5, "note": ""},
        ],
        "redlines": [], "issues": [{
            "sev": "提示", "clause": "E2", "where": "第1页",
            "problem": "旧版虚构文字示例 与 13900139000 需核对", "fix": "修改旧版虚构文字示例",
        }],
    }
    old_rp = write_json(os.path.join(old, "report.json"), old_rep)
    old_hash = sha(old_rp)
    old_full = os.path.join(old, "old_full.html")
    cp_old_full = run([PY, BUILD_HTML, old, old_rp, old_full, "--single"])
    check(cp_old_full.returncode == 0 and os.path.isfile(old_full),
          "旧版 report.json/facts 可生成内部完整版", cp_old_full.stderr[-300:])
    if cp_old_full.returncode == 0:
        of = open(old_full, encoding="utf-8").read()
        check("privacy-banner privacy-internal" in of and "未记录" in of
              and "旧版虚构文字示例" in of,
              "旧版完整版带敏感提示、保留未知模型「未记录」与旧内容")
    old_red = os.path.join(old, "old_red.html")
    cp_old_red = run([PY, BUILD_HTML, old, old_rp, old_red, "--single", "--redact"])
    check(cp_old_red.returncode == 0 and os.path.isfile(old_red),
          "旧版 report.json/facts 可生成对外脱敏版", cp_old_red.stdout[-300:] + cp_old_red.stderr[-300:])
    if cp_old_red.returncode == 0:
        orr = open(old_red, encoding="utf-8").read()
        check("旧版虚构文字示例" not in orr and "13900139000" not in orr
              and "旧版记录_虚构" not in orr,
              "旧版记录对外版不残留旧原文/号码/文件名")
        check('data-report-mode="external_redacted"' in orr and "未记录" in orr
              and "纯规则" not in orr.split("review-model")[1].split("</div>")[0],
              "旧版对外版保留未知模型「未记录」且不误标纯规则")
        check(not re.search(r"<img\b", orr, re.I) and "data:image/" not in orr.lower()
              and "dwg-schematic" in orr,
              "旧版对外版省略原图并保留位置示意区域")
    check(sha(old_rp) == old_hash and os.path.isfile(old_rp),
          "两种输出均未改写旧 report.json")


@case
def test_low_level_redaction_checks():
    r = report_privacy.SensitiveRedactor()
    r.add_term("虚构联系人李四", report_privacy.MASK_CUSTOMER)
    r.add_term("13912345678", report_privacy.MASK_PHONE)
    r.finalize()
    dirty = "<div>虚构联系人李四 13912345678 <img src='x'></div>"
    res = dict(report_privacy.verify_redacted_html(dirty, r, None))
    check(res.get("原始敏感词", 0) >= 1 and "手机号" in res
          and "图片标签" in res,
          "残留检查器可发现未脱敏词/手机号/图片标签", str(res))
    clean = "<div>%s %s</div>" % (report_privacy.MASK_CUSTOMER, report_privacy.MASK_PHONE)
    check(report_privacy.verify_redacted_html(clean, r, None) == [],
          "已替换且无图片的片段通过残留检查")


def main():
    failed = 0
    for ok, msg, detail in RESULTS:
        print(("  [PASS] " if ok else "  [FAIL] ") + msg
              + ((" :: " + str(detail)) if (not ok and detail) else ""))
        if not ok:
            failed += 1
    print("\n报告隐私与脱敏测试：%d/%d 通过" % (len(RESULTS) - failed, len(RESULTS)))
    for d in TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
