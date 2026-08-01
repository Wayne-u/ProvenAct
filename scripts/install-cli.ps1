param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Cli = Join-Path $Root "cli"

if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "CLI 需要 Node.js 22.12 或更高版本。"
}
$NodeVersion = [Version]((node --version).TrimStart("v"))
if ($NodeVersion -lt [Version]"22.12.0") {
    throw "CLI 需要 Node.js 22.12 或更高版本，当前为 $NodeVersion。"
}

Push-Location $Cli
try {
    if (-not $SkipInstall) {
        npm install
    }
    npm run build
    npm link
}
finally {
    Pop-Location
}

Write-Host "CLI 已安装：provenact" -ForegroundColor Green
Write-Host "首次使用请运行 provenact auth login。" -ForegroundColor DarkGray
