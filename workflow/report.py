# -*- coding: utf-8 -*-
"""判定完成后，一条命令出报告：校验 report.json → 自动标注 → 画框 → 生成 HTML。

用法:
    python workflow/report.py <工作目录> [--out <输出.html>] [--no-single] [--with-void] [--skip-validate]

做四件事：
    1. validate_report.py 校验 report.json 是否符合铁律、红线编号与分数口径
    2. auto_marks.py      从 report.json 的 issues 反推图面位置，写 marks.json
    3. markup_issues.py   按 marks.json 在分页 SVG 上画框，写 img/marked/
    4. build_html.py      出报告（默认单文件）

前置：<工作目录> 里要有 facts.json、pages_analysis.json、img/pages.json、report.json
（前三样由 run_all.py 产出，report.json 由判定环节写出）。
"""
import os
import sys
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
PY = sys.executable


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
    single = "--no-single" not in args
    with_void = "--with-void" in args
    skip_validate = "--skip-validate" in args
    out_html = None
    for flag in ("--no-single", "--with-void", "--skip-validate"):
        if flag in args:
            args.remove(flag)
    if "--out" in args:
        i = args.index("--out")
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

    if not skip_validate:
        print("[1/4] 校验 report.json（铁律、红线与分数一致性）…")
        run("validate_report.py", outdir, report_json)
    else:
        print("[1/4] 跳过 report.json 校验（--skip-validate）")

    print("[2/4] 自动标注：从 issues 反推图面位置…")
    run("auto_marks.py", outdir, *(["--with-void"] if with_void else []))

    print("[3/4] 画框：在分页 SVG 上标注…")
    run("markup_issues.py", outdir)

    print("[4/4] 出报告…")
    if not out_html:
        out_html = os.path.join(outdir, "report.html")
    run("build_html.py", outdir, report_json, out_html, *(["--single"] if single else []))

    print("\n完成：%s" % out_html)


if __name__ == "__main__":
    main()
