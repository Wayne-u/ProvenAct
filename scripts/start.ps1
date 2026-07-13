$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

. (Join-Path $PSScriptRoot "ensure-ollama.ps1")
Stop-ManagedService -Name "frontend-dev" -Port 5173
Stop-ManagedService -Name "backend-dev" -Port 8000
Stop-ManagedService -Name "backend-public" -Port 8000

Push-Location (Join-Path $Root "frontend")
try { npm run build } finally { Pop-Location }

Start-ManagedService `
    -Name "backend" `
    -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory (Join-Path $Root "backend") `
    -Port 8000 | Out-Null

Write-Host "Local RAG 已启动：http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "运行 .\scripts\stop.ps1 可完整停止服务。" -ForegroundColor DarkGray
