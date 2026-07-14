$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

. (Join-Path $PSScriptRoot "ensure-ollama.ps1")
Stop-ManagedService -Name "backend" -Port 8000
Stop-ManagedService -Name "backend-public" -Port 8000

Start-ManagedService `
    -Name "backend-dev" `
    -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory (Join-Path $Root "backend") `
    -Port 8000 `
    -StartupTimeoutSeconds 180 | Out-Null

Start-ManagedService `
    -Name "frontend-dev" `
    -FilePath "npm.cmd" `
    -ArgumentList @("run", "dev", "--", "--host", "127.0.0.1", "--port", "5173") `
    -WorkingDirectory (Join-Path $Root "frontend") `
    -Port 5173 | Out-Null

Write-Host "开发服务已启动：http://127.0.0.1:5173" -ForegroundColor Green
Write-Host "运行 .\scripts\stop.ps1 可完整停止前后端。" -ForegroundColor DarkGray
