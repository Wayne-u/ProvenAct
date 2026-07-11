$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "环境尚未安装，请先运行 scripts\setup.ps1。"
}

$Backend = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory "$Root\backend" -PassThru -WindowStyle Hidden

try {
    Push-Location "$Root\frontend"
    npm run dev
}
finally {
    Pop-Location
    if (-not $Backend.HasExited) { Stop-Process -Id $Backend.Id }
}

