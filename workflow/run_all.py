# -*- coding: utf-8 -*-
"""一键流水线：DWG/DXF → facts.json + 分页矢量图 + pages_analysis.json + cabinets.json。

用法:
    python run_all.py <图纸.dwg|.dxf> <工作目录> [--force 图框锚点] [--frames "x0,y0,x1,y1;..."] [--hw 产品库.json] [--overrides-dir <dir>] [--no-overrides] [--as-of YYYY-MM-DD] [--resume]
                     [--review-model 名称 [--review-version 版本]] [--review-result 外部结果.json] [--review-provenance 来源.json] [--review-rule-only]

跑完后由调用方按 standards/redlines.md 判定红线，写 <工作目录>/report.json，
再运行 workflow/report.py 或 build_html.py 出报告。

--review-model / --review-result / --review-provenance / --review-rule-only：
    记录本次审核模型来源到 <工作目录>/review_provenance.json，供报告顶部「审核模型」标签读取；
    不传任何模型参数时保留已有来源记录；没有记录时报告如实显示「未记录」。

--resume 断点续跑：只有在 <工作目录>/run_manifest.json 中记录的
    输入哈希、有效参数、相关上游产物哈希与工具/技能版本全部一致时，才跳过该步；
    旧工作目录没有清单或指纹变化时重跑受影响步骤，不再仅按文件存在判断。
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

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import review_meta                                          # noqa: E402
import run_manifest                                         # noqa: E402
import report_privacy                                       # noqa: E402
import text_fonts                                           # noqa: E402

CODE_CONVERT = ["tools/dwg2dxf.py"]
CODE_RENDER = ["tools/render_pages.py", "tools/paginate.py", "tools/themes.py",
               "tools/text_metrics.py", "tools/text_fonts.py"]
CODE_VOIDS = ["tools/voids.py", "tools/paginate.py"]
CODE_AUDIT = ["tools/audit.py", "tools/overrides.py", "tools/paginate.py",
              "tools/text_metrics.py", "tools/text_fonts.py"]
CODE_PAGE_ANALYSIS = ["tools/page_analysis.py"]
CODE_OLE = ["tools/ole_overlay.py", "tools/ole.py"]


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
    try:
        extra, review_spec = review_meta.consume_cli_args(extra)
    except review_meta.ReviewMetaError as ex:
        print("参数错误：%s" % ex, file=sys.stderr)
        raise SystemExit(2)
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

    import check_env
    check_env.ensure_core_deps(skill_root=ROOT)

    os.makedirs(outdir, exist_ok=True)
    t_all = time.perf_counter()
    timings = []

    def done(name, t0):
        dt = time.perf_counter() - t0
        timings.append((name, dt))
        print("      （耗时 %.1fs）" % dt)

    # ---- 运行清单与审核模型来源 ----
    prev_manifest = run_manifest.load_manifest(outdir)
    prev_steps = prev_manifest.get("steps", {}) if prev_manifest else {}
    if resume and prev_manifest is None:
        print("[resume] 未找到可校验的运行清单 run_manifest.json（旧工作目录或已损坏），"
              "本次不复用任何旧产物，全部重跑。")

    # 图纸原目录可能随图带 .shx 字体：作为字体搜索目录之一（仅当前进程及其子进程）
    try:
        _src_dir = os.path.dirname(os.path.abspath(src))
        _old_fd = os.environ.get("DWG_AUDIT_FONT_DIRS", "")
        if _src_dir and _src_dir not in [os.path.abspath(p) for p in _old_fd.replace(";", os.pathsep).split(os.pathsep) if p.strip()]:
            os.environ["DWG_AUDIT_FONT_DIRS"] = (_src_dir + os.pathsep + _old_fd) if _old_fd else _src_dir
    except Exception:
        pass
    source_sha256 = run_manifest.sha256_file(src)
    source_info = {"name": os.path.basename(src), "sha256": source_sha256}
    try:
        if review_spec is not None:
            prov = review_meta.build_provenance_from_spec(
                review_spec, workdir=outdir, root=ROOT, source_info=source_info)
            review_meta.write_provenance(outdir, prov)
            print("[审核模型] 已记录：%s" % review_meta.describe_prov_plain(prov))
        else:
            existing = None
            try:
                existing = review_meta.read_workdir_provenance(outdir)
            except review_meta.ReviewMetaError as ex:
                print("[审核模型] 已有 review_provenance.json 无效，按未记录处理：%s" % ex)
            prov = None
            if existing is not None:
                same_source = review_meta.provenance_matches_source(existing, source_info)
                if existing.get("mode") != "unrecorded" and same_source:
                    prov = existing
                else:
                    if existing.get("mode") != "unrecorded":
                        print("[审核模型] 检测到图纸已更换或旧模型记录未绑定当前图纸，"
                              "旧记录不再沿用；本次按未记录处理。")
                    if not same_source or existing.get("mode") != "unrecorded":
                        review_meta.write_provenance(
                            outdir,
                            review_meta.make_unrecorded_provenance(
                                source_info=source_info, root=ROOT))
    except review_meta.ReviewMetaError as ex:
        print("参数错误：%s" % ex, file=sys.stderr)
        raise SystemExit(2)
    review_fp = review_meta.fingerprint_provenance(prov)
    prev_review = prev_manifest.get("review") if isinstance(prev_manifest, dict) else None
    old_review_fp = prev_review.get("fingerprint") if isinstance(prev_review, dict) else None
    review_changed = bool(prev_manifest is not None and old_review_fp is not None
                          and old_review_fp != review_fp)
    if review_changed:
        print("[审核模型] 记录已变化：%s → %s。事实产物指纹未变时仍会复用，"
              "但旧 report.json / report.html 不得直接沿用，请让当前审核模型重新判定并重建报告。"
              % (prev_review.get("text") or "未记录", review_meta.describe_prov_plain(prov)))

    def reuse(name, inputs, params, code_files, extra_check=None):
        if not resume or prev_manifest is None:
            return False
        probe = run_manifest.build_step(ROOT, outdir, inputs, params, code_files, [])
        ok, why = run_manifest.can_reuse(prev_steps, name, probe, outdir, extra_check=extra_check)
        if not ok:
            print("      --resume 不复用 %s：%s" % (name, why))
        return ok

    # 1) 转 DXF（DXF 输入也要走：先抽 OLE 再剥离，否则大图进 ezdxf 会卡）
    t0 = time.perf_counter()
    is_dxf = src.lower().endswith(".dxf")
    if is_dxf:
        dxf_cand = os.path.join(outdir, "drawing.dxf")
    else:
        dxf_cand = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ".dxf")
    convert_inputs = {"source_sha256": source_sha256}
    convert_params = {
        "input_kind": "dxf" if is_dxf else "dwg",
        "source_name": os.path.basename(src),
        "engine": None if is_dxf else (engine or "auto"),
        "keep_ole": bool(keep_ole),
    }
    if reuse("convert", convert_inputs, convert_params, CODE_CONVERT):
        prev_outs = list((prev_steps.get("convert") or {}).get("outputs", {}).keys())
        dxf = os.path.join(outdir, prev_outs[0].replace("/", os.sep)) if prev_outs else dxf_cand
        if is_dxf:
            print("[1/6] 已是 DXF：复用 %s（--resume 校验一致）" % dxf)
        else:
            print("[1/6] DWG → DXF：复用 %s（--resume 校验一致）" % dxf)
    else:
        if is_dxf:
            print("[1/6] 已是 DXF：抽取 OLE 嵌入对象 + 剥离负载…")
            run("dwg2dxf.py", "--lighten-only", src, outdir,
                *(["--keep-ole"] if keep_ole else []))
            dxf = dxf_cand
            if not os.path.isfile(dxf):
                dxf = _first_dxf(outdir) or dxf
            print("      → %s" % dxf)
        else:
            print("[1/6] DWG → DXF 转换中…")
            run("dwg2dxf.py", src, outdir,
                *(["--engine", engine] if engine else []),
                *(["--keep-ole"] if keep_ole else []))
            dxf = dxf_cand
            if not os.path.isfile(dxf):
                found = _first_dxf(outdir)
                if not found:
                    raise SystemExit("转换后未找到 DXF")
                dxf = found
            print("      → %s" % dxf)
    dxf = os.path.abspath(dxf)
    dxf_hash = run_manifest.sha256_file(dxf)
    done("转 DXF", t0)

    # 2) 分页出图（先做，后面靠它把文字归属到具体页）
    imgdir = os.path.join(outdir, "img")
    pages_json = os.path.join(imgdir, "pages.json")
    t0 = time.perf_counter()
    render_inputs = {"dxf_sha256": dxf_hash}
    render_params = {"render_args": list(render_args),
                     "font_dirs": list(text_fonts.font_dirs_signature())}
    if reuse("render_pages", render_inputs, render_params, CODE_RENDER,
             extra_check=lambda: run_manifest.render_assets_present(outdir)):
        print("[2/6] 识别图框并生成矢量分页图：复用已有 pages.json 与页面图（--resume 校验一致）")
    else:
        print("[2/6] 识别图框并生成矢量分页图…")
        run("render_pages.py", dxf, imgdir, *render_args)
    pages_hash = run_manifest.sha256_file(pages_json) if os.path.isfile(pages_json) else None
    done("分页出图", t0)

    # 3/4) 一次性加载 doc，voids 与 audit 进程内复用；失败回退子进程
    voids_json = os.path.join(outdir, "voids.json")
    facts = os.path.join(outdir, "facts.json")
    summary = os.path.join(outdir, "facts_summary.json")

    voids_inputs = {"dxf_sha256": dxf_hash}
    voids_params = {}
    reuse_voids = reuse("voids", voids_inputs, voids_params, CODE_VOIDS)

    hw_eff = os.path.abspath(hw) if hw else os.path.join(ROOT, "standards", "hardware-library.json")
    overrides_eff = os.path.abspath(overrides_dir) if overrides_dir else os.path.join(ROOT, "standards", "overrides")
    audit_inputs = {
        "dxf_sha256": dxf_hash,
        "pages_json_sha256": pages_hash,
        "hw_sha256": run_manifest.hash_path(hw_eff),
        "overrides_sha256": None if no_overrides else run_manifest.hash_path(overrides_eff),
    }
    audit_params = {
        "font_dirs": list(text_fonts.font_dirs_signature()),
        "no_overrides": bool(no_overrides),
        "as_of": as_of or "",
        "file_label": os.path.basename(src),
        "dxf_label": os.path.basename(dxf),
        "hw_source": "custom" if hw else "default",
        "hw_name": os.path.basename(hw_eff),
        "overrides_source": "none" if no_overrides else ("custom" if overrides_dir else "default"),
    }
    reuse_audit = reuse("audit", audit_inputs, audit_params, CODE_AUDIT)

    need_voids = not reuse_voids
    need_audit = not reuse_audit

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
    if reuse_voids:
        print("[3/6] 检测打叉作废区域：复用已有 voids.json（--resume 校验一致）")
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
    if reuse_audit:
        print("[4/6] 抽取图纸要素：复用已有 facts.json / facts_summary.json（--resume 校验一致）")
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
    ole_manifest = os.path.join(outdir, "ole", "manifest.json")
    page_analysis_inputs = {
        "facts_sha256": run_manifest.hash_if_exists(facts),
        "facts_summary_sha256": run_manifest.hash_if_exists(summary),
        "pages_json_sha256": run_manifest.hash_if_exists(pages_json),
        "voids_sha256": run_manifest.hash_if_exists(voids_json),
        "ole_manifest_sha256": run_manifest.hash_if_exists(ole_manifest),
    }
    page_analysis_outputs = ["pages_analysis.json", "cabinets.json",
                             "view-integrity.json", "view-integrity.md"]
    if reuse("page_analysis", page_analysis_inputs, {}, CODE_PAGE_ANALYSIS):
        print("[5/6] 汇总分页内容：复用已有 pages_analysis.json / cabinets.json / view-integrity.*（--resume 校验一致）")
    else:
        print("[5/6] 汇总分页内容…")
        run("page_analysis.py", facts, outdir, "img")
    done("分页内容分析", t0)

    # 6) OLE 嵌入对象位置（在标注之前：标注图从 pageN.svg 复制）
    t0 = time.perf_counter()
    ole_inputs = {
        "dxf_sha256": dxf_hash,
        "pages_json_sha256": run_manifest.hash_if_exists(pages_json),
        "ole_manifest_sha256": run_manifest.hash_if_exists(ole_manifest),
    }
    if reuse("ole_overlay", ole_inputs, {}, CODE_OLE):
        print("[6/6] 计算 OLE 嵌入对象位置：复用已有 ole 定位结果（--resume 校验一致）")
    else:
        print("[6/6] 计算 OLE 嵌入对象位置…")
        run("ole_overlay.py", outdir)
    done("OLE 定位", t0)

    # 含原文的工作目录写入敏感信息提示（仅新增/更新提示文件，不删除或改写原始记录）
    report_privacy.write_workdir_notice(outdir)

    # ---- 落盘运行清单：按最终状态记录输入/参数/版本/输出哈希 ----
    page_analysis_inputs_final = {
        "facts_sha256": run_manifest.hash_if_exists(facts),
        "facts_summary_sha256": run_manifest.hash_if_exists(summary),
        "pages_json_sha256": run_manifest.hash_if_exists(pages_json),
        "voids_sha256": run_manifest.hash_if_exists(voids_json),
        "ole_manifest_sha256": run_manifest.hash_if_exists(ole_manifest),
    }
    steps = {
        "convert": run_manifest.build_step(
            ROOT, outdir, convert_inputs, convert_params, CODE_CONVERT,
            [os.path.relpath(dxf, outdir)]),
        "render_pages": run_manifest.build_step(
            ROOT, outdir, render_inputs, render_params, CODE_RENDER,
            ["img/pages.json"]),
        "voids": run_manifest.build_step(
            ROOT, outdir, voids_inputs, voids_params, CODE_VOIDS, ["voids.json"]),
        "audit": run_manifest.build_step(
            ROOT, outdir, audit_inputs, audit_params, CODE_AUDIT,
            ["facts.json", "facts_summary.json"]),
        "page_analysis": run_manifest.build_step(
            ROOT, outdir, page_analysis_inputs_final, {}, CODE_PAGE_ANALYSIS,
            page_analysis_outputs),
        "ole_overlay": run_manifest.build_step(
            ROOT, outdir, ole_inputs, {}, CODE_OLE, ["ole_pages.json"]),
    }
    manifest = {
        "schema": run_manifest.SCHEMA,
        "skill_version": review_meta.skill_version(ROOT),
        "source": {"name": os.path.basename(src), "sha256": convert_inputs["source_sha256"]},
        "review": {
            "fingerprint": review_fp,
            "mode": "rule_only" if prov and prov.get("mode") == "rule_only" else (
                "model_review" if prov else "unrecorded"),
            "models": [
                {"name": m.get("name", ""), "version": m.get("version", ""),
                 "origin": m.get("origin", "")}
                for m in ((prov or {}).get("models") or [])
            ],
            "text": review_meta.describe_prov_plain(prov),
            "changed_since_last_run": review_changed,
        },
        "steps": steps,
    }
    run_manifest.save_manifest(outdir, manifest)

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
    print("     并在 report.json.meta.review_models 声明审核模型（或运行 workflow/report.py 时传 --review-model）")
    print("  3) python workflow/report.py \"%s\" --review-model \"<审核模型名>\"" % outdir)


if __name__ == "__main__":
    main()
