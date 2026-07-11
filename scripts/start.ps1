$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

Push-Location "$Root\frontend"
try { npm run build } finally { Pop-Location }
Push-Location "$Root\backend"
try { & $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 } finally { Pop-Location }

