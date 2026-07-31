param(
    [ValidateSet("setup", "profiles", "plan", "preflight", "run")]
    [string]$Action = "plan",
    [ValidateSet("custom", "smoke", "formal", "harness_core", "skill_harness")]
    [string]$Suite = "custom",
    [string]$ProfileId,
    [string]$RunId,
    [ValidateSet("off", "low", "medium", "high", "xhigh", "max")]
    [string]$ThinkingEffort,
    [string[]]$HarnessTaskIds,
    [string[]]$HarnessTags,
    [int]$HarnessMaxCases,
    [string[]]$SkillTaskIds,
    [string[]]$SkillTags,
    [int]$SkillMaxCases
)

$ErrorActionPreference = "Stop"
$BenchmarkRoot = $PSScriptRoot
$RepositoryRoot = Split-Path -Parent $BenchmarkRoot
$CacheRoot = Join-Path $BenchmarkRoot ".cache"
$TemporaryRoot = Join-Path $CacheRoot "tmp"

New-Item -ItemType Directory -Force -Path $TemporaryRoot | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $CacheRoot "pip") | Out-Null

$env:PIP_CACHE_DIR = Join-Path $CacheRoot "pip"
$env:TEMP = $TemporaryRoot
$env:TMP = $TemporaryRoot
$env:XDG_CACHE_HOME = $CacheRoot
$env:PYTHONUTF8 = "1"

$Arguments = @("-X", "utf8", "-m", "benchmarks.cli", $Action, "--suite", $Suite)
if ($ProfileId) {
    $Arguments += @("--profile-id", $ProfileId)
}
if ($RunId) {
    $Arguments += @("--run-id", $RunId)
}
if ($ThinkingEffort) {
    $Arguments += @("--thinking-effort", $ThinkingEffort)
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
if ($SkillTaskIds) {
    $Arguments += @("--skill-task-ids", ($SkillTaskIds -join ","))
}
if ($SkillTags) {
    $Arguments += @("--skill-tags", ($SkillTags -join ","))
}
if ($PSBoundParameters.ContainsKey("SkillMaxCases")) {
    $Arguments += @("--skill-max-cases", "$SkillMaxCases")
}
& (Join-Path $RepositoryRoot ".venv\Scripts\python.exe") @Arguments
exit $LASTEXITCODE
