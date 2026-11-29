# 构建「ZLY 漫剧管理」Windows 安装包。
# 依赖：Node 20.x、pnpm、Python 3.10（建议 3.10.9）、Rust MSVC、WebView2。
[CmdletBinding()]
param(
    [string]$NodeDir = $env:ZLY_NODE20_DIR,
    [string]$PythonExe = "python",
    [string]$BuildPython = "",
    [string]$FfmpegDir = "",
    [string]$TargetDir = "",
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$desktop = $PSScriptRoot
$root = Split-Path -Parent $desktop

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Stop-Build([string]$Message) {
    throw "构建失败：$Message"
}

function Remove-BuildTree([string]$Path) {
    $resolvedTarget = [System.IO.Path]::GetFullPath($Path)
    $allowedPrefix = [System.IO.Path]::GetFullPath($desktop).TrimEnd('\') + '\'
    if (-not $resolvedTarget.StartsWith($allowedPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        Stop-Build "拒绝清理应用构建目录以外的路径：$resolvedTarget"
    }
    if (Test-Path -LiteralPath $resolvedTarget) { Remove-Item -LiteralPath $resolvedTarget -Recurse -Force }
}

if ($NodeDir) {
    $env:PATH = "$NodeDir;$env:PATH"
}

if ($TargetDir) {
    if ([System.IO.Path]::IsPathRooted($TargetDir)) {
        $env:CARGO_TARGET_DIR = $TargetDir
    } else {
        $env:CARGO_TARGET_DIR = [System.IO.Path]::GetFullPath((Join-Path $desktop $TargetDir))
    }
    Write-Host "使用独立构建目录：$env:CARGO_TARGET_DIR"
}
$targetRoot = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $desktop "src-tauri\target" }

Write-Step "检查构建环境"
$nodeVersion = (& node -v 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $nodeVersion -notmatch '^v20\.') {
    Stop-Build "需要 Node 20.x（当前：$nodeVersion）。用 -NodeDir 指向 Node 20 安装目录，例如 -NodeDir D:\nvm\v20.19.0。"
}
$pnpmVersion = (& pnpm -v 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    Stop-Build "未找到 pnpm。"
}
$rustVersion = (& rustc --version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    Stop-Build "未找到 Rust 工具链（需要 MSVC target）。"
}
Write-Host "Node $nodeVersion / pnpm $pnpmVersion / $rustVersion"

if (-not (Test-Path (Join-Path $root "frontend\node_modules"))) {
    Stop-Build "缺少 frontend/node_modules，请先在 frontend 目录执行 pnpm install。"
}
if (-not (Test-Path (Join-Path $desktop "node_modules"))) {
    Stop-Build "缺少 desktop-drama-manager/node_modules，请在该目录执行 npm ci。"
}

if (-not $SkipFrontend) {
    Write-Step "构建独立前端"
    Push-Location $root
    try {
        & pnpm --dir frontend build:drama
        if ($LASTEXITCODE -ne 0) { Stop-Build "前端构建失败。" }
    } finally {
        Pop-Location
    }
}
$webIndex = Join-Path $root "frontend\drama-dist\index.html"
if (-not (Test-Path $webIndex)) {
    Stop-Build "缺少 frontend/drama-dist/index.html，请先运行 pnpm --dir frontend build:drama。"
}

$venv = Join-Path $desktop ".venv-build"
$venvPython = if ($BuildPython) { [System.IO.Path]::GetFullPath($BuildPython) } else { Join-Path $venv "Scripts\python.exe" }
if (-not (Test-Path $venvPython)) {
    Write-Step "创建 Python 构建环境（.venv-build）"
    $pythonVersion = (& $PythonExe -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $pythonVersion -ne "3.10") {
        Stop-Build "需要 Python 3.10（当前：$pythonVersion）。用 -PythonExe 指向 python.exe。"
    }
    & $PythonExe -m venv $venv
    if ($LASTEXITCODE -ne 0) { Stop-Build "无法创建 Python 虚拟环境。" }
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { Stop-Build "pip 升级失败。" }
    & $venvPython -m pip install -r (Join-Path $root "backend\requirements.txt") "pyinstaller==6.22.3"
    if ($LASTEXITCODE -ne 0) { Stop-Build "Python 依赖安装失败。" }
} else {
    & $venvPython -c "import PyInstaller"
    if ($LASTEXITCODE -ne 0) {
        Write-Step "安装 PyInstaller 6.22.3"
        & $venvPython -m pip install "pyinstaller==6.22.3"
        if ($LASTEXITCODE -ne 0) { Stop-Build "PyInstaller 安装失败。" }
    }
}

Write-Step "构建本机后端 sidecar（PyInstaller onedir）"
$sidecarDist = Join-Path $desktop "dist\zly-drama-backend"
if (Test-Path $sidecarDist) {
    Remove-BuildTree $sidecarDist
}
Push-Location $desktop
try {
    & $venvPython -m PyInstaller --noconfirm --clean --distpath (Join-Path $desktop "dist") --workpath (Join-Path $desktop "build") (Join-Path $desktop "backend.spec")
    if ($LASTEXITCODE -ne 0) { Stop-Build "PyInstaller 构建失败。" }
} finally {
    Pop-Location
}

Write-Step "同步 sidecar 到 Tauri 资源目录"
$resourceBackend = Join-Path $desktop "src-tauri\resources\backend"
if (Test-Path $resourceBackend) {
    Remove-BuildTree $resourceBackend
}
Copy-Item -Recurse $sidecarDist $resourceBackend
if (-not (Test-Path (Join-Path $resourceBackend "zly-drama-backend.exe"))) {
    Stop-Build "sidecar 可执行文件未生成。"
}
if (-not (Test-Path (Join-Path $resourceBackend "_internal\web\index.html"))) {
    Stop-Build "sidecar 未包含前端静态文件（_internal/web）。"
}

Write-Step "检查内置 FFmpeg"
$ffmpegResourceDir = Join-Path $desktop "src-tauri\resources\ffmpeg"
New-Item -ItemType Directory -Force -Path $ffmpegResourceDir | Out-Null
if ($FfmpegDir) {
    foreach ($name in @("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt")) {
        $source = Join-Path $FfmpegDir $name
        if (-not (Test-Path $source)) { Stop-Build "FfmpegDir 中缺少 $name。" }
        Copy-Item -Force $source (Join-Path $ffmpegResourceDir $name)
    }
}
foreach ($name in @("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt")) {
    if (-not (Test-Path (Join-Path $ffmpegResourceDir $name))) {
        Stop-Build "缺少 src-tauri/resources/ffmpeg/$name。请下载 https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip，并把 bin/ffmpeg.exe、bin/ffprobe.exe 与 LICENSE 复制到该目录，或用 -FfmpegDir 指定已解压目录。"
    }
}

Write-Step "构建命令行工具 zly-edit"
$cargo = "cargo"
$cargoCommand = Get-Command $cargo -ErrorAction SilentlyContinue
if (-not $cargoCommand) { Stop-Build "未找到 cargo。" }
Push-Location $desktop
$previousTauriConfig = $env:TAURI_CONFIG
# 命令行工具和应用同属一个 Cargo 包；首次构建时 externalBin 还未生成，
# 先关闭该资源的打包校验，等 zly-edit.exe 产出后再由正式构建打包。
$env:TAURI_CONFIG = '{"bundle":{"externalBin":[]}}'
try {
    & $cargo build --release --manifest-path (Join-Path $desktop "src-tauri\Cargo.toml") --bin zly-edit
    if ($LASTEXITCODE -ne 0) { Stop-Build "命令行工具构建失败。" }
} finally {
    if ($null -eq $previousTauriConfig) {
        Remove-Item Env:\TAURI_CONFIG -ErrorAction SilentlyContinue
    } else {
        $env:TAURI_CONFIG = $previousTauriConfig
    }
    Pop-Location
}
$cliSource = Join-Path $targetRoot "release\zly-edit.exe"
if (-not (Test-Path $cliSource)) { Stop-Build "未生成 zly-edit.exe。" }
$binariesDir = Join-Path $desktop "src-tauri\binaries"
New-Item -ItemType Directory -Force -Path $binariesDir | Out-Null
Copy-Item -Force $cliSource (Join-Path $binariesDir "zly-edit-x86_64-pc-windows-msvc.exe")

Write-Step "构建 Tauri 安装包"
Push-Location $desktop
try {
    & npm run build
    if ($LASTEXITCODE -ne 0) { Stop-Build "Tauri 构建失败。" }
} finally {
    Pop-Location
}

$installer = Get-ChildItem (Join-Path $targetRoot "release\bundle\nsis\*-setup.exe") |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if (-not $installer) { Stop-Build "未找到 NSIS 安装包。" }

Write-Step "构建完成"
Write-Host $installer.FullName
$hash = Get-FileHash -Algorithm SHA256 $installer.FullName
Write-Host "SHA256 $($hash.Hash)"
