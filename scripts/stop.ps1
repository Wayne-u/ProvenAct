$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")

Stop-ManagedService -Name "frontend-dev" -Port 5173
Stop-ManagedService -Name "backend-dev" -Port 8000
Stop-ManagedService -Name "backend" -Port 8000
Stop-ManagedService -Name "backend-public" -Port 8000

$rerankerPidFile = Join-Path $LogDir "reranker-worker.pid"
if (Test-Path $rerankerPidFile) {
    $rerankerPid = [int](Get-Content $rerankerPidFile -Raw)
    Stop-ProcessTree -RootProcessId $rerankerPid
    Remove-Item -LiteralPath $rerankerPidFile -Force
}

Write-Host "Local RAG 前后端已停止。" -ForegroundColor Green
