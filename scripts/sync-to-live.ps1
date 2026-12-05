<#
.SYNOPSIS
    安全将开源仓（E:\IntelBureau_open_source）的代码与预编译 web/dist 同步到运行仓（E:\IntelBureau）。
.DESCRIPTION
    双仓保护铁律：
    - 硬编码排除 data/、config/secrets.yaml、config/settings.yaml、.venv/、.git/、third_party/、node_modules/；
    - 严禁使用 /MIR 或 /PURGE，绝不清空或覆盖运行仓任何数据与密钥；
    - 支持 -DryRun / -WhatIf 干跑预览；同步前后自动校验运行仓 secrets.yaml 与 bureau.db 哈希零改动。
    Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 (Heyang Zhihui Software Studio) & Merziller.
#>
[CmdletBinding()]
param(
    [string]$Source = "",
    [string]$Target = "E:\IntelBureau",
    [switch]$DryRun,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$isDry = [bool]($DryRun -or $WhatIf)
if ([string]::IsNullOrWhiteSpace($Source)) {
    $scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $Source = Split-Path -Parent $scriptDir
}

function Get-SafeHash([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $null
    }
    try {
        # 使用 FileShare.ReadWrite 共享只读打开，避免服务运行期间 SQLite 持有写锁导致 Get-FileHash 报错
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        try {
            $sha = [System.Security.Cryptography.SHA256]::Create()
            try {
                $bytes = $sha.ComputeHash($fs)
                return ([System.BitConverter]::ToString($bytes) -replace '-', '')
            } finally {
                $sha.Dispose()
            }
        } finally {
            $fs.Dispose()
        }
    } catch {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    }
}

$srcFull = (Resolve-Path -LiteralPath $Source).Path.TrimEnd('\')
if (-not (Test-Path -LiteralPath $Target -PathType Container)) {
    throw "目标运行仓目录不存在：$Target"
}
$dstFull = (Resolve-Path -LiteralPath $Target).Path.TrimEnd('\')

if ($srcFull.Equals($dstFull, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "源目录与目标目录不能相同：$srcFull"
}

$distIndex = Join-Path $srcFull "web\dist\index.html"
if (-not (Test-Path -LiteralPath $distIndex -PathType Leaf)) {
    Write-Warning "未检测到预编译前端产物 web\dist\index.html，建议先运行：npm --prefix web run build"
}

# 硬编码保护清单（严禁同步或覆写运行仓数据与机密）
# 根级排除目录：仅按完整根目录路径排除，绝不传裸 "data" 导致误伤 web/src/mock/data
$RootExcludedDirs = @(
    "data",
    ".venv",
    ".git",
    "third_party"
)

# 任意层级缓存/依赖排除目录
$RecursiveExcludedDirs = @(
    ".pytest_cache",
    "__pycache__",
    "node_modules",
    ".vite",
    ".mypy_cache",
    ".ruff_cache"
)

$ExcludedDirs = $RootExcludedDirs + $RecursiveExcludedDirs

$ExcludedFiles = @(
    "secrets.yaml",
    "settings.yaml",
    "bureau.db",
    "bureau.db-wal",
    "bureau.db-shm",
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.pyc",
    "*.pyo",
    "*.log",
    "Thumbs.db",
    ".DS_Store"
)

$protectedSecrets = Join-Path $dstFull "config\secrets.yaml"
$protectedSettings = Join-Path $dstFull "config\settings.yaml"
$protectedDb = Join-Path $dstFull "data\bureau.db"

$hashBeforeSecrets = Get-SafeHash $protectedSecrets
$hashBeforeSettings = Get-SafeHash $protectedSettings
$hashBeforeDb = Get-SafeHash $protectedDb

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " 禾杨情报局 · 双仓安全同步脚本 (sync-to-live.ps1)" -ForegroundColor Cyan
Write-Host " 源开源仓：$srcFull"
Write-Host " 目标运行仓：$dstFull"
Write-Host " 模式：$(if ($isDry) { 'DRY-RUN 干跑预览（不写入任何文件）' } else { 'LIVE 增量安全同步' })"
Write-Host " 硬编码排除目录：$($ExcludedDirs -join ', ')"
Write-Host " 硬编码排除文件：$($ExcludedFiles -join ', ')"
Write-Host "============================================================" -ForegroundColor Cyan

# 构建排除路径：根级敏感目录只用完整绝对路径排除（保护 web/src/mock/data 等子目录），缓存目录按名称递归排除
$xdArgs = @()
foreach ($d in $RootExcludedDirs) {
    $xdArgs += (Join-Path $srcFull $d)
    $xdArgs += (Join-Path $dstFull $d)
}
foreach ($d in $RecursiveExcludedDirs) {
    $xdArgs += $d
}

$xfArgs = @()
foreach ($f in $ExcludedFiles) {
    $xfArgs += $f
}
$xfArgs += (Join-Path $srcFull "config\secrets.yaml")
$xfArgs += (Join-Path $srcFull "config\settings.yaml")
$xfArgs += $protectedSecrets
$xfArgs += $protectedSettings

$roboArgs = @(
    $srcFull,
    $dstFull,
    "/E",
    "/FFT",
    "/R:2",
    "/W:1",
    "/NP",
    "/NDL",
    "/XD"
) + $xdArgs + @("/XF") + $xfArgs

if ($isDry) {
    $roboArgs += "/L"
}

& robocopy @roboArgs
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    throw "robocopy 执行异常（退出码 $rc），已中止同步"
}

# 同步后强校验：运行仓 secrets.yaml / settings.yaml / bureau.db 必须 100% 零改动
$hashAfterSecrets = Get-SafeHash $protectedSecrets
$hashAfterSettings = Get-SafeHash $protectedSettings
$hashAfterDb = Get-SafeHash $protectedDb

if ($hashBeforeSecrets -ne $hashAfterSecrets) {
    throw "严重安全告警：检测到运行仓 config\secrets.yaml 哈希变化！"
}
if ($hashBeforeSettings -ne $hashAfterSettings) {
    throw "严重安全告警：检测到运行仓 config\settings.yaml 哈希变化！"
}
if ($hashBeforeDb -ne $hashAfterDb) {
    throw "严重安全告警：检测到运行仓 data\bureau.db 哈希变化！"
}

if ($isDry) {
    Write-Host "[OK] 干跑预览完成（robocopy 退出码 $rc），未写入任何文件，data/ 与 config/secrets.yaml 100% 受保护。" -ForegroundColor Green
} else {
    Write-Host "[OK] 安全同步完成（robocopy 退出码 $rc），已核验 data/bureau.db 与 config/secrets.yaml 哈希零改动。" -ForegroundColor Green
}
exit 0
