param(
    [ValidateSet("setup", "profiles", "plan", "run")]
    [string]$Action = "plan",
    [ValidateSet("smoke", "formal")]
    [string]$Suite = "formal",
    [string]$ProfileId,
    [string]$JudgeProfileId,
    [string]$RunId
)

$ErrorActionPreference = "Stop"
$BenchmarkRoot = $PSScriptRoot
$RepositoryRoot = Split-Path -Parent $BenchmarkRoot
$CacheRoot = Join-Path $BenchmarkRoot ".cache"
$TemporaryRoot = Join-Path $CacheRoot "tmp"

New-Item -ItemType Directory -Force -Path $TemporaryRoot | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $CacheRoot "pip") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $CacheRoot "huggingface") | Out-Null

$env:PIP_CACHE_DIR = Join-Path $CacheRoot "pip"
$env:TEMP = $TemporaryRoot
$env:TMP = $TemporaryRoot
$env:HF_HOME = Join-Path $CacheRoot "huggingface"
$env:XDG_CACHE_HOME = $CacheRoot

$Arguments = @("-m", "benchmarks.cli", $Action, "--suite", $Suite)
if ($ProfileId) {
    $Arguments += @("--profile-id", $ProfileId)
}
if ($JudgeProfileId) {
    $Arguments += @("--judge-profile-id", $JudgeProfileId)
}
if ($RunId) {
    $Arguments += @("--run-id", $RunId)
}

& (Join-Path $RepositoryRoot ".venv\Scripts\python.exe") @Arguments
exit $LASTEXITCODE
