param(
    [switch]$SkipModels
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "需要 Python 3.12 或更高版本。"
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "需要 Node.js 20 或更高版本。"
}
if (-not (Test-Path $Python)) {
    python -m venv (Join-Path $Root ".venv")
}

& $Python -m ensurepip --upgrade
& $Python -m pip install -e "$Root\backend"
Push-Location "$Root\frontend"
try {
    npm install
    npm run build
}
finally {
    Pop-Location
}

if (-not $SkipModels) {
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        throw "尚未安装 Ollama。请从 https://ollama.com/download 安装后重新运行，或使用 -SkipModels 跳过模型下载。"
    }
    ollama pull qwen3.5:4b
    ollama pull qwen3-embedding:0.6b
    ollama create qwen3.5:4b-rag -f (Join-Path $PSScriptRoot "qwen3.5-rag.Modelfile")
}

Write-Host "安装完成。运行 scripts\dev.ps1 启动开发环境。" -ForegroundColor Green
