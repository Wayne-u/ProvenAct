$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

Stop-ManagedService -Name "frontend-dev" -Port 5173
Stop-ManagedService -Name "backend-dev" -Port 8000
Stop-ManagedService -Name "backend-public" -Port 8000

& (Join-Path $PSScriptRoot "ensure-ollama.ps1")

Push-Location (Join-Path $Root "frontend")
try { npm run build } finally { Pop-Location }

Start-ManagedService `
    -Name "backend" `
    -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory (Join-Path $Root "backend") `
    -Port 8000 `
    -StartupTimeoutSeconds 180 | Out-Null

$health = $null
$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline) {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 2
        if ($health.status -eq "ok") { break }
    } catch {
        Start-Sleep -Milliseconds 300
    }
}
if (-not $health) {
    Stop-ManagedService -Name "backend" -Port 8000
    throw "后端未能在 180 秒内完成启动，请检查 logs\backend.error.log。"
}

$deadline = (Get-Date).AddSeconds(180)
while (
    $health.rag_state -in @("starting", "warming_embedding", "warming_reranker") -and
    (Get-Date) -lt $deadline
) {
    Start-Sleep -Milliseconds 500
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 2
}

if ($health.rag_state -eq "ready") {
    Write-Host "Local RAG 已启动：http://127.0.0.1:8000" -ForegroundColor Green
} else {
    Write-Warning "服务已启动，但 RAG 未就绪：$($health.rag_error)"
}
Write-Host "运行 .\scripts\stop.ps1 可完整停止服务。" -ForegroundColor DarkGray
