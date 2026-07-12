$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

. (Join-Path $PSScriptRoot "ensure-ollama.ps1")

$Listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($Listener) {
    try {
        $Health = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 3
        if ($Health.status -eq "ok") {
            Write-Host "Local RAG 已在 http://127.0.0.1:8000 运行，无需重复启动。" -ForegroundColor Green
            exit 0
        }
    }
    catch {}
    throw "端口 8000 已被进程 $($Listener.OwningProcess) 占用。"
}

Push-Location "$Root\frontend"
try { npm run build } finally { Pop-Location }
Push-Location "$Root\backend"
try {
    & $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 `
        1>> (Join-Path $Root "logs\backend.log") `
        2>> (Join-Path $Root "logs\backend.error.log")
}
finally { Pop-Location }
