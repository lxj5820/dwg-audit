# -*- coding: utf-8 -*-
"""大图资源开销基准（离线、可复现）：生成样例 → 分阶段测峰值内存/耗时 → 记录输出哈希。

用法:
    # 1) 生成两个可复现样例（确定性种子，字节级可复现）
    python tests/bench_memory.py --gen <样例目录>

    # 2) 单阶段测量（本进程峰值驻留内存，Windows 用 GetProcessMemoryInfo）
    python tests/bench_memory.py --stage ole|lighten|normalize|render --sample <样例目录>

    # 3) 一键基准：每阶段独立子进程，汇总写 JSON（渲染阶段监控进程树并发内存）
    python tests/bench_memory.py --run-all --sample <样例目录> --out <结果.json>
        [--skip ole,lighten]   # 只跑部分阶段

阶段说明:
    ole        ole.extract 抽取嵌入对象（整文件读入 + 全部行拆分的老路径）
    lighten    dwg2dxf._lighten（抽 OLE + 剥离 OLE 负载）
    normalize  dwg2dxf._normalize_unicode（ACIS 剥离 + 编码规范化）
    render     render_pages 渲染分页 SVG（子进程 + 进程池，监控整棵树的并发内存）

设计:
    - 样例确定性生成，before/after 用同一批样例文件，输出哈希必须一致才算优化无副作用。
    - 不联网、不碰真实图纸；输出全部落在 --sample 目录下。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")

SEED = 20261217
OLE_FRAMES = 60            # ole 样例的 OLE2FRAME 数量
OLE_PAYLOAD = 300 * 1024   # 每个 OLE 载荷字节数（hex 后写入约 600KB 文本）
RENDER_LINES = 120000      # render 样例的几何实体数（目标 ~15MB DXF）
ANCHOR_TXT = "分页锚点-基准文字"


# ── Windows 峰值内存 ────────────────────────────────────────
def _win_api():
    """取带正确原型的 kernel32/psapi（64 位下句柄不设 argtypes 会被截成 32 位）。"""
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi = ctypes.windll.psapi
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    return ctypes, wintypes, PMC, k32, psapi


def peak_working_set_mb():
    """当前进程的历史峰值驻留内存（MB）。失败返回 None。"""
    try:
        ctypes, _w, PMC, k32, psapi = _win_api()
        buf = PMC()
        buf.cb = ctypes.sizeof(PMC)
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(buf), buf.cb):
            return round(buf.PeakWorkingSetSize / 1048576.0, 1)
    except Exception:
        return None
    return None


def _proc_ws_mb(pid):
    """单进程当前驻留内存（MB），失败返回 0。"""
    try:
        ctypes, _w, PMC, k32, psapi = _win_api()
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_VM_READ = 0x0010
        h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not h:
            return 0.0
        try:
            buf = PMC()
            buf.cb = ctypes.sizeof(PMC)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(buf), buf.cb):
                return buf.WorkingSetSize / 1048576.0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return 0.0
    return 0.0


def _descendant_pids(root_pid):
    """root_pid 及其全部后代进程号（Toolhelp32 快照）。"""
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x2

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_char * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
        k32.Process32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == -1:
            return {root_pid}
        parents = {}
        try:
            pe = PROCESSENTRY32()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
            if k32.Process32First(snap, ctypes.byref(pe)):
                while True:
                    parents[pe.th32ProcessID] = pe.th32ParentProcessID
                    if not k32.Process32Next(snap, ctypes.byref(pe)):
                        break
        finally:
            k32.CloseHandle(snap)
        kids = {}
        for pid, ppid in parents.items():
            kids.setdefault(ppid, []).append(pid)
        out, stack = set(), [root_pid]
        while stack:
            p = stack.pop()
            if p in out:
                continue
            out.add(p)
            stack.extend(kids.get(p, []))
        return out
    except Exception:
        return {root_pid}


def _hash_tree(root):
    """目录内全部文件的聚合 sha256（路径+内容），用于前后输出一致性比对。"""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            h.update(rel.encode("utf-8"))
            with open(full, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
    return h.hexdigest()


# ── 样例生成 ────────────────────────────────────────────────
def gen_ole_sample(path, seed=SEED):
    """~40MB 的 OLE 重载样例：真实组码结构 + 60 个 OLE2FRAME（300KB hex 载荷）。"""
    rnd = random.Random(seed)
    eol = b"\r\n" if path.endswith(".crlf.dxf") else b"\n"
    parts = []
    add = parts.append
    add(b"0"); add(b"SECTION"); add(b"2"); add(b"HEADER")
    add(b"9"); add(b"$ACADVER"); add(b"1"); add(b"AC1027")
    add(b"0"); add(b"ENDSEC")
    add(b"0"); add(b"SECTION"); add(b"2"); add(b"ENTITIES")
    # 普通几何/文字填充
    for i in range(3000):
        add(b"0"); add(b"TEXT")
        add(b"8"); add(b"0")
        add(b"10"); add(("%d" % (i * 10)).encode())
        add(b"20"); add(b"100")
        add(b"40"); add(b"250")
        add(b"1")
        add(("填充文字%04d" % i).encode("gbk"))
        add(b"0"); add(b"LINE")
        add(b"8"); add(b"0")
        add(b"10"); add(("%d" % i).encode()); add(b"20"); add(b"0")
        add(b"11"); add(("%d" % (i + 1)).encode()); add(b"21"); add(b"100")
    # OLE2FRAME：组码结构与真实样本一致（10/20/11/21 角点、90 载荷长、310 hex 分块）
    for f in range(OLE_FRAMES):
        payload = bytes(rnd.randrange(256) for _ in range(16))          # ACAD 包装头
        payload += bytes.fromhex("D0CF11E0A1B11AE1")                    # CFB 魔数
        payload += bytes(rnd.randrange(256) for _ in range(OLE_PAYLOAD - len(payload)))
        hexstr = payload.hex().encode("ascii")
        add(b"0"); add(b"OLE2FRAME")
        add(b"8"); add(b"OLE")
        add(b"10"); add(b"1000"); add(b"20"); add(b"2000")
        add(b"11"); add(b"3000"); add(b"21"); add(b"4000")
        add(b"90"); add(("%d" % len(payload)).encode())
        for i in range(0, len(hexstr), 128):
            add(b"310"); add(hexstr[i:i + 128])
    add(b"0"); add(b"ENDSEC")
    add(b"0"); add(b"EOF")
    data = eol.join(parts) + eol
    with open(path, "wb") as fh:
        fh.write(data)
    return os.path.getsize(path)


def gen_render_sample(path, seed=SEED + 1):
    """~15MB 的多页几何样例：4 个图框页 + 12 万条 LINE，供渲染并发基准。"""
    sys.path.insert(0, TOOLS)
    import ezdxf

    doc = ezdxf.new("R2010")
    # 固定时间类头变量，保证重复生成字节一致
    for var in ("$TDCREATE", "$TDUPDATE", "$TDINDWG", "$TDUSRTIMER"):
        try:
            doc.header[var] = 2460000.0
        except Exception:
            pass
    blk = doc.blocks.new("泛微图框-2026")
    blk.add_lwpolyline([(0, 0), (4200, 0), (4200, 2970), (0, 2970)], close=True)
    msp = doc.modelspace()
    rnd = random.Random(seed)
    for p in range(4):
        x0 = p * 5200
        msp.add_blockref("泛微图框-2026", (x0, 0))
        msp.add_text(ANCHOR_TXT, dxfattribs={
            "insert": (x0 + 100, 2800), "height": 200})
    # 几何填充：均分到 4 页内，保证每页都有实体
    for i in range(RENDER_LINES):
        p = i % 4
        x0 = p * 5200
        x = x0 + rnd.randrange(100, 4100)
        y = rnd.randrange(100, 2870)
        msp.add_line((x, y), (x + rnd.randrange(-60, 60), y + rnd.randrange(-60, 60)),
                     dxfattribs={"layer": "0"})
    # R2007+（AC1021+）DXF 一律按 UTF-8 读写（ezdxf 规则），不要用 GBK 字节
    doc.saveas(path, fmt="asc")
    return os.path.getsize(path)


def gen_samples(sample_dir):
    os.makedirs(sample_dir, exist_ok=True)
    info = {}
    ole_path = os.path.join(sample_dir, "ole_heavy.dxf")
    info["ole_heavy.dxf"] = gen_ole_sample(ole_path)
    render_path = os.path.join(sample_dir, "render_heavy.dxf")
    info["render_heavy.dxf"] = gen_render_sample(render_path)
    with open(os.path.join(sample_dir, "samples.json"), "w", encoding="utf-8") as fh:
        json.dump({"seed": SEED, "files": info}, fh, ensure_ascii=False, indent=2)
    return info


# ── 阶段执行（子进程入口）────────────────────────────────────
def stage_ole(sample_dir, work):
    sys.path.insert(0, TOOLS)
    import ole
    t0 = time.time()
    ole.extract(os.path.join(sample_dir, "ole_heavy.dxf"), work)
    return {"wall_s": round(time.time() - t0, 2),
            "peak_mb": peak_working_set_mb(),
            "out_sha256": _hash_tree(work)}


def stage_lighten(sample_dir, work):
    sys.path.insert(0, TOOLS)
    import dwg2dxf
    src = os.path.join(sample_dir, "ole_heavy.dxf")
    dst = os.path.join(work, "drawing.dxf")
    shutil.copyfile(src, dst)
    t0 = time.time()
    dwg2dxf._lighten(dst, keep_raw=True, keep_ole=False, extract_ole=True)
    return {"wall_s": round(time.time() - t0, 2),
            "peak_mb": peak_working_set_mb(),
            "out_sha256": _hash_tree(work),
            "out_bytes": os.path.getsize(dst)}


def stage_normalize(sample_dir, work):
    sys.path.insert(0, TOOLS)
    import dwg2dxf
    src = os.path.join(sample_dir, "ole_heavy.dxf")
    dst = os.path.join(work, "drawing.dxf")
    shutil.copyfile(src, dst)
    t0 = time.time()
    dwg2dxf._normalize_unicode(dst)
    return {"wall_s": round(time.time() - t0, 2),
            "peak_mb": peak_working_set_mb(),
            "out_sha256": _hash_tree(work)}


def stage_render(sample_dir, work, workers=None):
    """子进程跑 render_pages，主线程每 100ms 采样整棵进程树的驻留内存之和。"""
    src = os.path.join(sample_dir, "render_heavy.dxf")
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    if workers:
        env["DWG_AUDIT_WORKERS"] = str(workers)
    else:
        env.pop("DWG_AUDIT_WORKERS", None)
    cmd = [sys.executable, os.path.join(TOOLS, "render_pages.py"), src, work,
           "--force", ANCHOR_TXT]
    t0 = time.time()
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    max_total, samples = 0.0, 0
    while proc.poll() is None:
        total = sum(_proc_ws_mb(p) for p in _descendant_pids(proc.pid))
        max_total = max(max_total, total)
        samples += 1
        time.sleep(0.1)
    out_text = proc.stdout.read() or ""
    # 收尾再采一次（进程可能刚好在采样间隙退出）
    wall = round(time.time() - t0, 2)
    pages = None
    pj = os.path.join(work, "pages.json")
    if os.path.isfile(pj):
        try:
            pages = len(json.load(open(pj, encoding="utf-8")).get("pages") or [])
        except Exception:
            pages = None
    return {"wall_s": wall, "peak_tree_mb": round(max_total, 1), "samples": samples,
            "rc": proc.returncode, "pages": pages,
            "workers_env": env.get("DWG_AUDIT_WORKERS", "auto"),
            "stdout_tail": out_text.splitlines()[-6:],
            "out_sha256": _hash_tree(work)}


STAGES = ("ole", "lighten", "normalize", "render")


def run_stage(stage, sample_dir, workers=None):
    work = tempfile.mkdtemp(prefix="dwg-audit-bench-%s-" % stage)
    try:
        if stage == "ole":
            return stage_ole(sample_dir, work)
        if stage == "lighten":
            return stage_lighten(sample_dir, work)
        if stage == "normalize":
            return stage_normalize(sample_dir, work)
        if stage == "render":
            return stage_render(sample_dir, work, workers)
        raise SystemExit("未知阶段：%s" % stage)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="大图资源开销基准（离线）")
    ap.add_argument("--gen", metavar="DIR", help="生成可复现样例到 DIR")
    ap.add_argument("--stage", choices=STAGES, help="单阶段测量")
    ap.add_argument("--sample", metavar="DIR", help="样例目录")
    ap.add_argument("--run-all", action="store_true", help="全部阶段，各自独立子进程")
    ap.add_argument("--skip", default="", help="跳过的阶段，逗号分隔")
    ap.add_argument("--workers", type=int, help="render 阶段覆盖 DWG_AUDIT_WORKERS")
    ap.add_argument("--out", help="汇总 JSON 输出路径")
    ap.add_argument("--label", default="", help="结果里的标签（如 before/after）")
    args = ap.parse_args()

    if args.gen:
        info = gen_samples(args.gen)
        print(json.dumps({"generated": info}, ensure_ascii=False, indent=2))
        return

    if args.stage:
        if not args.sample:
            raise SystemExit("--stage 需要 --sample")
        res = run_stage(args.stage, args.sample, args.workers)
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.run_all:
        if not args.sample:
            raise SystemExit("--run-all 需要 --sample")
        skip = {s for s in args.skip.split(",") if s}
        summary = {"label": args.label, "stages": {}}
        for stage in STAGES:
            if stage in skip:
                continue
            cmd = [sys.executable, os.path.abspath(__file__), "--stage", stage,
                   "--sample", args.sample]
            if stage == "render" and args.workers:
                cmd += ["--workers", str(args.workers)]
            cp = subprocess.run(cmd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
            line = [ln for ln in (cp.stdout or "").splitlines() if ln.strip().startswith("{")]
            if cp.returncode != 0 or not line:
                summary["stages"][stage] = {"error": (cp.stdout + cp.stderr)[-800:]}
            else:
                summary["stages"][stage] = json.loads(line[-1])
            print("[%s] %s" % (stage, json.dumps(summary["stages"][stage],
                                                 ensure_ascii=False)[:300]))
        if args.out:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(summary, fh, ensure_ascii=False, indent=2)
            print("→ %s" % args.out)
        return

    ap.print_help()


if __name__ == "__main__":
    main()
