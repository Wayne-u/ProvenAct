param(
    [Parameter(Mandatory = $true)]
    [string]$PublicHost
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")
. (Join-Path $PSScriptRoot "ollama-models.ps1")
$Cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
$CloudflaredPath = if ($Cloudflared) {
    $Cloudflared.Source
}
else {
    "C:\Program Files (x86)\cloudflared\cloudflared.exe"
}
$Token = $env:RAG_TUNNEL_TOKEN

if (-not (Test-Path $Python)) { throw "环境尚未安装，请先运行 scripts\setup.ps1。" }
if (-not (Test-Path $CloudflaredPath)) { throw "未安装 cloudflared，请先按 Cloudflare Tunnel 官方文档安装。" }
if (-not $Token) { throw "请先把命名 Tunnel 的 token 写入环境变量 RAG_TUNNEL_TOKEN。" }

$env:RAG_SECURE_COOKIES = "true"
$env:RAG_PUBLIC_HTTPS = "true"
$env:RAG_ALLOWED_HOSTS = "localhost,127.0.0.1,$PublicHost"

Stop-ManagedProcess -Name "backend-dev"
Stop-ManagedProcess -Name "backend"
Stop-ManagedProcess -Name "backend-public"
Stop-ManagedProcess -Name "reranker-worker"
Stop-ManagedProcess -Name "cloudflared"
Stop-ManagedProcess -Name "frontend-dev"
Stop-StaleLocalBackend
Assert-PortAvailable -Port 8000

Push-Location (Join-Path $Root "frontend")
try { npm run build } finally { Pop-Location }

try {
    Start-ManagedService `
        -Name "backend-public" `
        -FilePath $Python `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1") `
        -WorkingDirectory (Join-Path $Root "backend") `
        -Port 8000 `
        -StartupTimeoutSeconds 180 | Out-Null

    $Health = $null
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $Health = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 2
            if ($Health.status -eq "ok") { break }
        }
        catch {}
    }
    if ($null -eq $Health -or $Health.status -ne "ok") {
        throw "后端启动失败，请检查 logs\backend-public.error.log。"
    }
    $Tunnel = Start-ManagedProcess `
        -Name "cloudflared" `
        -FilePath $CloudflaredPath `
        -ArgumentList @("tunnel", "run", "--token", $Token) `
        -WorkingDirectory $Root
    Write-Host "正在通过 https://$PublicHost 提供安全访问。" -ForegroundColor Green
    Wait-Process -Id $Tunnel.Id
    $Tunnel.Refresh()
    if ($Tunnel.ExitCode -ne 0) {
        throw "cloudflared 异常退出，退出码 $($Tunnel.ExitCode)，请检查 logs\cloudflared.error.log。"
    }
}
finally {
    Invoke-CleanupSteps -Steps @(
        @{ Label = "cloudflared"; Action = { Stop-ManagedProcess -Name "cloudflared" } }
        @{ Label = "backend-public"; Action = { Stop-ManagedProcess -Name "backend-public" } }
        @{ Label = "reranker-worker"; Action = { Stop-ManagedProcess -Name "reranker-worker" } }
        @{ Label = "Ollama"; Action = { Release-LocalModelLeases } }
        @{ Label = "端口 8000"; Action = { Assert-PortAvailable -Port 8000 } }
    )
}
