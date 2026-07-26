$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

Stop-ManagedProcess -Name "backend"
Stop-ManagedProcess -Name "backend-public"
Stop-ManagedProcess -Name "cloudflared"
Stop-ManagedProcess -Name "backend-dev"
Stop-ManagedProcess -Name "reranker-worker"
Stop-ManagedProcess -Name "frontend-dev"
Stop-StaleLocalBackend
Assert-PortAvailable -Port 8000
Assert-PortAvailable -Port 5173

try {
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
}
catch {
    $startupError = $_
    try { & (Join-Path $PSScriptRoot "stop.ps1") -Quiet }
    catch {
        throw "开发服务启动失败：$($startupError.Exception.Message)`n回滚失败：$($_.Exception.Message)"
    }
    throw $startupError
}

Write-Host "开发服务已启动：http://127.0.0.1:5173" -ForegroundColor Green
Write-Host "运行 .\scripts\stop.ps1 可完整停止前后端。" -ForegroundColor DarkGray
