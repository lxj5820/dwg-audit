# -*- coding: utf-8 -*-
"""一键流水线：DWG/DXF → facts.json + 分页矢量图 + pages_analysis.json + cabinets.json。

用法:
    python run_all.py <图纸.dwg|.dxf> <工作目录> [--force 图框锚点] [--frames "x0,y0,x1,y1;..."] [--hw 产品库.json] [--overrides-dir <dir>] [--no-overrides] [--as-of YYYY-MM-DD] [--resume]

跑完后由调用方按 standards/redlines.md 判定红线，写 <工作目录>/report.json，
再运行 build_html.py 出报告。

--resume 断点续跑：某一步的产物已存在时跳过该步（适合大图调试）。
性能：voids / audit 在进程内复用同一份已加载的 doc，DXF 只解析一次；
      若加载或进程内调用失败，自动回退为原来的子进程模式。
"""
import sys
import os
import time
import subprocess

# 防止 Windows GBK/cp936 控制台打印 U+FFFD 等字符时抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

HERE = os.path.dirname(os.path.abspath(__file__))          # workflow/
ROOT = os.path.dirname(HERE)                                # skill 根
TOOLS = os.path.join(ROOT, "tools")
PY = sys.executable


def run(script, *args):
    cmd = [PY, os.path.join(TOOLS, script)] + [str(a) for a in args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out:
        print(out)
    if proc.returncode != 0:
        print(err[-2000:], file=sys.stderr)
        raise SystemExit("步骤失败：%s" % script)


def _first_dxf(outdir):
    made = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".dxf"))
    return os.path.join(outdir, made[0]) if made else None


def _backfill_names(facts_path, src_name, dxf_name):
    """报告标题用原始 DWG 名；同时同步写入 facts_summary.json。"""
    try:
        import json
        data = json.load(open(facts_path, encoding="utf-8"))
        data["file"] = src_name
        data["dxf"] = dxf_name
        json.dump(data, open(facts_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        sp = os.path.join(os.path.dirname(facts_path), "facts_summary.json")
        if os.path.isfile(sp):
            sm = json.load(open(sp, encoding="utf-8"))
            sm["file"] = src_name
            sm["dxf"] = dxf_name
            json.dump(sm, open(sp, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
    except Exception as ex:
        print("      文件名回填失败（不影响后续）:", ex)


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    src, outdir = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    extra = sys.argv[3:]
    # --hw/--overrides-dir/--no-overrides/--as-of 给 audit.py；--engine 给 dwg2dxf.py；--keep-ole/--resume 全局；其余给 render_pages.py
    render_args, hw, engine, keep_ole, resume = [], None, None, False, False
    overrides_dir, no_overrides, as_of = None, False, None
    i = 0
    while i < len(extra):
        if extra[i] == "--hw" and i + 1 < len(extra):
            hw = extra[i + 1]
            i += 2
        elif extra[i] == "--overrides-dir" and i + 1 < len(extra):
            overrides_dir = extra[i + 1]
            i += 2
        elif extra[i] == "--no-overrides":
            no_overrides = True
            i += 1
        elif extra[i] == "--as-of" and i + 1 < len(extra):
            as_of = extra[i + 1]
            i += 2
        elif extra[i] == "--engine" and i + 1 < len(extra):
            engine = extra[i + 1]
            i += 2
        elif extra[i] == "--keep-ole":
            keep_ole = True
            i += 1
        elif extra[i] == "--resume":
            resume = True
            i += 1
        else:
            render_args.append(extra[i])
            i += 1

    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    import check_env
    check_env.ensure_core_deps(skill_root=ROOT)

    os.makedirs(outdir, exist_ok=True)
    t_all = time.perf_counter()
    timings = []

    def done(name, t0):
        dt = time.perf_counter() - t0
        timings.append((name, dt))
        print("      （耗时 %.1fs）" % dt)

    # 1) 转 DXF（DXF 输入也要走：先抽 OLE 再剥离，否则大图进 ezdxf 会卡）
    t0 = time.perf_counter()
    if src.lower().endswith(".dxf"):
        dxf = os.path.join(outdir, "drawing.dxf")
        if resume and os.path.isfile(dxf):
            print("[1/6] 已是 DXF：复用 %s（--resume 跳过）" % dxf)
        else:
            print("[1/6] 已是 DXF：抽取 OLE 嵌入对象 + 剥离负载…")
            run("dwg2dxf.py", "--lighten-only", src, outdir,
                *(["--keep-ole"] if keep_ole else []))
            if not os.path.isfile(dxf):
                dxf = _first_dxf(outdir) or dxf
            print("      → %s" % dxf)
    else:
        want = os.path.splitext(os.path.basename(src))[0] + ".dxf"
        cand = os.path.join(outdir, want)
        if resume and os.path.isfile(cand):
            dxf = cand
            print("[1/6] DWG → DXF：复用 %s（--resume 跳过）" % dxf)
        else:
            print("[1/6] DWG → DXF 转换中…")
            run("dwg2dxf.py", src, outdir,
                *(["--engine", engine] if engine else []),
                *(["--keep-ole"] if keep_ole else []))
            if not os.path.isfile(cand):
                found = _first_dxf(outdir)
                if not found:
                    raise SystemExit("转换后未找到 DXF")
                cand = found
            dxf = cand
            print("      → %s" % dxf)
    done("转 DXF", t0)

    # 2) 分页出图（先做，后面靠它把文字归属到具体页）
    imgdir = os.path.join(outdir, "img")
    pages_json = os.path.join(imgdir, "pages.json")
    t0 = time.perf_counter()
    if resume and os.path.isfile(pages_json):
        print("[2/6] 识别图框并生成矢量分页图：已有 pages.json（--resume 跳过）")
    else:
        print("[2/6] 识别图框并生成矢量分页图…")
        run("render_pages.py", dxf, imgdir, *render_args)
    done("分页出图", t0)

    # 3/4) 一次性加载 doc，voids 与 audit 进程内复用；失败回退子进程
    voids_json = os.path.join(outdir, "voids.json")
    facts = os.path.join(outdir, "facts.json")
    summary = os.path.join(outdir, "facts_summary.json")

    need_voids = not (resume and os.path.isfile(voids_json))
    need_audit = not (resume and os.path.isfile(facts) and os.path.isfile(summary))

    doc = None
    if need_voids or need_audit:
        try:
            import ezdxf
            t_load = time.perf_counter()
            doc = ezdxf.readfile(dxf)
            print("      DXF 已加载（%.1fs），voids/audit 复用同一份 doc"
                  % (time.perf_counter() - t_load))
        except Exception as ex:
            print("      DXF 预加载失败，回退子进程模式：%s" % ex)

    t0 = time.perf_counter()
    if not need_voids:
        print("[3/6] 检测打叉作废区域：已有 voids.json（--resume 跳过）")
    else:
        print("[3/6] 检测打叉作废区域…")
        if doc is not None:
            try:
                sys.path.insert(0, TOOLS)
                import voids
                voids.run(doc, dxf, outdir)
            except Exception as ex:
                print("      进程内检测失败，回退子进程：%s" % ex)
                run("voids.py", dxf, outdir)
        else:
            run("voids.py", dxf, outdir)
    done("叉号检测", t0)

    # 4) 要素抽取（读 pages.json，按页配对信息栏；五金按产品库核对名称）
    t0 = time.perf_counter()
    if not need_audit:
        print("[4/6] 抽取图纸要素：已有 facts.json / facts_summary.json（--resume 跳过）")
    else:
        print("[4/6] 抽取图纸要素…")
        ok = False
        if doc is not None:
            try:
                sys.path.insert(0, TOOLS)
                import audit
                audit.analyze(doc, dxf, facts, pages_json=pages_json, hw_arg=hw,
                              file_label=os.path.basename(src),
                              dxf_label=os.path.basename(dxf),
                              overrides_dir=overrides_dir,
                              no_overrides=no_overrides,
                              as_of=as_of)
                ok = True
            except Exception as ex:
                print("      进程内抽取失败，回退子进程：%s" % ex)
        if not ok:
            audit_cli_args = [dxf, facts, pages_json, "--file-label", os.path.basename(src)]
            if hw:
                audit_cli_args += ["--hw", hw]
            if overrides_dir:
                audit_cli_args += ["--overrides-dir", overrides_dir]
            if no_overrides:
                audit_cli_args.append("--no-overrides")
            if as_of:
                audit_cli_args += ["--as-of", as_of]
            run("audit.py", *audit_cli_args)
    done("要素抽取", t0)

    _backfill_names(facts, os.path.basename(src), os.path.basename(dxf))

    # 5) 分页内容分析
    t0 = time.perf_counter()
    if resume and os.path.isfile(os.path.join(outdir, "pages_analysis.json")) \
            and os.path.isfile(os.path.join(outdir, "cabinets.json")):
        print("[5/6] 汇总分页内容：已有 pages_analysis.json / cabinets.json（--resume 跳过）")
    else:
        print("[5/6] 汇总分页内容…")
        run("page_analysis.py", facts, outdir, "img")
    done("分页内容分析", t0)

    # 6) OLE 嵌入对象位置（在标注之前：标注图从 pageN.svg 复制）
    t0 = time.perf_counter()
    if resume and os.path.isfile(os.path.join(outdir, "ole_pages.json")):
        print("[6/6] 计算 OLE 嵌入对象位置：已有 ole_pages.json（--resume 跳过）")
    else:
        print("[6/6] 计算 OLE 嵌入对象位置…")
        run("ole_overlay.py", outdir)
    done("OLE 定位", t0)

    total = time.perf_counter() - t_all
    print("\n各步耗时：")
    for name, dt in timings:
        print("  %-12s %5.1fs" % (name, dt))
    print("  合计         %5.1fs" % total)

    print("\n完成。下一步：")
    print("  1) 优先读 %s 判定红线（完整原始文字见 facts.json）" % summary)
    print("     对照 standards/redlines.md 与 cabinets.json")
    print("     （视图完整性按 cabinets.json 的柜级结论判，不按页判）")
    print("  2) 按 output/report-schema.md 写 %s" % os.path.join(outdir, "report.json"))
    print("  3) python tools/build_html.py \"%s\" \"%s\" \"%s\" --single"
          % (outdir, os.path.join(outdir, "report.json"),
             os.path.join(outdir, "report.html")))


if __name__ == "__main__":
    main()
