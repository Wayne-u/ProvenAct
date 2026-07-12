param(
    [switch]$Inline,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

. (Join-Path $PSScriptRoot "ensure-ollama.ps1")

function Stop-BackendProcess {
    param([int]$ProcessId)
    try {
        Stop-Process -Id $ProcessId -Force -ErrorAction Stop
        Write-Host "已终止后端进程 PID $ProcessId。" -ForegroundColor Green
        Start-Sleep -Seconds 2
    }
    catch {
        Write-Host "无法终止进程 PID $ProcessId：$($_.Exception.Message)" -ForegroundColor Yellow
    }
}

$Listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($Listener) {
    $OwnerPid = $Listener.OwningProcess
    try {
        $Health = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 3
        if ($Health.status -eq "ok") {
            if ($Force) {
                Write-Host "强制重启 Local RAG（当前 PID $OwnerPid）..." -ForegroundColor Yellow
                Stop-BackendProcess -ProcessId $OwnerPid
            }
            else {
                Write-Host "Local RAG 已在 http://127.0.0.1:8000 运行（PID $OwnerPid），无需重复启动。" -ForegroundColor Green
                exit 0
            }
        }
    }
    catch {
        if ($Force) {
            Write-Host "强制释放端口 8000（当前 PID $OwnerPid）..." -ForegroundColor Yellow
            Stop-BackendProcess -ProcessId $OwnerPid
        }
        else {
            throw "端口 8000 已被进程 $OwnerPid 占用，且无法确认其是否为 Local RAG。请关闭该进程或使用 -Force 强制重启。"
        }
    }
    # 强制杀完后再次检查端口
    if ($Force -and (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
        throw "端口 8000 仍被占用，无法强制释放。请手动关闭占用进程或重启电脑。"
    }
}

Push-Location "$Root\frontend"
try { npm run build } finally { Pop-Location }

if ($Inline) {
    # 旧行为：在当前窗口阻塞运行
    Push-Location "$Root\backend"
    try {
        & $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 `
            1>> (Join-Path $Root "logs\backend.log") `
            2>> (Join-Path $Root "logs\backend.error.log")
    }
    finally { Pop-Location }
}
else {
    # 默认行为：弹出独立 PowerShell 窗口
    $BackendCommand = "cd `"$Root\backend`"; & `"$Python`" -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $BackendCommand
    Write-Host "已启动 Local RAG 生产服务 http://127.0.0.1:8000" -ForegroundColor Green
    Write-Host "关闭时请直接关闭对应的 PowerShell 窗口。" -ForegroundColor DarkGray
}
