param([switch]$Quiet)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")
. (Join-Path $PSScriptRoot "ollama-models.ps1")

Invoke-CleanupSteps -Steps @(
    @{ Label = "frontend-dev"; Action = { Stop-ManagedProcess -Name "frontend-dev" } }
    @{ Label = "cloudflared"; Action = { Stop-ManagedProcess -Name "cloudflared" } }
    @{ Label = "backend-dev"; Action = { Stop-ManagedProcess -Name "backend-dev" } }
    @{ Label = "backend"; Action = { Stop-ManagedProcess -Name "backend" } }
    @{ Label = "backend-public"; Action = { Stop-ManagedProcess -Name "backend-public" } }
    @{ Label = "reranker-worker"; Action = { Stop-ManagedProcess -Name "reranker-worker" } }
    @{ Label = "遗留 backend"; Action = { Stop-StaleLocalBackend } }
    @{ Label = "Ollama"; Action = { Release-LocalModelLeases } }
    @{ Label = "端口 5173"; Action = { Assert-PortAvailable -Port 5173 } }
    @{ Label = "端口 8000"; Action = { Assert-PortAvailable -Port 8000 } }
)

if (-not $Quiet) {
    Write-Host "Local RAG 前后端已停止。" -ForegroundColor Green
}
