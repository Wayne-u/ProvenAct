$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$LogDir = Join-Path $Root "logs"
$ModelCacheDir = Join-Path $Root "model_cache"
$env:HF_HOME = Join-Path $ModelCacheDir "huggingface"
$env:TORCH_HOME = Join-Path $ModelCacheDir "torch"
$env:DOCLING_CACHE_DIR = Join-Path $ModelCacheDir "docling"

function Stop-ProcessTree {
    param([int]$RootProcessId)
    $processes = Get-CimInstance Win32_Process
    $pending = @($RootProcessId)
    $tree = @()
    while ($pending.Count) {
        $current = $pending[0]
        $pending = @($pending | Select-Object -Skip 1)
        $children = @($processes | Where-Object { $_.ParentProcessId -eq $current } | ForEach-Object ProcessId)
        $pending += $children
        $tree = @($current) + $tree
    }
    foreach ($processId in $tree) {
        Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
    }
}

function Stop-ManagedService {
    param([string]$Name, [int]$Port)
    $pidFile = Join-Path $LogDir "$Name.pid"
    if (Test-Path $pidFile) {
        $managedPid = [int](Get-Content $pidFile -Raw)
        Stop-ProcessTree -RootProcessId $managedPid
        Remove-Item -LiteralPath $pidFile -Force
    }
    $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($listener) {
        Stop-ProcessTree -RootProcessId $listener.OwningProcess
    }
}

function Start-ManagedService {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [int]$Port
    )
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
    Stop-ManagedService -Name $Name -Port $Port
    $process = Start-Process -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -WorkingDirectory $WorkingDirectory `
        -WindowStyle Hidden `
        -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir "$Name.log") `
        -RedirectStandardError (Join-Path $LogDir "$Name.error.log")
    Set-Content -LiteralPath (Join-Path $LogDir "$Name.pid") -Value $process.Id
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 300
        if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
            return $process
        }
    }
    Stop-ProcessTree -RootProcessId $process.Id
    throw "$Name 启动失败，请检查 logs\$Name.error.log。"
}
