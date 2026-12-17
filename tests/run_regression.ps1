# dwg-audit Windows 自动回归：一键执行 tests/ 下全部 test_*.py 并汇总。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File tests\run_regression.ps1
#   powershell -File tests\run_regression.ps1 -Filter resource      # 只跑名字含 resource 的
#   powershell -File tests\run_regression.ps1 -Python "C:\path\python.exe"
#
# 约定：
#   - 强制 PYTHONUTF8=1：用例输出含中文，GBK 控制台会 UnicodeEncodeError 假失败；
#   - 任一用例文件非 0 退出码 → 整体退出 1，可直接接 CI / 计划任务；
#   - 解释器优先级：-Python 参数 > 环境变量 DWG_AUDIT_PYTHON > 自动探测；
#   - 自动探测顺序：PATH 上的 python/py/python3（-All 展开，逐个跳过
#     %LOCALAPPDATA%\Microsoft\WindowsApps 应用别名占位符）> 注册表 Python 安装记录
#     （HKCU/HKLM，不写入只读取）> 常见安装目录（含 %USERPROFILE%\.workbuddy）；
#     每个候选都用 `python -c "import sys"` 实测可用才采用，全部失败 → 打印
#     操作提示并 exit 1（[no-python] 标记）；
#   - 全程不安装、不修改任何系统环境（不写注册表、不改 PATH、不写死用户名）。
param(
    [string]$Python = "",
    [string]$Filter = ""
)
$ErrorActionPreference = "Continue"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here
Set-Location $root
$env:PYTHONUTF8 = "1"

# 解释器候选校验：返回可执行的完整路径，不可用返回 $null。
# WindowsApps 下的 python.exe/py.exe 是「应用执行别名」占位符（未装 Store Python 时
# 运行会拉起应用商店），直接跳过且不执行，避免弹窗。
function Resolve-PythonCandidate {
    param([string]$Candidate)
    if (-not $Candidate) { return $null }
    $paths = @()
    if ($Candidate -match "[\\/]") {
        if (Test-Path -LiteralPath $Candidate) { $paths = @($Candidate) }
    }
    else {
        $cmds = @(Get-Command $Candidate -All -ErrorAction SilentlyContinue)
        foreach ($c in $cmds) {
            $p = $c.Path
            if (-not $p) { $p = $c.Definition }
            if ($p) { $paths += $p }
        }
    }
    foreach ($p in $paths) {
        if ($p -like "*\Microsoft\WindowsApps\*") { continue }   # 占位符别名，非真实解释器
        & $p -c "import sys" *> $null
        if ($LASTEXITCODE -eq 0) { return $p }
    }
    return $null
}

$sourceTag = "auto"     # arg | env | auto，供用例断言
$sourceLabel = "自动探测"
if (-not $Python) {
    if ($env:DWG_AUDIT_PYTHON) {
        $Python = $env:DWG_AUDIT_PYTHON
        $sourceTag = "env"
        $sourceLabel = "环境变量 DWG_AUDIT_PYTHON"
    }
}
else {
    $sourceTag = "arg"
    $sourceLabel = "-Python 参数"
}

$resolved = $null
if ($sourceTag -eq "auto") {
    $candidates = @("python", "py", "python3")
    # 注册表安装记录（python.org / Store 安装都会写；只读不写）
    foreach ($hk in @("HKCU:\Software\Python\PythonCore",
                      "HKLM:\Software\Python\PythonCore",
                      "HKLM:\Software\WOW6432Node\Python\PythonCore")) {
        if (-not (Test-Path $hk)) { continue }
        foreach ($ver in @(Get-ChildItem $hk -ErrorAction SilentlyContinue)) {
            $ip = Join-Path $ver.PSPath "InstallPath"
            try {
                $key = Get-Item $ip -ErrorAction SilentlyContinue
                if (-not $key) { continue }
                $exe = $key.GetValue("ExecutablePath")
                if (-not $exe) {
                    $dir = $key.GetValue("")
                    if ($dir) { $exe = Join-Path $dir "python.exe" }
                }
                if ($exe) { $candidates += $exe }
            }
            catch { }
        }
    }
    # 常见安装目录（全部走环境变量定位，不写死用户名）
    $patterns = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python*\python.exe"),
        (Join-Path $env:ProgramFiles "Python*\python.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Python*\python.exe"),
        (Join-Path $env:USERPROFILE ".workbuddy\binaries\python\versions\*\python.exe")
    )
    foreach ($pat in $patterns) {
        if (-not $pat) { continue }
        foreach ($f in @(Get-Item $pat -ErrorAction SilentlyContinue)) {
            if ($f.FullName) { $candidates += $f.FullName }
        }
    }
    foreach ($cand in @($candidates | Select-Object -Unique)) {
        $resolved = Resolve-PythonCandidate $cand
        if ($resolved) { break }
    }
}
else {
    $resolved = Resolve-PythonCandidate $Python
}

if (-not $resolved) {
    Write-Host "[no-python] 找不到可用的 Python 解释器（来源：$sourceLabel [source=$sourceTag]）。"
    if ($sourceTag -eq "arg") {
        Write-Host "  -Python `"$Python`" 不可用：路径不存在、无法执行，或指向 WindowsApps 占位符别名。"
    }
    elseif ($sourceTag -eq "env") {
        Write-Host "  环境变量 DWG_AUDIT_PYTHON=`"$env:DWG_AUDIT_PYTHON`" 不可用：路径不存在、无法执行，或指向 WindowsApps 占位符别名。"
    }
    else {
        Write-Host "  已自动探测：PATH 上的 py/python/python3（跳过 WindowsApps 占位符）、注册表安装记录、常见安装目录，均未找到可用 Python。"
    }
    Write-Host "  处理方式（任选其一）："
    Write-Host "    1) 运行时传入：-Python `"C:\Path\To\python.exe`""
    Write-Host "    2) 设置环境变量：DWG_AUDIT_PYTHON=C:\Path\To\python.exe"
    Write-Host "    3) 安装 Python 3.10+（python.org 或 Microsoft Store），或把解释器目录加入 PATH"
    Write-Host "  注意：%LOCALAPPDATA%\Microsoft\WindowsApps 下的 python.exe 是应用别名占位符，不是可用解释器。"
    exit 1
}
$Python = $resolved
Write-Host "解释器：$Python    来源：$sourceLabel [source=$sourceTag]    工作目录：$root    PYTHONUTF8=1"

$files = Get-ChildItem -Path $here -Filter "test_*.py" | Sort-Object Name
if ($Filter) {
    $files = $files | Where-Object { $_.Name -like "*$Filter*" }
}
if (-not $files) {
    Write-Host "没有匹配的用例文件（Filter=$Filter）" -ForegroundColor Yellow
    exit 2
}

$results = @()
foreach ($f in $files) {
    Write-Host ""
    Write-Host "=== $($f.Name) ===" -ForegroundColor Cyan
    & $Python (Join-Path $here $f.Name)
    $results += [pscustomobject]@{ File = $f.Name; Exit = $LASTEXITCODE }
}

Write-Host ""
Write-Host "======== 回归汇总 ========"
$failed = 0
foreach ($r in $results) {
    if ($r.Exit -eq 0) {
        Write-Host ("[PASS] {0}" -f $r.File) -ForegroundColor Green
    }
    else {
        $failed++
        Write-Host ("[FAIL] {0} (exit={1})" -f $r.File, $r.Exit) -ForegroundColor Red
    }
}
Write-Host ("总计 {0} 个用例文件，{1} 失败" -f $results.Count, $failed)
if ($failed -gt 0) { exit 1 } else { exit 0 }
