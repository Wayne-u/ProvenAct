param(
    [ValidateSet("setup", "profiles", "plan", "run")]
    [string]$Action = "plan",
    [ValidateSet("custom", "smoke", "formal")]
    [string]$Suite = "custom",
    [string]$ProfileId,
    [string]$JudgeProfileId,
    [string]$RunId,
    [string[]]$Benchmarks,
    [ValidateSet("off", "low", "medium", "high", "xhigh")]
    [string]$ThinkingEffort,
    [ValidateSet("off", "low", "medium", "high", "xhigh")]
    [string]$JudgeThinkingEffort,
    [string[]]$HarnessTaskIds,
    [string[]]$HarnessTags,
    [int]$HarnessMaxCases,
    [string[]]$OctoCategories,
    [string[]]$OctoCaseIds,
    [int]$OctoMaxPerCategory,
    [int]$OctoMaxConflicts,
    [string[]]$BfclCategories,
    [string[]]$BfclCaseIds,
    [int]$BfclCasesPerCategory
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
$env:PYTHONUTF8 = "1"

$Arguments = @("-X", "utf8", "-m", "benchmarks.cli", $Action, "--suite", $Suite)
if ($ProfileId) {
    $Arguments += @("--profile-id", $ProfileId)
}
if ($JudgeProfileId) {
    $Arguments += @("--judge-profile-id", $JudgeProfileId)
}
if ($RunId) {
    $Arguments += @("--run-id", $RunId)
}
if ($Benchmarks) {
    $Arguments += @("--benchmarks", ($Benchmarks -join ","))
}
if ($ThinkingEffort) {
    $Arguments += @("--thinking-effort", $ThinkingEffort)
}
if ($JudgeThinkingEffort) {
    $Arguments += @("--judge-thinking-effort", $JudgeThinkingEffort)
}
if ($HarnessTaskIds) {
    $Arguments += @("--harness-task-ids", ($HarnessTaskIds -join ","))
}
if ($HarnessTags) {
    $Arguments += @("--harness-tags", ($HarnessTags -join ","))
}
if ($PSBoundParameters.ContainsKey("HarnessMaxCases")) {
    $Arguments += @("--harness-max-cases", "$HarnessMaxCases")
}
if ($OctoCategories) {
    $Arguments += @("--octo-categories", ($OctoCategories -join ","))
}
if ($OctoCaseIds) {
    $Arguments += @("--octo-case-ids", ($OctoCaseIds -join ","))
}
if ($PSBoundParameters.ContainsKey("OctoMaxPerCategory")) {
    $Arguments += @("--octo-max-per-category", "$OctoMaxPerCategory")
}
if ($PSBoundParameters.ContainsKey("OctoMaxConflicts")) {
    $Arguments += @("--octo-max-conflicts", "$OctoMaxConflicts")
}
if ($BfclCategories) {
    $Arguments += @("--bfcl-categories", ($BfclCategories -join ","))
}
if ($BfclCaseIds) {
    $Arguments += @("--bfcl-case-ids", ($BfclCaseIds -join ","))
}
if ($PSBoundParameters.ContainsKey("BfclCasesPerCategory")) {
    $Arguments += @("--bfcl-cases-per-category", "$BfclCasesPerCategory")
}

& (Join-Path $RepositoryRoot ".venv\Scripts\python.exe") @Arguments
exit $LASTEXITCODE
