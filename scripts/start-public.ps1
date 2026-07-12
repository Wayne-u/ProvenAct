param(
    [Parameter(Mandatory = $true)]
    [string]$PublicHost
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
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
if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    throw "端口 8000 已有服务运行，请先关闭本地模式再启动公网模式。"
}

$env:RAG_SECURE_COOKIES = "true"
$env:RAG_PUBLIC_HTTPS = "true"
$env:RAG_ALLOWED_HOSTS = "localhost,127.0.0.1,$PublicHost"

. (Join-Path $PSScriptRoot "ensure-ollama.ps1")

Push-Location (Join-Path $Root "frontend")
try { npm run build } finally { Pop-Location }

$Backend = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1") `
    -WorkingDirectory (Join-Path $Root "backend") -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Root "logs\backend-public.log") `
    -RedirectStandardError (Join-Path $Root "logs\backend-public.error.log")

try {
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $Health = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 2
            if ($Health.status -eq "ok") { break }
        }
        catch {}
    }
    if ($Health.status -ne "ok") { throw "后端启动失败，请检查 logs\backend-public.error.log。" }
    Write-Host "正在通过 https://$PublicHost 提供安全访问。" -ForegroundColor Green
    & $CloudflaredPath tunnel run --token $Token *>> (Join-Path $Root "logs\cloudflared.log")
}
finally {
    $Listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if ($Listener) { Stop-Process -Id $Listener.OwningProcess -Force }
    if (-not $Backend.HasExited) { Stop-Process -Id $Backend.Id -Force }
}
