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
$BackendAlreadyRunning = $false
if ($Listener) {
    $OwnerPid = $Listener.OwningProcess
    try {
        $Health = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 3
        if ($Health.status -eq "ok") {
            if ($Force) {
                Write-Host "强制重启后端（当前 PID $OwnerPid）..." -ForegroundColor Yellow
                Stop-BackendProcess -ProcessId $OwnerPid
            }
            else {
                Write-Host "复用已运行的后端 http://127.0.0.1:8000（PID $OwnerPid）。" -ForegroundColor Green
                $BackendAlreadyRunning = $true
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

if ($Inline) {
    # 旧行为：在当前窗口运行，后端作为隐藏进程，Ctrl+C 时一起结束
    $Backend = $null
    if (-not $BackendAlreadyRunning) {
        $Backend = Start-Process -FilePath $Python `
            -ArgumentList @("-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000") `
            -WorkingDirectory "$Root\backend" -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $Root "logs\backend-dev.log") `
            -RedirectStandardError (Join-Path $Root "logs\backend-dev.error.log")
    }
    try {
        Push-Location "$Root\frontend"
        npm run dev *>> (Join-Path $Root "logs\frontend-dev.log")
    }
    finally {
        Pop-Location
        if ($Backend -and -not $Backend.HasExited) { Stop-Process -Id $Backend.Id }
    }
}
else {
    # 默认行为：弹出独立 PowerShell 窗口，方便单独关闭和查看日志
    if (-not $BackendAlreadyRunning) {
        $BackendCommand = "cd `"$Root\backend`"; & `"$Python`" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000"
        Start-Process powershell -ArgumentList "-NoExit", "-Command", $BackendCommand
        Write-Host "已启动后端窗口 http://127.0.0.1:8000" -ForegroundColor Green
    }
    $FrontendCommand = "cd `"$Root\frontend`"; npm run dev"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $FrontendCommand
    Write-Host "已启动前端窗口 http://localhost:5173" -ForegroundColor Green
    Write-Host "关闭时请直接关闭对应的 PowerShell 窗口。" -ForegroundColor DarkGray
}
