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

$Backend = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory "$Root\backend" -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Root "logs\backend-dev.log") `
    -RedirectStandardError (Join-Path $Root "logs\backend-dev.error.log")

try {
    Push-Location "$Root\frontend"
    npm run dev *>> (Join-Path $Root "logs\frontend-dev.log")
}
finally {
    Pop-Location
    if (-not $Backend.HasExited) { Stop-Process -Id $Backend.Id }
}
