$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

Push-Location (Join-Path $root "backend")
try {
    & $python -m app.migrate_file_management
    if ($LASTEXITCODE -ne 0) { throw "File management migration failed" }
} finally {
    Pop-Location
}
