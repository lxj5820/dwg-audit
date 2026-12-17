# -*- coding: utf-8 -*-
"""判定完成后，一条命令出报告：校验 report.json → 自动标注 → 画框 → 生成 HTML。

用法:
    python workflow/report.py <工作目录> [--out <输出.html>] [--no-single] [--with-void] [--skip-validate] [--redact]
                              [--review-model 名称 [--review-version 版本]] [--review-result 外部结果.json]
                              [--review-provenance 来源.json] [--review-rule-only] [--allow-stale-report]

默认输出内部完整版 report.html（含原图页/附件与敏感信息提示）。
--redact 明确生成对外脱敏版（缺省输出 report_redacted.html，不覆盖完整版）：
    省略原图页、标注图、OLE 位图与复核截图，正文替换已知敏感值/号码/单号/人员姓名，
    保留审核模型标签与由坐标生成的空白问题位置示意；写出前做残留自检。

审核模型参数会写入 <工作目录>/review_provenance.json，并传到报告顶部「审核模型」标签；
不传时沿用已有来源记录或 report.json.meta 的声明，都没有则报告显示「未记录」。
若 report.json 与上次出报告时内容相同、但审核模型记录变了，默认拒绝出报告，避免把旧判定标成新模型；
确认结论仍适用时才加 --allow-stale-report。

做四件事：
    1. validate_report.py 校验 report.json 是否符合铁律、红线编号与分数口径
    2. auto_marks.py      从 report.json 的 issues 反推图面位置，写 marks.json
    3. markup_issues.py   按 marks.json 在分页 SVG 上画框，写 img/marked/
    4. build_html.py      出报告（默认单文件）

前置：<工作目录> 里要有 facts.json、pages_analysis.json、img/pages.json、report.json
（前三样由 run_all.py 产出，report.json 由判定环节写出）。
"""
import json
import os
import sys
import subprocess

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
PY = sys.executable
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import review_meta  # noqa: E402
import report_privacy  # noqa: E402


def run(script, *args):
    cmd = [PY, os.path.join(TOOLS, script)] + [str(a) for a in args]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    out = (proc.stdout or "").strip()
    if out:
        print(out)
    if proc.returncode != 0:
        print((proc.stderr or "")[-1500:], file=sys.stderr)
        raise SystemExit("步骤失败：%s" % script)


def main():
    args = list(sys.argv[1:])
    try:
        args, review_spec = review_meta.consume_cli_args(args)
    except review_meta.ReviewMetaError as ex:
        print("参数错误：%s" % ex, file=sys.stderr)
        raise SystemExit(2)
    single = "--no-single" not in args
    with_void = "--with-void" in args
    skip_validate = "--skip-validate" in args
    allow_stale = "--allow-stale-report" in args
    redact = "--redact" in args
    out_html = None
    for flag in ("--no-single", "--with-void", "--skip-validate", "--allow-stale-report", "--redact"):
        if flag in args:
            args.remove(flag)
    if "--out" in args:
        i = args.index("--out")
        if i + 1 >= len(args):
            raise SystemExit("--out 缺少输出路径")
        out_html = args[i + 1]
        del args[i:i + 2]
    if not args:
        raise SystemExit(__doc__)
    outdir = os.path.abspath(args[0])

    report_json = os.path.join(outdir, "report.json")
    if not os.path.isfile(report_json):
        raise SystemExit("缺 %s —— 先按 standards/ 判定并写出 report.json" % report_json)
    for need in ("facts.json", "pages_analysis.json", os.path.join("img", "pages.json")):
        if not os.path.isfile(os.path.join(outdir, need)):
            raise SystemExit("缺 %s —— 先跑 workflow/run_all.py" % need)
    report_privacy.write_workdir_notice(outdir)

    # 先确定审核模型来源并做换模型/换图过期检查；被拒绝时不写入来源、不污染旧记录
    try:
        with open(report_json, encoding="utf-8") as fh:
            report_data = json.load(fh)
        source_info = review_meta.workdir_source_info(outdir, report_data)
        if review_spec is not None:
            prov = review_meta.build_provenance_from_spec(
                review_spec, workdir=outdir, root=ROOT, source_info=source_info)
            review_meta.check_stale_report(outdir, report_json, prov,
                                           allow_stale=allow_stale,
                                           source_info=source_info)
            review_meta.write_provenance(outdir, prov)
            print("[审核模型] 已记录：%s" % review_meta.describe_prov_plain(prov))
        else:
            prov, _warns = review_meta.resolve_provenance(
                outdir, report_data, root=ROOT, source_info=source_info)
            for _w in _warns:
                print("[审核模型] %s" % _w)
            review_meta.check_stale_report(outdir, report_json, prov,
                                           allow_stale=allow_stale,
                                           source_info=source_info)
    except review_meta.ReviewMetaError as ex:
        print("报告未生成：%s" % ex, file=sys.stderr)
        raise SystemExit(2)
    except json.JSONDecodeError as ex:
        print("report.json 不是合法 JSON：%s" % ex, file=sys.stderr)
        raise SystemExit(2)

    if not skip_validate:
        print("[1/4] 校验 report.json（铁律、红线与分数一致性）…")
        run("validate_report.py", outdir, report_json)
    else:
        print("[1/4] 跳过 report.json 校验（--skip-validate）")

    print("[2/4] 自动标注：从 issues 反推图面位置…")
    run("auto_marks.py", outdir, *(["--with-void"] if with_void else []))

    if redact:
        print("[3/4] 对外脱敏版：跳过整图标注渲染（不写入含原图的 marked 图；仅用坐标生成位置示意）…")
    else:
        print("[3/4] 画框：在分页 SVG 上标注…")
        run("markup_issues.py", outdir)

    print("[4/4] 出报告…")
    if not out_html:
        out_html = os.path.join(outdir, "report_redacted.html" if redact else "report.html")
    run("build_html.py", outdir, report_json, out_html,
        *(["--single"] if single else []),
        *(["--redact"] if redact else []),
        *(["--allow-stale-report"] if allow_stale else []))

    print("\n完成：%s" % out_html)


if __name__ == "__main__":
    main()
