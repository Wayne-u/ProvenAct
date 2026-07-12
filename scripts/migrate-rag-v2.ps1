$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$backend = Join-Path $root "backend"

Push-Location $backend
try {
    & $python -m app.migrate_v2
    if ($LASTEXITCODE -ne 0) { throw "RAG v2 migration failed" }
} finally {
    Pop-Location
}
